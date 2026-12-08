#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在已安装的 S-UI 中创建专用、带密码认证的 SOCKS5 入站。MIT license。

本助手由 manager 注入 Deployment、SuiBinder 和 SuiMonthlyManager，既可
作为维护源码加载，也可完整嵌入发布脚本。它不安装第二套代理服务、不修改
已有用户的凭据、不接管已有入站、不配置防火墙或 Nginx，不重启整个面板。

S-UI 入站 DTO 会丢弃顶层 users，真正认证数据来自 clients.config.socks。
因此这里严格执行：新用户（尚未分配入站）→ 停用的新入站并绑定用户 →
实时读回密码与绑定 → 只启用该新入站 → 本机认证握手。每次 POST 之前
持久保存未决回执，超时或丢失响应不自动重发，不自动删除任何对象。
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
from dataclasses import asdict
import datetime
import getpass
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import tempfile
import warnings


OWNER = "reality-site-setup"
SCHEMA = 1
RECEIPT = "/var/lib/reality-site/s-ui-socks.json"
MAX_JSON = 8 * 1024 * 1024
SOCKS_ARGUMENTS = ("socks_listen", "socks_port", "socks_tag", "socks_username",
                   "socks_server", "socks_password_file")


class SocksError(RuntimeError):
    """只包含预先写好的提示；不把 API 原始正文或认证资料放进异常。"""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def integer(value, label, low=1, high=(1 << 32) - 1):
    # bool 是 int 的子类，但 true 绝不能悄悄变成 ID/端口 1。
    if isinstance(value, bool):
        raise ValueError(label + "必须是有效整数。")
    if isinstance(value, str):
        if not re.fullmatch(r"[0-9]+", value):
            raise ValueError(label + "必须是有效整数。")
        value = int(value)
    if not isinstance(value, int) or not low <= value <= high:
        raise ValueError(label + "超出允许范围。")
    return value


def username(value):
    # 这是新增专用账号的规则，不用于改名或限制面板已有的任意用户名。
    # ASCII 名称同时适用于 SOCKS 的字节长度和 S-UI 的订阅标识。
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{2,63}", value):
        raise ValueError("SOCKS 用户名需为 3–64 个英文字母、数字、点、下划线或横杠。")
    return value


