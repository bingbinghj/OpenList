#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按实际来源恢复本工具的主机设置；不执行备份中的 shell 或整机回放。

管理引擎通过 BACKUP_MODULE 注入备份协议，并把原 manager 模块作为 host
参数传入。这里不重新 import manager，不取得另一套部署实例，不重建数据库、
用户数据、ACME 账户、包管理数据库或外部 Nginx 业务文件。
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import copy
from dataclasses import asdict
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import socket
import ssl
import stat
import tempfile
import threading

try:
    import fcntl
except ImportError:  # Windows 仅运行临时 Paths 和假 runner 的隔离测试。
    fcntl = None

BACKUP_MODULE = globals().get("BACKUP_MODULE")
SCHEMA = 1
KIND = "host-restore"
FEATURES = ("site", "acme", "nginx", "kernel-upgrade", "kernel-cleanup",
            "hostname", "timezone-shanghai")
NATIVE_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,62}[A-Za-z0-9])?\Z")
ZONE = re.compile(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*\Z")
RELEASE = re.compile(r"[0-9][A-Za-z0-9.+~\-]*\Z")
GRUB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+\-]*\Z")
_LOCK = threading.RLock()


class HostRestoreError(RuntimeError):
    """来源、归属或核验不足时停止；错误文本不携带私钥和账户正文。"""


def _backup():
    if BACKUP_MODULE is None:
        raise HostRestoreError("主机恢复处理器尚未注入备份协议模块。")
    return BACKUP_MODULE


def _raw(entry):
    if not isinstance(entry, dict) or entry.get("kind") != "file":
        raise HostRestoreError("该恢复材料不是普通文件。")
    return base64.b64decode(entry["content_base64"], validate=True)


def _entry(raw, previous=None, *, mode=0o644):
    """从当前元数据构造有限文件候选；不把备份里的新路径加入白名单。"""
    previous = previous or {}
    return {"kind": "file", "content_base64": base64.b64encode(raw).decode("ascii"),
            "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
            "mode": previous.get("mode", mode), "uid": previous.get("uid", 0),
            "gid": previous.get("gid", 0)}


def _json(raw):
    try:
        value = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        raise HostRestoreError("当前受管 JSON 配置无法安全读取。") from None
    if not isinstance(value, dict):
        raise HostRestoreError("受管 JSON 配置必须是对象。")
    return value


def _json_entry(value, previous=None):
    return _entry((json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
                  previous, mode=0o600)


def _subset(snapshot, names):
    """在固定文件集合中选择本阶段允许写入的条目，不扩大路径白名单。"""
    return {"schema": snapshot["schema"], "kind": snapshot["kind"],
            "files": {name: copy.deepcopy(snapshot["files"][name]) for name in names}}


def _file_hash(path):
    """只捕获身份，不复制二进制或将旧程序作为恢复指令执行。"""
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise HostRestoreError("受管身份文件类型异常。")
    before = path.stat()
    if before.st_uid != 0 or before.st_nlink != 1:
        raise HostRestoreError("受管身份文件归属或硬链接数异常。")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    after = path.stat()
    identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns)
    if identity(before) != identity(after):
        raise HostRestoreError("身份文件在读取期间改变。")
    return {"sha256": digest.hexdigest(), "bytes": before.st_size,
            "mode": stat.S_IMODE(before.st_mode), "uid": before.st_uid, "gid": before.st_gid}


def _native_name(value):
    # 原生旧名称允许空值和大小写；恢复不能把原 transient 擅自固化成 static。
    if not isinstance(value, str) or (value and (len(value) > 64 or not NATIVE_NAME.fullmatch(value))):
        raise HostRestoreError("备份中的原生主机名无法安全表示。")
    if value and any(not part or part.startswith("-") or part.endswith("-")
                     for part in value.split(".")):
        raise HostRestoreError("备份中的原生主机名段不合法。")
    return value


