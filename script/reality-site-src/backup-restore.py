#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""受控操作备份与交互恢复；不运行定时任务，不执行备份中的脚本。

管理器仅在确认执行修改后调用 ``BackupStore.create``，并在真实操作及
核验结束后调用 ``finish``。本模块管理自己的 ``backup-history`` 目录，
不凭旧目录名或 mtime 删除历史 ``backups``、账本或永久回退资料。

各功能的恢复由管理器显式注册 RestoreHandler：它重新读取当前实例，
仅构造该功能的有限候选，并使用原生 API/命令应用和核验。历史备份
不能选择处理器、指定任意命令或覆盖当前流量账本。
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import base64
import contextvars
import copy
from dataclasses import dataclass
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
from typing import Any, Callable
import uuid

try:
    import fcntl
except ImportError:  # Windows 只用于临时目录单元测试；正式管理器要求 Linux。
    fcntl = None

OWNER = "reality-site-setup"
SCHEMA = 1
KEEP = 5
MAX_PAYLOAD = 16 * 1024 * 1024
MAX_MANIFEST = 2 * 1024 * 1024
MAX_NATIVE_MEMBERS = 4096
MAX_NATIVE_BYTES = 1024 * 1024 * 1024
NATIVE_MARKER = ".reality-site-backup-owner.json"
NATIVE_NAME_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,199}\Z")
TERMINAL_STATUSES = frozenset(("complete", "failed"))
PROTECTED_STATUSES = frozenset(("pending", "recovery_pending", "rollback-unconfirmed", "unknown"))
ID_PATTERN = re.compile(r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{12}\Z")
FEATURE_PATTERN = re.compile(r"[a-z][a-z0-9-]{0,63}\Z")
_THREAD_LOCKS: dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()
_NATIVE_OPERATION = contextvars.ContextVar("reality_site_native_operation", default=None)


class BackupError(RuntimeError):
    """备份身份、当前状态或恢复证据不足；不得猜测后继续修改。"""


@dataclass(frozen=True)
class Feature:
    key: str
    label: str
    menus: tuple[str, ...]
    mutable: bool = True


# 同一功能的开启和关闭共享五次操作额度。只读菜单也列出来，但不会
# 为一次状态查询制造“修改前快照”。管理器可传入更新后的菜单编号。
FEATURES = (
    Feature("site", "安装或更新伪装站", ("1",)),
    Feature("acme", "申请或安装证书", ("2",)),
    Feature("nginx", "Nginx 与 SNI 配置", ("3",)),
    Feature("status", "查看状态", ("23",), False),
    Feature("kernel-check", "检查内核更新", ("16",), False),
    Feature("kernel-upgrade", "升级内核", ("17",)),
    Feature("kernel-cleanup", "清理旧内核", ("18",)),
    Feature("sui-cn-route", "S-UI 回国屏蔽安装或取消", ("4", "5")),
    Feature("sui-panel", "S-UI 公网面板开启或关闭", ("8", "9")),
    Feature("sui-monthly", "S-UI 自然月计划", ("10",)),
    Feature("ports", "检查在用端口", ("22",), False),
    Feature("hostname", "主机名", ("19",)),
    Feature("timezone-shanghai", "系统时区", ("20",)),
    Feature("ipv6-address", "分配 IPv6", ("21",)),
    Feature("network-tune", "网络调优与 Swap", ("15",)),
    Feature("sui-youtube", "YouTube 与 Music 配置安装或取消", ("6", "7")),
    Feature("dns", "DNS 解锁开启或关闭", ("11", "12")),
    Feature("github-ipv6", "GitHub IPv6 解决或取消", ("13", "14")),
    Feature("legacy", "旧原生备份（仅查看，不自动恢复）", ("旧备份",), False),
)


def canonical(value: Any) -> bytes:
    """使用 JSON 可表示的有限状态，不把 Python 对象或命令字符串反序列化执行。"""
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                       allow_nan=False) + "\n").encode("utf-8")