def tag(value):
    if (not isinstance(value, str) or not value or len(value.encode("utf-8")) > 256 or
            any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("SOCKS 入站标签为空、过长或含控制字符。")
    return value


def password(value):
    # RFC 1929 的用户名、密码长度字段都是一个字节。按 UTF-8 字节数
    # 检查，不能把“255 个汉字”误当成 255 字节。手工密码至少 12 字节。
    if (not isinstance(value, str) or not 12 <= len(value.encode("utf-8")) <= 255 or
            any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("SOCKS 密码需为 12–255 个 UTF-8 字节，不能包含控制字符。")
    return value


def safe_parents(path):
    for parent in Path(path).absolute().parents:
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise SocksError("SOCKS 私有文件路径经过符号链接或非目录，拒绝操作。")


def private_metadata(metadata):
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or
            stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):
        raise SocksError("SOCKS 私有文件必须是 root 所有、0600 或更严格的单链接普通文件。")


def private_bytes(path, limit=MAX_JSON):
    """有界读取自己的回执/凭据；拒绝软链接、FIFO、硬链接与读取竞态。"""
    path = Path(path).absolute()
    safe_parents(path)
    try:
        before = path.lstat()
        private_metadata(before)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
        try:
            actual = os.fstat(fd)
            private_metadata(actual)
            if (before.st_dev, before.st_ino) != (actual.st_dev, actual.st_ino):
                raise SocksError("SOCKS 私有文件身份在读取时改变，拒绝操作。")
            with os.fdopen(fd, "rb", closefd=False) as source:
                data = source.read(limit + 1)
        finally:
            os.close(fd)
    except OSError:
        raise SocksError("不能安全读取 SOCKS 私有文件。") from None
    if len(data) > limit:
        raise SocksError("SOCKS 私有文件超过允许长度。")
    return data


def private_read(path):
    try:
        return json.loads(private_bytes(path))
    except (ValueError, UnicodeError):
        raise SocksError("SOCKS 私有 JSON 文件格式不兼容。") from None


def sync_directory(path):
    # Linux 目录 fsync 保证 rename 持久化，崩溃后仍保留“可能已发出”的
    # 请求标记。Windows 只运行 mock 测试，不承担生产权限语义。
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def private_json(path, value):
    path = Path(path).absolute()
    safe_parents(path)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.exists() or path.is_symlink():
        private_metadata(path.lstat())
    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8") + b"\n"
    fd, temporary = tempfile.mkstemp(prefix=".socks-", dir=path.parent)
    temporary = Path(temporary)
    try:
        os.fchmod(fd, 0o600) if hasattr(os, "fchmod") else temporary.chmod(0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def password_from_file(path):
    try:
        value = private_bytes(path, 4096).decode("utf-8")
    except UnicodeError:
        raise SocksError("SOCKS 密码文件必须使用 UTF-8。") from None
    # 允许文本文件末尾的一次换行，保留密码本身的空格；不能用 strip()
    # 使输入的密码与客户端使用的密码不一致。多个换行仍会被控制字符检查拒绝。
    value = value.removesuffix("\r\n") if value.endswith("\r\n") else value.removesuffix("\n")
    return password(value)


def hidden_password():
    """无 TTY 时禁止 getpass 降级回显；留空生成密码并只写入私有文件。"""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            first = getpass.getpass("SOCKS5 密码（输入不显示；回车生成随机密码）：")
            if first == "":
                return secrets.token_urlsafe(24), True
            password(first)
            second = getpass.getpass("再次输入 SOCKS5 密码（输入不显示）：")
    except (EOFError, OSError, getpass.GetPassWarning):
        raise SocksError("无法安全隐藏输入；非交互运行请使用 --socks-password-file。") from None
    if first != second:
        raise ValueError("两次 SOCKS5 密码不一致，尚未创建对象。")
    return first, False


def json_field(value, label):
    # 原生 json.RawMessage 返回 JSON 对象/数组。兼容已经确认过的旧数据
    # 字符串编码，但不把缺字段、非法 JSON 或 null 伪造为有效配置。
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, UnicodeError):
            raise SocksError(label + "不是有效 JSON。") from None
    return copy.deepcopy(value)


def rows(api, name, selected_id=None):
    request = name + ("?id=" + str(integer(selected_id, "对象 ID")) if selected_id is not None else "")
    obj = api.request(request)
    if not isinstance(obj, dict) or name not in obj:
        raise SocksError("S-UI " + name + " 响应格式不兼容，未猜测对象。")
    values = obj[name]
    # Go 的 nil slice 在空查询时为 null，等价于没有对象，绝不等价于
    # 一份可回写的完整用户/入站。所有非空结果都要求真实 ID。
    if values is None:
        return []
    if not isinstance(values, list) or not all(isinstance(row, dict) for row in values):
        raise SocksError("S-UI " + name + " 列表格式不兼容。")
    result = copy.deepcopy(values)
    ids = [integer(row.get("id"), "对象 ID") for row in result]
    for row, value in zip(result, ids):
        row["id"] = value
    if len(ids) != len(set(ids)):
        raise SocksError("S-UI 对象 ID 重复，尚未写入配置。")
    if selected_id is not None and any(value != selected_id for value in ids):
        raise SocksError("S-UI 按 ID 查询返回其他对象，拒绝操作。")
    return result


def inventory(api):
    current = {name: rows(api, name) for name in ("clients", "inbounds")}
    for client in current["clients"]:
        if not isinstance(client.get("name"), str) or not isinstance(client.get("enable"), bool):
            raise SocksError("S-UI 用户摘要缺少名称或启用状态。")
    for inbound in current["inbounds"]:
        if (not isinstance(inbound.get("tag"), str) or not isinstance(inbound.get("type"), str) or
                not isinstance(inbound.get("enable"), bool)):
            raise SocksError("S-UI 入站摘要缺少标签、类型或启用状态。")
    return current


def one_by_name(current, name, field, value):
    found = [row for row in current[name] if row.get(field) == value]
    if len(found) != 1:
        raise SocksError("新增 SOCKS 对象未唯一读回；没有自动重发请求。")
    return found[0]


def full_client(api, client_id, parameters, secret, inbound_ids):
    found = rows(api, "clients", client_id)
    if len(found) != 1:
        raise SocksError("新增 SOCKS 用户已删除或没有唯一读回。")
    client = found[0]
    required = ("id", "name", "enable", "config", "inbounds", "links", "volume", "expiry")
    if any(key not in client for key in required):
        raise SocksError("新增 SOCKS 用户缺少完整字段，未把摘要当作完整用户。")
    config = json_field(client["config"], "用户配置")
    assigned = json_field(client["inbounds"], "用户入站列表")
    links = json_field(client["links"], "用户链接列表")
    expected = {"socks": {"username": parameters["username"], "password": secret}}
    if (client["name"] != parameters["username"] or client["enable"] is not True or
            config != expected or assigned != inbound_ids or not isinstance(links, list) or
            client["volume"] != 0 or client["expiry"] != 0 or client.get("autoReset", False) is not False):
        raise SocksError("专用 SOCKS 用户的认证、入站绑定或独立限制已改变，未启用/接管。")
    return client


def full_inbound(api, inbound_id, parameters, enabled):
    found = rows(api, "inbounds", inbound_id)
    if len(found) != 1:
        raise SocksError("新增 SOCKS 入站已删除或没有唯一读回。")
    inbound = found[0]
    required = ("id", "type", "tag", "enable", "tls_id", "addrs", "out_json", "listen", "listen_port")
    if any(key not in inbound for key in required):
        raise SocksError("新增 SOCKS 入站缺少完整字段，未把摘要回写为完整入站。")
    expected_addrs = [{"server": parameters["server"], "server_port": parameters["port"]}]
    if (inbound["type"] != "socks" or inbound["tag"] != parameters["tag"] or
            inbound["enable"] is not enabled or inbound["tls_id"] != 0 or
            inbound["listen"] != parameters["listen"] or inbound["listen_port"] != parameters["port"] or
            json_field(inbound["addrs"], "入站连接地址") != expected_addrs or
            not isinstance(json_field(inbound["out_json"], "入站客户端配置"), dict) or
            any(key in inbound for key in ("users", "tls", "transport", "detour"))):
        raise SocksError("新增 SOCKS 入站的身份、监听、连接地址或协议已改变，拒绝接管。")
    return inbound


def read_exact(sock, length):
    result = bytearray()
    while len(result) < length:
        chunk = sock.recv(length - len(result))
        if not chunk:
            raise SocksError("SOCKS 本机认证握手提前关闭，未确认认证生效。")
        result.extend(chunk)
    return bytes(result)


def auth_probe(address, number, user, secret, *, connector=None):
    """只做本机握手，不发送 CONNECT/UDP ASSOCIATE，不访问任何代理目标。

    错误密码完全独立随机生成。上游 SOCKS 库可能把错误的尝试密码写入
    日志，不能用“真实密码改一个字符”的方式泄漏真实密码的大部分内容。
    """
    connector = connector or socket.create_connection
    user_bytes, password_bytes = user.encode("utf-8"), secret.encode("utf-8")
    wrong = secrets.token_urlsafe(24)
    while wrong == secret:
        wrong = secrets.token_urlsafe(24)
    try:
        with connector((address, number), timeout=5) as sock:
            sock.settimeout(5)
            sock.sendall(b"\x05\x01\x00")
            if read_exact(sock, 2) != b"\x05\xff":
                raise SocksError("SOCKS 入站没有拒绝无密码认证，验收失败。")
        for candidate, expected_success in ((password_bytes, True), (wrong.encode("ascii"), False)):
            with connector((address, number), timeout=5) as sock:
                sock.settimeout(5)
                sock.sendall(b"\x05\x01\x02")
                if read_exact(sock, 2) != b"\x05\x02":
                    raise SocksError("SOCKS 入站未选择用户名密码认证，验收失败。")
                sock.sendall(b"\x01" + bytes((len(user_bytes),)) + user_bytes +
                             bytes((len(candidate),)) + candidate)
                response = read_exact(sock, 2)
                if response[0] != 1 or (response[1] == 0) is not expected_success:
                    raise SocksError("SOCKS 正确/错误密码验收不一致。")
    except (OSError, http.client.HTTPException):
        raise SocksError("SOCKS 本机认证握手失败，未输出认证资料。") from None
    return {"no_auth_rejected": True, "correct_password_accepted": True,
            "wrong_password_rejected": True, "proxy_target_requested": False}


class SocksInstaller:
    """manager 的独立入口；创建专用对象，不替用户改变既有认证/账单。"""

    def __init__(self, deployment, host, *, binder=None, monthly=None, clock=None, probe=None):
        self.deployment, self.host = deployment, host
        self.paths, self.run = deployment.paths, deployment.run
        self.binder = binder or host.SuiBinder(deployment)
        self.monthly = monthly or host.SuiMonthlyManager(deployment, binder=self.binder)
        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self.probe = probe or auth_probe
        self.receipt_path = self.paths.at(RECEIPT)

    def say(self, message):
        self.host.say(message)

    @contextmanager
    def shared_lock(self):
        allowed = False
        try:
            with self.monthly.lock():
                if self.paths.sui_monthly_config.exists() or self.paths.sui_monthly_config.is_symlink():
                    config = self.monthly.existing()
                    self.monthly.existing_state(config)
                    allowed = self.monthly.timer_enabled()
                yield
        finally:
            # SOCKS 操作不打印账单提示；原已启用计划仍在释放共享锁后补查。
            self.monthly.post_lock_check(allowed, announce=False)

    def existing(self):
        if not self.receipt_path.exists() and not self.receipt_path.is_symlink():
            return None
        value = private_read(self.receipt_path)
        if (not isinstance(value, dict) or value.get("owner") != OWNER or value.get("schema") != SCHEMA or
                value.get("status") not in ("pending", "active", "cancelled", "disabled", "verification-failed") or
                not isinstance(value.get("parameters"), dict) or not isinstance(value.get("backup"), str)):
            raise SocksError("已有 SOCKS 回执格式、状态或所有权异常，未覆盖。")
        return value

    def folder(self):
        safe_parents(self.paths.backups / "placeholder")
        self.paths.backups.mkdir(parents=True, mode=0o700, exist_ok=True)
        metadata = self.paths.backups.stat()
        if metadata.st_uid != 0 or (os.name == "posix" and stat.S_IMODE(metadata.st_mode) & 0o022):
            raise SocksError("SOCKS 备份父目录必须由 root 管理且其他用户不可写。")
        prefix = self.clock().strftime("%Y%m%dT%H%M%S%fZ") + "-s-ui-socks-"
        folder = Path(tempfile.mkdtemp(prefix=prefix, dir=self.paths.backups))
        folder.chmod(0o700)
        return folder

    def check_service(self, service):
        current = self.binder.discover_service(service.unit)
        fields = ("unit", "binary", "db_folder", "database", "pid")
        if any(getattr(current, key) != getattr(service, key) for key in fields):
            raise SocksError("S-UI 实例或进程在操作中改变；未把旧计划提交到新实例。")

    def core_running(self, api):
        obj = api.request("status?r=sbd")
        status = obj.get("sbd") if isinstance(obj, dict) else None
        if (not isinstance(status, dict) or status.get("running") is not True or
                status.get("maintenance", False) is not False):
            raise SocksError("S-UI 核心未运行、处于维护模式或状态不兼容，尚未提交 SOCKS 修改。")

    def ports_available(self, current, number, *, own_id=None):
        # 本功能没有端口复用逻辑；同端口的其他 TCP/UDP socket 或已配置
        # 入站都停止。不会猜测它能停用，更不会挪走 443/Nginx/SSH/FRP。
        if any(row.get("id") != own_id and row.get("listen_port") == number for row in current["inbounds"]):
            raise SocksError("SOCKS 端口已被其他 S-UI 入站配置使用，请选择空闲端口。")
        result = self.run(["ss", "-H", "-lntup"], quiet=True, timeout=10)
        if result.returncode != 0:
            raise SocksError("读取 TCP/UDP 监听端口失败，未猜测空闲状态。")
        parsed = self.host.parse_listening_ports(result.stdout)
        if len(parsed) != len([line for line in result.stdout.splitlines() if line.strip()]):
            raise SocksError("不能完整识别当前 TCP/UDP 监听端口，未猜测空闲状态。")
        if any(row["port"] == number for row in parsed):
            raise SocksError("SOCKS 端口已有 TCP/UDP 监听；不会停止或覆盖已有服务。")

    def parameters(self, args, current):
        def value(key, prompt, default):
            provided = getattr(args, key, None)
            return provided if provided is not None else self.host.ask(prompt, default)

        address = str(ipaddress.ip_address(value("socks_listen", "SOCKS5 监听地址（默认仅本机；可选 0.0.0.0 / ::）", "127.0.0.1")))
        local = self.binder.local_addresses()
        parsed = ipaddress.ip_address(address)
        if not parsed.is_unspecified and address not in local:
            raise ValueError("SOCKS 监听地址必须是本机已配置的 IP，或 0.0.0.0 / ::。")
        number = integer(value("socks_port", "SOCKS5 TCP 监听端口", "1080"), "SOCKS 端口", 1, 65535)
        if number in (80, 443):
            raise ValueError("SOCKS 本功能不复用 80/443，请为 ACME、HTTPS 和 REALITY 保留这些端口。")
        chosen_user = username(value("socks_username", "新专用 SOCKS5 用户名（即 S-UI 用户名称）", "socks-user"))
        chosen_tag = tag(value("socks_tag", "新 SOCKS5 入站标签", "socks5-" + str(number)))
        if any(row["name"] == chosen_user for row in current["clients"]):
            raise SocksError("该 SOCKS 用户名称已存在；本功能不会修改或复用已有凭据。")
        if any(row["tag"] == chosen_tag for row in current["inbounds"]):
            raise SocksError("该 SOCKS 入站标签已存在；本功能不会修改或接管已有入站。")
        self.ports_available(current, number)
        default_server = ("::1" if address == "::" else "127.0.0.1" if address == "0.0.0.0" else address)
        server = str(value("socks_server", "SOCKS5 客户端连接地址（域名或 IP；用于订阅链接）", default_server)).strip()
        try:
            server = str(ipaddress.ip_address(server))
        except ValueError:
            server = self.host.domain(server)
        if server in ("0.0.0.0", "::"):
            raise ValueError("客户端连接地址不能填写通配监听地址。")
        return {"listen": address, "port": number, "tag": chosen_tag,
                "username": chosen_user, "server": server}

    def persist(self, receipt, *, expected):
        # 共享锁约束本脚本的合作进程；外部管理员可能不持锁。保存前还要
        # 核对自己的上次回执，禁止把新写入的未决记录覆盖为另一次请求。
        if self.existing() != expected:
            raise SocksError("SOCKS 回执已被并发修改，未覆盖新记录或发送请求。")
        receipt = copy.deepcopy(receipt)
        receipt["updated_at"] = self.clock().isoformat()
        private_json(Path(receipt["backup"]) / "receipt.json", receipt)
        private_json(self.receipt_path, receipt)
        return receipt

    def post(self, api, service, receipt, step, form):
        self.check_service(service)
        receipt = self.persist({**receipt, "status": "pending", "step": step}, expected=receipt)
        try:
            api.request("save", form)
        except Exception as error:
            # HTTP 200 中的 success=false 同样是失败。只保存异常类型，
            # 不记录 str(error)、响应正文、POST data 或认证资料。
            failed = {**receipt, "request_error": type(error).__name__, "not_retried": True}
            self.persist(failed, expected=receipt)
            raise SocksError("S-UI 未确认 SOCKS 保存成功；请求可能已提交，未自动重发。回执：" +
                             str(self.receipt_path)) from None
        return receipt

    def bound_pair(self, api, receipt, secret, *, enabled):
        parameters = receipt["parameters"]
        current = inventory(api)
        client_row = one_by_name(current, "clients", "name", parameters["username"])
        inbound_row = one_by_name(current, "inbounds", "tag", parameters["tag"])
        if client_row["id"] != receipt["client_id"] or inbound_row["id"] != receipt["inbound_id"]:
            raise SocksError("新增 SOCKS 对象的 ID 已改变，拒绝接管其他对象。")
        # GetAll 的 users 是关联用户名称摘要（包括停用用户），不是可回写
        # 的认证数组。这里只用来确认没有其他用户被并发绑定到专用入站。
        if inbound_row.get("users") != [parameters["username"]]:
            raise SocksError("专用 SOCKS 入站不再仅绑定本次新用户，未启用或修改。")
        client = full_client(api, receipt["client_id"], parameters, secret, [receipt["inbound_id"]])
        inbound = full_inbound(api, receipt["inbound_id"], parameters, enabled)
        return current, client, inbound

    def local_probe(self, api, service, receipt, secret):
        self.check_service(service)
        self.core_running(api)
        current, client, inbound = self.bound_pair(api, receipt, secret, enabled=True)
        parameters = receipt["parameters"]
        address = parameters["listen"]
        connect = "::1" if address == "::" else "127.0.0.1" if address == "0.0.0.0" else address
        # 复用现有监听所有权核验，确认这确实是所选 S-UI 主进程的
        # TCP socket，不能把另一服务碰巧回应 SOCKS 当成验收成功。
        endpoint = self.host.SuiEndpoint("http", connect, parameters["port"], "/", connect)
        self.binder.listeners(service, [endpoint])
        observed = self.probe(connect, parameters["port"], parameters["username"], secret)
        if observed != {"no_auth_rejected": True, "correct_password_accepted": True,
                        "wrong_password_rejected": True, "proxy_target_requested": False}:
            raise SocksError("SOCKS 本机认证验收未返回完整证据。")
        # 握手期间可能有独立管理员改配置，再读一次，不能把旧认证证据
        # 与新用户状态拼接成成功。此锁不被描述为跨 API 的数据库 CAS。
        self.bound_pair(api, receipt, secret, enabled=True)
        return observed, client, inbound

    def review_pending(self, api, service, previous):
        """重新进入时实时观察未决创建；不重发，不自动继续剩余写入。"""
        current = inventory(api)
        parameters = previous["parameters"]
        clients = [row for row in current["clients"] if row["name"] == parameters.get("username")]
        inbounds = [row for row in current["inbounds"] if row["tag"] == parameters.get("tag")]
        self.say("上次 SOCKS 创建尚未确认；当前同名用户 " + str(len(clients)) +
                 " 个、同标签入站 " + str(len(inbounds)) + " 个，未重新提交。")
        # 只有“启用请求已发出”的阶段且 ID 都已经确认，才能以只读
        # 验收把迟到的成功恢复为 active。其他半完成阶段不自动续写。
        if previous.get("step") == "enable-sent" and previous.get("client_id") and previous.get("inbound_id"):
            credentials = private_read(Path(previous["backup"]) / "credentials.json")
            if not isinstance(credentials, dict) or credentials.get("username") != parameters.get("username"):
                raise SocksError("未决 SOCKS 的私有凭据不兼容，未猜测认证。")
            secret = password(credentials.get("password"))
            observed, client, inbound = self.local_probe(api, service, previous, secret)
            active = self.persist({**previous, "status": "active", "step": "verified",
                                   "authentication": observed}, expected=previous)
            self.say("上次启用现已通过实时认证读回；没有发送新的保存请求。")
            return active
        raise SocksError("请先在 S-UI 核对未决专用用户/入站及回执；本功能不会重复创建、删除或接管：" +
                         str(self.receipt_path))

    def disable_new_inbound(self, api, service, receipt):
        """认证验收失败时只停用本次已确认的新入站，绝不恢复全数据库。

        ID 在本次创建后已经确认，且在操作前列表中不存在；停用前再次
        检查协议/标签/监听/客户端地址和服务进程。若身份改变或 API 不可用，
        保留未决回执停止，不能盲目停用另一个管理员改变后的对象。
        """
        self.check_service(service)
        current = full_inbound(api, receipt["inbound_id"], receipt["parameters"], True)
        disabled = copy.deepcopy(current)
        disabled["enable"] = False
        private_json(Path(receipt["backup"]) / "inbound-disable-after-failure.json", disabled)
        receipt = self.post(api, service, receipt, "disable-sent",
                            {"object": "inbounds", "action": "edit", "data": canonical(disabled).decode("utf-8")})
        full_inbound(api, receipt["inbound_id"], receipt["parameters"], False)
        return self.persist({**receipt, "status": "disabled", "step": "disabled-after-verification-failure"},
                            expected=receipt)

    def install(self, args):
        """直接命令入口；所有提示只在调用本功能时显示，与主菜单无关。"""
        self.say("SOCKS5 使用用户名密码认证，本身不提供 TLS；默认仅监听本机 127.0.0.1。")
        self.say("公网监听请使用可信网络或外层加密；本功能不修改防火墙、Nginx 或已有协议。")
        with self.shared_lock():
            previous = self.existing()
            service = self.binder.discover_service(getattr(args, "sui_service", None))
            if previous and (previous.get("service") != service.unit or
                             previous.get("binary") != str(service.binary) or
                             previous.get("db_folder") != str(service.db_folder)):
                raise SocksError("已有 SOCKS 回执属于另一 S-UI 实例，未覆盖或接管。")
            endpoint = self.binder.panel_endpoint(args, service)
            api = self.binder.api_factory(endpoint, self.binder.access_token(args, service),
                                         ca_file=getattr(args, "sui_ca_file", None),
                                         insecure=getattr(args, "sui_api_insecure", False))
            self.core_running(api)
            if previous and previous["status"] == "pending":
                return self.review_pending(api, service, previous)
            current = inventory(api)
            parameters = self.parameters(args, current)
            supplied_file = getattr(args, "socks_password_file", None)
            secret, generated = ((password_from_file(supplied_file), False) if supplied_file else hidden_password())
            client = {"enable": True, "name": parameters["username"],
                      "config": {"socks": {"username": parameters["username"], "password": secret}},
                      "inbounds": [], "links": [], "volume": 0, "expiry": 0,
                      "up": 0, "down": 0, "desc": "专用 SOCKS5 认证用户（由 reality-site 创建）",
                      "group": "reality-site-socks", "remark": "", "delayStart": False,
                      "autoReset": False, "resetDays": 0, "nextReset": 0,
                      "totalUp": 0, "totalDown": 0}
            inbound = {"type": "socks", "tag": parameters["tag"], "enable": False, "tls_id": 0,
                       "listen": parameters["listen"], "listen_port": parameters["port"],
                       "addrs": [{"server": parameters["server"], "server_port": parameters["port"]}],
                       "out_json": {}}
            folder = self.folder()
            private_json(folder / "inventory-before.json", current)
            private_json(folder / "receipt-before.json", previous or {})
            private_json(folder / "credentials.json", {"username": parameters["username"], "password": secret,
                                                       "generated": generated})
            private_json(folder / "client-new.json", client)
            private_json(folder / "inbound-new-disabled.json", inbound)
            self.binder.official_backup(service, folder)
            self.say("即将新建专用 SOCKS5：" + parameters["username"] + " / " + parameters["tag"] +
                     "；监听 " + parameters["listen"] + ":" + str(parameters["port"]))
            self.say("客户端连接地址：" + parameters["server"] + ":" + str(parameters["port"]) + "。")
            self.say("该专用用户：流量不限、永不过期、不开原生自动重置，不共享其他用户的月度账单。")
            self.say("后续须保持至少一个有效认证用户；停用/删除最后一个用户前应先停用 SOCKS 入站。")
            self.say("私有备份与认证资料：" + str(folder) + "（目录 0700，文件 0600；密码不回显）。")
            explicit = all(getattr(args, key, None) is not None for key in SOCKS_ARGUMENTS)
            if not explicit and not self.host.confirm_yes_no("确认创建以上专用用户和入站"):
                self.say("已保留私有候选和备份，尚未发送任何 S-UI 保存请求。")
                return None
            # 备份/确认期间不能沿用旧列表或旧实例；名称及端口须再次核实。
            self.check_service(service)
            self.core_running(api)
            latest = inventory(api)
            if (any(row["name"] == parameters["username"] for row in latest["clients"]) or
                    any(row["tag"] == parameters["tag"] for row in latest["inbounds"])):
                raise SocksError("确认期间出现同名 SOCKS 对象，尚未发送创建请求。")
            self.ports_available(latest, parameters["port"])
            receipt = {"owner": OWNER, "schema": SCHEMA, "status": "pending", "step": "prepared",
                       "service": service.unit, "binary": str(service.binary), "db_folder": str(service.db_folder),
                       "database": str(service.database), "pid": service.pid, "endpoint": asdict(endpoint),
                       "parameters": parameters, "backup": str(folder), "credential_file": str(folder / "credentials.json"),
                       "client_id": None, "inbound_id": None, "created_at": self.clock().isoformat(),
                       "operation_id": secrets.token_hex(16), "before_inventory_hash": fingerprint(latest)}
            receipt = self.persist(receipt, expected=previous)
            receipt = self.post(api, service, receipt, "client-sent",
                                {"object": "clients", "action": "new", "data": canonical(client).decode("utf-8")})
            saved = one_by_name(inventory(api), "clients", "name", parameters["username"])
            if any(row["id"] == saved["id"] for row in latest["clients"]):
                raise SocksError("SOCKS 创建返回已有用户 ID，未继续创建入站。")
            confirmed = full_client(api, saved["id"], parameters, secret, [])
            private_json(folder / "client-before-inbound.json", confirmed)
            receipt = self.persist({**receipt, "client_id": saved["id"], "step": "client-confirmed"}, expected=receipt)
            # 即使面板核心正在运行，这次 new 的 enable=false 也不启动监听；
            # initUsers 会在数据库事务中把新入站 ID 加到专用用户 inbounds。
            self.ports_available(inventory(api), parameters["port"])
            receipt = self.post(api, service, receipt, "inbound-sent",
                                {"object": "inbounds", "action": "new", "data": canonical(inbound).decode("utf-8"),
                                 "initUsers": str(receipt["client_id"])})
            saved_inbound = one_by_name(inventory(api), "inbounds", "tag", parameters["tag"])
            if any(row["id"] == saved_inbound["id"] for row in latest["inbounds"]):
                raise SocksError("SOCKS 创建返回已有入站 ID，拒绝启用。")
            receipt = self.persist({**receipt, "inbound_id": saved_inbound["id"],
                                    "step": "inbound-confirmed"}, expected=receipt)
            current, confirmed, disabled = self.bound_pair(api, receipt, secret, enabled=False)
            private_json(folder / "client-bound.json", confirmed)
            private_json(folder / "inbound-before-enable.json", disabled)
            self.check_service(service)
            self.core_running(api)
            self.ports_available(current, parameters["port"], own_id=receipt["inbound_id"])
            # 对完整的最新专用入站仅改 enable，一律不把列表摘要或 users
            # 回写给 API；后端启用时从已确认的数据库客户端注入真实认证。
            current, confirmed, disabled = self.bound_pair(api, receipt, secret, enabled=False)
            candidate = copy.deepcopy(disabled)
            candidate["enable"] = True
            private_json(folder / "inbound-enable.json", candidate)
            receipt = self.post(api, service, receipt, "enable-sent",
                                {"object": "inbounds", "action": "edit", "data": canonical(candidate).decode("utf-8")})
            # 出错不重发启用或全库恢复。对于已确认创建的新入站，认证
            # 验收失败会尝试单独停用；保存响应不明则在 post() 内停止。
            try:
                observed, confirmed, enabled = self.local_probe(api, service, receipt, secret)
            except Exception as error:
                receipt = self.persist({**receipt, "verification_error": type(error).__name__}, expected=receipt)
                try:
                    self.disable_new_inbound(api, service, receipt)
                except Exception:
                    raise SocksError("SOCKS 认证验收失败，停用新入站也未能确认；未重试或删除对象，请立即核对回执：" +
                                     str(self.receipt_path)) from None
                raise SocksError("SOCKS 认证验收失败，已停用本次新建入站；用户和备份保留，请核对回执：" +
                                 str(self.receipt_path)) from None
            private_json(folder / "client-after.json", confirmed)
            private_json(folder / "inbound-after.json", enabled)
            receipt = self.persist({**receipt, "status": "active", "step": "verified",
                                    "authentication": observed}, expected=receipt)
            self.say("SOCKS5 已创建并验证：无认证被拒绝，正确密码可认证，错误密码被拒绝。")
            self.say("回执：" + str(self.receipt_path) + "；认证资料：" + str(folder / "credentials.json"))
            return receipt


# 保留简单别名，便于与其他独立助手一样从测试或维护代码加载。
Installer = SocksInstaller