class HostRestorer:
    def __init__(self, deployment, host, args=None):
        self.deployment, self.host, self.args = deployment, host, args
        self.paths, self.run = deployment.paths, deployment.run
        self.system = host.SystemSettingsManager(self.paths, runner=self.run)

    def _machine(self):
        root = self.paths.root.resolve()
        info = root.stat()
        machine = self.paths.at("/etc/machine-id")
        signature = _file_hash(machine)
        return {"machine_id_sha256": signature["sha256"] if signature else None,
                "root_dev": info.st_dev, "root_ino": info.st_ino}

    def _identity(self, extra=None):
        boot = self.paths.at("/proc/sys/kernel/random/boot_id")
        boot_id = boot.read_text("ascii").strip() if boot.is_file() else None
        return {"machine": self._machine(), "boot_id": boot_id, "extra": extra}

    @contextmanager
    def lock(self):
        """业务锁不跨交互等待；Coordinator 在取得此锁后重新计算完整候选。"""
        lock = self.paths.at("/run/lock/reality-site-host-restore.lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        for parent in lock.parents:
            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                raise HostRestoreError("主机恢复锁的父路径不可信。")
        with _LOCK:
            descriptor = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1:
                    raise HostRestoreError("主机恢复锁的文件归属不可信。")
                if fcntl is not None:
                    fcntl.flock(descriptor, fcntl.LOCK_EX)
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                os.close(descriptor)

    def _paths(self, feature, *, data=None):
        if feature == "hostname":
            return {"hosts": self.paths.at("/etc/hosts"), "hostname": self.paths.at("/etc/hostname")}
        if feature == "timezone-shanghai":
            return {"localtime": self.paths.at("/etc/localtime"), "timezone": self.paths.at("/etc/timezone")}
        if feature == "acme":
            return {"cert": self.paths.cert, "key": self.paths.key}
        if feature == "nginx":
            return {"http": self.paths.http, "stream": self.paths.stream,
                    "patch": self.paths.patch, "state": self.paths.state}
        if feature == "site" and data:
            return {"config": self.paths.at(data.rstrip("/") + "/config.json")}
        raise HostRestoreError("本功能没有可直接回放的固定文件集合。")

    def _source(self, payload, feature):
        if (not isinstance(payload, dict) or set(payload) != {"schema", "kind", "feature", "machine", "state"}
                or payload["schema"] != SCHEMA or payload["kind"] != KIND or payload["feature"] != feature
                or not isinstance(payload["state"], dict)):
            raise HostRestoreError("主机备份的类型或版本不兼容。")
        if payload["machine"] != self._machine():
            raise HostRestoreError("备份属于另一台主机或另一根文件系统，未恢复。")
        return payload["state"]

    def capture(self, feature):
        if feature not in FEATURES:
            raise HostRestoreError("主机功能不在受控恢复范围中。")
        state = getattr(self, "_capture_" + feature.replace("-", "_"))()
        return {"schema": SCHEMA, "kind": KIND, "feature": feature,
                "machine": self._machine(), "state": state}

    def prepare(self, feature, payload):
        source = self._source(payload, feature)
        before = self.capture(feature)
        candidate, summary, extra = getattr(self, "_prepare_" + feature.replace("-", "_"))(source, before)
        return _backup().RestorePlan(before, candidate, tuple(summary), self._identity(extra))

    def apply(self, feature, plan):
        # 再核对一次有限实际状态；不能把 prepare 的输出当任意文件写入方案执行。
        if self.capture(feature) != plan.before:
            raise HostRestoreError("实际主机配置在应用前改变，请重新选择恢复。")
        if self._identity(plan.identity["extra"]) != plan.identity:
            raise HostRestoreError("主机运行实例在应用前改变，未执行旧候选。")
        return getattr(self, "_apply_" + feature.replace("-", "_"))(plan)

    def verify(self, feature, plan, result):
        if not isinstance(result, dict) or result.get("verified") is not True:
            return False
        if self._identity(plan.identity["extra"]) != plan.identity:
            return False
        if feature == "nginx" and self._nginx_native_source() != plan.identity["extra"]["native"]:
            return False
        return self.capture(feature) == plan.candidate

    def _service(self, name):
        active = self.run(["systemctl", "is-active", name], check=False, quiet=True).stdout.strip()
        enabled = self.run(["systemctl", "is-enabled", name], check=False, quiet=True).stdout.strip()
        # 不把过渡状态、未知的 alias/static/masked 状态当 disabled 进行重写。
        if active not in ("active", "inactive", "failed", "unknown"):
            raise HostRestoreError("服务正在过渡或当前状态无法核实，请稍后重试。")
        return {"active": active, "enabled": enabled}

    def _capture_hostname(self):
        names = self.system.hostnames()
        for value in names.values():
            _native_name(value)
        pretty = self.run(["hostnamectl", "--pretty"], quiet=True).stdout.strip()
        return {"names": names, "pretty": pretty,
                "files": _backup().capture_files(self._paths("hostname"))}

    def _prepare_hostname(self, source, before):
        if set(source) != {"names", "pretty", "files"} or set(source["names"]) != {"static", "transient"}:
            raise HostRestoreError("主机名备份结构不兼容。")
        names = {kind: _native_name(value) for kind, value in source["names"].items()}
        files = self._paths("hostname")
        _backup().validate_files(source["files"], files)
        saved = source["files"]["files"]["hostname"]
        if (saved["kind"] == "file" and _raw(saved).decode("utf-8").strip() != names["static"]
                or saved["kind"] == "absent" and names["static"]):
            raise HostRestoreError("原生静态主机名与备份文件不一致。")
        candidate = copy.deepcopy(before)
        target = candidate["state"]
        target["names"] = names
        target["files"]["files"]["hostname"] = copy.deepcopy(saved)
        current = target["files"]["files"]["hosts"]
        text = _raw(current).decode("utf-8") if current["kind"] == "file" else ""
        for name in dict.fromkeys(names.values()):
            if name:
                text = self.host.hostname_hosts(text, name)
        target["files"]["files"]["hosts"] = _entry(text.encode("utf-8"), current)
        return candidate, ("恢复静态主机名：" + (names["static"] or "未设置"),
                           "恢复临时主机名：" + (names["transient"] or "未设置"),
                           "在当前 hosts 中补充回环映射；保留业务映射和 pretty 名称。"), None

    def _apply_hostname(self, plan):
        files = self._paths("hostname")
        target = plan.candidate["state"]
        # hostnamectl 管理真实 native 名称；文件替换只保留原始格式和权限，
        # 且 hosts 候选由当前正文局部追加生成，不复制历史整份 hosts。
        _backup().replace_files(_subset(target["files"], ("hosts",)), {"hosts": files["hosts"]},
                                expected=_subset(plan.before["state"]["files"], ("hosts",)))
        for kind in ("static", "transient"):
            self.run(["hostnamectl", "--" + kind, "set-hostname", target["names"][kind]], quiet=True)
        current = _backup().capture_files(files)
        if self.system.hostnames() != target["names"]:
            raise HostRestoreError("原生主机名核验未通过；恢复前快照已保留。")
        if current["files"]["hosts"] != target["files"]["files"]["hosts"]:
            raise HostRestoreError("hosts 在原生命令期间改变，保留同期修改并停止。")
        native = current["files"]["hostname"]
        if ((native["kind"] == "file" and _raw(native).decode("utf-8").strip() != target["names"]["static"])
                or (native["kind"] == "absent" and target["names"]["static"])):
            raise HostRestoreError("静态主机名文件在原生命令期间改变，未覆盖未知状态。")
        _backup().replace_files(target["files"], files, expected=current)
        for name in dict.fromkeys(target["names"].values()):
            if not name:
                continue
            records = self.system.resolve(name, None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM, flags=0)
            if not records or not all(ipaddress.ip_address(row[4][0]).is_loopback for row in records):
                raise HostRestoreError("恢复名称的 NSS 解析不是回环地址，未声明恢复成功。")
        return {"verified": True, "static": target["names"]["static"], "transient": target["names"]["transient"]}

    def _zone(self, value):
        if not isinstance(value, str) or not ZONE.fullmatch(value):
            raise HostRestoreError("时区必须是安全的 IANA 名称。")
        root = self.paths.at("/usr/share/zoneinfo").resolve()
        path = self.paths.at("/usr/share/zoneinfo/" + value)
        if not path.is_file() or not path.resolve().is_relative_to(root):
            raise HostRestoreError("系统 tzdata 没有该时区；不会执行备份中的时区文件或安装指令。")
        raw = path.read_bytes()
        if not raw.startswith(b"TZif"):
            raise HostRestoreError("系统时区数据不是 TZif 文件。")
        return path, raw

    def _zone_links(self, zone):
        path, _ = self._zone(zone)
        return {"localtime": ("/usr/share/zoneinfo/" + zone, "../usr/share/zoneinfo/" + zone, str(path))}

    def _tzdata_missing(self):
        """仅把不存在或真正为空的原生目录认定为无 tzdata，不掩盖部分损坏。

        这里不安装软件包，也不读取链接指向的外部目录；目录或父路径异常
        仍须拒绝，不能借“缺省”标记绕过正常时区恢复的来源校验。
        """
        root = self.paths.at("/usr/share/zoneinfo")
        for path in (root, *root.parents):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
                raise HostRestoreError("tzdata 目录或父路径的类型、归属异常，不能判定为缺省。")
        try:
            before = root.stat()
        except FileNotFoundError:
            return True
        if next(root.iterdir(), None) is not None:
            return False
        after = root.stat()
        identity = lambda info: (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
        if identity(before) != identity(after):
            raise HostRestoreError("tzdata 目录在审计检查期间改变，请重新操作。")
        return True

    def _clock_policy(self):
        return {key: self.run(["timedatectl", "show", "--property=" + key, "--value"], quiet=True).stdout.strip()
                for key in ("NTP", "LocalRTC")}

    def _capture_timezone_shanghai(self):
        zone = self.run(["timedatectl", "show", "--property=Timezone", "--value"], quiet=True).stdout.strip()
        if not isinstance(zone, str) or not ZONE.fullmatch(zone):
            raise HostRestoreError("时区必须是安全的 IANA 名称。")
        if self._tzdata_missing():
            # 最小 Debian 可能只有复制的 localtime、缺省文件或指向尚未安装
            # tzdata 的白名单链接。这些字节只做审计，不能声称可原生恢复。
            # 链接目标仍只来自已核验的当前时区名，禁止接受任意外部路径。
            path = self.paths.at("/usr/share/zoneinfo/" + zone)
            links = {"localtime": ("/usr/share/zoneinfo/" + zone, "../usr/share/zoneinfo/" + zone, str(path))}
            files = _backup().capture_files(self._paths("timezone-shanghai"), symlink_targets=links)
            policy = self._clock_policy()
            if not self._tzdata_missing():
                raise HostRestoreError("tzdata 在审计捕获期间出现，请按实际状态重新操作。")
            return {"zone": zone, "clock_policy": policy, "files": files,
                    "audit_only_reason": "tzdata-missing"}
        path, raw = self._zone(zone)
        files = _backup().capture_files(self._paths("timezone-shanghai"), symlink_targets=self._zone_links(zone))
        localtime = self.paths.at("/etc/localtime")
        if not localtime.is_file() or localtime.read_bytes() != raw:
            raise HostRestoreError("系统原生时区与 localtime 不一致，未建立可恢复快照。")
        return {"zone": zone, "clock_policy": self._clock_policy(), "files": files}

    def _prepare_timezone_shanghai(self, source, before):
        if source.get("audit_only_reason") == "tzdata-missing":
            raise HostRestoreError("该时区快照捕获时缺少 tzdata，仅供审计；安装后也不能将其当作可恢复来源。")
        if before["state"].get("audit_only_reason") == "tzdata-missing":
            raise HostRestoreError("当前系统缺少 tzdata，请先完成原生安装；恢复助手不会安装软件包。")
        if set(source) != {"zone", "clock_policy", "files"}:
            raise HostRestoreError("时区备份结构不兼容。")
        path, raw = self._zone(source["zone"])
        files = self._paths("timezone-shanghai")
        _backup().validate_files(source["files"], files, symlink_targets=self._zone_links(source["zone"]))
        candidate = copy.deepcopy(before)
        target = candidate["state"]
        target["zone"] = source["zone"]
        saved = source["files"]["files"]["localtime"]
        if saved["kind"] == "absent":
            raise HostRestoreError("时区来源缺少 localtime，无法用原生命令一致恢复。")
        # 使用当前 tzdata 的真实内容，避免把旧数据库字节覆到新的系统时区文件。
        target["files"]["files"]["localtime"] = ({"kind": "symlink", "target": saved["target"]}
            if saved["kind"] == "symlink" else _entry(raw, saved))
        timezone = source["files"]["files"]["timezone"]
        target["files"]["files"]["timezone"] = (copy.deepcopy(timezone) if timezone["kind"] == "absent"
            else _entry((source["zone"] + "\n").encode(), timezone))
        return candidate, ("恢复系统时区：" + source["zone"],
                           "使用当前 tzdata；保留 NTP、RTC 和账单计划独立时区。"), {"zone_sha256": hashlib.sha256(raw).hexdigest()}

    def _apply_timezone_shanghai(self, plan):
        target = plan.candidate["state"]
        _, zone_raw = self._zone(target["zone"])
        if hashlib.sha256(zone_raw).hexdigest() != plan.identity["extra"]["zone_sha256"]:
            raise HostRestoreError("目标 tzdata 在应用前更新，请重新选择恢复。")
        self.run(["timedatectl", "set-timezone", target["zone"]], quiet=True)
        files = self._paths("timezone-shanghai")
        links = self._zone_links(target["zone"])
        current = _backup().capture_files(files, symlink_targets=links)
        _, raw = self._zone(target["zone"])
        if (self.run(["timedatectl", "show", "--property=Timezone", "--value"], quiet=True).stdout.strip() != target["zone"]
                or not files["localtime"].is_file() or files["localtime"].read_bytes() != raw):
            raise HostRestoreError("系统时区在原生命令期间改变，未覆盖未知状态。")
        if current["files"]["timezone"] not in (plan.before["state"]["files"]["files"]["timezone"],
                                                 target["files"]["files"]["timezone"]):
            raise HostRestoreError("timezone 文件在原生命令期间改变，保留同期修改。")
        _backup().replace_files(target["files"], files, expected=current, symlink_targets=links)
        if self._clock_policy() != plan.before["state"]["clock_policy"]:
            raise HostRestoreError("NTP 或 RTC 策略在操作期间改变，尚未核验一致。")
        return {"verified": True, "zone": target["zone"]}

    def _nginx_settings(self, *, scope="nginx"):
        state = _backup().capture_files({"state": self.paths.state})["files"]["state"]
        stored = _json(_raw(state)) if state["kind"] == "file" else {}
        if stored and stored.get("owner") != "reality-site-setup":
            raise HostRestoreError("当前部署状态不属于本工具。")
        values = stored.get("settings", {})
        if not isinstance(values, dict):
            raise HostRestoreError("部署设置不是对象。")
        settings = self.host.Settings(**{key: value for key, value in values.items()
                                       if key in self.host.Settings.__dataclass_fields__})
        observed = self.deployment._nginx_actual(settings, scope=scope)
        for key, value in observed.items():
            setattr(settings, key, value)
        return settings, stored

    def _graph_identity(self):
        if not self.paths.main.is_file():
            return None
        graph = self.deployment.graph()
        return {str(path): _file_hash(path) for path in sorted(graph.files, key=str)}

    def _nginx_native_source(self):
        """证明 systemd 与原生语法检查使用本工具的默认配置来源。

        自定义 -c/-p、启动包装器或其他编译配置路径不自动迁移；否则
        对默认文件执行 nginx -t，不能证明正在运行的服务采用了这些文件。
        这里只读取 native 展示值，不执行其中的 argv 或 shell 文本。
        """
        start = self.run(["systemctl", "show", "nginx.service", "--property=ExecStart", "--value"], quiet=True).stdout.strip()
        match = re.fullmatch(r"\{\s*path=(.*?)\s*;\s*argv\[\]=(.*?)\s*;\s*ignore_errors=(?:yes|no)\s*;.*\}", start)
        if not match or match.group(1) != "/usr/sbin/nginx" or match.group(2).split(maxsplit=1)[:1] != ["/usr/sbin/nginx"]:
            raise HostRestoreError("Nginx 不是可验证的 Debian 默认启动方式，未修改默认配置文件。")
        if re.search(r"(?:^|\s)-[cp](?:\s|[^\s]*)", match.group(2)):
            raise HostRestoreError("Nginx 正在使用自定义 -c/-p 配置来源，请先明确其实际配置。")
        build = self.run(["nginx", "-V"], quiet=True)
        config = re.search(r"(?:^|\s)--conf-path=([^\s]+)", build.stdout + build.stderr)
        if not config or config.group(1).strip("'\"") != "/etc/nginx/nginx.conf":
            raise HostRestoreError("Nginx 编译默认配置路径不同，未恢复到未使用的配置文件。")
        return {"binary": match.group(1), "argv_sha256": hashlib.sha256(match.group(2).encode("utf-8")).hexdigest(),
                "config": str(self.paths.main)}

    def _capture_nginx(self):
        settings, _ = self._nginx_settings()
        files = _backup().capture_files(self._paths("nginx"))
        text = _raw(files["files"]["http"]).decode("utf-8") if files["files"]["http"]["kind"] == "file" else ""
        layout = {"http": bool(text), "tls": "# BEGIN REALITY SITE HTTPS" in text,
                  "stream": files["files"]["stream"]["kind"] == "file"}
        uses_managed = False
        if layout == {"http": True, "tls": True, "stream": True} and self.paths.main.is_file():
            graph = self.deployment.graph()
            uses_managed = (any(server.path.resolve() == self.paths.http.resolve() for server, _ in graph.http_servers)
                            and any(server.path.resolve() == self.paths.stream.resolve() for server, _ in graph.stream_servers))
        return {"parameters": asdict(settings), "layout": layout, "files": files,
                "service": self._service("nginx"), "graph": self._graph_identity(), "uses_managed": uses_managed}

    def _validate_nginx_source(self, source):
        if set(source) != {"parameters", "layout", "files", "service", "graph", "uses_managed"}:
            raise HostRestoreError("Nginx 备份结构不兼容。")
        _backup().validate_files(source["files"], self._paths("nginx"))
        parameters = source["parameters"]
        if not isinstance(parameters, dict) or set(parameters) != set(self.host.Settings.__dataclass_fields__):
            raise HostRestoreError("Nginx 备份的参数白名单不匹配。")
        if (any(type(parameters[key]) is not int for key in ("site_port", "reality_port", "tls_port", "legacy_port", "http_port", "https_port"))
                or type(parameters["ipv6"]) is not bool or not isinstance(parameters["legacy_hosts"], list)
                or any(not isinstance(value, str) or self.host.legacy_name(value) != value for value in parameters["legacy_hosts"])):
            raise HostRestoreError("历史 Nginx 端口、IPv6 开关或 legacy 名称类型不匹配。")
        settings = self.host.Settings(**copy.deepcopy(parameters)).validate()
        if source["layout"] != {"http": True, "tls": True, "stream": True}:
            raise HostRestoreError("初次安装前或仅 HTTP-01 的备份仅供审计；不会撤销当前入口及已迁移业务。")
        if source["uses_managed"] is not True:
            raise HostRestoreError("历史配置未在活动配置图中引用，仅供审计。")
        # 只接受本工具已知完整模板；历史原始正文不作为可执行 nginx 指令回放。
        files = source["files"]["files"]
        stream = self.host.parse_file(self.paths.stream, text=_raw(files["stream"]).decode("utf-8"))
        if self.deployment._nginx_layout(stream) != self.deployment._nginx_layout(
                self.host.parse_file(self.paths.stream, text=self.host.stream_config(settings))):
            raise HostRestoreError("历史 stream 与受管参数不一致，未恢复未知指令。")
        http = self.host.parse_file(self.paths.http, text=_raw(files["http"]).decode("utf-8"))
        allowed = (self.host.http_config(settings, self.paths, default=default) +
                   self.host.tls_config(settings, self.paths, version)
                   for default in (False, True) for version in ((1, 24, 0), (1, 26, 0)))
        if not any(self.deployment._nginx_layout(http) == self.deployment._nginx_layout(
                self.host.parse_file(self.paths.http, text=text)) for text in allowed):
            raise HostRestoreError("历史 HTTP/TLS 不是可完整表示的受管模板。")
        return settings

    def _prepare_nginx(self, source, before):
        saved = self._validate_nginx_source(source)
        current, stored = self._nginx_settings()
        if before["state"]["layout"] != {"http": True, "tls": True, "stream": True}:
            raise HostRestoreError("当前完整受管入口缺失；请先修复真实安装，不进行整图回放。")
        if before["state"]["uses_managed"] is not True:
            raise HostRestoreError("当前服务配置图未引用本工具的 HTTP/stream 文件，未修改闲置配置。")
        native_source = self._nginx_native_source()
        if saved.domain != current.domain:
            raise HostRestoreError("证书和现有入口域名不同，不能跨站点恢复。")
        # 当前外部 SNI 映射及迁移后的监听属于现有业务，优先保留当前值。
        # 恢复只选择自有入口参数；不能把历史 legacy 端口覆到仍在用的业务。
        values = asdict(current)
        for key in ("reality_port", "tls_port", "http_port", "https_port", "ipv6"):
            values[key] = getattr(saved, key)
        actual_site = self.deployment._openlist_actual()
        if not actual_site:
            raise HostRestoreError("实际 OpenList 安装缺失，未恢复指向空后端的 Nginx。")
        values["site_port"] = actual_site["site_port"]
        settings = self.host.Settings(**values).validate()
        self.deployment.validate_certificate(settings)
        self.deployment.check_site(settings)
        graph = self.deployment.graph()
        self.deployment.check_domain_conflicts(graph, settings)
        self.deployment.check_internal_conflicts(graph, settings)
        self.deployment.listener_preflight(settings)
        managed = {self.paths.http.resolve(), self.paths.stream.resolve()}
        for server, nodes in graph.http_servers + graph.stream_servers:
            if server.path.resolve() in managed:
                continue
            if any(self.host.listen_port(node) == settings.https_port and "udp" not in node.words[2:]
                   and "quic" not in node.words[2:] for node in nodes):
                raise HostRestoreError("候选入口端口已由现有 Nginx 业务使用；恢复不会再次迁移该业务。")
        version = self.run(["nginx", "-v"], quiet=True)
        match = re.search(r"nginx/(\d+)\.(\d+)\.(\d+)", version.stdout + version.stderr)
        if not match:
            raise HostRestoreError("无法核实当前 Nginx 版本。")
        native_version = tuple(int(value) for value in match.groups())
        default = not any(self.host.listen_port(node) == settings.http_port
                          for server, nodes in graph.http_servers if server.path.resolve() not in managed for node in nodes)
        candidate = copy.deepcopy(before)
        target = candidate["state"]
        target["parameters"] = asdict(settings)
        target_files = target["files"]["files"]
        target_files["http"] = _entry((self.host.http_config(settings, self.paths, default=default) +
                                     self.host.tls_config(settings, self.paths, native_version)).encode("utf-8"), target_files["http"])
        target_files["stream"] = _entry(self.host.stream_config(settings).encode("utf-8"), target_files["stream"])
        patch = _json(_raw(target_files["patch"])) if target_files["patch"]["kind"] == "file" else {}
        patch.update(listen="127.0.0.1", listen_port=settings.reality_port)
        tls = patch.setdefault("tls", {})
        if not isinstance(tls, dict) or not isinstance(tls.get("reality", {}), dict):
            raise HostRestoreError("当前入站模板的 TLS/reality 类型异常，未覆盖未知设置。")
        tls.update(enabled=True, server_name=settings.domain)
        reality = tls.setdefault("reality", {})
        if not isinstance(reality.get("handshake", {}), dict):
            raise HostRestoreError("当前入站模板的握手字段类型异常，未覆盖未知设置。")
        reality["enabled"] = True
        reality.setdefault("handshake", {}).update(server="127.0.0.1", server_port=settings.tls_port)
        target_files["patch"] = _json_entry(patch, target_files["patch"])
        stored = copy.deepcopy(stored)
        stored["settings"] = dict(stored.get("settings", {}), **asdict(settings))
        target_files["state"] = _json_entry(stored, target_files["state"])
        for path, name in ((self.paths.http, "http"), (self.paths.stream, "stream")):
            if target["graph"] is not None and str(path.resolve()) in target["graph"]:
                target["graph"][str(path.resolve())] = {key: value for key, value in target_files[name].items()
                                                        if key in ("sha256", "bytes", "mode", "uid", "gid")}
        return candidate, ("恢复本工具的 HTTP/TLS、REALITY 与 SNI 入口参数。",
                           "保留当前外部 SNI、迁移后端、OpenList 实际端口及 Nginx 服务状态。",
                           f"公网 TCP：{settings.http_port}/{settings.https_port}；REALITY 后端：127.0.0.1:{settings.reality_port}。"), {"graph": before["state"]["graph"], "native": native_source}

    def _apply_nginx(self, plan):
        files = self._paths("nginx")
        before, candidate = plan.before["state"], plan.candidate["state"]
        if self._nginx_native_source() != plan.identity["extra"]["native"]:
            raise HostRestoreError("Nginx 原生启动来源在应用前改变，未写入旧候选。")
        _backup().replace_files(candidate["files"], files, expected=before["files"])
        try:
            self.run(["nginx", "-t"], quiet=True)
            settings = self.host.Settings(**candidate["parameters"])
            self.deployment.check_site(settings)
            self.deployment.validate_certificate(settings)
            if before["service"]["active"] == "active":
                self.run(["systemctl", "reload", "nginx"], quiet=True)
        except Exception:
            # 只回滚自己刚写入且仍与 candidate 一致的文件；同期管理员修改
            # 会导致 CAS 拒绝覆盖，Coordinator 将保留 recovery_pending。
            _backup().replace_files(before["files"], files, expected=candidate["files"])
            self.run(["nginx", "-t"], quiet=True)
            if before["service"]["active"] == "active":
                self.run(["systemctl", "reload", "nginx"], quiet=True)
            raise
        return {"verified": True, "syntax_verified": True,
                "reload_performed": before["service"]["active"] == "active"}

    def _site_identity(self):
        marker = self.paths.at("/opt/openlist-lite/.install.json")
        signature = _file_hash(marker)
        if signature is None:
            return None
        state = _json(marker.read_bytes())
        if state.get("owner") != "openlist-lite" or state.get("service") != "openlist-lite":
            raise HostRestoreError("OpenList 安装标记不匹配本方案。")
        data = state.get("data", "/var/lib/openlist-lite")
        if (not isinstance(data, str) or not data.startswith("/") or "\\" in data or "\0" in data
                or ".." in data.split("/") or data.rstrip("/") == ""):
            raise HostRestoreError("OpenList 实际数据路径不安全。")
        unit = self.paths.at("/etc/systemd/system/openlist-lite.service")
        binary = self.paths.at("/opt/openlist-lite/openlist-lite")
        if _file_hash(unit) is None or _file_hash(binary) is None:
            raise HostRestoreError("OpenList 可验证的程序或自有服务单元缺失。")
        return {"data": data, "marker": signature, "unit": _file_hash(unit), "binary": _file_hash(binary)}

    def _capture_site(self):
        installed = self._site_identity()
        if installed is None:
            return {"installed": False}
        actual = self.deployment._openlist_actual()
        files = _backup().capture_files(self._paths("site", data=installed["data"]))
        value = _json(_raw(files["files"]["config"]))
        if value.get("listen") != "127.0.0.1:" + str(actual["site_port"]):
            raise HostRestoreError("OpenList 实际配置在捕获期间改变。")
        return {"installed": True, "identity": installed, "port": actual["site_port"],
                "files": files, "service": self._service("openlist-lite")}

    def _prepare_site(self, source, before):
        if source.get("installed") is not True or before["state"].get("installed") is not True:
            raise HostRestoreError("安装前快照仅供审计；恢复不卸载程序、不删除新账号或用户数据。")
        if set(source) != {"installed", "identity", "port", "files", "service"}:
            raise HostRestoreError("OpenList 恢复材料的结构不兼容。")
        if source["identity"] != before["state"]["identity"]:
            raise HostRestoreError("OpenList 程序、安装实例或服务单元已改变；不会回放旧程序和服务脚本。")
        number = self.host.port(source["port"])
        files = self._paths("site", data=before["state"]["identity"]["data"])
        _backup().validate_files(source["files"], files)
        saved = _json(_raw(source["files"]["files"]["config"]))
        if saved.get("listen") != "127.0.0.1:" + str(number):
            raise HostRestoreError("OpenList 历史 listen 与端口字段不一致。")
        service = source["service"]
        if not isinstance(service, dict) or set(service) != {"active", "enabled"} or service["active"] not in ("active", "inactive"):
            raise HostRestoreError("历史服务状态不是可原生恢复的稳定状态。")
        if service["enabled"] not in ("enabled", "disabled"):
            raise HostRestoreError("历史服务启用状态不支持安全恢复。")
        if before["state"]["service"]["enabled"] not in ("enabled", "disabled"):
            raise HostRestoreError("当前服务为 static、masked 或其他状态，未改变其原生管理方式。")
        if before["state"]["service"]["active"] not in ("active", "inactive"):
            raise HostRestoreError("当前 OpenList 服务不是稳定运行或停止状态，请先核对实际服务。")
        if number != before["state"]["port"]:
            nginx, _ = self._nginx_settings()
            if self.paths.stream.is_file() or self.paths.http.is_file() and "# BEGIN REALITY SITE HTTPS" in self.paths.http.read_text("utf-8"):
                raise HostRestoreError("OpenList 端口变化涉及当前 Nginx 依赖；请先明确调整后端，未恢复不一致入口。")
            self.deployment.listener_preflight(nginx, (number,))
        candidate = copy.deepcopy(before)
        target = candidate["state"]
        target["port"], target["service"] = number, copy.deepcopy(service)
        config = _json(_raw(target["files"]["files"]["config"]))
        config["listen"] = "127.0.0.1:" + str(number)
        if number != before["state"]["port"]:
            target["files"]["files"]["config"] = _json_entry(config, target["files"]["files"]["config"])
        return candidate, (f"OpenList 本机监听：127.0.0.1:{number}。",
                           "仅恢复 listen 和自有服务的启用/运行状态；保留当前账号、用户名和数据。"), None

    def _apply_site(self, plan):
        before, target = plan.before["state"], plan.candidate["state"]
        files = self._paths("site", data=before["identity"]["data"])
        _backup().replace_files(target["files"], files, expected=before["files"])
        if target["service"]["enabled"] != before["service"]["enabled"]:
            self.run(["systemctl", "enable" if target["service"]["enabled"] == "enabled" else "disable", "openlist-lite"], quiet=True)
        active = target["service"]["active"] == "active"
        if active:
            command = "restart" if target["port"] != before["port"] else "start"
            self.run(["systemctl", command, "openlist-lite"], quiet=True)
            settings = self.host.Settings(site_port=target["port"])
            self.deployment.check_site(settings)
        elif before["service"]["active"] == "active":
            self.run(["systemctl", "stop", "openlist-lite"], quiet=True)
        return {"verified": True, "port": target["port"], "active": active}

    def _capture_acme(self):
        files = _backup().capture_files(self._paths("acme"))
        kinds = {entry["kind"] for entry in files["files"].values()}
        if kinds == {"absent"}:
            return {"installed": False, "files": files}
        if kinds != {"file"}:
            raise HostRestoreError("证书和私钥应同时存在且是普通文件。")
        settings, _ = self._nginx_settings(scope="acme")
        return {"installed": True, "domain": settings.domain, "files": files,
                "service": self._service("nginx")}

    def _check_certificate(self, files, name):
        self.host.domain(name)
        _backup().validate_files(files, self._paths("acme"))
        if any(entry["kind"] != "file" for entry in files["files"].values()):
            raise HostRestoreError("证书备份缺少完整证书和私钥。")
        # 临时目录只用于标准 TLS/openssl 的离线验证，退出时自动销毁。
        # 不把备份文件当 shell、ACME reloadcmd 或新服务单元执行。
        with tempfile.TemporaryDirectory(prefix="reality-site-cert-verify-") as folder:
            root = Path(folder)
            root.chmod(0o700)
            cert, key = root / "certificate.pem", root / "private-key.pem"
            for name_, path in (("cert", cert), ("key", key)):
                path.write_bytes(_raw(files["files"][name_]))
                path.chmod(0o600)
            try:
                ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
                self.run(["openssl", "x509", "-in", cert, "-noout", "-checkend", "0"], quiet=True)
                self.run(["openssl", "verify", "-partial_chain", "-trusted", cert,
                          "-verify_hostname", name, cert], quiet=True)
            except Exception:
                raise HostRestoreError("旧证书与私钥不匹配、已到期、尚未生效或域名不匹配。") from None

    def _prepare_acme(self, source, before):
        if source.get("installed") is not True or before["state"].get("installed") is not True:
            raise HostRestoreError("首次申请前的证书快照仅供审计；不会删除当前证书、ACME 账户或续期任务。")
        if set(source) != {"installed", "domain", "files", "service"}:
            raise HostRestoreError("证书备份结构不兼容。")
        if source["domain"] != before["state"]["domain"]:
            raise HostRestoreError("当前站点域名与历史证书域名不同。")
        self._check_certificate(source["files"], source["domain"])
        candidate = copy.deepcopy(before)
        candidate["state"]["files"] = copy.deepcopy(source["files"])
        # 所有私钥都以 0600 恢复；不借历史文件模式重新暴露私钥。
        candidate["state"]["files"]["files"]["key"]["mode"] = 0o600
        return candidate, ("恢复当前域名的完整证书与私钥到固定安装路径。",
                           "保留 ACME 账户、自动续期、HTTP-01 入口和 Nginx 当前服务状态。"), None

    def _apply_acme(self, plan):
        before, candidate = plan.before["state"], plan.candidate["state"]
        files = self._paths("acme")
        _backup().replace_files(candidate["files"], files, expected=before["files"])
        try:
            settings = self.host.Settings(domain=candidate["domain"])
            self.deployment.validate_certificate(settings)
            if before["service"]["active"] == "active":
                self.run(["nginx", "-t"], quiet=True)
                self.run(["systemctl", "reload", "nginx"], quiet=True)
        except Exception:
            _backup().replace_files(before["files"], files, expected=candidate["files"])
            if before["service"]["active"] == "active":
                self.run(["nginx", "-t"], quiet=True)
                self.run(["systemctl", "reload", "nginx"], quiet=True)
            raise
        return {"verified": True, "certificate_pair_verified": True,
                "reload_performed": before["service"]["active"] == "active"}

    def _grub_entries(self):
        """只识别 Debian 生成的、含确定内核镜像的静态 menuentry。

        这是读配置的有限识别器，不是 shell 解释器。菜单 ID 只从已生成的
        root 管理 grub.cfg 取出；备份提供的标题、命令或 ID 均不会被执行。
        对复杂自定义菜单、重复目标和恢复模式保持拒绝，不猜测序号。
        """
        path = self.paths.at("/boot/grub/grub.cfg")
        signature = _file_hash(path)
        if signature is None:
            return [], None
        rows = path.read_text("utf-8").splitlines()
        declarations = []
        for index, row in enumerate(rows):
            match = re.match(r"^([ \t]*)(submenu|menuentry)\s+(.*?)\s*\{\s*$", row)
            if not match:
                continue
            indentation, kind, text = match.groups()
            try:
                words = shlex.split(text)
            except ValueError:
                raise HostRestoreError("GRUB 菜单引号不完整。") from None
            ids = []
            for number, word in enumerate(words):
                if word == "$menuentry_id_option" and number + 1 < len(words):
                    ids.append(words[number + 1])
                elif word == "--id" and number + 1 < len(words):
                    ids.append(words[number + 1])
                elif word.startswith("--id="):
                    ids.append(word[5:])
            if len(ids) != 1 or not GRUB_ID.fullmatch(ids[0]) or not ids[0].startswith("gnulinux-"):
                # 自定义条目留在原处，不把其中的变量值或任意脚本当安全菜单 ID。
                continue
            end = next((number for number in range(index + 1, len(rows))
                        if rows[number] == indentation + "}"), None)
            if end is None:
                raise HostRestoreError("GRUB 静态菜单缺少可识别的闭合位置。")
            declarations.append({"start": index, "end": end, "indent": len(indentation.expandtabs()),
                                 "kind": kind, "id": ids[0], "title": words[0] if words else ""})
        entries = []
        for item in declarations:
            if item["kind"] != "menuentry":
                continue
            images, recovery = [], "recovery" in item["title"].lower()
            for row in rows[item["start"] + 1:item["end"]]:
                match = re.match(r"^\s*(?:linux|linuxefi)\s+(.*)$", row)
                if not match:
                    continue
                try:
                    words = shlex.split(match.group(1))
                except ValueError:
                    raise HostRestoreError("GRUB 内核镜像路径无法安全读取。") from None
                if not words:
                    continue
                image = re.fullmatch(r"(?:/[^\s$`]+/|/)?(?:vmlinuz-|vmlinux-)([0-9][A-Za-z0-9.+~\-]*)", words[0])
                if image:
                    images.append(image.group(1))
                recovery |= any(word in ("single", "recovery") for word in words[1:])
            if len(images) != 1 or recovery:
                continue
            parents = [parent for parent in declarations if parent["kind"] == "submenu"
                       and parent["start"] < item["start"] < parent["end"] and parent["indent"] < item["indent"]]
            parents.sort(key=lambda value: value["indent"])
            entries.append({"release": images[0], "id": ">".join([parent["id"] for parent in parents] + [item["id"]]),
                            "advanced": bool(parents)})
        return entries, signature

    def _grub_env(self):
        path = self.paths.at("/boot/grub/grubenv")
        signature = _file_hash(path)
        if signature is None:
            return None
        output = self.run(["grub-editenv", path, "list"], quiet=True).stdout
        value = {}
        for row in output.splitlines():
            if "=" not in row:
                raise HostRestoreError("GRUB 环境块返回无法识别的字段。")
            key, item = row.split("=", 1)
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or key in value:
                raise HostRestoreError("GRUB 环境块字段重复或不合法。")
            value[key] = item
        return value

    def _capture_kernel_upgrade(self):
        manager = self.host.KernelManager(self.paths, runner=self.run)
        environment = manager.environment()
        images = []
        for package in environment["packages"].values():
            release = self.host.kernel_release(package.name)
            if release and package.architecture == environment["architecture"]:
                ready, reason = manager.image_evidence(release, environment["current"])
                images.append({"name": package.name, "version": package.version, "architecture": package.architecture,
                               "release": release, "ready": ready, "reason": reason})
        images.sort(key=lambda value: value["name"])
        kernel_packages = [{"name": package.name, "version": package.version, "architecture": package.architecture,
                            "held": package.name in environment["held"] or package.name + ":" + package.architecture in environment["held"],
                            "automatic": package.name in environment["automatic"] or package.name + ":" + package.architecture in environment["automatic"]}
                           for package in environment["packages"].values()
                           if package.name.startswith(("linux-image-", "linux-headers-", "linux-kbuild-"))]
        kernel_packages.sort(key=lambda value: (value["name"], value["architecture"]))
        entries, cfg = self._grub_entries()
        env = self._grub_env() if cfg else None
        next_entry = (env or {}).get("next_entry", "")
        selected = [item["release"] for item in entries if item["id"] == next_entry]
        selected_release = selected[0] if len(selected) == 1 else environment["current"]
        return {"codename": environment["codename"], "architecture": environment["architecture"],
                "running": environment["current"], "target_release": selected_release,
                "images": images, "kernel_packages": kernel_packages,
                "grub": {"available": cfg is not None and env is not None and (not next_entry or len(selected) == 1),
                                           "config": cfg, "environment": env, "entries": entries}}

    def _capture_kernel_cleanup(self):
        # 同样保留安装前的准确包名、版本和启动证据；这不是 dpkg 数据库备份。
        return self._capture_kernel_upgrade()

    def _prepare_kernel_upgrade(self, source, before):
        if set(source) != {"codename", "architecture", "running", "target_release", "images", "kernel_packages", "grub"}:
            raise HostRestoreError("内核审计备份结构不兼容。")
        current = before["state"]
        if source["codename"] != current["codename"] or source["architecture"] != current["architecture"]:
            raise HostRestoreError("发行版或架构已变化，不能用旧备份安排启动。")
        release = source["target_release"]
        if not isinstance(release, str) or not RELEASE.fullmatch(release):
            raise HostRestoreError("来源的内核版本不合法。")
        source_grub = source["grub"]
        if (not isinstance(source["images"], list) or any(not isinstance(image, dict) for image in source["images"])
                or not isinstance(source_grub, dict) or source_grub.get("available") is not True):
            raise HostRestoreError("来源缺少完整启动材料或含无法表示的一次性启动计划。")
        original = [image for image in source["images"] if image.get("release") == release]
        installed = [image for image in current["images"] if image.get("release") == release and image.get("ready") is True]
        if len(original) != 1 or len(installed) != 1 or any(original[0].get(key) != installed[0].get(key)
                for key in ("name", "version", "architecture")):
            raise HostRestoreError("原内核包已缺失、版本变化或启动材料不完整；元数据不能恢复已 purge 的包。")
        grub = current["grub"]
        if not grub["available"]:
            raise HostRestoreError("没有可验证的 GRUB 环境块；BLS、容器或未知引导器不自动恢复。")
        entries = [item for item in grub["entries"] if item["release"] == release]
        advanced = [item for item in entries if item["advanced"]]
        choices = advanced or entries
        if len(choices) != 1:
            raise HostRestoreError("原内核的非 recovery GRUB 条目不唯一，未猜测菜单序号。")
        entry = choices[0]["id"]
        next_entry = grub["environment"].get("next_entry", "")
        if next_entry and next_entry != entry:
            raise HostRestoreError("已有其他一次性启动计划 next_entry，保留原计划并停止。")
        # next_entry 必须被当前生成配置显式消费和清除，避免旧模板永久复用。
        cfg = self.paths.at("/boot/grub/grub.cfg")
        text = cfg.read_text("utf-8")
        if not all(part in text for part in ('set default="${next_entry}"', "set next_entry=", "save_env next_entry")):
            raise HostRestoreError("当前 GRUB 配置没有可验证的一次性启动消费逻辑。")
        env_path = self.paths.at("/boot/grub/grubenv")
        mount = self.run(["findmnt", "-n", "-o", "FSTYPE,SOURCE", "--target", env_path], quiet=True).stdout.strip().split()
        if (len(mount) != 2 or mount[0] not in ("ext2", "ext3", "ext4") or not mount[1].startswith("/dev/")
                or any(part in mount[1] for part in ("/mapper/", "/dm-", "/md"))):
            raise HostRestoreError("GRUB 环境块的写回介质无法保守证明；不在 RAID/LVM/未知文件系统安排一次性启动。")
        abstraction = self.run(["grub-probe", "--target=abstraction", env_path], quiet=True).stdout.strip()
        if abstraction:
            raise HostRestoreError("GRUB 检测到存储抽象层；保留原引导计划，不安排一次性启动。")
        self.run(["grub-script-check", cfg], quiet=True)
        candidate = copy.deepcopy(before)
        candidate["state"]["target_release"] = release
        candidate["state"]["grub"]["environment"]["next_entry"] = entry
        return candidate, ("将下一次手动重启安排到仍安装的原内核：" + release,
                           "只设置一次性 GRUB next_entry；不卸载新内核、不删除当前内核、不自动重启。",
                           "此恢复不还原已清理的包；启动是否成功仍需手动重启核验。"), {"mount": mount, "abstraction": abstraction, "grub": grub["config"]}

    def _apply_kernel_upgrade(self, plan):
        before, candidate = plan.before["state"], plan.candidate["state"]
        entry = candidate["grub"]["environment"]["next_entry"]
        env_path = self.paths.at("/boot/grub/grubenv")
        mount = self.run(["findmnt", "-n", "-o", "FSTYPE,SOURCE", "--target", env_path], quiet=True).stdout.strip().split()
        abstraction = self.run(["grub-probe", "--target=abstraction", env_path], quiet=True).stdout.strip()
        if mount != plan.identity["extra"]["mount"] or abstraction != plan.identity["extra"]["abstraction"]:
            raise HostRestoreError("GRUB 环境块的实际介质在应用前改变，未设置启动计划。")
        try:
            self.run(["grub-reboot", "--boot-directory=" + str(self.paths.at("/boot")), entry], quiet=True)
            current = self._grub_env()
            if current != candidate["grub"]["environment"]:
                raise HostRestoreError("GRUB 一次性启动环境与候选不一致，未声明恢复成功。")
            if self.run(["uname", "-r"], quiet=True).stdout.strip() != before["running"]:
                raise HostRestoreError("运行内核在操作期间变化，需重新核验。")
        except Exception:
            # 仅撤销自己本次设置且仍一致的 next_entry，保留其他环境变量。
            current = self._grub_env()
            old = before["grub"]["environment"]
            if current and current.get("next_entry") == entry and {key: value for key, value in current.items() if key != "next_entry"} == {
                    key: value for key, value in old.items() if key != "next_entry"}:
                path = self.paths.at("/boot/grub/grubenv")
                if "next_entry" in old:
                    self.run(["grub-editenv", path, "set", "next_entry=" + old["next_entry"]], quiet=True)
                else:
                    self.run(["grub-editenv", path, "unset", "next_entry"], quiet=True)
            raise
        return {"verified": True, "target_kernel": candidate["target_release"],
                "running_kernel": before["running"], "reboot_performed": False}

    def _prepare_kernel_cleanup(self, source, before):
        raise HostRestoreError("内核清理备份仅供审计：不能凭软件包元数据恢复已 purge 的镜像、initramfs 和 modules。")

    def _apply_kernel_cleanup(self, plan):
        raise HostRestoreError("内核清理没有通用反向包管理处理器。")


def capture_payload(feature, deployment, host, args=None):
    """普通操作在真正变更前调用；只读和取消路径不应调用 BackupStore.create。"""
    return HostRestorer(deployment, host, args).capture(feature)


def payload_restorable(feature, payload):
    """在备份菜单中明确区分可恢复和仅审计材料，不猜测首次卸载的副作用。"""
    try:
        if payload.get("schema") != SCHEMA or payload.get("kind") != KIND or payload.get("feature") != feature:
            return False
        state = payload["state"]
        if feature in ("site", "acme"):
            return state.get("installed") is True and (feature == "acme" or (
                state.get("service", {}).get("active") in ("active", "inactive") and
                state.get("service", {}).get("enabled") in ("enabled", "disabled")))
        if feature == "nginx":
            return state.get("layout") == {"http": True, "tls": True, "stream": True} and state.get("uses_managed") is True
        if feature == "kernel-cleanup":
            return False
        if feature == "kernel-upgrade":
            return bool(state.get("grub", {}).get("available")) and len([
                image for image in state.get("images", []) if isinstance(image, dict)
                and image.get("release") == state.get("target_release") and image.get("ready") is True]) == 1
        if feature == "timezone-shanghai":
            # 正常快照保持原来的三个字段；带审计标记或未知字段的来源不可恢复。
            return set(state) == {"zone", "clock_policy", "files"}
        return feature == "hostname"
    except (AttributeError, KeyError, TypeError):
        return False


def capture_note(feature, payload):
    if feature == "kernel-cleanup":
        return ("内核清理的包清单和启动证据；被 purge 的软件包不能仅凭元数据恢复。",)
    if (feature == "timezone-shanghai" and isinstance(payload, dict)
            and isinstance(payload.get("state"), dict)
            and payload["state"].get("audit_only_reason") == "tzdata-missing"):
        return ("当前系统缺少 tzdata；快照仅供审计，原状态不可恢复，可继续原生 tzdata 安装。",)
    if not payload_restorable(feature, payload):
        return ("安装前、部分安装或缺少启动材料的快照仅供审计；不会回放卸载或系统脚本。",)
    labels = {"site": "OpenList 实际监听与服务状态", "acme": "固定安装路径的证书与私钥",
              "nginx": "实际受管 Nginx 模板及参数", "hostname": "原生主机名与当前 hosts",
              "timezone-shanghai": "原生系统时区", "kernel-upgrade": "原内核及可验证的下次引导选择"}
    return (labels[feature],)


def register_handlers(registry, deployment, host, args=None):
    """固定注册表与固定 native 处理函数；备份材料不能选择新的处理器。"""
    restorer = HostRestorer(deployment, host, args)
    for feature in FEATURES:
        registry.register(feature, _backup().RestoreHandler(
            prepare=lambda payload, selected=feature: restorer.prepare(selected, payload),
            apply=lambda plan, selected=feature: restorer.apply(selected, plan),
            verify=lambda plan, result, selected=feature: restorer.verify(selected, plan, result),
            lock=restorer.lock))
    return restorer
