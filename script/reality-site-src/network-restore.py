#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""network-tune 的有限原生恢复处理器。

本模块只描述、恢复九个托管 sysctl、固定模块持久文件中的 tcp_bbr 项，
以及工具自有 Swap 的 fstab 目标。它既不执行历史 rollback.sh，也不回放
历史命令、测速程序或整份外来配置。恢复协调器在确认及 CAS 后保存 before，
本处理器才进行一次原生应用；任何部分失败由协调器保留 recovery_pending。

管理器按源码加载本文件后显式注入 BACKUP_MODULE 和 TUNE_MODULE。这里不
导入 manager，避免循环导入，也避免将备份中的模块名或路径变成执行入口。
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
import copy
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import threading

try:
    import fcntl
except ImportError:  # Windows 仅使用临时目录、假命令和显式假激活器测试。
    fcntl = None

BACKUP_MODULE = None
TUNE_MODULE = None
FEATURE = "network-tune"
SCHEMA = 1
KIND = "network-tune-state"
OWNER = "reality-site-network-tune"
MARKER = "# Managed by " + OWNER
SYSCTL_KEYS = (
    "net.ipv4.tcp_congestion_control", "net.core.default_qdisc",
    "net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem", "net.core.rmem_max",
    "net.core.wmem_max", "net.ipv4.tcp_moderate_rcvbuf",
    "net.ipv4.tcp_slow_start_after_idle", "vm.swappiness",
)
FILE_PATHS = {
    "sysctl": "/etc/sysctl.d/99-bbr-direct.conf",
    "bbr_module": "/etc/modules-load.d/bbr-direct.conf",
    "fstab": "/etc/fstab",
}
SWAP_DIRECTORY = "/var/lib/reality-site/swap"
SWAP_NAME = re.compile(r"swap-[0-9a-f]{32}\.swap\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
MAX_FILE = 512 * 1024
MAX_JSON = 2 * 1024 * 1024
MAX_SWAPS = 64
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


class NetworkRestoreError(RuntimeError):
    """当前证据不足；只允许展示此处固定中文错误，不输出私有快照正文。"""


def _exact(value, keys, name):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise NetworkRestoreError(name + " 的字段集合不兼容。")


def _integer(value, minimum=0, maximum=(1 << 63) - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise NetworkRestoreError("状态中的整数超出允许范围。")
    return value


def _text(raw):
    try:
        return raw.decode("utf-8") if raw is not None else ""
    except UnicodeError:
        raise NetworkRestoreError("托管配置不是 UTF-8 文本，停止自动合并。") from None


def _safe_parents(path):
    # 写入目标和自有 Swap 的每层路径都禁止符号链接。依赖图中的系统
    # 只读链接另行解析，绝不使用这个例外扩大可写白名单。
    if any(parent.is_symlink() or (parent.exists() and not parent.is_dir())
           for parent in Path(path).parents):
        raise NetworkRestoreError("托管路径的父目录含链接或非目录。")


def _read_regular(path, *, maximum=MAX_JSON, expected_uid=0):
    path = Path(path)
    _safe_parents(path)
    try:
        before = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
            before.st_uid != expected_uid or before.st_size > maximum):
        raise NetworkRestoreError("状态文件的类型、归属或大小不可核实。")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        opened = os.fstat(descriptor)
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            raw = stream.read(maximum + 1)
        after, held = path.lstat(), os.fstat(descriptor)
        signature = lambda row: (row.st_dev, row.st_ino, row.st_size, row.st_mtime_ns,
                                 row.st_uid, row.st_gid, row.st_mode, row.st_nlink)
        if (len(raw) > maximum or signature(before) != signature(opened) or
                signature(opened) != signature(held) or signature(held) != signature(after)):
            raise NetworkRestoreError("状态文件在读取期间改变，未使用旧快照。")
        return raw
    finally:
        os.close(descriptor)


def _json_file(path, expected_uid):
    raw = _read_regular(path, expected_uid=expected_uid)
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        raise NetworkRestoreError("网络回执或事务账本不可解析。") from None
    if not isinstance(value, dict):
        raise NetworkRestoreError("网络回执或事务账本不是有限对象。")
    # 再用核心序列化拒绝 NaN/Infinity；正文始终留在内存和私有文件中。
    BACKUP_MODULE.canonical(value)
    return value


def protection_documents(deployment, host=None, args=None):
    """只读当前回执和固定事务目录，供统一轮换器提取受保护 RecordRef。"""
    del host, args
    uid = os.getuid() if hasattr(os, "getuid") else 0
    documents = []
    latest = _json_file(deployment.paths.at("/var/lib/reality-site/network-tune/latest.json"), uid)
    if latest is not None:
        documents.append({"kind": "receipt", "document": latest})
    folder = deployment.paths.at("/run/reality-site")
    _safe_parents(folder)
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise NetworkRestoreError("网络事务目录不能安全扫描，暂停轮换。")
    if folder.exists():
        children = sorted(folder.glob("network-tune-*"))
        if len(children) > MAX_SWAPS:
            raise NetworkRestoreError("网络事务目录数量过多，暂停自动扫描。")
        for child in children:
            if child.is_symlink() or not child.is_dir():
                raise NetworkRestoreError("网络事务目录存在未知成员，暂停轮换。")
            value = _json_file(child / "transaction.json", uid)
            if value is None:
                raise NetworkRestoreError("网络事务目录缺少可核实的账本。")
            documents.append({"kind": "transaction", "document": value})
    return documents


def current_references(deployment, host=None, args=None):
    """不追随备份路径、不执行文件；读取失败向上传递，不能冒充空引用集。"""
    if BACKUP_MODULE is None:
        raise NetworkRestoreError("备份核心尚未注入。")
    return BACKUP_MODULE.refs_in_documents(protection_documents(deployment, host, args),
        deployment.paths.at("/var/lib/reality-site/backup-history"))


class NetworkRestore:
    """显式依赖注入；测试必须提供假 native_guard/activator，不触碰系统 Swap。"""

    def __init__(self, deployment, host=None, args=None, *, native_guard=None,
                 activator=None, swap_probe=None, expected_uid=None):
        del host, args
        if BACKUP_MODULE is None or TUNE_MODULE is None or tuple(TUNE_MODULE.SYSCTL_KEYS) != SYSCTL_KEYS:
            raise NetworkRestoreError("恢复核心或受管 sysctl 白名单尚未正确注入。")
        self.backup, self.tune = BACKUP_MODULE, TUNE_MODULE
        self.deployment, self.paths = deployment, deployment.paths
        self.files = {key: self.paths.at(path) for key, path in FILE_PATHS.items()}
        self.uid = (os.getuid() if hasattr(os, "getuid") else 0) if expected_uid is None else expected_uid
        self.native_guard = self._require_native if native_guard is None else native_guard
        self.activator = self._native_activate if activator is None else activator
        self.swap_probe = self._probe_swap_file if swap_probe is None else swap_probe
        self.locked = False
        self.lease_identity = None

    def _require_native(self):
        if (sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0 or
                self.paths.root != Path("/")):
            raise NetworkRestoreError("真实恢复仅允许原生 Linux/root /；测试需显式注入假后端。")

    def call(self, command, *, check=True):
        # command 由本文件固定构造，永远不用 shell=True，不接受历史命令。
        return self.deployment.run(list(command), check=check, quiet=True, timeout=20)

    def value(self, key, value):
        if key not in SYSCTL_KEYS or not isinstance(value, str) or len(value) > 128:
            raise NetworkRestoreError("恢复值包含未知 sysctl 键或类型。")
        try:
            result = self.tune.sysctl_value(key, value)
        except (ValueError, self.tune.TuneError):
            raise NetworkRestoreError("原生 sysctl 值不能安全恢复。") from None
        if key in ("net.ipv4.tcp_moderate_rcvbuf", "net.ipv4.tcp_slow_start_after_idle") and result not in ("0", "1"):
            raise NetworkRestoreError("TCP 布尔参数只能取 0 或 1。")
        if key == "vm.swappiness" and not 0 <= int(result) <= 200:
            raise NetworkRestoreError("vm.swappiness 必须在 0–200 之间。")
        if key in ("net.core.rmem_max", "net.core.wmem_max") and int(result) < 1:
            raise NetworkRestoreError("socket 缓冲区上限必须为正整数。")
        if key in ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem"):
            result = " ".join(map(str, self.tune.parse_triplet(result)))
        elif key not in ("net.ipv4.tcp_congestion_control", "net.core.default_qdisc"):
            result = str(int(result))
        return result

    def sysctl(self):
        return {key: self.value(key, " ".join(self.call(["sysctl", "-n", key]).stdout.split()))
                for key in SYSCTL_KEYS}

    def algorithms(self):
        values = self.call(["sysctl", "-n", "net.ipv4.tcp_available_congestion_control"]).stdout.split()
        if not values or len(values) > 64 or any(not re.fullmatch(r"[a-z0-9_-]{1,32}", value) for value in values):
            raise NetworkRestoreError("当前可用拥塞控制算法列表不可核实。")
        return sorted(set(values))

    def machine(self):
        info = self.paths.root.stat()
        raw = _read_regular(self.paths.at("/etc/machine-id"), maximum=128, expected_uid=self.uid)
        token = None if raw is None else _text(raw).strip()
        if token is not None and not re.fullmatch(r"[0-9a-f]{32}", token):
            raise NetworkRestoreError("machine-id 不能用于确认同一 VPS 实例。")
        return {"machine_id_sha256": None if token is None else hashlib.sha256(token.encode()).hexdigest(),
                "root_dev": info.st_dev, "root_ino": info.st_ino}

    def boot_identity(self):
        # boot_id 是运行时依赖，只校验当前候选，不将历史 boot_id 写回。
        raw = _read_regular(self.paths.at("/proc/sys/kernel/random/boot_id"), maximum=128, expected_uid=self.uid)
        boot = None if raw is None else _text(raw).strip()
        if boot is not None and not UUID.fullmatch(boot):
            raise NetworkRestoreError("当前启动身份不可核实。")
        kernel = self.call(["uname", "-r"]).stdout.strip()
        if not re.fullmatch(r"[A-Za-z0-9._+-]{1,128}", kernel):
            raise NetworkRestoreError("当前内核版本不可核实。")
        return {"boot_id": boot, "kernel": kernel}

    def qdiscs(self):
        try:
            rows = json.loads(self.call(["tc", "-j", "qdisc", "show"]).stdout)
        except (ValueError, UnicodeError):
            raise NetworkRestoreError("实际接口队列不能核实，未猜测替换队列。") from None
        if not isinstance(rows, list) or len(rows) > 4096:
            raise NetworkRestoreError("实际接口队列列表不兼容。")
        stable = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("kind"), str):
                raise NetworkRestoreError("实际接口队列缺少类型。")
            # backlog、drop、统计计数会随正常流量变化，不参与确认 CAS。
            selected = {key: row[key] for key in ("kind", "dev", "handle", "parent", "root") if key in row}
            if any(not isinstance(value, (str, bool)) for value in selected.values()):
                raise NetworkRestoreError("实际接口队列的身份字段不可核实。")
            if "options" in row:
                if not isinstance(row["options"], dict) or len(self.backup.canonical(row["options"])) > MAX_FILE:
                    raise NetworkRestoreError("实际接口队列选项不能完整核实。")
                selected["options"] = row["options"]
            stable.append(selected)
        return sorted(stable, key=lambda row: self.backup.canonical(row))

    def _file_bodies(self, snapshot):
        if not isinstance(snapshot, dict) or type(snapshot.get("schema")) is not int:
            raise NetworkRestoreError("配置快照版本必须为明确整数。")
        bodies = self.backup.validate_files(snapshot, self.files, expected_uid=self.uid)
        for entry in snapshot["files"].values():
            if entry["kind"] == "file":
                if type(entry["bytes"]) is not int or type(entry["uid"]) is not int or entry["bytes"] > MAX_FILE:
                    raise NetworkRestoreError("配置快照的长度或归属类型不兼容。")
        if any(value is not None and not isinstance(value, bytes) for value in bodies.values()):
            raise NetworkRestoreError("网络恢复不允许配置符号链接。")
        return bodies

    def assignments(self, raw):
        try:
            result = self.tune.parse_sysctl_assignments(_text(raw), SYSCTL_KEYS)
            return {key: self.value(key, match[2].strip()) for key, (_, match) in result.items()}
        except (ValueError, self.tune.TuneError):
            raise NetworkRestoreError("受管 sysctl 赋值重复或语法复杂，未覆盖原文。") from None

    def module_enabled(self, raw):
        text = _text(raw)
        for line in text.splitlines():
            body = line.strip()
            if body and not body.startswith(("#", ";")) and body.split()[0] == "tcp_bbr" and body != "tcp_bbr":
                raise NetworkRestoreError("tcp_bbr 持久项使用复杂语法，未猜测后覆盖。")
        matches = [line for line in text.splitlines() if line.strip() == "tcp_bbr"]
        if len(matches) > 1:
            raise NetworkRestoreError("模块持久文件中 tcp_bbr 重复，不能猜测归属。")
        # 可以描述原有外来项，但 merge_module 只允许删除带自有标记的项。
        return bool(matches)

    def _swap_name(self, path):
        prefix = SWAP_DIRECTORY + "/"
        if not isinstance(path, str) or not path.startswith(prefix):
            return None
        name = path[len(prefix):]
        if not SWAP_NAME.fullmatch(name):
            raise NetworkRestoreError("自有 Swap 目录中出现未知目标名称。")
        return name

    def fstab_entries(self, raw):
        text, found = _text(raw), {}
        for number, line in enumerate(text.splitlines(keepends=True)):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            fields = stripped.split()
            name = self._swap_name(fields[0])
            if name is None:
                continue
            if (MARKER not in text or name in found or len(fields) != 6 or
                    fields[1:] != ["none", "swap", "sw", "0", "0"]):
                raise NetworkRestoreError("自有 Swap 的 fstab 条目重复、未标记或使用未知选项。")
            found[name] = number
        return found

    def active_swaps(self):
        # /proc 伪文件报告 st_size=0，因此使用有界读取，而不是依据大小猜内容。
        raw = _read_regular(self.paths.at("/proc/swaps"), maximum=MAX_FILE, expected_uid=self.uid)
        if raw is None:
            raise NetworkRestoreError("内核活动 Swap 列表缺失，未修改任何交换区。")
        lines = _text(raw).splitlines()
        if not lines or lines[0].split()[:2] != ["Filename", "Type"]:
            raise NetworkRestoreError("内核活动 Swap 列表的表头不兼容。")
        rows, seen = [], set()
        for line in lines[1:]:
            fields = line.split()
            if (len(fields) != 5 or fields[1] not in ("file", "partition") or
                    not fields[2].isdecimal() or not fields[3].isdecimal() or
                    not re.fullmatch(r"-?[0-9]+", fields[4]) or fields[0] in seen):
                raise NetworkRestoreError("内核活动 Swap 列表存在未知或重复状态。")
            if len(rows) >= 4096:
                raise NetworkRestoreError("活动交换区数量超过扫描上限。")
            size, used = int(fields[2]) * 1024, int(fields[3]) * 1024
            _integer(size, 1024)
            _integer(used, 0, size)
            priority = _integer(int(fields[4]), -(1 << 31), (1 << 31) - 1)
            seen.add(fields[0])
            rows.append({"path": fields[0], "type": fields[1], "size_bytes": size, "priority": priority})
        # 已用页数不参与目标和 CAS；正常运行的 Swap 不能因页数变化被误判。
        return sorted(rows, key=lambda row: row["path"])

    def _probe_swap_file(self, name):
        path = self.paths.at(SWAP_DIRECTORY) / name
        _safe_parents(path)
        try:
            before = path.lstat()
        except FileNotFoundError:
            return None
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != self.uid or
                stat.S_IMODE(before.st_mode) & 0o077 or not 1024 * 1024 <= before.st_size <= 2 * 1024 ** 3):
            raise NetworkRestoreError("自有 Swap 的类型、权限、大小或归属不兼容。")
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            opened = os.fstat(descriptor)
            # 交换头使用固定首 4 KiB 摘要。活动数据页不断变化，不能读取整个
            # Swap 做 fingerprint，也不能把其中用户数据存入备份。
            header = os.read(descriptor, 4096)
            after = path.lstat()
            identity = lambda row: (row.st_dev, row.st_ino, row.st_size, row.st_uid,
                                    row.st_gid, stat.S_IMODE(row.st_mode), row.st_nlink)
            if identity(before) != identity(opened) or identity(opened) != identity(after):
                raise NetworkRestoreError("自有 Swap 在读取期间被替换。")
            return {"device": after.st_dev, "inode": after.st_ino, "bytes": after.st_size,
                    "uid": after.st_uid, "gid": after.st_gid, "mode": stat.S_IMODE(after.st_mode),
                    "header_sha256": hashlib.sha256(header).hexdigest()}
        finally:
            os.close(descriptor)

    def swaps(self, fstab):
        persistent, active, foreign = self.fstab_entries(fstab), {}, []
        for row in self.active_swaps():
            name = self._swap_name(row["path"])
            if name is None:
                foreign.append(row)
            elif row["type"] != "file":
                raise NetworkRestoreError("自有 Swap 目标被用作未知类型交换区。")
            else:
                active[name] = row
        names = sorted(set(persistent) | set(active))
        if len(names) > MAX_SWAPS:
            raise NetworkRestoreError("自有 Swap 目标数量过多。")
        managed = []
        for name in names:
            file = self.swap_probe(name)
            if name in active and file is None:
                raise NetworkRestoreError("活动 Swap 文件缺失或改名，不能确认同 inode 归属。")
            managed.append({"name": name, "file": file, "active": name in active,
                            "size_bytes": active[name]["size_bytes"] if name in active else 0,
                            "persistent": name in persistent})
        return {"managed": managed, "foreign": foreign}

    def validate(self, payload):
        _exact(payload, ("schema", "kind", "owner", "machine", "sysctl", "files", "swap"), "网络备份")
        if type(payload["schema"]) is not int or payload["schema"] != SCHEMA or payload["kind"] != KIND or payload["owner"] != OWNER:
            raise NetworkRestoreError("网络备份版本或工具归属不兼容。")
        _exact(payload["machine"], ("machine_id_sha256", "root_dev", "root_ino"), "实例身份")
        machine_id = payload["machine"]["machine_id_sha256"]
        if machine_id is not None and (not isinstance(machine_id, str) or not HEX64.fullmatch(machine_id)):
            raise NetworkRestoreError("实例 machine-id 指纹不兼容。")
        _integer(payload["machine"]["root_dev"])
        _integer(payload["machine"]["root_ino"])
        _exact(payload["sysctl"], SYSCTL_KEYS, "受管 sysctl")
        for key, value in payload["sysctl"].items():
            if self.value(key, value) != value:
                raise NetworkRestoreError("网络备份的 sysctl 值未规范化。")
        bodies = self._file_bodies(payload["files"])
        self.assignments(bodies["sysctl"])
        self.module_enabled(bodies["bbr_module"])
        persistent = self.fstab_entries(bodies["fstab"])
        _exact(payload["swap"], ("managed", "foreign"), "Swap 目标")
        managed, foreign = payload["swap"]["managed"], payload["swap"]["foreign"]
        if not isinstance(managed, list) or len(managed) > MAX_SWAPS or not isinstance(foreign, list) or len(foreign) > 4096:
            raise NetworkRestoreError("Swap 目标列表不兼容。")
        seen, persisted = set(), set()
        for row in managed:
            _exact(row, ("name", "file", "active", "size_bytes", "persistent"), "自有 Swap")
            name = row["name"]
            if not isinstance(name, str) or not SWAP_NAME.fullmatch(name) or name in seen:
                raise NetworkRestoreError("自有 Swap 名称未知、重复或含路径。")
            if type(row["active"]) is not bool or type(row["persistent"]) is not bool or not (row["active"] or row["persistent"]):
                raise NetworkRestoreError("自有 Swap 目标缺少明确活动/持久状态。")
            seen.add(name)
            if row["persistent"]:
                persisted.add(name)
            file = row["file"]
            if file is not None:
                _exact(file, ("device", "inode", "bytes", "uid", "gid", "mode", "header_sha256"), "Swap 文件身份")
                for key in ("device", "inode", "uid", "gid"):
                    _integer(file[key])
                _integer(file["bytes"], 1024 * 1024, 2 * 1024 ** 3)
                _integer(file["mode"], 0, 0o777)
                if file["uid"] != self.uid or not isinstance(file["header_sha256"], str) or not HEX64.fullmatch(file["header_sha256"]):
                    raise NetworkRestoreError("Swap 文件归属或交换头指纹不兼容。")
            _integer(row["size_bytes"], 0, 2 * 1024 ** 3)
            if (row["active"] and (file is None or not 0 < row["size_bytes"] <= file["bytes"]) or
                    (not row["active"] and row["size_bytes"] != 0)):
                raise NetworkRestoreError("Swap 活动容量与文件身份不一致。")
        if persisted != set(persistent) or [row["name"] for row in managed] != sorted(seen):
            raise NetworkRestoreError("Swap 目标与受管 fstab 条目不一致或未排序。")
        foreign_seen = set()
        for row in foreign:
            _exact(row, ("path", "type", "size_bytes", "priority"), "外来 Swap 只读状态")
            path = row["path"]
            if (not isinstance(path, str) or not path.startswith("/") or len(path) > 4096 or
                    any(character.isspace() or ord(character) < 32 for character in path) or
                    path in foreign_seen or self._swap_name(path) is not None or row["type"] not in ("file", "partition")):
                raise NetworkRestoreError("外来 Swap 只读状态的路径或类型不兼容。")
            foreign_seen.add(path)
            _integer(row["size_bytes"], 1024)
            _integer(row["priority"], -(1 << 31), (1 << 31) - 1)
        if [row["path"] for row in foreign] != sorted(foreign_seen):
            raise NetworkRestoreError("外来 Swap 只读列表未排序。")
        self.backup.canonical(payload)
        return bodies

    def assert_quiet(self):
        documents = protection_documents(self.deployment)
        for envelope in documents:
            document = envelope["document"]
            if envelope["kind"] == "transaction":
                if type(document.get("schema")) is not int or document.get("schema") != 1 or document.get("status") not in ("closed", "recovered", "committed"):
                    raise NetworkRestoreError("存在在用、未决或未知网络事务；先完成原生恢复，未重放旧账本。")
            cleanup = document.get("cleanup")
            if isinstance(cleanup, dict) and (cleanup.get("watchdog_running") or cleanup.get("recovery_pending")):
                raise NetworkRestoreError("网络看门狗仍在用或原生恢复未决，暂停菜单恢复。")
        # prepare 在用户确认前只打开已有锁，不创建锁文件或目录。
        lease = self.paths.at("/run/lock/reality-site-network-tune.lock")
        _safe_parents(lease)
        if self.locked:
            info = lease.lstat()
            if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != self.lease_identity:
                raise NetworkRestoreError("持有的网络业务锁被替换，停止应用。")
        if not self.locked and lease.exists():
            if lease.is_symlink() or not lease.is_file() or lease.stat().st_uid != self.uid:
                raise NetworkRestoreError("网络业务锁不能核实。")
            with lease.open("rb") as handle:
                if fcntl:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        raise NetworkRestoreError("本 VPS 正在测绘或恢复，请等待当前业务锁释放。") from None
        return self.backup.fingerprint(documents)

    def dependencies(self):
        """只读原生 sysctl 依赖图；快照中的路径永远不参与图枚举或写入。"""
        effective, graph = {}, []
        for absolute in ("/etc/sysctl.d", "/run/sysctl.d", "/usr/local/lib/sysctl.d", "/usr/lib/sysctl.d", "/lib/sysctl.d"):
            folder = self.paths.at(absolute)
            if folder.is_dir():
                for path in sorted(folder.glob("*.conf")):
                    effective.setdefault(path.name, path)
        suspects = [path for path in effective.values() if path != self.files["sysctl"]]
        last = self.paths.at("/etc/sysctl.conf")
        if last.exists() or last.is_symlink():
            suspects.append(last)
        if len(suspects) > 4096:
            raise NetworkRestoreError("sysctl 依赖图过大，无法核实持久配置。")
        root = self.paths.root.resolve()
        for path in sorted(set(suspects), key=str):
            try:
                resolved = path.resolve(strict=True)
                resolved.relative_to(root)
            except (OSError, ValueError, RuntimeError):
                raise NetworkRestoreError("sysctl 只读依赖链接无法安全解析。") from None
            # 原生 /dev/null mask 是明确只读例外，不能成为恢复写入目标。
            if resolved == self.paths.at("/dev/null"):
                raw = b""
            else:
                raw = _read_regular(resolved, maximum=MAX_FILE, expected_uid=self.uid)
                if raw is None:
                    raise NetworkRestoreError("sysctl 依赖在读取期间消失。")
            graph.append({"path": str(path.relative_to(self.paths.root)), "target": str(resolved.relative_to(root)),
                          "sha256": hashlib.sha256(raw).hexdigest(), "assignments": self.assignments(raw)})
        return graph

    def capture(self):
        self.assert_quiet()
        snapshot = self.backup.capture_files(self.files, expected_uid=self.uid)
        bodies = self._file_bodies(snapshot)
        payload = {"schema": SCHEMA, "kind": KIND, "owner": OWNER, "machine": self.machine(),
                   "sysctl": self.sysctl(), "files": snapshot, "swap": self.swaps(bodies["fstab"])}
        self.validate(payload)
        # 多个原生读取不能提供全系统原子快照，因此在返回前再次读回有限范围；
        # 正常流量的页数和队列计数已经排除，实际配置变化则停止使用混合状态。
        if (self.backup.capture_files(self.files, expected_uid=self.uid) != snapshot or
                self.sysctl() != payload["sysctl"] or self.machine() != payload["machine"] or
                self.swaps(bodies["fstab"]) != payload["swap"]):
            raise NetworkRestoreError("网络状态在捕获期间改变，未保存混合快照。")
        return payload

    def identity(self):
        return {"machine": self.machine(), "boot": self.boot_identity(), "qdiscs": self.qdiscs(),
                "available_algorithms": self.algorithms(), "dependencies": self.dependencies(),
                "transactions_sha256": self.assert_quiet()}

    def _entry(self, before, raw):
        # 当前元数据也属于管理员配置；只合并受管内容，不恢复旧 uid/gid/mode。
        if raw is None:
            return {"kind": "absent"}
        metadata = {"mode": 0o644, "uid": self.uid, "gid": self.uid}
        if before["kind"] == "file":
            metadata = {key: before[key] for key in ("mode", "uid", "gid")}
        return {"kind": "file", "content_base64": base64.b64encode(raw).decode("ascii"),
                "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), **metadata}

    def merge_sysctl(self, current, source):
        text, target = _text(current), self.assignments(source)
        try:
            assignments = self.tune.parse_sysctl_assignments(text, SYSCTL_KEYS)
        except self.tune.TuneError:
            raise NetworkRestoreError("当前 sysctl 不能按受管键合并。") from None
        lines = text.splitlines(keepends=True)
        for key, (number, match) in assignments.items():
            # 来源缺少某个受管项时只移除该赋值行；其余文件和外来行原样保留。
            if key in target:
                lines[number] = match[1] + target[key] + match[3] + (match[4] or "")
            else:
                comment = match[3].lstrip()
                lines[number] = comment + (match[4] or "") if comment.startswith(("#", ";")) else ""
        combined = "".join(lines)
        missing = [key for key in SYSCTL_KEYS if key in target and key not in assignments]
        if missing:
            if combined and not combined.endswith("\n"):
                combined += "\n"
            if MARKER not in combined:
                combined += MARKER + "\n"
            combined += "".join(key + " = " + target[key] + "\n" for key in missing)
        return None if current is None and not combined else combined.encode("utf-8")

    def merge_module(self, current, source):
        target, text = self.module_enabled(source), _text(current)
        enabled = self.module_enabled(current)
        if target == enabled:
            return current
        if not target:
            if MARKER not in text:
                raise NetworkRestoreError("当前 tcp_bbr 持久项属于外来配置，未删除。")
            return "".join(line for line in text.splitlines(keepends=True) if line.strip() != "tcp_bbr").encode("utf-8")
        if any(line.strip() == "tcp_bbr" for line in text.splitlines()):
            raise NetworkRestoreError("当前 tcp_bbr 持久项属于外来配置，未认领或覆盖。")
        if text and not text.endswith("\n"):
            text += "\n"
        if MARKER not in text:
            text += MARKER + "\n"
        return (text + "tcp_bbr\n").encode("utf-8")

    def merge_fstab(self, current, target):
        existing, wanted = self.fstab_entries(current), {row["name"] for row in target if row["persistent"]}
        lines = _text(current).splitlines(keepends=True)
        for name, number in existing.items():
            if name not in wanted:
                lines[number] = ""
        text = "".join(lines)
        missing = sorted(wanted - set(existing))
        if missing:
            if text and not text.endswith("\n"):
                text += "\n"
            if MARKER not in text:
                text += MARKER + "；保留原有全部交换区。\n"
            text += "".join(SWAP_DIRECTORY + "/" + name + " none swap sw 0 0\n" for name in missing)
        return None if current is None and not text else text.encode("utf-8")

    def swap_preflight(self, source, before):
        current = {row["name"]: row for row in before["managed"]}
        target = {row["name"]: row for row in source["managed"]}
        for name, row in current.items():
            if row["active"] and (name not in target or not target[name]["active"] or
                                  target[name]["size_bytes"] != row["size_bytes"]):
                # 即使 Used=0 或 MemAvailable 较大，也不能证明 swapoff 不影响
                # 正在运行的业务。当前版本不缩小、不 swapoff，且不假称恢复完成。
                raise NetworkRestoreError("历史目标需要缩小或停用在用 Swap；本版在任何修改前停止。")
        result = []
        for name in sorted(target):
            row = copy.deepcopy(target[name])
            file = self.swap_probe(name)
            if file is None or row["file"] != file:
                raise NetworkRestoreError("历史 Swap 文件已缺失、换 inode、改权限或交换头，未重建或覆盖。")
            if name in current and current[name]["file"] != file:
                raise NetworkRestoreError("当前自有 Swap 身份已经改变。")
            if row["active"] and not current.get(name, {}).get("active", False):
                for foreign in before["foreign"]:
                    try:
                        alias = self.paths.at(foreign["path"]).stat()
                    except OSError:
                        raise NetworkRestoreError("不能核实外来活动 Swap 的 inode，未激活可能重复的目标。") from None
                    if (alias.st_dev, alias.st_ino) == (file["device"], file["inode"]):
                        raise NetworkRestoreError("历史自有 Swap inode 已被其他活动路径使用，未重复激活。")
                with self._held_swap(row):
                    pass  # 只读交换头预检；确认前不 swapon、不新增文件。
            result.append(row)
        return {"managed": result, "foreign": copy.deepcopy(before["foreign"])}

    def _check_persistence(self, snapshot):
        values = self.assignments(self._file_bodies(snapshot)["sysctl"])
        try:
            self.tune.SysctlPersistence(self.deployment).conflicts(values)
        except (ValueError, self.tune.TuneError):
            raise NetworkRestoreError("较晚的原生 sysctl 配置与恢复持久目标冲突，未改动外来文件。") from None

    def prepare(self, payload):
        source = self.validate(payload)
        before = self.capture()
        if payload["machine"] != before["machine"]:
            raise NetworkRestoreError("来源备份不属于当前 VPS 实例，未按主机名或 IP 猜测归属。")
        candidate = copy.deepcopy(before)
        candidate["sysctl"] = copy.deepcopy(payload["sysctl"])
        candidate["swap"] = self.swap_preflight(payload["swap"], before["swap"])
        current = self._file_bodies(before["files"])
        merged = {
            "sysctl": self.merge_sysctl(current["sysctl"], source["sysctl"]),
            "bbr_module": self.merge_module(current["bbr_module"], source["bbr_module"]),
            "fstab": self.merge_fstab(current["fstab"], candidate["swap"]["managed"]),
        }
        for name, raw in merged.items():
            candidate["files"]["files"][name] = self._entry(before["files"]["files"][name], raw)
        self.validate(candidate)
        identity = self.identity()
        algorithm = candidate["sysctl"]["net.ipv4.tcp_congestion_control"]
        if algorithm not in identity["available_algorithms"]:
            if algorithm != "bbr" or self.call(["modprobe", "-n", "-q", "tcp_bbr"], check=False).returncode != 0:
                raise NetworkRestoreError("历史拥塞算法不被当前内核提供，未升级内核或安装替代实现。")
        self._check_persistence(candidate["files"])
        changes = sum(before["sysctl"][key] != candidate["sysctl"][key] for key in SYSCTL_KEYS)
        file_changes = [name for name in self.files if before["files"]["files"][name] != candidate["files"]["files"][name]]
        summary = ("恢复 " + str(changes) + " 个受管运行值及 " + str(len(file_changes)) + " 份配置中的受管项；保留外来内容。",
                   "默认 TCP 拥塞控制只影响新连接；default_qdisc 不替换现有接口队列。",
                   "只恢复同 inode 自有 Swap 目标；不缩小、停用或删除任何在用交换区。")
        return self.backup.RestorePlan(before, candidate, summary, identity)

    @contextmanager
    def lock(self):
        # 与 RuntimeTransaction 使用同一业务 lease，先业务锁再 BackupStore
        # 短时锁。这里不跨用户交互；确认前 prepare 不创建任何锁文件。
        path = self.paths.at("/run/lock/reality-site-network-tune.lock")
        _safe_parents(path)
        key = str(path.absolute())
        with _LOCKS_GUARD:
            mutex = _LOCKS.setdefault(key, threading.RLock())
        with mutex:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise NetworkRestoreError("网络业务锁目标不安全。")
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                info = os.fstat(descriptor)
                current = path.lstat()
                if (info.st_uid != self.uid or info.st_nlink != 1 or not stat.S_ISREG(current.st_mode) or
                        (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)):
                    raise NetworkRestoreError("网络业务锁归属不安全。")
                if fcntl:
                    try:
                        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        raise NetworkRestoreError("已有网络测绘/恢复持有业务锁，未并行修改。") from None
                self.locked = True
                self.lease_identity = (info.st_dev, info.st_ino)
                yield
            finally:
                self.locked = False
                self.lease_identity = None
                os.close(descriptor)

    def _native_activate(self, descriptor_path):
        self._require_native()
        library = ctypes.CDLL(None, use_errno=True)
        activate = library.swapon
        activate.argtypes, activate.restype = (ctypes.c_char_p, ctypes.c_int), ctypes.c_int
        if activate(os.fsencode(descriptor_path), 0) != 0:
            raise NetworkRestoreError("原生 Swap 激活未成功；未回退命令、重发或删除文件。")

    @contextmanager
    def _held_swap(self, row):
        name, expected = row["name"], row["file"]
        path = self.paths.at(SWAP_DIRECTORY) / name
        if self.swap_probe(name) != expected:
            raise NetworkRestoreError("Swap 在激活前被替换。")
        _safe_parents(path)
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            held = os.fstat(descriptor)
            if (held.st_dev, held.st_ino, held.st_size) != (expected["device"], expected["inode"], expected["bytes"]):
                raise NetworkRestoreError("Swap 打开后不再指向历史同 inode 文件。")
            descriptor_path = "/proc/" + str(os.getpid()) + "/fd/" + str(descriptor)
            # blkid 只探测持有 fd 的 TYPE/LABEL，不格式化、不相信历史命令。
            checked = self.call(["blkid", "-p", "-o", "export", descriptor_path], check=False)
            fields = {}
            for line in checked.stdout.splitlines():
                if "=" in line:
                    key, value = line.split("=", 1)
                    if key in fields:
                        raise NetworkRestoreError("交换头探测结果重复，未激活。")
                    fields[key] = value
            if checked.returncode != 0 or fields.get("TYPE") != "swap" or fields.get("LABEL") != "reality-tune":
                raise NetworkRestoreError("现有文件不是工具标签的有效交换区，未格式化或激活。")
            if self.swap_probe(name) != expected:
                raise NetworkRestoreError("交换头探测期间 Swap 路径发生变化。")
            yield descriptor_path
        finally:
            os.close(descriptor)

    def _activate_existing(self, row):
        name, expected = row["name"], row["file"]
        with self._held_swap(row) as descriptor_path:
            # 单次原生调用；异常或超时结果未知时保留文件与 before 快照。
            self.activator(descriptor_path)
            if self.swap_probe(name) != expected:
                raise NetworkRestoreError("Swap 激活后路径身份变化；保留文件等待原生核查。")
            actual = {entry["path"]: entry for entry in self.active_swaps()}
            native_path = SWAP_DIRECTORY + "/" + name
            if native_path not in actual or actual[native_path]["size_bytes"] != row["size_bytes"]:
                raise NetworkRestoreError("Swap 激活后的活动容量未读回一致；未重发激活。")

    def apply(self, plan):
        if not isinstance(plan, self.backup.RestorePlan):
            raise NetworkRestoreError("恢复候选类型错误。")
        self.validate(plan.before)
        self.validate(plan.candidate)
        self.native_guard()
        if self.capture() != plan.before or self.identity() != plan.identity:
            raise NetworkRestoreError("恢复应用前状态再次改变，未覆盖新配置。")
        if plan.candidate["machine"] != plan.before["machine"] or plan.candidate["swap"]["foreign"] != plan.before["swap"]["foreign"]:
            raise NetworkRestoreError("恢复候选试图改变实例或外来交换区。")
        self.swap_preflight(plan.candidate["swap"], plan.before["swap"])
        self._check_persistence(plan.candidate["files"])
        loaded = False
        algorithm = plan.candidate["sysctl"]["net.ipv4.tcp_congestion_control"]
        if algorithm not in self.algorithms():
            if algorithm != "bbr":
                raise NetworkRestoreError("历史拥塞控制算法已经不可用。")
            self.call(["modprobe", "tcp_bbr"])
            loaded = True
            if algorithm not in self.algorithms():
                raise NetworkRestoreError("原生 BBR 模块加载后仍不可用；未重试或卸载其他模块。")
        file_changes = [name for name in self.files if plan.before["files"]["files"][name] != plan.candidate["files"]["files"][name]]
        if file_changes:
            whitelist = {name: self.files[name] for name in file_changes}
            subset = lambda snapshot: {"schema": 1, "kind": "files", "files": {name: snapshot["files"][name] for name in file_changes}}
            self.backup.replace_files(subset(plan.candidate["files"]), whitelist,
                expected=subset(plan.before["files"]), expected_uid=self.uid)
        changed = []
        for key in SYSCTL_KEYS:
            previous, target = plan.before["sysctl"][key], plan.candidate["sysctl"][key]
            if previous == target:
                continue
            if self.value(key, " ".join(self.call(["sysctl", "-n", key]).stdout.split())) != previous:
                raise NetworkRestoreError("受管运行值在写入前被其他操作更新，未覆盖。")
            self.call(["sysctl", "-w", key + "=" + target])
            changed.append(key)
            if self.value(key, " ".join(self.call(["sysctl", "-n", key]).stdout.split())) != target:
                raise NetworkRestoreError("原生 sysctl 热加载未读回一致；未重发或回放旧全配置。")
        current = {row["name"]: row for row in plan.before["swap"]["managed"]}
        activated = []
        for row in plan.candidate["swap"]["managed"]:
            if row["active"] and not current.get(row["name"], {}).get("active", False):
                self._activate_existing(row)
                activated.append(row["name"])
        return {"schema": 1, "kind": "network-tune-restore-result", "sysctl_keys": changed,
                "files": file_changes, "swap_activated": activated, "loaded_native_bbr": loaded,
                "default_congestion_control_for_new_connections": True, "existing_qdiscs_replaced": False}

    def verify(self, plan, result):
        _exact(result, ("schema", "kind", "sysctl_keys", "files", "swap_activated", "loaded_native_bbr",
                       "default_congestion_control_for_new_connections", "existing_qdiscs_replaced"), "恢复核验结果")
        if (type(result["schema"]) is not int or result["schema"] != 1 or result["kind"] != "network-tune-restore-result" or
                result["default_congestion_control_for_new_connections"] is not True or
                result["existing_qdiscs_replaced"] is not False or type(result["loaded_native_bbr"]) is not bool):
            return False
        expected_keys = [key for key in SYSCTL_KEYS if plan.before["sysctl"][key] != plan.candidate["sysctl"][key]]
        expected_files = [name for name in self.files if plan.before["files"]["files"][name] != plan.candidate["files"]["files"][name]]
        previous = {row["name"]: row for row in plan.before["swap"]["managed"]}
        expected_swaps = [row["name"] for row in plan.candidate["swap"]["managed"] if row["active"] and not previous.get(row["name"], {}).get("active", False)]
        if result["sysctl_keys"] != expected_keys or result["files"] != expected_files or result["swap_activated"] != expected_swaps:
            return False
        if self.capture() != plan.candidate:
            return False
        actual = self.identity()
        expected = copy.deepcopy(plan.identity)
        if result["loaded_native_bbr"]:
            expected["available_algorithms"] = sorted(set(expected["available_algorithms"]) | {"bbr"})
        return actual == expected


def register_handlers(registry, deployment, host, args):
    """统一管理器入口；不允许同功能的重复注册覆盖已审查处理器。"""
    handler = NetworkRestore(deployment, host, args)
    registry.register(FEATURE, BACKUP_MODULE.RestoreHandler(handler.prepare, handler.apply, handler.verify, handler.lock))
    return handler


def capture_payload(feature, deployment, host, args):
    """供已确认的新网络操作保存修改前状态；纯读取，不启动测速或申请资源。"""
    if feature != FEATURE:
        raise NetworkRestoreError("该处理器只能捕获 network-tune 状态。")
    return NetworkRestore(deployment, host, args).capture()