def fingerprint(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def clean_label(value: Any, limit: int = 180) -> str:
    text = str(value)
    text = "".join(char for char in text if ord(char) >= 32 and not 127 <= ord(char) <= 159)
    return text[:limit]


def result_value(value: Any) -> Any:
    """仅处理结构化结果；凭据仍可在私有快照中，但不能进入菜单结果展示。

    调用者应提交固定字段的变更与核验结果，不提交原始终端输出；后者
    可能混入一次性 bootstrap 或 API 令牌，无法用通用字符串过滤可靠剔除。
    """
    hidden = {"password", "token", "api_token", "api_key", "secret", "signature", "nonce",
              "bootstrap", "session_id", "authorization", "private_key", "raw_output", "stdout", "stderr"}
    if isinstance(value, dict):
        return {str(key): "[已隐藏]" if str(key).lower().replace("-", "_") in hidden else result_value(item)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [result_value(item) for item in value]
    if isinstance(value, str):
        return clean_label(value, 2048)
    if value is None or isinstance(value, (bool, int, float)):
        canonical(value)  # 拒绝 NaN/Infinity，不把异常数值写入回执。
        return value
    raise BackupError("备份结果必须是可审查的 JSON 状态。")


@dataclass(frozen=True)
class RecordRef:
    feature: str
    identifier: str


@dataclass(frozen=True)
class Record:
    ref: RecordRef
    directory: Path
    manifest: dict
    payload: Any
    version: tuple


@dataclass
class NativeOperationScope:
    """仅绑定当前调用上下文；每次认领原生目录后保留最新版清单视图。"""

    store: Any
    record: Record


def claim_current_artifact(path):
    """在刚创建的原生空目录处调用；没有修改操作上下文时不接管旧行为。

    管理器和原生功能共享一个 ContextVar，嵌套操作会在退出时还原外层
    上下文。这里不搜索目录、不推断归属，也不在状态查询时创建备份。
    """
    scope = _NATIVE_OPERATION.get()
    if scope is None:
        return None
    scope.record = scope.store.claim_artifact(scope.record, path)
    return scope.record


def validate_ref(ref: RecordRef) -> RecordRef:
    if (not isinstance(ref, RecordRef) or not isinstance(ref.feature, str) or
            not isinstance(ref.identifier, str) or not FEATURE_PATTERN.fullmatch(ref.feature) or
            not ID_PATTERN.fullmatch(ref.identifier)):
        raise BackupError("备份功能或编号格式错误。")
    return ref


def refs_in_documents(documents: Any, root: Path) -> set[RecordRef]:
    """从受控读取的当前回执/账本中提取对新目录的引用，旧目录始终不轮换。

    不跟随引用读取更多文件，更不执行其中的路径。调用者须先按本机
    私有文件策略读取当前回执；读取失败应向上传递，暂停轮换。
    """
    root = Path(root).absolute()
    result: set[RecordRef] = set()

    def visit(value):
        if isinstance(value, dict):
            if set(value) >= {"feature", "identifier"}:
                try:
                    result.add(validate_ref(RecordRef(value["feature"], value["identifier"])))
                except (TypeError, BackupError):
                    pass
            for child in value.values():
                visit(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                visit(child)
        elif isinstance(value, str):
            try:
                parts = Path(value).absolute().relative_to(root).parts
            except (ValueError, OSError):
                return
            if len(parts) >= 2:
                try:
                    result.add(validate_ref(RecordRef(parts[0], parts[1])))
                except BackupError:
                    pass

    visit(documents)
    return result


def _target_parents(path):
    """目标由运行时代码固定提供；备份不能自己扩大可写路径集合。"""
    for parent in path.parents:
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise BackupError("恢复目标的父路径包含链接或非目录。")


def capture_files(files: dict[str, Path], *, symlink_targets=None, expected_uid=0):
    """捕获显式白名单中的文件，不把 manifest 中的路径当可执行恢复指令。

    该工具只描述文件原始字节；主机名、时区、Nginx 等功能仍须自己的
    原生应用/核验处理器。S-UI 账本、数据库或包管理状态不能通用回放。
    """
    targets = symlink_targets or {}
    entries = {}
    for name, value in files.items():
        path = Path(value).absolute()
        _target_parents(path)
        try:
            before = path.lstat()
        except FileNotFoundError:
            entries[name] = {"kind": "absent"}
            continue
        if before.st_uid != expected_uid:
            raise BackupError("恢复目标不属于预期管理用户。")
        if stat.S_ISLNK(before.st_mode):
            link = os.readlink(path)
            if link not in targets.get(name, ()):
                raise BackupError("目标符号链接未在本功能的明确白名单中。")
            entries[name] = {"kind": "symlink", "target": link}
        elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1:
            if before.st_size > MAX_PAYLOAD:
                raise BackupError("恢复目标超过允许的文件大小。")
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                opened = os.fstat(descriptor)
                if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                    raise BackupError("目标文件在打开期间改变。")
                with os.fdopen(descriptor, "rb", closefd=False) as stream:
                    raw = stream.read(MAX_PAYLOAD + 1)
                after = path.lstat()
                identity = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
                if len(raw) > MAX_PAYLOAD or identity(before) != identity(after):
                    raise BackupError("目标文件在读取期间改变。")
            finally:
                os.close(descriptor)
            entries[name] = {"kind": "file", "content_base64": base64.b64encode(raw).decode("ascii"),
                             "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                             "mode": stat.S_IMODE(before.st_mode), "uid": before.st_uid, "gid": before.st_gid}
        else:
            raise BackupError("恢复目标必须是普通文件、缺省文件或白名单链接。")
    return {"schema": SCHEMA, "kind": "files", "files": entries}


def validate_files(snapshot, files, *, symlink_targets=None, expected_uid=0):
    """只接受固定白名单的完整描述；不允许历史文件新增路径或执行命令。"""
    if (not isinstance(snapshot, dict) or set(snapshot) != {"schema", "kind", "files"} or
            snapshot["schema"] != SCHEMA or snapshot["kind"] != "files" or
            not isinstance(snapshot["files"], dict) or set(snapshot["files"]) != set(files)):
        raise BackupError("文件备份结构与本功能白名单不一致。")
    targets = symlink_targets or {}
    decoded = {}
    for name, entry in snapshot["files"].items():
        if not isinstance(entry, dict):
            raise BackupError("文件备份条目不是对象。")
        kind = entry.get("kind")
        if kind == "absent" and set(entry) == {"kind"}:
            decoded[name] = None
        elif kind == "symlink" and set(entry) == {"kind", "target"}:
            if entry["target"] not in targets.get(name, ()):
                raise BackupError("备份链接目标不在本功能白名单中。")
            decoded[name] = entry["target"]
        elif kind == "file" and set(entry) == {"kind", "content_base64", "bytes", "sha256", "mode", "uid", "gid"}:
            if (entry["uid"] != expected_uid or isinstance(entry["mode"], bool) or
                    not isinstance(entry["mode"], int) or not 0 <= entry["mode"] <= 0o777 or
                    isinstance(entry["gid"], bool) or not isinstance(entry["gid"], int) or entry["gid"] < 0):
                raise BackupError("备份文件权限或所有者不允许恢复。")
            try:
                raw = base64.b64decode(entry["content_base64"], validate=True)
            except (ValueError, TypeError) as error:
                raise BackupError("备份原始文件编码无效。") from error
            if (len(raw) > MAX_PAYLOAD or len(raw) != entry["bytes"] or
                    hashlib.sha256(raw).hexdigest() != entry["sha256"]):
                raise BackupError("备份原始文件长度或 SHA256 不一致。")
            decoded[name] = raw
        else:
            raise BackupError("文件备份条目的类型或字段不兼容。")
    return decoded


def replace_files(snapshot, files, *, expected, symlink_targets=None, expected_uid=0):
    """仅写白名单文件并做确认期间 CAS；服务应用及语义核验由功能处理器负责。

    调用前必须已有恢复前快照。本工具不自动重放失败写入，也不自行
    启停服务；部分写入失败时外层保留 recovery_pending 和 before。
    """
    decoded = validate_files(snapshot, files, symlink_targets=symlink_targets, expected_uid=expected_uid)
    if capture_files(files, symlink_targets=symlink_targets, expected_uid=expected_uid) != expected:
        raise BackupError("恢复前文件已经改变，未覆盖新的配置。")

    def check_member(name, path):
        # 全体预检不能替代逐个提交前的复核：处理前一个文件时，原生命令
        # 或管理员仍可能更新后一个文件。只核对尚未提交的当前成员，已
        # 成功写入的成员不被误判为外部变化；任何后续变化立即停止。
        actual = capture_files({name: path}, symlink_targets=symlink_targets, expected_uid=expected_uid)
        if actual["files"][name] != expected["files"][name]:
            raise BackupError("批次期间的恢复目标已经改变，未覆盖新的配置。")

    for name, value in files.items():
        path = Path(value).absolute()
        _target_parents(path)
        entry = snapshot["files"][name]
        if entry["kind"] == "absent":
            check_member(name, path)
            path.unlink(missing_ok=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".reality-restore-", dir=path.parent)
        temporary = Path(temporary)
        try:
            if entry["kind"] == "symlink":
                os.close(descriptor)
                temporary.unlink()
                temporary.symlink_to(decoded[name])
            else:
                if hasattr(os, "fchmod"):
                    os.fchmod(descriptor, entry["mode"])
                else:
                    temporary.chmod(entry["mode"])
                if hasattr(os, "fchown"):
                    os.fchown(descriptor, expected_uid, entry["gid"])
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(decoded[name])
                    stream.flush()
                    os.fsync(stream.fileno())
            check_member(name, path)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    if capture_files(files, symlink_targets=symlink_targets, expected_uid=expected_uid) != snapshot:
        raise BackupError("恢复后的白名单文件原始字节或权限未读回一致。")
    return {"files_verified": True, "paths": list(files)}


class BackupStore:
    """每次修改一个记录；先 pending，真实核验完成后才轮换终态记录。"""

    def __init__(self, root, *, features=FEATURES, keep=KEEP, clock=None, protector=None,
                 expected_uid=0, strict_permissions=None, native_root=None):
        self.root = Path(root).absolute()
        # 原生子材料只能位于运行时代码明确给出的根目录。目录名来自已注册
        # 操作，不能把快照中的任意绝对路径当作删除指令。
        self.native_root = Path(native_root).absolute() if native_root is not None else self.root.parent / "backups"
        if self.native_root == self.root or self.root in self.native_root.parents or self.native_root in self.root.parents:
            raise BackupError("原生回退材料根目录须与操作历史目录分离。")
        features = tuple(features)
        self.features = {feature.key: feature for feature in features}
        if len(self.features) != len(features) or any(
                not isinstance(key, str) or not FEATURE_PATTERN.fullmatch(key) for key in self.features):
            raise BackupError("备份功能目录重复或格式错误。")
        if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
            raise BackupError("备份保留数量必须是正整数。")
        self.keep = keep
        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self.protector = protector or (lambda: set())
        self.expected_uid = expected_uid
        self.strict = os.name != "nt" if strict_permissions is None else strict_permissions
        self.lock_path = self.root / ".lock"
        with _THREAD_LOCKS_GUARD:
            self.thread_lock = _THREAD_LOCKS.setdefault(str(self.root), threading.RLock())

    def feature(self, key) -> Feature:
        if key not in self.features:
            raise BackupError("没有注册该备份功能。")
        return self.features[key]

    def _now(self):
        now = self.clock()
        if not isinstance(now, datetime.datetime) or now.tzinfo is None:
            raise BackupError("备份时间必须包含时区。")
        return now.astimezone(datetime.timezone.utc)

    def _parents(self, path):
        # 不跟随祖先目录的符号链接。无需改变系统原有父目录权限。
        for candidate in (path, *path.parents):
            if candidate.is_symlink():
                raise BackupError("备份路径包含符号链接：" + str(candidate))

    def _directory(self, path, *, create=False):
        self._parents(path)
        if not path.exists():
            if not create:
                raise BackupError("备份目录不存在。")
            path.mkdir(parents=True, mode=0o700)
            path.chmod(0o700)
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != self.expected_uid or
                (self.strict and stat.S_IMODE(info.st_mode) != 0o700)):
            raise BackupError("备份目录必须由受控用户管理并使用 0700。")
        return info

    def _file_info(self, path):
        self._parents(path)
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != self.expected_uid or
                (self.strict and stat.S_IMODE(info.st_mode) != 0o600) or info.st_nlink != 1):
            raise BackupError("备份文件须为受控用户的 0600 普通文件，且不能是硬链接。")
        return info

    @contextmanager
    def lock(self, *, create=False):
        with self.thread_lock:
            if not self.root.exists():
                if not create:
                    yield
                    return
                self._directory(self.root, create=True)
            else:
                self._directory(self.root)
            if not self.lock_path.exists():
                if not create:
                    raise BackupError("备份锁文件缺失，未接管未知目录。")
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(self.lock_path, flags, 0o600)
                os.close(descriptor)
            self._file_info(self.lock_path)
            descriptor = os.open(self.lock_path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            try:
                opened = os.fstat(descriptor)
                named = self._file_info(self.lock_path)
                if (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino):
                    raise BackupError("备份锁身份在打开期间改变。")
                if fcntl is not None:
                    fcntl.flock(descriptor, fcntl.LOCK_EX)
                elif os.name != "nt":
                    raise BackupError("Linux 备份操作需要原生 flock。")
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                os.close(descriptor)

    def _read_bytes(self, path, maximum):
        before = self._file_info(path)
        if before.st_size > maximum:
            raise BackupError("备份文件超过允许的大小。")
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            opened = os.fstat(descriptor)
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise BackupError("备份文件在打开期间改变。")
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                raw = stream.read(maximum + 1)
            after = self._file_info(path)
            version = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
            if len(raw) > maximum or version(before) != version(after):
                raise BackupError("备份文件在读取期间改变。")
            return raw, version(after)
        finally:
            os.close(descriptor)

    def _native_directory(self, name):
        """只接受原生材料根目录的直属受控目录；不按历史目录名猜测归属。"""
        if not isinstance(name, str) or not NATIVE_NAME_PATTERN.fullmatch(name):
            raise BackupError("原生材料目录名格式错误。")
        self._parents(self.native_root)
        base = self.native_root.lstat()
        if (not stat.S_ISDIR(base.st_mode) or base.st_uid != self.expected_uid or
                (self.strict and stat.S_IMODE(base.st_mode) & 0o022)):
            raise BackupError("原生材料根目录须由受控用户管理，且不能由其他用户写入。")
        folder = self.native_root / name
        self._directory(folder)
        if folder.is_mount():
            raise BackupError("原生材料目录是挂载点，未接管或删除。")
        return folder

    def _native_owner(self, name, ref=None):
        folder = self._native_directory(name)
        raw, _ = self._read_bytes(folder / NATIVE_MARKER, MAX_MANIFEST)
        try:
            marker = json.loads(raw)
        except (ValueError, UnicodeError) as error:
            raise BackupError("原生材料归属标记不是有效 JSON。") from error
        if (not isinstance(marker, dict) or set(marker) != {
                "owner", "schema", "kind", "feature", "identifier", "artifact"} or
                marker.get("owner") != OWNER or type(marker.get("schema")) is not int or
                marker.get("schema") != SCHEMA or marker.get("kind") != "native-artifact" or
                marker.get("artifact") != name):
            raise BackupError("原生材料归属标记异常，未接管或删除。")
        actual = validate_ref(RecordRef(marker.get("feature"), marker.get("identifier")))
        self.feature(actual.feature)
        if ref is not None and actual != ref:
            raise BackupError("原生材料不属于本次功能操作，未接管或删除。")
        return actual

    @staticmethod
    def _native_identity(info):
        # 排除 atime：只读哈希本身可能更新访问时间；其他身份、权限和修改
        # 时间必须一致，不能把人工补入或正在写入的材料当作已封存快照。
        return {"device": info.st_dev, "inode": info.st_ino,
                "mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid, "gid": info.st_gid,
                "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns}

    def _native_inventory(self, artifact, ref):
        """枚举当前真实目录后流式计算哈希；永不按清单中的成员路径读写。"""
        self._native_owner(artifact["name"], ref)
        folder = self._native_directory(artifact["name"])
        named = folder.lstat()
        if artifact["directory"] != {"device": named.st_dev, "inode": named.st_ino}:
            raise BackupError("原生材料目录身份已改变，暂停轮换。")
        entries = {}
        total = 0

        def capture(path, relative):
            nonlocal total
            if len(entries) >= MAX_NATIVE_MEMBERS:
                raise BackupError("原生材料成员过多，保留材料并暂停轮换。")
            self._parents(path)
            before = path.lstat()
            identity = self._native_identity(before)
            if (before.st_uid != self.expected_uid or
                    (self.strict and stat.S_IMODE(before.st_mode) & 0o6022)):
                raise BackupError("原生材料成员归属或写入权限异常，暂停轮换。")
            if stat.S_ISDIR(before.st_mode):
                if path.is_mount():
                    raise BackupError("原生材料包含挂载点，暂停轮换。")
                entries[relative] = {"kind": "directory", **identity}
                children = sorted(path.iterdir(), key=lambda child: child.name)
                for child in children:
                    child_relative = child.name if relative == "." else relative + "/" + child.name
                    capture(child, child_relative)
                if self._native_identity(path.lstat()) != identity:
                    raise BackupError("原生材料目录在读取期间改变，暂停轮换。")
            elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1:
                if before.st_size < 0 or total + before.st_size > MAX_NATIVE_BYTES:
                    raise BackupError("原生材料过大，保留材料并暂停轮换。")
                descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                digest = hashlib.sha256()
                count = 0
                try:
                    opened_identity = self._native_identity(os.fstat(descriptor))
                    # Windows 的路径 stat 与 CRT fstat 对重命名文件的 ctime
                    # 含义不同；临时目录测试仅在跨接口比较时排除此项。
                    # Linux 正式运行仍比较全部字段，后续路径读回也不省略。
                    comparable = lambda value: {key: item for key, item in value.items()
                                                if os.name != "nt" or key != "ctime_ns"}
                    if comparable(opened_identity) != comparable(identity):
                        raise BackupError("原生材料文件在打开期间改变，暂停轮换。")
                    with os.fdopen(descriptor, "rb", closefd=False) as stream:
                        while True:
                            chunk = stream.read(1024 * 1024)
                            if not chunk:
                                break
                            count += len(chunk)
                            if total + count > MAX_NATIVE_BYTES:
                                raise BackupError("原生材料在读取时超出大小上限，暂停轮换。")
                            digest.update(chunk)
                    finished = os.fstat(descriptor)
                    after = path.lstat()
                    # fd-open/fd-finish 使用同一接口，因此所有平台都必须
                    # 保留 ctime 等全部字段；只有 Windows 的跨接口比较
                    # 排除 ctime，不能顺带放宽读取期间自身发生的变化。
                    if (self._native_identity(finished) != opened_identity or finished.st_nlink != 1 or
                            finished.st_size != count or self._native_identity(after) != identity or after.st_nlink != 1 or
                            count != before.st_size):
                        raise BackupError("原生材料文件在读取期间改变，暂停轮换。")
                finally:
                    os.close(descriptor)
                total += count
                entries[relative] = {"kind": "file", **identity, "bytes": count,
                                     "sha256": digest.hexdigest()}
            else:
                raise BackupError("原生材料包含链接或特殊文件，暂停轮换。")

        capture(folder, ".")
        return {"schema": SCHEMA, "entries": entries, "bytes": total}

    def _validate_artifacts(self, manifest):
        artifacts = manifest.get("native_artifacts", [])
        if not isinstance(artifacts, list) or len(artifacts) > 64:
            raise BackupError("原生材料引用格式或数量异常。")
        names = set()
        for artifact in artifacts:
            if (not isinstance(artifact, dict) or set(artifact) != {
                    "name", "directory", "state", "inventory"} or
                    not isinstance(artifact["name"], str) or
                    not NATIVE_NAME_PATTERN.fullmatch(artifact["name"]) or artifact["name"] in names or
                    not isinstance(artifact["directory"], dict) or
                    set(artifact["directory"]) != {"device", "inode"} or
                    any(type(value) is not int or value < 0 for value in artifact["directory"].values()) or
                    artifact["state"] not in ("claimed", "sealed") or
                    (artifact["state"] == "claimed" and artifact["inventory"] is not None) or
                    (artifact["state"] == "sealed" and not isinstance(artifact["inventory"], dict))):
                raise BackupError("原生材料引用身份、归属或封存状态异常。")
            names.add(artifact["name"])
        return artifacts

    def claim_artifact(self, record, path):
        """只认领修改边界之后刚创建的空目录，返回更新后的 Record。

        一次操作的多个子材料共享同一条历史记录和五份额度。旧目录即使
        名字恰好相同，只要已有成员也不会补写标记或纳入自动删除范围。
        """
        if not isinstance(record, Record):
            raise BackupError("原生材料需要明确的当前操作记录。")
        path = Path(path).absolute()
        try:
            relative = path.relative_to(self.native_root).parts
        except ValueError as error:
            raise BackupError("原生材料不在本功能的受控根目录内。") from error
        if len(relative) != 1:
            raise BackupError("原生材料须为受控根目录的直属新目录。")
        name = relative[0]
        with self.lock():
            current = self._record(record.ref)
            if current.version != record.version or current.manifest["status"] != "pending":
                raise BackupError("当前操作记录已改变或已完成，未追加原生材料。")
            artifacts = self._validate_artifacts(current.manifest)
            if any(artifact["name"] == name for artifact in artifacts):
                raise BackupError("原生材料已被本次操作认领，未重复追加。")
            folder = self._native_directory(name)
            info = folder.lstat()
            if any(folder.iterdir()):
                raise BackupError("原生材料目录不是新空目录，未接管已有备份。")
            marker = {"owner": OWNER, "schema": SCHEMA, "kind": "native-artifact",
                      "feature": current.ref.feature, "identifier": current.ref.identifier,
                      "artifact": name}
            self._atomic_json(folder / NATIVE_MARKER, marker)
            after = folder.lstat()
            if (info.st_dev, info.st_ino) != (after.st_dev, after.st_ino):
                raise BackupError("原生材料目录在认领期间改变，未继续修改。")
            manifest = copy.deepcopy(current.manifest)
            manifest["native_artifacts"] = [*artifacts, {
                "name": name, "directory": {"device": after.st_dev, "inode": after.st_ino},
                "state": "claimed", "inventory": None}]
            self._atomic_json(current.directory / "manifest.json", manifest)
            return self._record(record.ref)

    @contextmanager
    def native_operation(self, record):
        """绑定当前原生材料认领上下文；不跨 API 或交互持有备份锁。"""
        current = self.read(record.ref)
        if current.version != record.version or current.manifest["status"] != "pending":
            raise BackupError("原生操作上下文需要当前未完成的操作记录。")
        scope = NativeOperationScope(self, current)
        token = _NATIVE_OPERATION.set(scope)
        try:
            yield scope
        finally:
            _NATIVE_OPERATION.reset(token)

    def references_in_documents(self, documents):
        """将当前受控回执里的历史或新原生材料引用映射到同一操作记录。

        无标记的旧目录不接管；有标记但身份异常时抛出错误，不能以空
        集合冒充引用扫描成功。这里只读取本机小标记，不获取业务锁。
        """
        result = refs_in_documents(documents, self.root)
        names = set()

        def visit(value):
            if isinstance(value, dict):
                for child in value.values():
                    visit(child)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    visit(child)
            elif isinstance(value, str):
                try:
                    parts = Path(value).absolute().relative_to(self.native_root).parts
                except (ValueError, OSError):
                    return
                if parts and NATIVE_NAME_PATTERN.fullmatch(parts[0]) and ".." not in parts:
                    names.add(parts[0])

        visit(documents)
        for name in names:
            folder = self.native_root / name
            marker = folder / NATIVE_MARKER
            if not marker.exists() and not marker.is_symlink():
                continue
            result.add(self._native_owner(name))
        return result

    def list_legacy(self):
        """只读列出未关联新历史的原生材料，不推断其功能或执行旧脚本。

        为判断新标记是否已关联，仅读取固定归属标记和新历史清单；不
        打开旧 manifest、数据库、快照正文或任何旧目录中的其他文件。
        """
        if not self.native_root.exists():
            if self.native_root.is_symlink():
                raise BackupError("原生材料根目录是链接，不能只读枚举。")
            return []
        self._parents(self.native_root)
        base = self.native_root.lstat()
        if (not stat.S_ISDIR(base.st_mode) or base.st_uid != self.expected_uid or
                (self.strict and stat.S_IMODE(base.st_mode) & 0o022)):
            raise BackupError("原生材料根目录归属或写入权限异常，不能只读枚举。")
        result = []
        with self.lock():
            for path in sorted(self.native_root.iterdir(), key=lambda item: item.name):
                info = path.lstat()
                if stat.S_ISDIR(info.st_mode):
                    reason = "缺少新操作的受控归属标记，不能证明功能及当前恢复条件。"
                    marker = path / NATIVE_MARKER
                    if marker.exists() or marker.is_symlink():
                        try:
                            ref = self._native_owner(path.name)
                            history = self.root / ref.feature / ref.identifier
                            self._directory(history.parent)
                            self._directory(history)
                            raw, _ = self._read_bytes(history / "manifest.json", MAX_MANIFEST)
                            manifest = json.loads(raw)
                            if (not isinstance(manifest, dict) or manifest.get("owner") != OWNER or
                                    type(manifest.get("schema")) is not int or manifest.get("schema") != SCHEMA or
                                    manifest.get("feature") != ref.feature or manifest.get("identifier") != ref.identifier or
                                    not any(artifact["name"] == path.name and artifact["directory"] == {
                                        "device": info.st_dev, "inode": info.st_ino}
                                        for artifact in self._validate_artifacts(manifest))):
                                raise BackupError("原生材料与新历史清单未关联。")
                            continue
                        except (BackupError, OSError, ValueError, TypeError):
                            reason = "归属标记异常或未关联新操作清单，只能查看原路径。"
                    kind = "目录"
                elif stat.S_ISLNK(info.st_mode):
                    kind = "链接"
                    reason = "这是链接，未跟随目标，不能自动恢复。"
                elif stat.S_ISREG(info.st_mode):
                    kind = "文件"
                    reason = "缺少功能归属及有限恢复描述，未读取文件正文。"
                else:
                    kind = "特殊成员"
                    reason = "这不是受控普通材料，不能自动恢复。"
                result.append({"path": str(path), "name": path.name, "kind": kind, "reason": reason})
        return result

    def _atomic_json(self, path, value):
        raw = canonical(value)
        if len(raw) > MAX_MANIFEST:
            raise BackupError("备份元数据过大。")
        if path.exists() or path.is_symlink():
            self._file_info(path)
        descriptor, temporary = tempfile.mkstemp(prefix=".new-", dir=path.parent)
        temporary = Path(temporary)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, 0o600)
            else:
                temporary.chmod(0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            if os.name != "nt":
                directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)

    def _record(self, ref, *, with_payload=True):
        validate_ref(ref)
        self.feature(ref.feature)
        folder = self.root / ref.feature / ref.identifier
        self._directory(folder.parent)
        self._directory(folder)
        raw, manifest_version = self._read_bytes(folder / "manifest.json", MAX_MANIFEST)
        try:
            manifest = json.loads(raw)
        except (ValueError, UnicodeError) as error:
            raise BackupError("备份清单不是有效 JSON。") from error
        if (not isinstance(manifest, dict) or manifest.get("owner") != OWNER or
                type(manifest.get("schema")) is not int or manifest.get("schema") != SCHEMA or
                manifest.get("feature") != ref.feature or manifest.get("identifier") != ref.identifier or
                not isinstance(manifest.get("status"), str) or
                manifest.get("status") not in TERMINAL_STATUSES | PROTECTED_STATUSES or
                not isinstance(manifest.get("restorable"), bool) or
                not isinstance(manifest.get("summary"), list) or
                not all(isinstance(value, str) for value in manifest["summary"]) or
                isinstance(manifest.get("sequence"), bool) or not isinstance(manifest.get("sequence"), int) or
                manifest["sequence"] < 1):
            raise BackupError("备份清单归属、功能、状态或顺序异常。")
        self._validate_artifacts(manifest)
        payload_raw, payload_version = self._read_bytes(folder / "snapshot.json", MAX_PAYLOAD)
        if (len(payload_raw) != manifest.get("payload_bytes") or
                hashlib.sha256(payload_raw).hexdigest() != manifest.get("payload_sha256")):
            raise BackupError("备份快照长度或 SHA256 不一致。")
        try:
            payload = json.loads(payload_raw)
        except (ValueError, UnicodeError) as error:
            raise BackupError("备份快照不是有效 JSON。") from error
        # 菜单与引用扫描不保留所有快照正文，避免小内存 VPS 为列出
        # 五份较大快照而同时驻留多份 JSON；真正恢复通过 read 加载一份。
        return Record(ref, folder, manifest, payload if with_payload else None,
                      (manifest_version, hashlib.sha256(raw).hexdigest(), payload_version,
                       hashlib.sha256(payload_raw).hexdigest()))

    def _list(self, feature):
        self.feature(feature)
        folder = self.root / feature
        if not folder.exists():
            return []
        self._directory(folder)
        records = []
        for child in folder.iterdir():
            # 未知成员不纳入轮换，也不猜测属于某个历史操作。
            if not ID_PATTERN.fullmatch(child.name):
                continue
            records.append(self._record(RecordRef(feature, child.name), with_payload=False))
        sequences = [record.manifest["sequence"] for record in records]
        if len(sequences) != len(set(sequences)):
            raise BackupError("备份顺序编号重复，停止选择和轮换。")
        return sorted(records, key=lambda row: (row.manifest["sequence"], row.ref.identifier), reverse=True)

    def list(self, feature):
        with self.lock():
            return self._list(feature)

    def read(self, ref):
        with self.lock():
            return self._record(ref)

    def create(self, feature, payload, *, summary, operation="update", restorable=True, source_backup=None):
        kind = self.feature(feature)
        if not kind.mutable:
            raise BackupError("只读菜单不创建修改前快照。")
        if not isinstance(restorable, bool) or not isinstance(summary, (str, list, tuple)):
            raise BackupError("备份恢复标志或描述格式错误。")
        summary = [clean_label(value) for value in ([summary] if isinstance(summary, str) else summary)]
        raw = canonical(payload)
        if len(raw) > MAX_PAYLOAD:
            raise BackupError("备份快照过大；数据库等永久回退资料应使用受控外部引用。")
        if source_backup is not None:
            validate_ref(source_backup)
        with self.lock(create=True):
            folder = self.root / feature
            self._directory(folder, create=True)
            records = self._list(feature)
            if source_backup is not None:
                self._record(source_backup)
            now = self._now()
            identifier = now.strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:12]
            ref = RecordRef(feature, identifier)
            target = folder / identifier
            target.mkdir(mode=0o700)
            target.chmod(0o700)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(target / "snapshot.json", flags, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            manifest = {"owner": OWNER, "schema": SCHEMA, "feature": feature,
                        "identifier": identifier, "sequence": 1 + max(
                            (record.manifest["sequence"] for record in records), default=0),
                        "operation": clean_label(operation), "created_at": now.isoformat(),
                        "status": "pending", "restorable": restorable, "summary": summary,
                        "payload_bytes": len(raw), "payload_sha256": hashlib.sha256(raw).hexdigest(),
                        "source_backup": ({"feature": source_backup.feature, "identifier": source_backup.identifier}
                                          if source_backup is not None else None)}
            self._atomic_json(target / "manifest.json", manifest)
            # 不在 create 时删除任何记录；当前修改和恢复尚未核验。
            return self._record(ref)

    def _protected(self):
        values = self.protector()
        if not isinstance(values, (set, frozenset, list, tuple)):
            raise BackupError("当前备份引用扫描格式异常，暂停轮换。")
        protected = {validate_ref(value) for value in values}
        for feature in self.features:
            for record in self._list(feature):
                if any(artifact["state"] != "sealed" for artifact in self._validate_artifacts(record.manifest)):
                    # 修改可能成功，但原生材料没有封存；保持记录及材料，
                    # 不凭终态标签将仍在写入或无法核验的目录删除。
                    protected.add(record.ref)
                if record.manifest["status"] in PROTECTED_STATUSES:
                    protected.add(record.ref)
                    source = record.manifest.get("source_backup")
                    if source is not None:
                        if not isinstance(source, dict):
                            raise BackupError("未决恢复的源备份引用异常，暂停轮换。")
                        protected.add(validate_ref(RecordRef(source.get("feature"), source.get("identifier"))))
        return protected

    def _prune(self, feature):
        records = self._list(feature)
        protected = self._protected()
        # 五份是普通终态记录额度；正在使用的回退和未决记录另外保留。
        eligible = [record for record in records if record.ref not in protected and
                    record.manifest["status"] in TERMINAL_STATUSES]
        victims = eligible[self.keep:]
        for record in victims:
            current = self._record(record.ref)
            if current.version != record.version or set(child.name for child in current.directory.iterdir()) != {
                    "manifest.json", "snapshot.json"}:
                raise BackupError("待轮换备份已改变或包含未知成员，暂停删除。")
            if current.directory.is_mount():
                raise BackupError("待轮换备份是挂载点，暂停删除。")
            for artifact in self._validate_artifacts(current.manifest):
                if (artifact["state"] != "sealed" or
                        self._native_inventory(artifact, current.ref) != artifact["inventory"]):
                    raise BackupError("待轮换原生材料的成员或哈希改变，暂停删除。")
        # 删除前已验证全部候选；每个受控目录仍在独立的 root 私有边界内。
        for record in victims:
            for artifact in self._validate_artifacts(record.manifest):
                if self._native_inventory(artifact, record.ref) != artifact["inventory"]:
                    raise BackupError("原生材料在删除前改变，暂停删除。")
                shutil.rmtree(self._native_directory(artifact["name"]))
            shutil.rmtree(record.directory)
        return [record.ref for record in victims]

    def prune(self, feature):
        with self.lock():
            return self._prune(feature)

    def finish(self, record, *, status="complete", result=None):
        if status not in TERMINAL_STATUSES | PROTECTED_STATUSES:
            raise BackupError("备份操作终态无效。")
        with self.lock():
            current = self._record(record.ref)
            if current.version != record.version:
                raise BackupError("操作备份已改变，未覆盖新回执。")
            if current.manifest["status"] in TERMINAL_STATUSES:
                raise BackupError("终态备份不能再次修改状态。")
            manifest = copy.deepcopy(current.manifest)
            manifest.update(status=status, completed_at=self._now().isoformat(),
                            result=result_value(result))
            artifact_error = None
            if status in TERMINAL_STATUSES:
                try:
                    for artifact in self._validate_artifacts(manifest):
                        artifact["inventory"] = self._native_inventory(artifact, current.ref)
                        artifact["state"] = "sealed"
                        if len(canonical(manifest)) > MAX_MANIFEST:
                            raise BackupError("本次原生材料清单过大，保留材料并暂停轮换。")
                except Exception as error:
                    # 原生材料封存失败与真实修改结果分开处理，避免把已
                    # 成功的 API/系统操作误报失败后重新执行。
                    artifact_error = "原生材料封存暂缓：" + clean_label(str(error), 500)
                    # 不将超大或半封存的清单写回；原始 claim 描述仍足够
                    # 绑定并保护所有本次材料，且不会撑满小内存机器。
                    if "native_artifacts" in current.manifest:
                        manifest["native_artifacts"] = copy.deepcopy(current.manifest["native_artifacts"])
            self._atomic_json(current.directory / "manifest.json", manifest)
            final = self._record(record.ref)
            removed = []
            rotation_error = artifact_error
            if status in TERMINAL_STATUSES and artifact_error is None:
                try:
                    removed = self._prune(record.ref.feature)
                except Exception as error:
                    # 修改已成功时，轮换错误不能被写成“修改失败”并诱发重发。
                    rotation_error = str(error)
            return {"record": final, "removed": removed, "rotation_error": rotation_error}


@dataclass(frozen=True)
class RestorePlan:
    before: Any
    candidate: Any
    summary: tuple[str, ...]
    identity: Any = None

    def fingerprint(self):
        if not isinstance(self.summary, tuple) or not all(isinstance(value, str) for value in self.summary):
            raise BackupError("恢复候选的说明必须是固定字符串列表。")
        return fingerprint({"before": self.before, "candidate": self.candidate,
                            "summary": self.summary, "identity": self.identity})


@dataclass(frozen=True)
class RestoreHandler:
    prepare: Callable[[Any], RestorePlan]
    apply: Callable[[RestorePlan], Any]
    verify: Callable[[RestorePlan, Any], bool]
    lock: Callable[[], Any] = nullcontext


class FeatureRegistry:
    def __init__(self, features=FEATURES):
        self.features = tuple(features)
        self.catalogue = {feature.key: feature for feature in self.features}
        if len(self.catalogue) != len(self.features):
            raise BackupError("恢复功能重复。")
        self.handlers: dict[str, RestoreHandler] = {}

    def register(self, key, handler):
        if key not in self.catalogue or not self.catalogue[key].mutable or not isinstance(handler, RestoreHandler):
            raise BackupError("只能为明确的修改功能注册受控恢复处理器。")
        if key in self.handlers:
            raise BackupError("恢复处理器不能被重复替换。")
        self.handlers[key] = handler


@dataclass(frozen=True)
class PreparedRestore:
    record: Record
    plan: RestorePlan
    plan_hash: str


class RestoreCoordinator:
    """每个恢复请求只执行一次；结果未知保留 before 快照和受保护源记录。"""

    def __init__(self, store, registry):
        self.store, self.registry = store, registry

    def prepare(self, ref):
        record = self.store.read(ref)
        if (record.manifest["status"] not in TERMINAL_STATUSES or not record.manifest["restorable"] or
                ref.feature not in self.registry.handlers):
            raise BackupError("该记录未完成、仅供审计或尚无受控恢复处理器。")
        plan = self.registry.handlers[ref.feature].prepare(copy.deepcopy(record.payload))
        if not isinstance(plan, RestorePlan):
            raise BackupError("恢复处理器未返回有限候选。")
        return PreparedRestore(record, plan, plan.fingerprint())

    def restore(self, prepared, *, approved=False):
        # 必须是真正布尔 True；字符串 'n' 或旧确认关键字不能被当作真值。
        if approved is not True:
            return {"status": "cancelled", "backup": None}
        if not isinstance(prepared, PreparedRestore):
            raise BackupError("恢复候选类型错误。")
        ref = prepared.record.ref
        handler = self.registry.handlers.get(ref.feature)
        if handler is None:
            raise BackupError("该功能没有受控恢复处理器。")
        with handler.lock():
            # 先取业务锁，再短时取备份锁；备份锁从不跨 API 或交互等待，
            # 避免与 S-UI 月度/路由共享锁形成相反锁顺序。
            current = self.store.read(ref)
            if current.version != prepared.record.version:
                raise BackupError("确认期间源备份改变，未恢复旧候选。")
            fresh = handler.prepare(copy.deepcopy(current.payload))
            if not isinstance(fresh, RestorePlan) or fresh.fingerprint() != prepared.plan_hash:
                raise BackupError("确认期间实际配置、实例或恢复候选改变，请重新选择。")
            if canonical(fresh.before) == canonical(fresh.candidate):
                return {"status": "unchanged", "backup": None}
            backup = self.store.create(ref.feature, fresh.before, summary=("恢复前的当前配置",),
                                       operation="restore", source_backup=ref)
            try:
                with self.store.native_operation(backup) as native_scope:
                    result = handler.apply(fresh)
                    if handler.verify(fresh, result) is not True:
                        raise BackupError("恢复结果尚未核验一致；保留恢复前快照，未重发。")
            except BaseException as error:
                self.store.finish(self.store.read(backup.ref), status="recovery_pending",
                                  result={"verified": False, "error_type": type(error).__name__})
                raise
            completed = self.store.finish(native_scope.record, status="complete",
                                          result={"verified": True, "changes": result})
            return {"status": "restored", "backup": completed["record"].ref,
                    "rotation_error": completed["rotation_error"]}


class RestoreMenu:
    """功能 → 备份 → 单序号 → 候选 → y/n；各层 0 返回，不改变主菜单循环。"""

    def __init__(self, store, registry, *, ask, say, confirmer=None):
        self.store, self.registry = store, registry
        self.ask, self.say = ask, say
        self.coordinator = RestoreCoordinator(store, registry)
        self.confirmer = confirmer

    def _selection(self, prompt, size):
        # 单选不使用回车全选；空输入留在当前层，不选择第一份或最新备份。
        value = self.ask(prompt)
        if value == "0":
            return None
        if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]*", value):
            raise BackupError("请输入一个备份序号；输入 0 返回。")
        selected = int(value) - 1
        if selected >= size:
            raise BackupError("备份序号超出当前列表。")
        return selected

    def _confirm(self):
        if self.confirmer is not None:
            return self.confirmer("确认恢复以上功能配置") is True
        value = self.ask("确认恢复以上功能配置 [y/n，回车 n]")
        return isinstance(value, str) and value.strip().lower() == "y"

    def legacy_menu(self):
        """旧材料仅展示路径和限制；单序号不会调用恢复或创建新备份。"""
        while True:
            rows = self.store.list_legacy()
            self.say("\n旧原生备份：仅查看，不自动恢复")
            if not rows:
                self.say("没有尚未关联新操作历史的原生材料。")
                return
            for index, row in enumerate(rows, 1):
                self.say(f"  {index}: {row['kind']} / " + clean_label(row["path"], 1000))
            try:
                index = self._selection("选择一份旧材料查看说明（0 返回）", len(rows))
                if index is None:
                    return
                row = rows[index]
                self.say("原路径：" + clean_label(row["path"], 1000))
                self.say(row["reason"])
                self.say("未读取材料正文、执行旧脚本、修改系统或删除文件。")
            except BackupError as error:
                self.say(str(error))

    def feature_menu(self, feature):
        if feature.key == "legacy":
            return self.legacy_menu()
        while True:
            records = self.store.list(feature.key)
            self.say("\n" + feature.label + "的备份：")
            if not records:
                self.say("没有该功能的操作备份。" if feature.mutable else "这是只读功能，不创建修改前备份。")
                return
            for index, record in enumerate(records, 1):
                manifest = record.manifest
                available = manifest["status"] in TERMINAL_STATUSES and manifest["restorable"] and \
                            feature.key in self.registry.handlers
                self.say(f"  {index}: {clean_label(manifest.get('created_at', ''))} / "
                         f"{clean_label(manifest['status'])} / " +
                         ("可恢复" if available else "仅审计或受保护") + " / " +
                         "；".join(clean_label(value) for value in manifest.get("summary", [])))
            try:
                index = self._selection("选择一份备份（0 返回）", len(records))
                if index is None:
                    return
                prepared = self.coordinator.prepare(records[index].ref)
                self.say("即将恢复的具体配置：")
                for message in prepared.plan.summary:
                    self.say("  " + clean_label(message, 500))
                outcome = self.coordinator.restore(prepared, approved=self._confirm())
                self.say({"cancelled": "已取消，未创建新备份或修改配置。",
                          "unchanged": "当前配置已经一致，未创建重复备份。",
                          "restored": "恢复已核验；恢复前的当前配置已另行备份。"}[outcome["status"]])
                if outcome.get("rotation_error"):
                    self.say("备份轮换暂缓：" + clean_label(outcome["rotation_error"], 500))
            except BackupError as error:
                self.say(str(error))

    def run(self):
        while True:
            self.say("\n恢复备份：选择相关功能")
            for index, feature in enumerate(self.registry.features, 1):
                self.say(f"  {index}: {'/'.join(feature.menus)}. {feature.label}")
            try:
                selected = self._selection("选择功能（0 返回主菜单）", len(self.registry.features))
                if selected is None:
                    return
                self.feature_menu(self.registry.features[selected])
            except BackupError as error:
                self.say(str(error))
