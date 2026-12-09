#!/usr/bin/env python3
"""OpenList Lite / acme.sh / Nginx / installed S-UI TLS helper. MIT license."""
from __future__ import annotations

import argparse
import base64
from contextlib import closing, contextmanager
import copy
import contextvars
from dataclasses import asdict, dataclass, field
import datetime
from functools import cmp_to_key
import glob
import getpass
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import socket
import ssl
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import types
import urllib.request
import urllib.parse
import warnings

try:
    import fcntl
except ImportError:  # Windows 只运行本地纯函数/mock 测试，正式管理仍要求 Linux。
    fcntl = None

VERSION = "1.9.5"
# 维护源码保持可直接解析；生成器把独立助手完整注入各自的字符串常量。
# 正式单文件 .sh 不需要从网络下载第二个 Python 文件。
MONTHLY_RESET_SOURCE = ""
ROUTE_GUARD_SOURCE = ""
NETWORK_TUNE_SOURCE = ""
SOCKS_SOURCE = ""
YOUTUBE_SOURCE = ""
DNS_UNLOCK_SOURCE = ""
BACKUP_RESTORE_SOURCE = ""
SUI_RESTORE_SOURCE = ""
HOST_RESTORE_SOURCE = ""
NETWORK_RESTORE_SOURCE = ""
GITHUB_IPV6_SOURCE = ""
IPV6_ADDRESS_SOURCE = ""
ACTIVE_OPERATION_HISTORY = contextvars.ContextVar("reality_site_operation_history", default=None)
# IPv6 分配只在自己的入口传播网卡、前缀、起始地址和数量；所有值仍由
# 助手根据本轮原生网络来源校验，手工参数不能绕过服务商权限或地址冲突。
IPV6_ADDRESS_ARGUMENTS = ("ipv6_interface", "ipv6_prefix", "ipv6_address", "ipv6_count")
# SOCKS 凭据不放在命令行；这里只传播与本项有关的监听、名称和私有文件路径。
SOCKS_ARGUMENTS = ("socks_listen", "socks_port", "socks_tag", "socks_username", "socks_server", "socks_password_file")
# 数值参数以 None 表示未显式提供，由网络助手在独立流程内选择默认值。
# 这样即使手工填入默认秒数，也能阻止调优参数误传到其他业务动作。
TUNE_VALUE_ARGUMENTS = ("tune_vps_mbps", "tune_down_mbps", "tune_up_mbps", "tune_devices",
                        "tune_address4", "tune_address6", "tune_seconds", "tune_join_timeout")
TUNE_FLAG_ARGUMENTS = ("tune_no_swap", "tune_skip_compare", "tune_dry_run", "tune_no_fallback")
MARKER = "# Managed by reality-site-setup"
INCLUDE_HTTP = "# reality-site-setup HTTP include"
INCLUDE_STREAM = "# reality-site-setup stream include"
OPENLIST_INSTALLER = "https://raw.githubusercontent.com/bingbinghj/OpenList/main/script/v4.sh"
ACME_SOURCE = "https://codeload.github.com/acmesh-official/acme.sh/tar.gz/master"


def say(message):
    print(message, flush=True)


def run(args, *, check=True, quiet=False, timeout=180, cwd=None, env_overrides=None, live=False):
    command = [str(arg) for arg in args]
    env = dict(os.environ, LC_ALL="C", DEBIAN_FRONTEND="noninteractive")
    if env_overrides:
        env.update(env_overrides)
    result = subprocess.run(command, capture_output=not live, text=True, errors="replace",
                            timeout=timeout, cwd=cwd, env=env)
    if check and result.returncode:
        raise RuntimeError("执行失败：" + shlex.join(command) + "\n" +
                           (result.stderr or "").strip() + "\n" + (result.stdout or "").strip())
    if not quiet and (result.stdout or "").strip():
        say(result.stdout.strip())
    return result


def write(path, content, mode=0o644):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        output.write(content.encode("utf-8") if isinstance(content, str) else content)
        output.flush()
        os.fsync(output.fileno())
    try:
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path, default=None):
    path = Path(path)
    return json.loads(path.read_text("utf-8")) if path.is_file() else default


def save_json(path, value):
    write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n", 0o600)


class TerminalInputError(ValueError):
    """终端已关闭或不存在：与可重新选择的普通菜单输入错误分开。"""


class OperationInterrupted(RuntimeError):
    """交互动作收到 SIGINT，按普通异常进入该动作已有的恢复分支。"""


@contextmanager
def menu_interrupts():
    """仅在菜单执行动作期间把 Ctrl+C 交给已有事务恢复逻辑。

    原事务捕获 Exception；默认 KeyboardInterrupt 属于 BaseException，直接
    返回菜单会跳过恢复。首次 SIGINT 改为普通异常，并暂时忽略重复 SIGINT，
    让恢复过程执行完；离开动作后恢复原信号处理器。命令行动作保持原语义。
    """
    previous = signal.getsignal(signal.SIGINT)

    def interrupt(signum, frame):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise OperationInterrupted("操作收到 Ctrl+C")

    try:
        signal.signal(signal.SIGINT, interrupt)
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def ask(prompt, default=""):
    suffix = " [" + str(default) + "]" if default != "" else ""
    try:
        if sys.stdin.isatty():
            result = input(prompt + suffix + "：").strip()
        else:
            with open("/dev/tty", "r+", encoding="utf-8") as terminal:
                terminal.write(prompt + suffix + "：")
                terminal.flush()
                raw = terminal.readline()
                if raw == "":
                    raise EOFError("控制终端已关闭")
                result = raw.strip()
    except (EOFError, OSError) as error:
        raise TerminalInputError("终端输入已结束；非交互运行请提供具体动作和参数，使用 --help 查看。") from error
    return result or str(default)


def confirm_yes_no(prompt, *, asker=None):
    """仅解析操作确认；普通域名、日期、密码、列表选择仍由 ask 处理。

    用户明确要求所有确认只使用 y/n，直接回车为 n。保持 EOF 和控制
    终端异常向上传递，不能把失效终端当成拒绝后反复刷菜单。非 y/n
    输入明确拒绝本次操作，也不能把旧版 APPLY 等关键字视作同意。
    asker 用于已有内核管理器的测试注入，不改变该边界的调用方式。
    """
    response = (asker or ask)(prompt + "（y/n，回车默认 n）")
    value = str(response).strip().lower()
    if value in ("", "n"):
        return False
    if value == "y":
        return True
    raise ValueError("操作确认只接受 y 或 n；本次未执行，请重新选择。")


def domain(value):
    value = value.strip().rstrip(".").lower()
    try:
        value = value.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise ValueError("域名格式错误。") from error
    labels = value.split(".")
    if (len(value) > 253 or len(labels) < 2 or
            not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in labels) or labels[-1].isdigit()):
        raise ValueError("请输入域名，例如 files.example.com；不要添加 https://、端口、路径或通配符。")
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return value
    raise ValueError("证书域名不能填写 IP 地址。")


def email(value):
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        raise ValueError("请输入有效的 ACME 账户邮箱。")
    return value


def public_certificate_address(value):
    """公共 HTTP-01 目标须为单播地址；is_global 本身不排除组播。"""
    address = ipaddress.ip_address(value)
    return address.is_global and not address.is_multicast and "%" not in str(address)


class ACMEDNSHTTPSRedirect(urllib.request.HTTPRedirectHandler):
    """公网 DNS 查询始终验证 HTTPS，拒绝被重定向到明文 HTTP。"""
    def redirect_request(self, request, fp, code, message, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise RuntimeError("ACME 公网 DNS 查询被重定向到非 HTTPS 地址。")
        return super().redirect_request(request, fp, code, message, headers, newurl)


def public_certificate_addresses(name):
    """通过公开 HTTPS DNS 核对 A/AAAA，不修改任何系统解析配置。

    主机名常在 /etc/hosts 中映射到回环，glibc NSS 和某些本地 DNS stub 都
    可以返回这个合法映射。证书由 CA 从公网验证，所以本机映射异常时直接
    查询 Google DNS，网络/协议失败再用 Cloudflare DNS 备用。两个服务均有
    IPv6 HTTPS 入口；连接沿用系统 TLS CA 验证，不依赖 IPv4 字面地址，
    也不读取 HTTP_PROXY/HTTPS_PROXY。这里的结果仍不证明公网 80 已可达。
    """
    name = domain(name)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), ACMEDNSHTTPSRedirect())
    failures = []
    for label, base in (("Google DNS", "https://dns.google/resolve"),
                        ("Cloudflare DNS", "https://cloudflare-dns.com/dns-query")):
        addresses = set()
        try:
            # 即使服务器仅有 IPv6，也检查 A 与 AAAA；没有 A 是正常结果，
            # 不能补造 127.0.0.1 或把 IPv6-only 判为证书申请条件不满足。
            for kind, number in (("A", 1), ("AAAA", 28)):
                url = base + "?" + urllib.parse.urlencode({"name": name, "type": kind})
                request = urllib.request.Request(url, headers={"Accept": "application/dns-json",
                    "User-Agent": "Reality-Site-Setup/" + VERSION})
                with opener.open(request, timeout=10) as response:
                    if response.status != 200:
                        raise ValueError("DNS HTTPS 状态码不是 200。")
                    data = response.read(65537)
                if len(data) > 65536:
                    raise ValueError("DNS 响应超过允许长度。")
                result = json.loads(data)
                if (not isinstance(result, dict) or type(result.get("Status")) is not int or
                        result["Status"] != 0 or not isinstance(result.get("Answer", []), list)):
                    raise ValueError("DNS 返回错误状态或不兼容的数据。")
                for record in result.get("Answer", []):
                    if not isinstance(record, dict) or type(record.get("type")) is not int:
                        raise ValueError("DNS Answer 不是记录列表。")
                    if record.get("type") == number:
                        value = record.get("data", "")
                        if not isinstance(value, str):
                            raise ValueError("DNS 地址不是字符串。")
                        address = ipaddress.ip_address(value)
                        if address.version != (4 if number == 1 else 6):
                            raise ValueError("DNS 地址与 A/AAAA 记录类型不一致。")
                        addresses.add(str(address))
        except (OSError, ValueError, http.client.HTTPException) as error:
            failures.append(label + "：" + str(error))
            continue
        if not addresses:
            failures.append(label + "：没有可用的 A/AAAA 记录。")
            continue
        invalid = [value for value in sorted(addresses) if not public_certificate_address(value)]
        if invalid:
            raise RuntimeError("公网 DNS 的 A/AAAA 包含非公网地址：" + ", ".join(invalid) +
                               "；尚未修改服务或申请证书。")
        say(label + " 核对的公网 A/AAAA：" + ", ".join(sorted(addresses)))
        return sorted(addresses)
    raise RuntimeError("无法核对公网 A/AAAA；保留 hosts 与系统 DNS，尚未申请证书。\n" +
                       "\n".join(failures))


def certificate_addresses(name, *, public_resolver=None):
    """先读取 NSS；本地映射异常时用公网结果，不删除合法主机名映射。

    IPv6-only 可以只有 AAAA。本机 getaddrinfo 遵循 hosts/NSS 配置；调用者
    提供 public_resolver 时，非公网、空结果或解析失败会触发只读公网查询。
    公网查询也失败时才停止。无 resolver 的纯检查保持 fail-closed，方便
    离线测试；任何分支都不修改 hosts、系统 DNS、路由或防火墙。
    """
    def query_public():
        # 调用边界再次验证完整结果，不能让空结果或混合私网记录绕过检查。
        values = public_resolver(name)
        if not isinstance(values, list) or not values or not all(isinstance(value, str) for value in values):
            raise RuntimeError("公网 DNS 未返回完整地址列表，尚未申请证书。")
        try:
            result = sorted({str(ipaddress.ip_address(value)) for value in values})
        except ValueError as error:
            raise RuntimeError("公网 DNS 地址格式错误，尚未申请证书。") from error
        if any(not public_certificate_address(value) for value in result):
            raise RuntimeError("公网 DNS 结果包含非公网地址，尚未申请证书。")
        return result

    try:
        records = socket.getaddrinfo(name, 80, family=socket.AF_UNSPEC,
                                     type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        if public_resolver is not None:
            say("系统域名解析失败，正在只读核对公网 A/AAAA；系统解析配置保留。")
            return query_public()
        raise RuntimeError("域名尚未解析，请先设置 A 或 AAAA 记录再申请证书。") from error
    addresses = sorted({record[4][0] for record in records})
    if not addresses:
        if public_resolver is not None:
            say("系统没有返回域名地址，正在只读核对公网 A/AAAA。")
            return query_public()
        raise RuntimeError("系统没有返回域名的 IPv4/IPv6 地址，尚未开始申请证书。")
    invalid = [value for value in addresses if not public_certificate_address(value)]
    if invalid:
        if public_resolver is not None:
            say("系统解析包含本地主机名映射或非公网地址：" + ", ".join(invalid) +
                "；保留 hosts，正在核对公网 A/AAAA。")
            return query_public()
        raise RuntimeError("域名的系统解析包含非公网地址：" + ", ".join(invalid) +
                           "。请核对 /etc/hosts、/etc/nsswitch.conf 和 DNS 的 A/AAAA 记录；" +
                           "这不是本机 HTTP 验证使用的 127.0.0.1，尚未修改服务或申请证书。")
    return addresses


def port(value):
    value = int(value)
    if not 1 <= value <= 65535:
        raise ValueError("端口必须在 1–65535 之间。")
    return value


def nginx_quote(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


@dataclass
class Settings:
    domain: str = ""
    email: str = ""
    site_port: int = 5244
    reality_port: int = 1443
    tls_port: int = 8443
    legacy_port: int = 9443
    http_port: int = 80
    https_port: int = 443
    ipv6: bool = True
    legacy_hosts: list[str] = field(default_factory=list)
    sni_backends: dict[str, str] = field(default_factory=dict)

    def validate(self):
        if self.domain:
            self.domain = domain(self.domain)
        values = [port(getattr(self, name)) for name in
                  ("site_port", "reality_port", "tls_port", "legacy_port", "http_port", "https_port")]
        if len(set(values)) != len(values):
            raise ValueError("网站、REALITY、内部 TLS、复用后端、HTTP 和 HTTPS 的 TCP 端口不能相同。")
        normalized = {}
        for host, target in self.sni_backends.items():
            host, target = sni_backend(host + "=" + target)
            number = int(target.rsplit(":", 1)[1])
            if host == self.domain or number in (self.http_port, self.https_port, self.site_port,
                                                self.tls_port, self.reality_port):
                raise ValueError("其他 SNI 后端与网站/REALITY 入口冲突，会形成回环或错误路由。")
            normalized[host] = target
        self.sni_backends = normalized
        return self


class Paths:
    """Production uses '/'; a different root is available to isolated tests."""
    def __init__(self, root=Path("/")):
        self.root = Path(root)
        self.main = self.at("/etc/nginx/nginx.conf")
        self.http = self.at("/etc/nginx/reality-site/http.conf")
        self.stream = self.at("/etc/nginx/reality-site/stream.conf")
        self.state = self.at("/var/lib/reality-site/state.json")
        self.backups = self.at("/var/lib/reality-site/backups")
        self.webroot = self.at("/var/www/acme")
        self.cert_dir = self.at("/etc/ssl/reality-site")
        self.cert = self.cert_dir / "fullchain.pem"
        self.key = self.cert_dir / "privkey.pem"
        self.acme_home = self.at("/root/.acme.sh")
        self.acme = self.acme_home / "acme.sh"
        self.manager = self.at("/usr/local/lib/reality-site/manager.py")
        self.wrapper = self.at("/usr/local/bin/reality-site")
        self.reload = self.at("/usr/local/lib/reality-site/reload-nginx.sh")
        self.sui_binding = self.at("/var/lib/reality-site/s-ui-tls.json")
        self.sui_panel = self.at("/var/lib/reality-site/s-ui-panel.json")
        self.sui_monthly_config = self.at("/etc/reality-site/s-ui-monthly.json")
        self.sui_monthly_token = self.at("/etc/reality-site/s-ui-monthly.token")
        self.sui_monthly_state = self.at("/var/lib/reality-site/s-ui-monthly-state.json")
        self.sui_monthly_receipt = self.at("/var/lib/reality-site/s-ui-monthly-setup.json")
        self.sui_monthly_lock = self.at("/run/lock/reality-site-s-ui-monthly.lock")
        self.sui_monthly_helper = self.at("/usr/local/lib/reality-site/sui-monthly-reset.py")
        self.sui_monthly_service = self.at("/etc/systemd/system/reality-site-s-ui-monthly.service")
        self.sui_monthly_timer = self.at("/etc/systemd/system/reality-site-s-ui-monthly.timer")
        self.patch = self.at("/var/lib/reality-site/sing-box-inbound.patch.json")

    def at(self, absolute):
        return self.root / absolute.lstrip("/")


def guarded(path):
    """Only overwrite files already managed by this helper."""
    if path.exists() or path.is_symlink():
        if path.is_symlink() or not path.is_file() or MARKER not in path.read_text("utf-8", errors="replace"):
            raise RuntimeError("目标文件属于其他配置，拒绝覆盖：" + str(path))


class Snapshot:
    def __init__(self, paths, label):
        self.folder = paths.backups / (datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y%m%dT%H%M%S%fZ") + "-" + label)
        self.folder.mkdir(parents=True, mode=0o700)
        self.folder.chmod(0o700)
        # 普通菜单在真实修改边界才创建有限状态历史。恢复 Coordinator 已
        # 建立当前 before 操作时，沿用它的 context，不另建重复历史。
        current_history = ACTIVE_OPERATION_HISTORY.get()
        if current_history is not None:
            current_history.ensure(paths)
        backup_module().claim_current_artifact(self.folder)
        self.entries = {}

    def capture(self, path):
        path = Path(path)
        if path in self.entries:
            return
        if path.is_symlink():
            self.entries[path] = {"symlink": os.readlink(path)}
        elif path.is_file():
            stat = path.stat()
            backup = self.folder / (str(len(self.entries)) + ".backup")
            write(backup, path.read_bytes(), 0o600)
            self.entries[path] = {"backup": str(backup), "mode": stat.st_mode & 0o777,
                                  "uid": stat.st_uid, "gid": stat.st_gid}
        elif path.exists():
            raise RuntimeError("需要普通文件的位置被目录占用：" + str(path))
        else:
            self.entries[path] = {"absent": True}
        save_json(self.folder / "manifest.json", {str(k): v for k, v in self.entries.items()})

    def replace(self, path, content, mode=0o644):
        self.capture(path)
        old = self.entries[Path(path)]
        if "symlink" in old:
            raise RuntimeError("配置写入位置不能是符号链接：" + str(path))
        write(path, content, mode)
        if "uid" in old and hasattr(os, "chown"):
            os.chown(path, old["uid"], old["gid"])

    def restore(self):
        for path, entry in reversed(list(self.entries.items())):
            if path.is_symlink():
                path.unlink()
            if entry.get("absent"):
                path.unlink(missing_ok=True)
            elif "symlink" in entry:
                path.unlink(missing_ok=True)
                path.symlink_to(entry["symlink"])
            else:
                write(path, Path(entry["backup"]).read_bytes(), entry["mode"])
                if hasattr(os, "chown"):
                    os.chown(path, entry["uid"], entry["gid"])


def system_hostname(value):
    """按 Linux/systemd 的 64 字节限制验证静态主机名，不套用 DNS 的 253 字节上限。"""
    # 先检查原始输入，不能让 Unicode 大小写折叠把非 ASCII 字符变成合法名称。
    # 交互 ask 已整理首尾空白；命令行显式参数则严格按用户提供的名称验证。
    if not isinstance(value, str) or not value.isascii():
        raise ValueError("主机名只能使用 ASCII 字母、数字、横杠和点。")
    value = value.lower()
    labels = value.split(".")
    if (not value or len(value) > 64 or not value.isascii() or
            any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in labels)):
        raise ValueError("主机名需为 1–64 个 ASCII 字符；各段使用字母、数字或横杠，不能以横杠开头或结尾。")
    return value


def hostname_hosts(content, name):
    """只补新名称的回环映射；保留旧主机名、业务域名、注释和 IPv6 原生条目。"""
    name = system_hostname(name)
    found = False
    for line in content.splitlines():
        words = line.partition("#")[0].split()
        if len(words) < 2 or name not in [word.lower() for word in words[1:]]:
            continue
        try:
            address = ipaddress.ip_address(words[0])
        except ValueError as error:
            raise ValueError("新主机名已有无法识别的 hosts 映射，请先核对：" + name) from error
        if not address.is_loopback:
            raise ValueError("新主机名已有非回环 hosts 映射，保留原映射并停止修改：" + name)
        found = True
    if found:
        return content
    separator = "" if not content or content.endswith("\n") else "\n"
    return content + separator + "127.0.1.1\t" + name + "\n"


class SystemSettingsManager:
    """使用 Debian 原生命令管理主机名和时区，不读取站点域名或 S-UI 账单状态。"""
    SHANGHAI = "Asia/Shanghai"

    def __init__(self, paths=None, runner=run, resolver=None):
        self.paths = paths or Paths()
        self.run = runner
        self.resolve = resolver or socket.getaddrinfo

    def hostnames(self):
        # 显式读取两种名称，恢复时分别还原；不修改用户设置的 pretty 名称。
        return {kind: self.run(["hostnamectl", "--" + kind], quiet=True).stdout.strip()
                for kind in ("static", "transient")}

    def hostname(self, value=None):
        previous = self.hostnames()
        if value is None:
            say("当前静态主机名：" + (previous["static"] or "未设置"))
            while True:
                # 不把当前名称作为 ask 默认值；空输入应真正保留全部原状态，
                # 不能意外把 transient 固化为 static 或归一化旧名称的大小写。
                entered = ask("新主机名（回车保留，输入 0 取消）")
                if entered in ("", "0"):
                    say("已保留当前主机名。" if entered == "" else "已取消主机名修改。")
                    return False
                try:
                    value = system_hostname(entered)
                    break
                except ValueError as error:
                    say(str(error))
        value = system_hostname(value)
        hosts = self.paths.at("/etc/hosts")
        static = self.paths.at("/etc/hostname")
        for path in (hosts, static):
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise RuntimeError("主机名配置需为普通文件，请先核对：" + str(path))
        # 按原始字节解码，追加新映射时保留旧文件的 LF/CRLF 换行和注释。
        original = hosts.read_bytes().decode("utf-8") if hosts.exists() else ""
        candidate = hostname_hosts(original, value)
        if previous == {"static": value, "transient": value} and candidate == original:
            say("主机名已是 " + value + "，本机映射已存在。")
            return True
        # 输入主机名期间可能经过较长时间，应用前再次核对，避免覆盖同期更名。
        if self.hostnames() != previous:
            raise RuntimeError("输入期间主机名已被其他程序修改，请重新选择本项。")
        snapshot = Snapshot(self.paths, "hostname")
        snapshot.capture(static)
        snapshot.capture(hosts)
        attempted = False
        try:
            if candidate != original:
                mode = stat.S_IMODE(hosts.stat().st_mode) if hosts.exists() else 0o644
                snapshot.replace(hosts, candidate, mode)
            attempted = True
            self.run(["hostnamectl", "--static", "--transient", "set-hostname", value], quiet=True)
            if self.hostnames() != {"static": value, "transient": value}:
                raise RuntimeError("主机名修改后的原生状态核验失败。")
            if not static.is_file() or static.read_text("utf-8").strip() != value:
                raise RuntimeError("/etc/hostname 未持久保存新名称。")
            # getent hosts 会优先单独查询 IPv6，可能绕过 hosts 中的 IPv4
            # 回环映射而返回公网 AAAA。使用 AF_UNSPEC 的 NSS 联合查询；
            # 不带 AI_ADDRCONFIG，以兼容仅启用 IPv6 回环地址的最小环境。
            records = self.resolve(value, None, family=socket.AF_UNSPEC,
                                   type=socket.SOCK_STREAM, flags=0)
            addresses = [record[4][0] for record in records]
            if not addresses or not all(ipaddress.ip_address(a).is_loopback for a in addresses):
                raise RuntimeError("新主机名的本机解析未返回回环地址，请核对 NSS 配置。")
        except (Exception, KeyboardInterrupt) as error:
            failures = []
            if attempted:
                for kind in ("static", "transient"):
                    try:
                        self.run(["hostnamectl", "--" + kind, "set-hostname", previous[kind]], quiet=True)
                    except Exception as restore_error:
                        failures.append(str(restore_error))
            try:
                snapshot.restore()
            except Exception as restore_error:
                failures.append(str(restore_error))
            if failures:
                raise RuntimeError("主机名修改失败且恢复未完成；备份：" + str(snapshot.folder) +
                                   "\n" + "\n".join(failures)) from error
            raise
        say("主机名已修改为：" + value + "；备份：" + str(snapshot.folder))
        say("现有 SSH 会话继续使用；命令提示符中的新名称通常在重新登录后显示。")
        return True

    def timezone_shanghai(self):
        previous = self.run(["timedatectl", "show", "--property=Timezone", "--value"], quiet=True).stdout.strip()
        if not previous:
            raise RuntimeError("无法读取当前系统时区，尚未修改配置。")
        zone = self.paths.at("/usr/share/zoneinfo/" + self.SHANGHAI)
        if not zone.is_file():
            # 最小化 Debian 镜像可能没有 tzdata，仅在缺失时安装原生时区数据库。
            begin_host_operation(self.paths)
            self.run(["apt-get", "update"], timeout=600)
            self.run(["apt-get", "install", "-y", "--no-install-recommends", "tzdata"], timeout=600)
        if not zone.is_file():
            raise RuntimeError("tzdata 未提供 Asia/Shanghai，尚未修改时区。")
        localtime = self.paths.at("/etc/localtime")
        timezone = self.paths.at("/etc/timezone")
        if timezone.is_symlink() or (timezone.exists() and not timezone.is_file()):
            raise RuntimeError("/etc/timezone 类型异常，请先核对。")
        if (previous == self.SHANGHAI and localtime.is_file() and localtime.read_bytes() == zone.read_bytes() and
                (not timezone.exists() or timezone.read_text("utf-8").strip() == self.SHANGHAI)):
            say("当前已经是 Asia/Shanghai（UTC+8），原生配置一致；无需修改或创建备份。")
            return False
        snapshot = Snapshot(self.paths, "timezone-shanghai")
        snapshot.capture(localtime)
        snapshot.capture(timezone)
        try:
            # set-timezone 不设系统时钟、不切换 NTP/RTC 模式。若原系统
            # LocalRTC=yes，systemd 会按原模式同步 RTC，这是原生命令行为。
            self.run(["timedatectl", "set-timezone", self.SHANGHAI], quiet=True)
            # 兼容仍保留 /etc/timezone 的 Debian；新系统未创建该文件时保持缺省。
            if timezone.exists():
                snapshot.replace(timezone, self.SHANGHAI + "\n", stat.S_IMODE(timezone.stat().st_mode))
            current = self.run(["timedatectl", "show", "--property=Timezone", "--value"], quiet=True).stdout.strip()
            if current != self.SHANGHAI or not localtime.is_file() or localtime.read_bytes() != zone.read_bytes():
                raise RuntimeError("上海时区的原生状态或 /etc/localtime 核验失败。")
        except (Exception, KeyboardInterrupt) as error:
            failures = []
            try:
                self.run(["timedatectl", "set-timezone", previous], quiet=True)
            except Exception as restore_error:
                failures.append(str(restore_error))
            try:
                snapshot.restore()
            except Exception as restore_error:
                failures.append(str(restore_error))
            if failures:
                raise RuntimeError("时区修改失败且恢复未完成；备份：" + str(snapshot.folder) +
                                   "\n" + "\n".join(failures)) from error
            raise
        # 显式 TZ 只用于展示已核验的目标时区，避免调用环境的 TZ 覆盖显示。
        display = self.run(["date", "+%Y-%m-%d %H:%M:%S %Z %z"], quiet=True,
                           env_overrides={"TZ": self.SHANGHAI}).stdout.strip()
        say("时区已设置为 Asia/Shanghai（UTC+8）；当前时间：" + display)
        say("备份：" + str(snapshot.folder))
        return True


@dataclass
class Token:
    value: str
    start: int
    end: int
    punctuation: bool = False


@dataclass
class Node:
    words: list[str]
    path: Path
    start: int
    end: int
    close: int = -1
    children: list["Node"] = field(default_factory=list)


def tokenize(text):
    """Nginx tokens with source spans; comments and quoted braces are preserved."""
    tokens = []
    i = 0
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        if text[i] == "#":
            newline = text.find("\n", i)
            i = len(text) if newline == -1 else newline + 1
            continue
        start = i
        if text[i] in "{};":
            tokens.append(Token(text[i], i, i + 1, True))
            i += 1
            continue
        value = []
        quote = None
        while i < len(text):
            char = text[i]
            if quote:
                if char == quote:
                    quote = None
                elif char == "\\" and i + 1 < len(text):
                    i += 1
                    value.append(text[i])
                else:
                    value.append(char)
                i += 1
            elif char in "'\"":
                quote = char
                i += 1
            elif char == "\\" and i + 1 < len(text):
                i += 1
                value.append(text[i])
                i += 1
            elif char == "$" and i + 1 < len(text) and text[i + 1] == "{":
                end = text.find("}", i + 2)
                if end == -1:
                    raise ValueError("Nginx 变量缺少闭合括号。")
                value.append(text[i:end + 1])
                i = end + 1
            elif char.isspace() or char in "{};#":
                break
            else:
                value.append(char)
                i += 1
        if quote:
            raise ValueError("Nginx 配置存在未闭合的引号。")
        if not value and i == start:
            raise ValueError("无法安全解析 Nginx 配置。")
        tokens.append(Token("".join(value), start, i))
    return tokens


def parse_file(path, *, text=None):
    # 模板核对在内存中复用同一个语法解析器；普通调用继续读取实际文件。
    # 不用临时配置文件、正则压平或执行 nginx 指令来识别管理员修改。
    text = Path(path).read_text("utf-8") if text is None else text
    tokens = tokenize(text)
    index = 0

    def parse(closing=False):
        nonlocal index
        result = []
        while index < len(tokens):
            if tokens[index].punctuation and tokens[index].value == "}":
                if not closing:
                    raise ValueError("Nginx 配置存在多余的闭合括号：" + str(path))
                close = tokens[index]
                index += 1
                return result, close
            first = tokens[index]
            words = []
            while index < len(tokens) and not tokens[index].punctuation:
                words.append(tokens[index].value)
                index += 1
            if not words or index == len(tokens) or tokens[index].value == "}":
                raise ValueError("Nginx 指令无法安全解析：" + str(path))
            delimiter = tokens[index]
            index += 1
            if delimiter.value == "{":
                children, close = parse(True)
                result.append(Node(words, Path(path), first.start, close.end, close.start, children))
            else:
                result.append(Node(words, Path(path), first.start, delimiter.end))
        if closing:
            raise ValueError("Nginx 配置缺少闭合括号：" + str(path))
        return result, None
    return parse()[0]


class ConfigGraph:
    def __init__(self, main):
        self.main = Path(main).resolve()
        self.prefix = self.main.parent
        self.files = {}
        self.http = []
        self.stream = []
        self.http_servers = []
        self.stream_servers = []
        self.loads = []
        self._walk(self._load(self.main), (), [], [])

    def _load(self, path):
        path = Path(path).resolve()
        if path not in self.files:
            self.files[path] = parse_file(path)
        return self.files[path]

    def expanded(self, nodes, trail=()):
        output = []
        for node in nodes:
            if node.words[0] == "include":
                if len(node.words) != 2 or "$" in node.words[1]:
                    raise ValueError("不支持包含变量的 Nginx include。")
                pattern = Path(node.words[1])
                if not pattern.is_absolute():
                    pattern = self.prefix / pattern
                matches = sorted(glob.glob(str(pattern)))
                if not matches and not any(char in str(pattern) for char in "*?["):
                    raise ValueError("Nginx include 文件不存在：" + str(pattern))
                for match in matches:
                    path = Path(match).resolve()
                    if path in trail:
                        raise ValueError("Nginx include 循环：" + str(path))
                    output.extend(self.expanded(self._load(path), trail + (path,)))
            else:
                output.append(node)
        return output

    def _walk(self, nodes, context, trail, parents):
        for node in self.expanded(nodes, tuple(trail)):
            kind = node.words[0]
            if kind == "load_module":
                self.loads.append(node)
            if kind == "http":
                self.http.append(node)
            elif kind == "stream":
                self.stream.append(node)
            elif kind == "server" and context and context[-1] == "http":
                self.http_servers.append((node, self.expanded(node.children)))
            elif kind == "server" and context and context[-1] == "stream":
                self.stream_servers.append((node, self.expanded(node.children)))
            if node.close != -1:
                self._walk(node.children, context + (kind,), trail, parents + [node])


def listen_port(node):
    if node.words[0] != "listen" or len(node.words) < 2:
        return None
    address = node.words[1]
    if address.isdigit():
        return int(address)
    match = re.search(r":(\d+)$", address)
    return int(match.group(1)) if match else None


def legacy_name(value):
    if value == "_" or value == "":
        return None
    try:
        ipaddress.ip_address(value)
        return None
    except ValueError:
        pass
    if value.startswith("*."):
        return "*." + domain(value[2:])
    if value.startswith("."):
        return "." + domain(value[1:])
    if value.startswith("~") or "$" in value:
        raise ValueError("已有 443 网站使用正则或动态域名，需手工安排 SNI 复用。")
    return domain(value)


def sni_backend(value):
    if "=" not in value:
        raise ValueError("SNI 后端格式应为 app.example.com=127.0.0.1:9444。")
    host, target = value.split("=", 1)
    host = domain(host.strip())
    target = target.strip()
    match = re.fullmatch(r"(127\.0\.0\.1|\[::1\]):(\d+)", target)
    if not match:
        raise ValueError("其他 TLS 后端必须是 127.0.0.1:端口 或 [::1]:端口。")
    return host, match.group(1) + ":" + str(port(match.group(2)))


def migrate_https(graph, settings, managed_paths, *, raw=False):
    """Move ordinary named HTTP TLS virtual hosts off public TCP 443."""
    edits = {}
    hosts = {}
    default_assigned = False
    count = 0
    for server, children in graph.stream_servers:
        if server.path.resolve() in managed_paths:
            continue
        for directive in children:
            if listen_port(directive) == settings.https_port and "udp" not in directive.words[2:]:
                raise RuntimeError("已有 Nginx stream 服务占用 TCP 443；请先合并其入口，脚本未修改该服务。")
    for server, children in graph.http_servers:
        if server.path.resolve() in managed_paths:
            continue
        public = [n for n in children if listen_port(n) == settings.https_port and
                  "quic" not in n.words[2:]]
        if not public:
            continue
        if any("ssl" not in node.words[2:] for node in public):
            raise RuntimeError("已有 TCP 443 是非 TLS 的 HTTP 服务，无法按 SNI 自动复用。")
        allowed = {"ssl", "http2", "default_server", "ipv6only=on", "ipv6only=off"}
        for directive in public:
            if set(directive.words[2:]) - allowed:
                raise RuntimeError("已有 443 listen 使用特殊选项，需手工复用：" + str(directive.path))
            if directive.path != server.path:
                raise RuntimeError("已有 443 listen 来自共享 include，需手工迁移：" + str(directive.path))
        names = [legacy_name(value) for node in children if node.words[0] == "server_name"
                 for value in node.words[1:]]
        names = [name for name in names if name]
        if not names:
            raise RuntimeError("已有 443 网站只有默认/IP 入口；拒绝空 SNI 与保留该入口冲突，需手工规划。")
        for name in names:
            if name == settings.domain:
                raise RuntimeError("该域名已用于已有 443 网站，请使用另一个域名或先手工整合网站。")
            if name in hosts and hosts[name] != (server.path, server.start):
                raise RuntimeError("已有 443 网站包含重复域名，不能安全合并：" + name)
            hosts[name] = (server.path, server.start)
        options = ["ssl"]
        if any("http2" in node.words[2:] for node in public):
            options.append("http2")
        if any("default_server" in node.words[2:] for node in public) and not default_assigned:
            options.append("default_server")
            default_assigned = True
        replacement = "listen 127.0.0.1:" + str(settings.legacy_port) + " " + " ".join(options) + ";"
        for index, directive in enumerate(public):
            edits.setdefault(directive.path, []).append((directive.start, directive.end,
                                                        replacement if index == 0 else ""))
        count += 1
    return (edits if raw else apply_edits(edits)), sorted(hosts), count


def apply_edits(edits):
    output = {}
    for path, changes in edits.items():
        text = path.read_text("utf-8")
        previous_start = len(text) + 1
        for start, end, replacement in sorted(changes, reverse=True):
            if end > previous_start:
                raise ValueError("配置修改范围重叠，拒绝写入：" + str(path))
            text = text[:start] + replacement + text[end:]
            previous_start = start
        output[path] = text
    return output


def insert_include(node, marker, target, changed=None):
    text = changed if changed is not None else node.path.read_text("utf-8")
    line = "include " + nginx_quote(target) + ";"
    if marker in text:
        if line not in text:
            raise RuntimeError("已有管理 include 的路径不匹配：" + str(node.path))
        return text
    return text[:node.close] + "\n    " + marker + "\n    " + line + "\n" + text[node.close:]


def http_config(settings, paths, *, default=False):
    # HTTP-01 申请和日后自动续期都依赖公网 TCP 80；部署 HTTPS 后仍保留
    # 此 HTTP 入口及验证路径。启用 AAAA 时，IPv6 的 80 端口同样必须可达。
    # 普通请求与验证请求分开处理，不能因为只使用 HTTPS 就删除此监听。
    name = settings.domain
    ipv6 = "    listen [::]:" + str(settings.http_port) + ";\n" if settings.ipv6 else ""
    default_block = ""
    if default:
        v6_default = ("    listen [::]:" + str(settings.http_port) +
                      " default_server ipv6only=on;\n") if settings.ipv6 else ""
        default_block = ("server {\n    listen 0.0.0.0:" + str(settings.http_port) +
                         " default_server;\n" + v6_default +
                         "    server_name _;\n    server_tokens off;\n    return 444;\n}\n")
    http_suffix = "" if settings.http_port == 80 else ":" + str(settings.http_port)
    https_suffix = "" if settings.https_port == 443 else ":" + str(settings.https_port)
    return f'''{MARKER}
map $http_host $rs_acme_host_ok {{
    default 0;
    {name} 1;
    {name}:{settings.http_port} 1;
}}
{default_block}
server {{
    listen 0.0.0.0:{settings.http_port};
{ipv6}    server_name {name};
    server_tokens off;
    if ($rs_acme_host_ok = 0) {{ return 444; }}
    location ^~ /.well-known/acme-challenge/ {{
        root {nginx_quote(paths.webroot)};
        default_type text/plain;
        try_files $uri =404;
    }}
    location / {{ return 301 https://{name}{https_suffix}$request_uri; }}
}}
'''


def tls_config(settings, paths, nginx_version):
    name = settings.domain
    modern_h2 = nginx_version >= (1, 25, 1)
    listen_h2 = "" if modern_h2 else " http2"
    h2 = "    http2 on;\n" if modern_h2 else ""
    return f'''
# BEGIN REALITY SITE HTTPS
map $http_host $rs_site_host_ok {{
    default 0;
    {name} 1;
    {name}:{settings.https_port} 1;
}}
server {{
    listen 127.0.0.1:{settings.tls_port} ssl default_server;
    server_name _;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ecdh_curve X25519;
    ssl_reject_handshake on;
    server_tokens off;
    return 421;
}}
server {{
    listen 127.0.0.1:{settings.tls_port} ssl{listen_h2};
    server_name {name};
{h2}    ssl_certificate {nginx_quote(paths.cert)};
    ssl_certificate_key {nginx_quote(paths.key)};
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ecdh_curve X25519;
    ssl_session_cache shared:rs_site_tls:1m;
    ssl_session_timeout 10m;
    ssl_session_tickets off;
    server_tokens off;
    client_header_timeout 15s;
    client_max_body_size 1m;
    if ($rs_site_host_ok = 0) {{ return 421; }}
    location / {{
        proxy_pass http://127.0.0.1:{settings.site_port};
        proxy_http_version 1.1;
        proxy_set_header Host {name};
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header Connection "";
        proxy_connect_timeout 3s;
        proxy_read_timeout 30s;
        proxy_hide_header X-Powered-By;
    }}
}}
'''


def stream_config(settings):
    targets = {host: "127.0.0.1:" + str(settings.legacy_port) for host in settings.legacy_hosts}
    for host, target in settings.sni_backends.items():
        if host in targets and targets[host] != target:
            raise ValueError("手工 SNI 后端与自动迁移的原网站冲突：" + host)
        targets[host] = target
    mapping = "\n".join("        " + host + " " + target + ";" for host, target in sorted(targets.items()))
    ipv6 = ("    listen [::]:" + str(settings.https_port) + " ipv6only=on;\n"
            if settings.ipv6 else "")
    return f'''{MARKER}
# Included INSIDE stream {{}}; this file deliberately has no outer stream block.
upstream rs_reality_or_site {{
    server 127.0.0.1:{settings.reality_port} max_fails=1 fail_timeout=3s;
    server 127.0.0.1:{settings.tls_port} backup;
}}
map $ssl_preread_server_name $rs_tcp_backend {{
    hostnames;
    {settings.domain} rs_reality_or_site;
{mapping}
    default 127.0.0.1:{settings.tls_port};
}}
server {{
    listen 0.0.0.0:{settings.https_port};
{ipv6}    ssl_preread on;
    preread_timeout 5s;
    preread_buffer_size 16k;
    proxy_connect_timeout 3s;
    proxy_next_upstream on;
    proxy_timeout 1h;
    proxy_pass $rs_tcp_backend;
}}
'''


def parse_listening_ports(text):
    """解析 ss -H -lntup 的 TCP/UDP 端口快照，不推断服务是否可以停用。

    UDP 表示已绑定的 socket，可能属于动态业务；没有监听记录也不能排除
    NAT、容器端口映射或后续才启用的服务，所以此函数不生成自动关闭清单。
    """
    rows = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[0] not in ("tcp", "udp"):
            continue
        endpoint = fields[4]
        match = re.fullmatch(r"(.+):(\d+)", endpoint)
        if not match or not 1 <= int(match.group(2)) <= 65535:
            continue
        address = match.group(1).strip("[]")
        try:
            parsed = ipaddress.ip_address(address.split("%", 1)[0])
            mapped = getattr(parsed, "ipv4_mapped", None)
            loopback = parsed.is_loopback or bool(mapped and mapped.is_loopback)
        except ValueError:
            loopback = False
        # 进程名称仅用于展示归属，不依赖名称决定是否修改系统或放行防火墙。
        detail = " ".join(fields[6:])
        processes = re.findall(r'\("([^"\r\n]+)",pid=(\d+)', detail)
        owner = ", ".join(name + "(PID " + pid + ")" for name, pid in processes) or "未提供进程信息"
        rows.append({"protocol": fields[0], "address": address, "port": int(match.group(2)),
                     "loopback": loopback, "owner": owner})
    return sorted(rows, key=lambda item: (item["port"], item["protocol"], item["address"]))


class Deployment:
    def __init__(self, paths=None, runner=run):
        self.paths = paths or Paths()
        self.run = runner
        self.nginx_version = (1, 26, 0)

    @staticmethod
    def _nginx_layout(nodes):
        """比较本工具模板的指令结构，忽略注释和已知独立指令的排列顺序。

        每个块仍单独比较，重复指令也保留计数；额外 location/include 或
        修改安全指令不会被当作普通端口变更而在下一次部署中悄悄删除。
        """
        return tuple(sorted((tuple(node.words), node.close != -1,
                             Deployment._nginx_layout(node.children)) for node in nodes))

    @staticmethod
    def _one_directive(nodes, words):
        matches = [node for node in nodes if node.words[:len(words)] == list(words)]
        if len(matches) != 1:
            raise ValueError("托管 Nginx 实际配置需要唯一指令：" + " ".join(words))
        return matches[0]

    @classmethod
    def _server_port(cls, server):
        listeners = [node for node in server.children if node.words[0] == "listen"]
        numbers = {listen_port(node) for node in listeners}
        if not listeners or len(numbers) != 1 or None in numbers:
            raise ValueError("托管 Nginx 虚拟主机的监听端口不唯一，无法自动复用。")
        return port(numbers.pop())

    @staticmethod
    def _local_backend_port(value):
        match = re.fullmatch(r"127\.0\.0\.1:(\d+)", value)
        if not match:
            raise ValueError("托管 Nginx 网站/REALITY 后端必须使用 127.0.0.1:端口。")
        return port(match.group(1))

    def _nginx_actual(self, previous, *, scope="nginx"):
        """从实际托管文件识别当前域名、端口和完整 SNI 映射。

        缓存只帮助区分历史迁移网站和手工后端，不补回实际 map 已删除的
        条目。只接受能完整表示的本工具模板；未知结构保持原文件并报错。
        HTTP-01 首次申请只有 HTTP 文件时也可以正常观察。
        """
        files = {}
        # 证书动作只重建 HTTP 验证区段、原样保留已有 HTTPS 区段；stream
        # 不在该动作写入范围内，不能因其自定义布局阻止证书菜单。
        sources = (self.paths.http,) if scope == "acme" else (self.paths.http, self.paths.stream)
        for path in sources:
            if not path.exists() and not path.is_symlink():
                continue
            guarded(path)
            text = path.read_text("utf-8")
            files[path] = (text, parse_file(path, text=text))
        if not files:
            return {}
        if self.paths.http not in files:
            raise ValueError("已有托管 stream 配置但 HTTP 配置缺失，请先核对实际 Nginx 文件。")
        text, nodes = files[self.paths.http]
        servers = [node for node in nodes if node.words == ["server"] and node.close != -1]
        plain, tls = [], []
        for server in servers:
            name = self._one_directive(server.children, ("server_name",))
            if len(name.words) != 2:
                raise ValueError("托管网站必须只有一个明确的 server_name。")
            if name.words[1] == "_":
                continue
            listeners = [node for node in server.children if node.words[0] == "listen"]
            target = tls if any("ssl" in node.words[2:] for node in listeners) else plain
            target.append((server, domain(name.words[1])))
        if len(plain) != 1 or len(tls) > 1:
            raise ValueError("实际托管网站的 HTTP/HTTPS 虚拟主机数量不兼容。")
        server, name = plain[0]
        values = {"domain": name, "http_port": self._server_port(server),
                  "ipv6": any(node.words[0] == "listen" and node.words[1].startswith("[::]:")
                              for node in server.children)}
        if scope != "acme":
            values.update(legacy_hosts=[], sni_backends={})
        location = self._one_directive(server.children, ("location", "/"))
        redirect = self._one_directive(location.children, ("return", "301"))
        match = (re.fullmatch(r"https://" + re.escape(name) + r"(?::(\d+))?\$request_uri", redirect.words[2])
                 if len(redirect.words) == 3 else None)
        if not match:
            raise ValueError("托管 HTTP 网站的 HTTPS 跳转目标与实际域名不一致。")
        values["https_port"] = port(match.group(1) or 443)
        if tls:
            tls_server, tls_name = tls[0]
            if tls_name != name or "# BEGIN REALITY SITE HTTPS" not in text:
                raise ValueError("托管 HTTPS 域名/区段标记与 HTTP 不一致，未更新配置。")
            if scope != "acme":
                values["tls_port"] = self._server_port(tls_server)
                proxy = self._one_directive(self._one_directive(tls_server.children,
                    ("location", "/")).children, ("proxy_pass",))
                if len(proxy.words) != 2 or not proxy.words[1].startswith("http://"):
                    raise ValueError("实际 OpenList 反代目标无法表示为本机端口。")
                values["site_port"] = self._local_backend_port(proxy.words[1][7:])
        if self.paths.stream in files:
            _, stream_nodes = files[self.paths.stream]
            upstream = self._one_directive(stream_nodes, ("upstream", "rs_reality_or_site"))
            primary = [node for node in upstream.children if node.words[0] == "server" and "backup" not in node.words]
            backup = [node for node in upstream.children if node.words[0] == "server" and "backup" in node.words]
            if (len(primary) != 1 or len(backup) != 1 or
                    len(primary[0].words) < 2 or len(backup[0].words) < 2):
                raise ValueError("托管 REALITY upstream 需要唯一主后端和备用网站后端。")
            values["reality_port"] = self._local_backend_port(primary[0].words[1])
            backup_port = self._local_backend_port(backup[0].words[1])
            if not tls or values["tls_port"] != backup_port:
                raise ValueError("REALITY 备用后端与实际 HTTPS 网站端口不一致。")
            mapping = self._one_directive(stream_nodes, ("map", "$ssl_preread_server_name", "$rs_tcp_backend"))
            default = self._one_directive(mapping.children, ("default",))
            if len(default.words) != 2 or self._local_backend_port(default.words[1]) != backup_port:
                raise ValueError("实际默认 SNI 后端与 HTTPS 网站端口不一致。")
            targets, site_hosts = {}, []
            for entry in mapping.children:
                if entry.words[0] in ("default", "hostnames"):
                    continue
                if len(entry.words) != 2:
                    raise ValueError("实际 SNI 映射不是域名与后端的唯一配对。")
                host, target = entry.words
                if target == "rs_reality_or_site":
                    site_hosts.append(domain(host))
                    continue
                host = legacy_name(host)
                if not host or host in targets:
                    raise ValueError("实际 SNI 映射包含未知或重复的域名。")
                if host.startswith(("*.", ".")):
                    self._local_backend_port(target)
                else:
                    host, target = sni_backend(host + "=" + target)
                targets[host] = target
            if site_hosts != [name]:
                raise ValueError("实际 SNI 网站映射与 HTTP/HTTPS 域名不一致。")
            known_legacy = {legacy_name(host) for host in previous.legacy_hosts}
            legacy = {host: target for host, target in targets.items()
                      if host in known_legacy or host.startswith(("*.", "."))}
            if legacy:
                numbers = {self._local_backend_port(target) for target in legacy.values()}
                if len(numbers) != 1:
                    raise ValueError("实际迁移网站使用多个后端端口，需先手工合并，脚本未覆盖。")
                values["legacy_port"] = numbers.pop()
            values["legacy_hosts"] = sorted(legacy)
            values["sni_backends"] = {host: target for host, target in targets.items() if host not in legacy}
            stream_server = self._one_directive(stream_nodes, ("server",))
            if self._server_port(stream_server) != values["https_port"]:
                raise ValueError("实际公网 HTTPS 监听与网站跳转端口不一致。")
            v6 = any(node.words[0] == "listen" and node.words[1].startswith("[::]:")
                     for node in stream_server.children)
            if v6 != values["ipv6"]:
                raise ValueError("托管 HTTP 与 stream 的 IPv6 监听配置不一致。")
        candidate = Settings(**dict(asdict(previous), **values))
        default = any(self._one_directive(server.children, ("server_name",)).words == ["server_name", "_"]
                      and not any(node.words[0] == "listen" and "ssl" in node.words[2:]
                                  for node in server.children) for server in servers)
        layout = self._nginx_layout(parse_file(self.paths.http,
            text=text.split("# BEGIN REALITY SITE HTTPS", 1)[0])) if scope == "acme" else self._nginx_layout(nodes)
        templates = [http_config(candidate, self.paths, default=default) +
                     (tls_config(candidate, self.paths, version) if tls and scope != "acme" else "")
                     for version in ((1, 24, 0), (1, 26, 0))]
        if not any(layout == self._nginx_layout(parse_file(self.paths.http, text=template))
                   for template in templates):
            raise ValueError("托管 HTTP/HTTPS 文件存在模板之外的修改，无法无损重建；已保留实际文件。")
        if self.paths.stream in files and self._nginx_layout(files[self.paths.stream][1]) != self._nginx_layout(
                parse_file(self.paths.stream, text=stream_config(candidate))):
            raise ValueError("托管 stream 文件存在模板之外的修改，无法无损重建；已保留实际文件。")
        return values

    def _openlist_actual(self):
        """只读实际账号数据目录的 listen，不用安装时的 port 缓存。

        运行中的实例还要核对 PID、程序、数据路径和实际 socket，避免把
        另一个进程的监听当作当前 OpenList；服务停止时仅观察已安装配置。
        账号字段不打印、不持久复制，也不在这里修改。
        """
        marker = self.paths.at("/opt/openlist-lite/.install.json")
        if not marker.exists() and not marker.is_symlink():
            return {}
        if marker.is_symlink() or not marker.is_file():
            raise ValueError("OpenList 安装标记必须为普通文件。")
        installed = read_json(marker, {})
        if (not isinstance(installed, dict) or installed.get("owner") != "openlist-lite" or
                installed.get("service") != "openlist-lite"):
            raise ValueError("已有 OpenList 安装标记不匹配。")
        data = installed.get("data", "/var/lib/openlist-lite")
        if (not isinstance(data, str) or not data.startswith("/") or "\x00" in data or
                "\\" in data or ".." in data.split("/") or data.rstrip("/") == ""):
            raise ValueError("实际 OpenList 数据目录不是安全的绝对 Linux 路径。")
        config = self.paths.at(data.rstrip("/") + "/config.json")
        if (config.is_symlink() or not config.is_file() or
                not config.resolve().is_relative_to(self.paths.root.resolve())):
            raise ValueError("实际 OpenList 配置路径缺失或类型异常，请先核对安装实例。")
        actual = read_json(config, {})
        listen = actual.get("listen") if isinstance(actual, dict) else None
        match = re.fullmatch(r"127\.0\.0\.1:(\d+)", listen) if isinstance(listen, str) else None
        if not match:
            raise ValueError("本方案 OpenList 实际 listen 必须为 127.0.0.1:端口。")
        number = port(match.group(1))
        process = self.run(["systemctl", "show", "openlist-lite.service", "--property=MainPID", "--value"],
                           check=False, quiet=True)
        raw_pid = process.stdout.strip()
        if process.returncode or (raw_pid and not raw_pid.isdigit()):
            raise RuntimeError("无法读取实际 OpenList systemd 实例，请先核对服务。")
        if raw_pid and int(raw_pid) > 0:
            pid = int(raw_pid)
            binary = self.paths.at("/opt/openlist-lite/openlist-lite")
            executable = self.paths.at("/proc/" + str(pid) + "/exe")
            cmdline = self.paths.at("/proc/" + str(pid) + "/cmdline")
            if not executable.is_symlink() or executable.resolve() != binary.resolve() or not cmdline.is_file():
                raise RuntimeError("正在运行的 OpenList 程序与安装标记不一致，未采用其他实例端口。")
            arguments = cmdline.read_bytes().decode("utf-8").rstrip("\0").split("\0")
            if arguments[1:] != ["serve", "--data", data]:
                raise RuntimeError("正在运行的 OpenList 数据路径与安装标记不一致。")
            listeners = self.run(["ss", "-H", "-lntp"], quiet=True).stdout
            owned = [line for line in listeners.splitlines() if re.search(r"\bpid=" + str(pid) + r"\b", line)]
            endpoints = [line.split()[3] for line in owned if len(line.split()) >= 5]
            if not endpoints or set(endpoints) != {"127.0.0.1:" + str(number)}:
                raise RuntimeError("OpenList 配置的 listen 与运行中的 socket 不一致，请先重启或核对实例。")
        return {"site_port": number}

    @staticmethod
    def _acme_assignment(path, key):
        """只读官方 acme.sh 保存的简单赋值，绝不 source/eval 账户配置。

        私有账户文件可能含 DNS API 凭据；只返回要求的一个键，遇到重复、
        动态 shell 表达式或损坏值时明确停止，不打印配置正文。
        """
        if not path.exists() and not path.is_symlink():
            return None
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise ValueError("acme.sh 账户配置不是可读取的普通文件，请先核对。")
        matches = [line for line in path.read_text("utf-8").splitlines()
                   if re.match(r"^\s*(?:export\s+)?" + re.escape(key) + r"\s*=", line)]
        if not matches:
            return None
        if len(matches) != 1 or "$" in matches[0] or "`" in matches[0]:
            raise ValueError("acme.sh 的 " + key + " 不是唯一的简单赋值，请显式指定邮箱或核对账户配置。")
        try:
            words = shlex.split(matches[0], comments=True, posix=True)
        except ValueError:
            raise ValueError("acme.sh 的 " + key + " 引号不完整，请先核对账户配置。") from None
        if words[:1] == ["export"]:
            words = words[1:]
        if len(words) != 1 or not words[0].startswith(key + "="):
            raise ValueError("acme.sh 的 " + key + " 赋值结构不兼容，请先核对账户配置。")
        value = words[0][len(key) + 1:]
        start, end = "__ACME_BASE64__START_", "__ACME_BASE64__END_"
        if value.startswith(start) and value.endswith(end):
            try:
                value = base64.b64decode(value[len(start):-len(end)], validate=True).decode("utf-8")
            except (ValueError, UnicodeError):
                raise ValueError("acme.sh 的 " + key + " 编码不兼容，请先核对账户配置。") from None
        return value

    def _acme_email_actual(self):
        """本脚本固定使用 Let's Encrypt；当前 CA 邮箱优先于全局账户邮箱。

        这是 acme.sh _getAccountEmail 的已保存默认值顺序。显式 --email
        在调用者中优先，不会为读取无关旧默认而阻止用户修复账户设置。
        """
        account = self.paths.acme_home / "account.conf"
        custom = self._acme_assignment(account, "ACCOUNT_CONF_PATH")
        if custom:
            if (not custom.startswith("/") or "\\" in custom or "\x00" in custom or
                    ".." in custom.split("/")):
                raise ValueError("acme.sh 的实际账户路径不是安全的绝对 Linux 路径。")
            account = self.paths.at(custom)
            if not account.exists() and not account.is_symlink():
                raise ValueError("acme.sh 保存的实际账户文件不存在，请显式指定邮箱或先核对账户路径。")
        ca_home = self._acme_assignment(account, "CA_HOME")
        if ca_home:
            if (not ca_home.startswith("/") or "\\" in ca_home or "\x00" in ca_home or
                    ".." in ca_home.split("/")):
                raise ValueError("acme.sh 的实际 CA 目录不是安全的绝对 Linux 路径。")
            ca_home = self.paths.at(ca_home)
        else:
            ca_home = self.paths.acme_home / "ca"
        ca = ca_home / "acme-v02.api.letsencrypt.org" / "directory" / "ca.conf"
        ca_email = self._acme_assignment(ca, "CA_EMAIL")
        account_email = self._acme_assignment(account, "ACCOUNT_EMAIL") if not ca_email else None
        if not account.exists() and not ca.exists():
            return {}
        actual = ca_email or account_email or ""
        return {"email": email(actual) if actual else ""}

    def settings(self, args, *, interactive=False, announce=True):
        # S-UI 各项从正在运行的实例读取实际配置，不借用网站的历史域名或端口。
        # 该对象只满足既有助手接口；保存 S-UI 结果时也必须保留站点原有设置。
        if args.action.startswith("sui-"):
            return Settings()
        if self.paths.state.is_symlink() or (self.paths.state.exists() and not self.paths.state.is_file()):
            raise RuntimeError("部署状态必须为普通文件，拒绝读取或覆盖其他路径。")
        stored = read_json(self.paths.state, {})
        if not isinstance(stored, dict) or (stored and stored.get("owner") != "reality-site-setup"):
            raise RuntimeError("已有状态文件不属于本工具，拒绝覆盖。")
        values = stored.get("settings", {})
        if not isinstance(values, dict):
            raise ValueError("已保存设置的结构不兼容，请先核对状态文件。")
        settings = Settings(**{k: v for k, v in values.items() if k in Settings.__dataclass_fields__})
        # 每次进入本项重新读取相关实际配置；S-UI/账单菜单不因无关站点
        # 的文件或监听问题失败，也不显示其他菜单的配置提示。
        observed = {}
        if args.action in ("acme", "nginx", "status", "ports"):
            observed.update(self._nginx_actual(settings, scope=args.action))
        if args.action == "acme" and getattr(args, "email", None) is None:
            observed.update(self._acme_email_actual())
        if args.action in ("site", "nginx", "status", "ports"):
            actual_site = self._openlist_actual()
            if (announce and actual_site and "site_port" in observed and
                    actual_site["site_port"] != observed["site_port"]):
                say("实际 OpenList 监听与 Nginx 反代端口不同；本项采用 OpenList 端口 " +
                    str(actual_site["site_port"]) + "，配置 Nginx 时会核对并修正反代目标。")
            observed.update(actual_site)
        changed = [key for key, value in observed.items() if getattr(settings, key) != value]
        for key, value in observed.items():
            setattr(settings, key, value)
        protected_domain = observed.get("domain") or values.get("domain")
        if announce and changed and args.action not in ("status", "ports"):
            labels = {"domain": "网站域名", "email": "ACME 账户邮箱", "site_port": "OpenList 端口", "reality_port": "REALITY 端口",
                      "tls_port": "内部 TLS 端口", "legacy_port": "原网站后端端口", "http_port": "HTTP 端口",
                      "https_port": "HTTPS 端口", "ipv6": "IPv6 监听", "legacy_hosts": "原网站 SNI 映射",
                      "sni_backends": "其他 SNI 映射"}
            say("已按本项实际配置更新默认值：" + "、".join(labels[key] for key in changed) + "。")
        # 显式命令行参数/本轮交互最后应用，不能被实际观察或旧缓存覆盖。
        for key in ("domain", "email", "site_port", "reality_port", "tls_port", "legacy_port"):
            value = getattr(args, key, None)
            if value is not None:
                setattr(settings, key, value)
        for value in getattr(args, "sni_backend", None) or []:
            host, target = sni_backend(value)
            settings.sni_backends[host] = target
        for host in getattr(args, "remove_sni_backend", None) or []:
            settings.sni_backends.pop(domain(host), None)
        # IPv6 is enabled when the Linux IPv6 stack has a usable interface.
        interfaces = self.paths.at("/proc/net/if_inet6")
        settings.ipv6 = observed.get("ipv6", socket.has_ipv6 and interfaces.is_file() and
                                     bool(interfaces.read_text().strip()))
        needs_domain = args.action not in ("site", "status", "ports", "sui-route", "sui-route-remove",
                "sui-youtube", "sui-youtube-remove", "sui-panel-off", "sui-panel-on",
                "sui-monthly-menu", "sui-monthly-setup", "sui-monthly-status",
                "sui-monthly-stop", "sui-monthly-acknowledge", "sui-socks")
        if needs_domain and args.action == "acme" and interactive and getattr(args, "domain", None) is None:
            # 每次菜单申请都展示保存的域名并重新确认；不能因上次失败已保存
            # bootstrap 状态，就跳过本次输入。命令行显式 --domain 继续可复用。
            settings.domain = ask("本次申请/续期使用的域名", settings.domain)
        elif needs_domain and not settings.domain:
            settings.domain = ask("网站域名，例如 files.example.com")
        if settings.domain:
            settings.domain = domain(settings.domain)
        if protected_domain and settings.domain != protected_domain:
            raise ValueError("已有站点的域名不同。为保护原证书与网站，请在另一台服务器部署或先手工迁移。")
        return settings.validate()

    def persist(self, settings, stage):
        for path in (self.paths.manager, self.paths.wrapper):
            guarded(path)
        sui_stage = stage.startswith("s-ui")
        try:
            state = self.paths.state
            unreadable_site = sui_stage and (state.is_symlink() or state.exists() and not state.is_file())
            old = None if unreadable_site else read_json(state, {})
        except (OSError, ValueError):
            if not sui_stage:
                raise
            old = None
        # 站点缓存损坏时，S-UI 已核验的变更仍可完成。保留原始缓存，
        # 仅升级自有入口，不用空站点默认值覆盖损坏数据。
        stages = old.get("stages", []) if isinstance(old, dict) else None
        if not isinstance(stages, list) or not all(isinstance(item, str) for item in stages):
            if not sui_stage:
                raise ValueError("部署状态的阶段列表不兼容。")
            old = None
        text = Path(__file__).read_text("utf-8")
        if MARKER not in text:
            text = MARKER + "\n" + text
        wrapper = "#!/bin/sh\n" + MARKER + "\nexec python3 " + shlex.quote(str(self.paths.manager)) + ' "$@"\n'
        # S-UI 的默认 Settings 不代表网站当前配置。只升级管理入口与本项阶段，
        # 原样保留站点字段（包括未知扩展），避免把已有 SNI 映射或端口重置为默认。
        files = {self.paths.manager: (text, 0o755), self.paths.wrapper: (wrapper, 0o755)}
        changes = {path: (content, mode) for path, (content, mode) in files.items()
                   if not path.is_file() or path.read_text("utf-8") != content or
                   stat.S_IMODE(path.stat().st_mode) != mode}
        if old is not None:
            state = dict(old, owner="reality-site-setup", version=VERSION,
                         stages=stages if stage in stages else stages + [stage])
            if not sui_stage:
                state["settings"] = asdict(settings)
            if state != old:
                state["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                changes[self.paths.state] = (json.dumps(state, ensure_ascii=False, indent=2) + "\n", 0o600)
        if not changes:
            return False
        # 当前实例辅助文件需要实际升级时才备份；时间戳不用于制造无变化写入。
        # 其来源仍由本轮动作捕获，保留旧 state 中管理员附加的未知元数据。
        begin_host_operation(self.paths)
        snapshot = Snapshot(self.paths, "manager-state")
        try:
            if self.paths.state in changes:
                self.paths.state.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                self.paths.state.parent.chmod(0o700)
            for path, (content, mode) in changes.items():
                snapshot.replace(path, content, mode)
        except Exception:
            snapshot.restore()
            raise
        return True

    def active(self):
        return self.run(["systemctl", "is-active", "--quiet", "nginx"],
                        check=False, quiet=True).returncode == 0

    def audit_ports(self, settings, *, scope=None):
        """自动显示在用端口，并单独核对本方案内部后端是否暴露。

        本步骤是只读快照；部署事务仍在真正写配置前重新检测冲突。
        对未知监听、SSH、FRP、EasyTier 等业务保留原状，不能仅凭端口号
        或进程名称停止服务、修改绑定地址，或建立一份不完整的防火墙白名单。
        菜单进入具体动作时，只显示该动作涉及的端口；独立端口检查继续
        显示完整快照。筛选只影响终端提示，不影响后续事务的实际占用复核。
        """
        if scope not in (None, "site", "acme", "nginx"):
            raise ValueError("端口提示范围必须为 site、acme、nginx 或完整检查。")
        result = self.run(["ss", "-H", "-lntup"], quiet=True)
        rows = parse_listening_ports(result.stdout)
        relevant = None
        if scope == "site":
            relevant = {settings.site_port}
        elif scope == "acme":
            relevant = {settings.http_port}
        elif scope == "nginx":
            relevant = {settings.http_port, settings.https_port, settings.reality_port,
                        settings.tls_port, settings.legacy_port}
            relevant.update(int(target.rsplit(":", 1)[1]) for target in settings.sni_backends.values())
        visible = [row for row in rows if relevant is None or row["port"] in relevant]
        # 网站和 HTTP-01 只使用 TCP；Nginx 复用同时展示同端口 UDP，便于核对
        # TUIC 等服务共存。这里不把 UDP 绑定误当成 TCP 冲突。
        if scope in ("site", "acme"):
            visible = [row for row in visible if row["protocol"] == "tcp"]
        labels = {"site": "OpenList", "acme": "HTTP-01 验证", "nginx": "Nginx 与端口复用"}
        say("\n" + (labels[scope] + "相关在用端口：" if scope else
                        "自动识别在用端口（TCP 监听 / UDP 已绑定）："))
        if not visible:
            say("未读取到" + ("相关" if scope else "") + "监听记录；仍需核对 NAT、容器和动态端口映射。")
        for row in visible:
            binding = "仅回环" if row["loopback"] else "非回环绑定"
            say(f"  {row['protocol'].upper():3} {row['address']}:{row['port']}  {binding}  {row['owner']}")
        internal = {settings.site_port: "OpenList", settings.tls_port: "网站 TLS",
                    settings.legacy_port: "原网站复用后端", settings.reality_port: "REALITY 后端"}
        exposed = [row for row in visible if row["protocol"] == "tcp" and
                   row["port"] in internal and not row["loopback"]]
        for row in exposed:
            say(f"  需核对：{internal[row['port']]} 端口 {row['port']} 当前不是回环绑定；" +
                "确认服务归属后将本方案后端设为 127.0.0.1 或 ::1。")
        if scope is None or any(not row["loopback"] for row in visible):
            say("非回环绑定是否可从公网到达还取决于防火墙与端口映射。")
        if scope in (None, "acme", "nginx"):
            say("请持续放行公网 TCP 80 用于 HTTP-01 自动续期；有 AAAA 时同时保留 IPv6 可达性。")
        return rows

    def reload_nginx(self):
        self.run(["nginx", "-t"], quiet=True)
        self.run(["systemctl", "reload" if self.active() else "start", "nginx"], quiet=True)

    def restore_nginx(self, snapshot, was_active):
        snapshot.restore()
        if was_active:
            self.run(["nginx", "-t"], quiet=True)
            self.run(["systemctl", "reload", "nginx"], quiet=True)
        elif self.active():
            self.run(["systemctl", "stop", "nginx"], quiet=True)

    def listener_preflight(self, settings, ports=None):
        ports = set(ports if ports is not None else (settings.http_port, settings.https_port, settings.tls_port))
        result = self.run(["ss", "-H", "-lntp"], quiet=True)
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) < 4:
                continue
            match = re.search(r":(\d+)$", fields[3])
            if not match:
                continue
            number = int(match.group(1))
            if number in ports:
                if '"nginx"' not in line:
                    raise RuntimeError(f"TCP {number} 已由其他服务监听。请安排另一个 IP/端口或先迁移服务；脚本没有停止它。")
                if not self.active():
                    raise RuntimeError("检测到手工启动的 Nginx；请先纳入 systemd 管理后再运行。")

    def packages(self, names):
        policy = self.paths.at("/usr/sbin/policy-rc.d")
        created_policy = not policy.exists() and not policy.is_symlink()
        if created_policy:
            write(policy, "#!/bin/sh\n# Temporary installer policy\nexit 101\n", 0o755)
        try:
            self.run(["apt-get", "update"], quiet=True, timeout=300)
            self.run(["apt-get", "install", "-y", "--no-install-recommends", *names],
                     quiet=True, timeout=600)
        finally:
            if created_policy:
                policy.unlink(missing_ok=True)

    def ensure_nginx(self, settings, *, full=False):
        self.listener_preflight(settings, None if full else (settings.http_port,))
        if not shutil.which("nginx"):
            say("正在安装 Nginx 与 stream 模块……")
            begin_host_operation(self.paths)
            self.packages(["nginx", "libnginx-mod-stream", "openssl", "curl", "ca-certificates"])
        else:
            version = self.run(["nginx", "-V"], quiet=True)
            build = version.stdout + version.stderr
            if "--with-stream" not in build:
                raise RuntimeError("当前自编译 Nginx 没有 stream 功能；请先安装支持 stream 的版本。")
            if "--with-stream=dynamic" in build and not self.paths.at("/usr/lib/nginx/modules/ngx_stream_module.so").exists():
                begin_host_operation(self.paths)
                self.packages(["libnginx-mod-stream"])
        version = self.run(["nginx", "-v"], quiet=True)
        match = re.search(r"nginx/(\d+)\.(\d+)\.(\d+)", version.stdout + version.stderr)
        if not match:
            raise RuntimeError("无法识别 Nginx 版本。")
        self.nginx_version = tuple(int(value) for value in match.groups())
        if self.nginx_version < (1, 19, 4):
            raise RuntimeError("需要 Nginx 1.19.4 或更新版本以使用 ssl_reject_handshake。推荐 Debian 12/13 或 Ubuntu 24.04。")
        self.run(["nginx", "-t"], quiet=True)

    def graph(self):
        graph = ConfigGraph(self.paths.main)
        if len(graph.http) != 1 or len(graph.stream) > 1:
            raise RuntimeError("需要唯一的 Nginx http 块，最多一个 stream 块。")
        return graph

    def include_changes(self, graph, with_stream, *, raw=False):
        # Offset edits are collected together because http and stream may share a file.
        edits = {}
        for node, marker, target in [(graph.http[0], INCLUDE_HTTP, self.paths.http)]:
            source = node.path.read_text("utf-8")
            line = "include " + nginx_quote(target) + ";"
            if marker not in source:
                edits.setdefault(node.path, []).append((node.close, node.close,
                    "\n    " + marker + "\n    " + line + "\n"))
            elif line not in source:
                raise RuntimeError("HTTP include 管理路径不一致。")
        if with_stream:
            if graph.stream:
                node = graph.stream[0]
                source = node.path.read_text("utf-8")
                line = "include " + nginx_quote(self.paths.stream) + ";"
                if INCLUDE_STREAM not in source:
                    edits.setdefault(node.path, []).append((node.close, node.close,
                        "\n    " + INCLUDE_STREAM + "\n    " + line + "\n"))
                elif line not in source:
                    raise RuntimeError("stream include 管理路径不一致。")
            else:
                path = self.paths.main.resolve()
                source = path.read_text("utf-8")
                edits.setdefault(path, []).append((len(source), len(source),
                    "\nstream {\n    " + INCLUDE_STREAM + "\n    include " +
                    nginx_quote(self.paths.stream) + ";\n}\n"))
        if with_stream and not any("ngx_stream_module" in " ".join(node.words) for node in graph.loads):
            build = self.run(["nginx", "-V"], quiet=True)
            if "--with-stream=dynamic" in build.stdout + build.stderr:
                module = self.paths.at("/usr/lib/nginx/modules/ngx_stream_module.so")
                if not module.is_file():
                    raise RuntimeError("没有找到 Nginx stream 动态模块。")
                path = self.paths.main.resolve()
                edits.setdefault(path, []).append((0, 0, MARKER + "\nload_module " + nginx_quote(module) + ";\n"))
        return edits if raw else apply_edits(edits)

    def check_domain_conflicts(self, graph, settings):
        for server, children in graph.http_servers:
            if server.path.resolve() in {self.paths.http.resolve()}:
                continue
            if any(settings.domain in [value.lower().rstrip(".") for value in node.words[1:]]
                   for node in children if node.words[0] == "server_name"):
                raise RuntimeError("网站域名已存在于另一份 Nginx 配置，拒绝创建冲突虚拟主机：" + settings.domain)

    def check_internal_conflicts(self, graph, settings):
        managed = {self.paths.http.resolve(), self.paths.stream.resolve()}
        for server, children in graph.http_servers + graph.stream_servers:
            if server.path.resolve() in managed:
                continue
            if any(listen_port(node) == settings.tls_port for node in children):
                raise RuntimeError("内部 TLS 端口已用于其他 Nginx 业务；请使用 --tls-port 选择空闲端口。")

    def bootstrap(self, settings):
        self.ensure_nginx(settings)
        for path in (self.paths.http, self.paths.stream):
            guarded(path)
        graph = self.graph()
        self.check_domain_conflicts(graph, settings)
        managed = {self.paths.http.resolve(), self.paths.stream.resolve()}
        other_http = [node for server, children in graph.http_servers if server.path.resolve() not in managed
                      for node in children if listen_port(node) == settings.http_port]
        challenge = self.paths.webroot / ".well-known/acme-challenge"
        config = http_config(settings, self.paths, default=not other_http)
        if self.paths.http.is_file():
            previous = self.paths.http.read_text("utf-8")
            if "# BEGIN REALITY SITE HTTPS" in previous:
                config += "\n# BEGIN REALITY SITE HTTPS" + previous.split("# BEGIN REALITY SITE HTTPS", 1)[1]
        was_active = self.active()
        edits = {path: text for path, text in self.include_changes(graph, False).items()
                 if path.read_text("utf-8") != text}
        needs_http = not self.paths.http.is_file() or self.paths.http.read_text("utf-8") != config
        needs_directories = any(not path.is_dir() or stat.S_IMODE(path.stat().st_mode) != 0o755
                                for path in (self.paths.webroot, challenge))
        enabled = self.run(["systemctl", "is-enabled", "--quiet", "nginx"], quiet=True, check=False).returncode == 0
        snapshot = None
        if needs_http or edits or not was_active or not enabled or needs_directories:
            begin_host_operation(self.paths)
            snapshot = Snapshot(self.paths, "acme-http")
            for path in (self.paths.state, self.paths.manager, self.paths.wrapper):
                snapshot.capture(path)
        try:
            if needs_directories:
                for path in (self.paths.webroot, challenge):
                    path.mkdir(parents=True, exist_ok=True)
                    path.chmod(0o755)
            if needs_http:
                snapshot.replace(self.paths.http, config)
            for path, text in edits.items():
                snapshot.replace(path, text, path.stat().st_mode & 0o777)
            if needs_http or edits or not was_active:
                self.reload_nginx()
            probe = challenge / ("reality-site-check-" + os.urandom(6).hex())
            content = os.urandom(20).hex()
            write(probe, content, 0o644)
            try:
                ready = False
                # A graceful reload returns before new workers serve requests.
                # Existing HTTP workers may briefly answer with the old vhost.
                for attempt in range(30):
                    conn = http.client.HTTPConnection("127.0.0.1", settings.http_port, timeout=2)
                    try:
                        conn.request("GET", "/.well-known/acme-challenge/" + probe.name,
                                     headers={"Host": settings.domain})
                        response = conn.getresponse()
                        ready = response.status == 200 and response.read().decode() == content
                    except (OSError, http.client.HTTPException):
                        ready = False
                    finally:
                        conn.close()
                    if ready:
                        break
                    time.sleep(0.2)
                if not ready:
                    raise RuntimeError("本机 HTTP-01 验证路径未正确响应。")
            finally:
                probe.unlink(missing_ok=True)
            self.persist(settings, "acme-http")
            if not enabled:
                self.run(["systemctl", "enable", "nginx"], quiet=True)
        except Exception:
            if snapshot is not None:
                self.restore_nginx(snapshot, was_active)
            raise
        say("HTTP-01 本机验证路径已就绪" + ("；备份：" + str(snapshot.folder) if snapshot else "；现有配置已核验，无需重写。"))

    def install_site(self, settings):
        marker = self.paths.at("/opt/openlist-lite/.install.json")
        if marker.exists() or marker.is_symlink():
            # 安装标记的 port 是安装时快照；管理员修改实际 config.listen
            # 后必须采用新值，不能在 settings 已识别新端口后又误报旧端口。
            actual_port = self._openlist_actual()["site_port"]
            if actual_port != settings.site_port:
                raise RuntimeError("已有 OpenList Lite 实际端口为 " + str(actual_port) +
                                   "，请使用 --site-port 指定它，脚本不替换原账号配置。")
            # 已安装且正在运行时只核对实际监听，不把无变化重复记为备份。
            # 真正由停止态启动时，先捕获这一动作的有限服务状态。
            active = self.run(["systemctl", "is-active", "openlist-lite"],
                              quiet=True, check=False).returncode == 0
            if not active:
                begin_host_operation(self.paths)
                self.run(["systemctl", "start", "openlist-lite"], quiet=True)
            say("已使用现有 OpenList Lite 安装。")
        else:
            with tempfile.TemporaryDirectory(prefix="reality-site-openlist-") as folder:
                installer = Path(folder) / "v4.sh"
                fetch(OPENLIST_INSTALLER, installer)
                begin_host_operation(self.paths)
                self.run(["bash", installer, "install", "--port", settings.site_port], timeout=600)
        self.check_site(settings)
        self.persist(settings, "openlist")

    def check_site(self, settings):
        try:
            conn = http.client.HTTPConnection("127.0.0.1", settings.site_port, timeout=5)
            conn.request("GET", "/api/public/init/status")
            response = conn.getresponse()
            obj = json.loads(response.read())
            conn.close()
            if response.status != 200 or obj.get("data", {}).get("initialized") is not True:
                raise RuntimeError("初始化响应不正确。")
        except Exception as error:
            raise RuntimeError("OpenList Lite 本机健康检查失败，请先安装或启动站点。") from error

    def acme_cron_installed(self):
        """只读核验当前 home 的官方续期行，不执行 crontab 中的内容。

        官方安装器会按 acme.sh 关键字判断已有任务；其他 home 或无法
        证明身份的自定义命令不能被当作本实例已配置，也不能被我们覆盖。
        """
        current = self.run(["crontab", "-l"], check=False, quiet=True)
        if current.returncode:
            if "no crontab" in (current.stderr + current.stdout).lower():
                return False
            raise RuntimeError("无法只读核验 root 的续期任务，尚未修改 crontab。")
        matches, ambiguous = 0, False
        for line in current.stdout.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            fields = stripped.split(None, 1 if stripped.startswith("@") else 5)
            if len(fields) != (2 if stripped.startswith("@") else 6):
                continue
            try:
                words = shlex.split(fields[-1])
            except ValueError:
                words = []
            if "acme.sh" not in fields[-1] or "--cron" not in fields[-1]:
                continue
            executable = words[1:] if words[:1] == ["sh"] else words
            home_positions = [index for index, word in enumerate(words) if word == "--home"]
            if (executable[:2] == [str(self.paths.acme), "--cron"] and len(home_positions) == 1 and
                    home_positions[0] + 1 < len(words) and
                    words[home_positions[0] + 1] == str(self.paths.acme_home)):
                matches += 1
            else:
                ambiguous = True
        if matches > 1 or (not matches and ambiguous):
            raise RuntimeError("已有 ACME 续期行与本实例不一致或重复，请先核对 root crontab；未覆盖管理员任务。")
        return matches == 1

    def install_acme(self, settings):
        guarded(self.paths.reload)
        hook = ("#!/bin/sh\n" + MARKER + "\nset -eu\n/usr/sbin/nginx -t\n"
                "if /usr/bin/systemctl is-active --quiet nginx; then\n"
                "    /usr/bin/systemctl reload nginx\nfi\n")
        if not shutil.which("crontab"):
            begin_host_operation(self.paths)
            self.packages(["cron"])
        cron_active = self.run(["systemctl", "is-active", "--quiet", "cron"],
                               quiet=True, check=False).returncode == 0
        cron_enabled = self.run(["systemctl", "is-enabled", "--quiet", "cron"],
                                quiet=True, check=False).returncode == 0
        if not cron_active or not cron_enabled:
            begin_host_operation(self.paths)
            self.run(["systemctl", "enable", "--now", "cron"], quiet=True)
        home_options = ["--home", self.paths.acme_home]
        if not self.paths.acme.is_file():
            say("正在安装官方 acme.sh……")
            with tempfile.TemporaryDirectory(prefix="reality-site-acme-") as folder:
                archive = Path(folder) / "acme.tar.gz"
                fetch(ACME_SOURCE, archive)
                with tarfile.open(archive, "r:gz") as package:
                    for member in package.getmembers():
                        target = (Path(folder) / member.name).resolve()
                        if not target.is_relative_to(Path(folder).resolve()) or not (member.isfile() or member.isdir()):
                            raise RuntimeError("acme.sh 源码包包含不安全的路径或文件类型。")
                    package.extractall(folder)
                scripts = list(Path(folder).glob("acme.sh-*/acme.sh"))
                if len(scripts) != 1:
                    raise RuntimeError("acme.sh 源码包结构不匹配。")
                begin_host_operation(self.paths)
                self.run(["sh", scripts[0], "--install", *home_options, "--no-profile",
                          "--accountemail", settings.email], quiet=True, cwd=scripts[0].parent)
        if not self.acme_cron_installed():
            begin_host_operation(self.paths)
            self.run(["sh", self.paths.acme, "--install-cronjob", *home_options], quiet=True)
            if not self.acme_cron_installed():
                raise RuntimeError("官方 acme.sh 续期任务未通过只读核验，请核对 root crontab。")
        if (not self.paths.reload.is_file() or self.paths.reload.read_text("utf-8") != hook or
                stat.S_IMODE(self.paths.reload.stat().st_mode) != 0o755):
            begin_host_operation(self.paths)
            write(self.paths.reload, hook, 0o755)

    def certificate(self, settings):
        if settings.http_port != 80:
            raise ValueError("公开 HTTP-01 验证必须使用 TCP 80。")
        settings.email = email(settings.email or ask("ACME 账户邮箱"))
        resolved = certificate_addresses(settings.domain, public_resolver=public_certificate_addresses)
        say("HTTP-01 检查使用的域名地址：" + ", ".join(resolved))
        say("请确保这些地址的公网 TCP 80 持续可达，申请成功后也不要关闭；错误的 AAAA 或 CDN 代理可能导致验证失败。")
        self.bootstrap(settings)
        self.install_acme(settings)
        # 不硬编码 --keylength，交由官方 acme.sh 使用自身默认值。新版默认
        # 使用 ECC，已不再接受普通 ec-256 申请；安装仍用 --ecc 和固定路径。
        # 日后续期由 acme.sh 管理，不添加 --force 去绕过官方检查。
        # issue 可能更新 ACME 账户与签发状态，必须先捕获原安装证书；
        # 即使 HTTP 和 cron 已一致，也不能等 install-cert 写入后才备份。
        begin_host_operation(self.paths)
        issued = self.run(["sh", self.paths.acme, "--issue", "--server", "letsencrypt",
                           "-d", settings.domain, "--webroot", self.paths.webroot,
                           "--home", self.paths.acme_home,
                           "--accountemail", settings.email], check=False, quiet=True, timeout=600)
        if issued.returncode not in (0, 2):
            raise RuntimeError("ACME 申请失败。HTTP 验证配置已保留，可修正 DNS/80 端口后重试。\n" +
                               issued.stdout.strip() + "\n" + issued.stderr.strip())
        self.paths.cert_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.paths.cert_dir.chmod(0o700)
        snapshot = Snapshot(self.paths, "certificate")
        for path in (self.paths.cert, self.paths.key):
            snapshot.capture(path)
        try:
            self.run(["sh", self.paths.acme, "--install-cert", "-d", settings.domain, "--ecc",
                      "--key-file", self.paths.key, "--fullchain-file", self.paths.cert,
                      "--reloadcmd", str(self.paths.reload), "--home", self.paths.acme_home],
                     quiet=True, timeout=180)
            self.paths.key.chmod(0o600)
            self.validate_certificate(settings)
        except Exception:
            snapshot.restore()
            if self.active():
                self.reload_nginx()
            raise
        self.persist(settings, "certificate")
        say("证书已安装：" + str(self.paths.cert))
        say("私钥路径：" + str(self.paths.key))
        say("续期由 acme.sh 自己的 cron 处理，续期后自动重载 Nginx。")
        say("自动续期继续使用 HTTP-01：保留 Nginx 的 TCP 80 和验证路径，以及所有 A/AAAA 地址的公网可达性。")

    def validate_certificate(self, settings):
        if not self.paths.cert.is_file() or not self.paths.key.is_file():
            raise RuntimeError("没有找到安装后的证书与私钥，请先执行证书步骤。")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.paths.cert, self.paths.key)
        self.run(["openssl", "x509", "-in", self.paths.cert, "-noout", "-checkend", "0"], quiet=True)
        self.run(["openssl", "verify", "-partial_chain", "-trusted", self.paths.cert,
                  "-verify_hostname", settings.domain, self.paths.cert], quiet=True)

    def configure_nginx(self, settings):
        self.check_site(settings)
        self.validate_certificate(settings)
        self.ensure_nginx(settings, full=True)
        graph = self.graph()
        self.check_domain_conflicts(graph, settings)
        self.check_internal_conflicts(graph, settings)
        for path in (self.paths.http, self.paths.stream):
            guarded(path)
        managed = {self.paths.http.resolve(), self.paths.stream.resolve()}
        edits, names, count = migrate_https(graph, settings, managed, raw=True)
        if count:
            self.listener_preflight(settings, (settings.legacy_port,))
            previous = read_json(self.paths.state, {}).get("settings", {})
            if not previous.get("legacy_hosts"):
                legacy_listeners = [node for server, children in graph.http_servers
                                    if server.path.resolve() not in managed for node in children
                                    if listen_port(node) == settings.legacy_port]
                if legacy_listeners:
                    raise RuntimeError("复用后端端口已用于另一个 Nginx 业务，请使用 --legacy-port 选择空闲端口。")
        settings.legacy_hosts = sorted(set(settings.legacy_hosts + names))
        if settings.domain in settings.legacy_hosts:
            raise RuntimeError("站点域名与原有复用域名冲突。")
        # Combine source spans before writing, including inline virtual hosts.
        for path, additions in self.include_changes(graph, True, raw=True).items():
            edits.setdefault(path, []).extend(additions)
        changes = {path: content for path, content in apply_edits(edits).items()
                   if path.read_text("utf-8") != content}
        other_http = [node for server, children in graph.http_servers if server.path.resolve() not in managed
                      for node in children if listen_port(node) == settings.http_port]
        was_active = self.active()
        enabled = self.run(["systemctl", "is-enabled", "--quiet", "nginx"], quiet=True, check=False).returncode == 0
        http_text = http_config(settings, self.paths, default=not other_http) + tls_config(settings, self.paths, self.nginx_version)
        stream_text = stream_config(settings)
        patch = {"listen": "127.0.0.1", "listen_port": settings.reality_port,
                 "tls": {"enabled": True, "server_name": settings.domain,
                         "reality": {"enabled": True, "handshake": {
                             "server": "127.0.0.1", "server_port": settings.tls_port}}}}
        needs_http = not self.paths.http.is_file() or self.paths.http.read_text("utf-8") != http_text
        needs_stream = not self.paths.stream.is_file() or self.paths.stream.read_text("utf-8") != stream_text
        needs_patch = read_json(self.paths.patch) != patch
        if not needs_http and not needs_stream and not needs_patch and not changes and was_active and enabled:
            self.persist(settings, "nginx")
            say("Nginx 实际配置、复用映射与服务状态已符合目标，无需写入配置或重载。")
            return False
        snapshot = Snapshot(self.paths, "nginx")
        for path in (self.paths.state, self.paths.manager, self.paths.wrapper, self.paths.patch):
            snapshot.capture(path)
        try:
            if needs_http:
                snapshot.replace(self.paths.http, http_text)
            if needs_stream:
                snapshot.replace(self.paths.stream, stream_text)
            for path, content in changes.items():
                snapshot.replace(path, content, path.stat().st_mode & 0o777)
            if needs_http or needs_stream or changes or not was_active:
                self.reload_nginx()
            self.persist(settings, "nginx")
            if needs_patch:
                save_json(self.paths.patch, patch)
            if not enabled:
                self.run(["systemctl", "enable", "nginx"], quiet=True)
        except Exception:
            self.restore_nginx(snapshot, was_active)
            say("配置失败，已恢复本次写入前的 Nginx 文件；备份：" + str(snapshot.folder))
            raise
        if count:
            say(f"已将 {count} 个原有 HTTPS 虚拟主机迁至 127.0.0.1:{settings.legacy_port}，保留 SNI 入口。")
        say("网站：https://" + settings.domain + "/")
        say(f"REALITY：入站 127.0.0.1:{settings.reality_port}；握手目标 127.0.0.1:{settings.tls_port}。")
        say("REALITY 未启动时会直接提供网站；启动后自动转入 REALITY。")
        say("s-ui TLS 模板及面板可使用：" + str(self.paths.cert) + " 和 " + str(self.paths.key))
        say("Nginx 配置备份：" + str(snapshot.folder))

    def status(self):
        state = read_json(self.paths.state, {})
        actual = self.settings(types.SimpleNamespace(action="status"), announce=False)
        say("当前本机配置（实际托管文件优先）：")
        say(json.dumps(asdict(actual), ensure_ascii=False, indent=2))
        say("保存的部署记录：")
        say(json.dumps(state, ensure_ascii=False, indent=2))
        self.run(["systemctl", "is-active", "nginx", "openlist-lite", "cron"], check=False)
        self.run(["ss", "-lntup"], check=False)
        if self.paths.cert.is_file():
            self.run(["openssl", "x509", "-in", self.paths.cert, "-noout", "-subject", "-issuer", "-dates"], check=False)


SUI_TLS_KEYS = ("webCertFile", "webKeyFile", "subCertFile", "subKeyFile")


def sui_unit(value):
    """只接受单个 systemd 服务名，避免把选项或 shell 文本误当服务名。"""
    if not re.fullmatch(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]*", value or ""):
        raise ValueError("S-UI 服务名格式错误，请填写例如 s-ui.service。")
    return value if value.endswith(".service") else value + ".service"


def sui_path(value):
    """与官方 GetWebPath/GetSubPath 一样补齐两端斜杠，保留路径本身。"""
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        raise ValueError("S-UI 路径格式错误。")
    value = value or "/"
    return ("" if value.startswith("/") else "/") + value + ("" if value.endswith("/") else "/")


@dataclass(frozen=True)
class SuiEndpoint:
    scheme: str
    host: str
    port: int
    path: str
    connect: str = "127.0.0.1"

    @property
    def authority(self):
        host = "[" + self.host + "]" if ":" in self.host else self.host
        return host + ":" + str(self.port)

    @property
    def url(self):
        return self.scheme + "://" + self.authority + self.path


def sui_url(value, connect="127.0.0.1"):
    """URL 只决定 Host/SNI、端口和路径；传输始终连接核验过的本机 IP。"""
    parsed = urllib.parse.urlsplit(value)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or
            parsed.username is not None or parsed.password is not None or
            parsed.query or parsed.fragment or any(ord(c) < 33 for c in value)):
        raise ValueError("请填写 S-UI 原有完整面板地址，如 http://127.0.0.1:2095/8888/。")
    host = parsed.hostname
    try:
        ipaddress.ip_address(host)
    except ValueError:
        host = domain(host)
    number = port(parsed.port or (443 if parsed.scheme == "https" else 80))
    return SuiEndpoint(parsed.scheme, host, number, sui_path(parsed.path),
                       str(ipaddress.ip_address(connect)))


def read_sui_token_file(path):
    """有界读取既有私有令牌，不跟随软链接，也不创建、复制或替换凭据。

    打开前与打开后分别核对文件身份，O_NONBLOCK 避免误把 FIFO 当文件时
    阻塞终端。生产 Linux 使用 O_NOFOLLOW；Windows 仅用于隔离回归测试。
    所有错误只说明文件安全条件，不包含令牌内容或解码失败的原始字节。
    """
    path = Path(path).absolute()
    try:
        for parent in path.parents:
            if parent.is_symlink():
                raise ValueError("S-UI 令牌文件路径不能经过符号链接。")
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or
                stat.S_IMODE(before.st_mode) & 0o077 or before.st_nlink != 1):
            raise ValueError("S-UI 令牌需为 root 所有、0600 或更严格的单链接普通文件。")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        descriptor = os.open(path, flags)
        try:
            metadata = os.fstat(descriptor)
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or
                    stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1 or
                    (metadata.st_dev, metadata.st_ino) != (before.st_dev, before.st_ino)):
                raise ValueError("S-UI 令牌文件身份、权限或类型在读取时异常。")
            with os.fdopen(descriptor, "rb", closefd=False) as source:
                raw = source.read(8193)
            if len(raw) > 8192:
                raise ValueError("S-UI 令牌文件超出允许长度。")
            token = raw.decode("ascii").strip()
        finally:
            os.close(descriptor)
    except (OSError, UnicodeError):
        raise ValueError("不能安全读取 S-UI 私有令牌文件。") from None
    if not token or len(token) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValueError("S-UI API 令牌为空或含有不允许的字符。")
    return token


def sui_token(args, default_file=None):
    """显式文件、环境、本实例已保存文件、隐藏输入依次选择，不额外落盘。"""
    token_file = getattr(args, "sui_token_file", None)
    new_token = getattr(args, "sui_new_token", False)
    if new_token and token_file:
        raise ValueError("--sui-new-token 与 --sui-token-file 不能同时使用。")
    if token_file:
        return read_sui_token_file(token_file)
    token = "" if new_token else os.environ.get("SUI_API_TOKEN", "").strip()
    if not new_token and not token and default_file is not None:
        path = Path(default_file)
        if path.exists() or path.is_symlink():
            token = read_sui_token_file(path)
            say("复用本实例已保存的 S-UI API 令牌。")
    if not token:
        try:
            with warnings.catch_warnings():
                # 无 /dev/tty 时禁止 getpass 降级成可能回显的普通输入。
                warnings.simplefilter("error", getpass.GetPassWarning)
                token = getpass.getpass("请输入 S-UI 完整 API 令牌（输入不显示）：").strip()
        except (EOFError, OSError, getpass.GetPassWarning) as error:
            raise ValueError("非交互运行请设置 SUI_API_TOKEN 或 --sui-token-file。") from error
    if not token or len(token) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValueError("S-UI API 令牌为空或含有不允许的字符。")
    return token


class SuiAPI:
    """官方 apiv2 的最小客户端；不跟随重定向，不使用代理环境变量。"""
    def __init__(self, endpoint, token, *, ca_file=None, insecure=False):
        self.endpoint = endpoint
        self.token = token
        self.ca_file = ca_file
        self.insecure = insecure

    def request(self, name, form=None):
        endpoint = self.endpoint
        connection = http.client.HTTPConnection(endpoint.connect, endpoint.port, timeout=5)
        try:
            connection.connect()
            if endpoint.scheme == "https":
                # insecure 仅由用户明确选择，用于替换本机旧自签名/过期证书；
                # 新证书上线及续期验收始终使用严格校验。
                context = (ssl._create_unverified_context() if self.insecure else
                           ssl.create_default_context(cafile=self.ca_file))
                connection.sock = context.wrap_socket(connection.sock, server_hostname=endpoint.host)
            headers = {"Host": endpoint.authority, "Token": self.token}
            body = None
            if form is not None:
                body = urllib.parse.urlencode(form).encode("utf-8")
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            connection.request("POST" if form is not None else "GET",
                               endpoint.path + "apiv2/" + name, body, headers)
            response = connection.getresponse()
            raw = response.read(8 * 1024 * 1024 + 1)
            if response.status != 200 or len(raw) > 8 * 1024 * 1024:
                raise RuntimeError("S-UI API 的状态码或响应长度异常；请核对令牌、Host 和完整路径。")
            obj = json.loads(raw)
            # 官方失败响应也可能是 HTTP 200，不能只看 curl/HTTP 的退出状态。
            if not isinstance(obj, dict) or obj.get("success") is not True:
                raise RuntimeError("S-UI API 未确认操作成功；未输出响应正文或令牌。")
            return obj.get("obj")
        finally:
            connection.close()

    def settings(self):
        obj = self.request("settings")
        required = (*SUI_TLS_KEYS, "webPort", "webPath", "webListen", "webDomain",
                    "subPort", "subPath", "subListen", "subDomain")
        if (not isinstance(obj, dict) or not all(key in obj for key in required) or
                not all(isinstance(key, str) and isinstance(value, str) for key, value in obj.items())):
            raise RuntimeError("S-UI settings 响应结构不兼容，已停止配置。")
        return obj

    def save_tls(self, values):
        if set(values) != set(SUI_TLS_KEYS) or not all(isinstance(v, str) for v in values.values()):
            raise ValueError("S-UI 证书更新只能包含四个证书/密钥键。")
        # 官方 Save 在事务内处理部分 settings；绝不回传整张设置表。
        self.request("save", {"object": "settings", "action": "set",
                             "data": json.dumps(values, ensure_ascii=False)})

    def restart(self):
        # 官方 restartApp 延迟约 3 秒发送 SIGHUP；restartSb 不会重建 Web/Sub。
        self.request("restartApp", {})

    def save_panel_listen(self, value):
        """公网面板开关只提交 webListen，不带订阅或核心设置。"""
        if not isinstance(value, str):
            raise ValueError("S-UI 原监听必须是字符串。")
        if value:
            ipaddress.ip_address(value)
        self.request("save", {"object": "settings", "action": "set",
                             "data": json.dumps({"webListen": value})})


@dataclass(frozen=True)
class SuiService:
    unit: str
    binary: Path
    db_folder: Path
    database: Path
    pid: int
    user: str = "root"


class SuiBinder:
    """只对已运行的 S-UI 绑定现有证书；不安装面板，不修改数据库结构。"""
    def __init__(self, deployment, *, api_factory=SuiAPI, sleeper=time.sleep):
        self.deployment = deployment
        self.paths = deployment.paths
        self.run = deployment.run
        self.api_factory = api_factory
        self.sleep = sleeper

    def service_record(self, unit, *, automatic=False):
        unit = sui_unit(unit)
        result = self.run(["systemctl", "show", unit, "--property=LoadState",
                           "--property=ActiveState", "--property=MainPID", "--property=User",
                           "--property=RootDirectory", "--property=RootImage"], check=False, quiet=True)
        values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if values.get("LoadState") != "loaded" or values.get("ActiveState") != "active":
            raise RuntimeError("S-UI 服务未安装或未运行：" + unit)
        if values.get("RootDirectory") or values.get("RootImage"):
            raise RuntimeError("S-UI 使用隔离根目录，需先使证书路径在服务内可读；脚本未修改其隔离配置。")
        pid = int(values.get("MainPID", "0"))
        if pid <= 0:
            raise RuntimeError("S-UI 服务没有可核验的主进程。")
        proc = self.paths.at("/proc/" + str(pid))
        binary = (proc / "exe").resolve(strict=True)
        if not binary.is_file() or (automatic and binary.name != "sui"):
            raise RuntimeError("服务主进程不是可识别的 S-UI 二进制。")
        version = self.run([binary, "-v"], check=False, quiet=True, timeout=10)
        match = re.search(r"S-UI\s+Panel\s+v?(\d+\.\d+\.\d+)", version.stdout)
        if not match or tuple(map(int, match[1].split("."))) < (1, 6, 10):
            raise RuntimeError("此动作要求已安装的官方 S-UI v1.6.10 或更新兼容版本。")
        # 从真实进程读取 DB 环境与 argv[0]，不能把 /usr/local/s-ui 当成必然路径。
        env = {}
        for item in (proc / "environ").read_bytes().split(b"\0"):
            if b"=" in item:
                key, value = item.split(b"=", 1)
                env[os.fsdecode(key)] = os.fsdecode(value)
        cwd = (proc / "cwd").resolve(strict=True)
        invoked = Path(os.fsdecode((proc / "cmdline").read_bytes().split(b"\0")[0]))
        if not invoked.is_absolute():
            invoked = cwd / invoked
        folder = Path(env.get("SUI_DB_FOLDER") or str(invoked.parent / "db"))
        if not folder.is_absolute():
            folder = cwd / folder
        folder = folder.resolve()
        database = folder / "s-ui.db"
        if database.is_symlink() or not database.is_file():
            raise RuntimeError("未找到该 S-UI 进程实际使用的原生数据库；未创建或修改数据库。")
        with database.open("rb") as source:
            header = source.read(16)
        if header != b"SQLite format 3\0":
            raise RuntimeError("未找到该 S-UI 进程实际使用的原生数据库；未创建或修改数据库。")
        return SuiService(unit, binary, folder, database, pid, values.get("User") or "root")

    def discover_service(self, requested=None, *, optional=False):
        if requested:
            return self.service_record(requested)
        result = self.run(["systemctl", "list-units", "--type=service", "--state=running",
                           "--no-legend", "--plain"], quiet=True)
        units = {line.split()[0] for line in result.stdout.splitlines() if line.split()}
        services = []
        for unit in sorted(units):
            try:
                services.append(self.service_record(unit, automatic=True))
            except (RuntimeError, OSError, ValueError):
                continue
        if optional and not services:
            return None
        if len(services) > 1 and sys.stdin.isatty():
            say("当前已运行的兼容 S-UI 实例：")
            for index, service in enumerate(services, 1):
                say(f"  {index}: {service.unit}")
            # 仅在真正读到多个实例时补充交互；后台任务不猜测第一项。
            chosen = ask("选择一个 S-UI 实例序号或服务名（0 取消）").strip()
            if chosen == "0":
                raise OperationInterrupted()
            if chosen.isdigit() and 1 <= int(chosen) <= len(services):
                return services[int(chosen) - 1]
            matches = [service for service in services if service.unit == chosen]
            if len(matches) == 1:
                return matches[0]
            raise ValueError("请明确选择本轮列出的一个 S-UI 实例序号或服务名。")
        if len(services) != 1:
            raise RuntimeError("未找到唯一的兼容 S-UI 服务；请用 --sui-service 指定已运行的服务名。")
        return services[0]

    def native_panel_settings(self, service):
        """只读当前进程的数据库白名单，不调用会初始化/迁移 DB 的 setting CLI。

        mode=ro 与 query_only 同时使用；不设置 immutable，避免忽略运行中的
        WAL 新配置。缺字段不冒充读取到了默认端口/路径，后续只询问缺项。
        原生 key 没有唯一约束，重复键或异常类型不能静默选其中一条。
        """
        keys = ("webListen", "webDomain", "webPort", "webPath", "webCertFile", "webKeyFile", "webURI")
        try:
            if service.database.is_symlink() or not service.database.is_file():
                return {}
            with closing(sqlite3.connect(service.database.resolve().as_uri() + "?mode=ro",
                                         uri=True, timeout=2)) as source:
                source.execute("PRAGMA query_only=ON")
                rows = source.execute("SELECT key, CASE WHEN length(value) <= 4096 THEN value ELSE NULL END "
                                      "FROM settings WHERE key IN (" +
                                      ",".join("?" for _ in keys) + ") LIMIT 15", keys).fetchall()
            values = {}
            for key, value in rows:
                if (key not in keys or key in values or not isinstance(value, str) or
                        len(value) > 4096):
                    return {}
                values[key] = value
            return values
        except (OSError, sqlite3.Error, ValueError):
            # 不输出数据库正文或 SQL 错误中的值；手工 URL 仍可覆盖未知格式。
            return {}

    @staticmethod
    def _private_record(path):
        """仅借用本脚本的私有回执；读取失败不接管、不修复、不另建缓存。"""
        try:
            SuiMonthlyManager.private(path)
            if Path(path).stat().st_size > 1024 * 1024:
                return None
            value = read_json(path)
            return value if isinstance(value, dict) else None
        except (OSError, ValueError, RuntimeError):
            return None

    @staticmethod
    def _record_matches(record, service):
        return (isinstance(record, dict) and record.get("owner") == "reality-site-setup" and
                record.get("service") == service.unit and record.get("binary") == str(service.binary) and
                record.get("db_folder") == str(service.db_folder))

    def _monthly_access_record(self, service):
        """令牌和旧 Host 都必须由月度配置与安装回执共同证明属于当前实例。"""
        config = self._private_record(self.paths.sui_monthly_config)
        receipt = self._private_record(self.paths.sui_monthly_receipt)
        if (not config or config.get("owner") != "reality-site-setup" or config.get("schema") != 1 or
                config.get("service") != service.unit or not self._record_matches(receipt, service) or
                receipt.get("endpoint") != config.get("endpoint")):
            return None
        try:
            return monthly_module().validate_config(config)
        except (KeyError, TypeError, ValueError, RuntimeError):
            return None

    @staticmethod
    def _saved_endpoint(values):
        """旧回执只提供经过同一 URL 校验的入口，不直接信任 JSON 中的数据类型。"""
        if not isinstance(values, dict):
            return None
        try:
            endpoint = SuiEndpoint(**{key: values[key] for key in SuiEndpoint.__dataclass_fields__})
            checked = sui_url(endpoint.url, endpoint.connect)
            return checked if asdict(checked) == asdict(endpoint) else None
        except (KeyError, TypeError, ValueError, AttributeError):
            return None

    def saved_web_endpoint(self, service):
        """只使用同实例私有记录；月度 Host 优先，防止本机入口覆盖公网 Host。"""
        config = self._monthly_access_record(service)
        if config:
            endpoint = self._saved_endpoint(config.get("endpoint"))
            if endpoint:
                return endpoint
        for path, key in ((self.paths.sui_panel, "endpoint"), (self.paths.sui_binding, "web")):
            record = self._private_record(path)
            if self._record_matches(record, service):
                endpoint = self._saved_endpoint(record.get(key))
                if endpoint:
                    return endpoint
        for name in ("s-ui-route-guard.json", "s-ui-youtube.json", "s-ui-dns-unlock.json"):
            record = self._private_record(self.paths.at("/var/lib/reality-site/" + name))
            if (self._record_matches(record, service) and record.get("schema") == 1 and
                    record.get("status") in ("active", "removed", "pending", "rollback-unconfirmed")):
                endpoint = self._saved_endpoint(record.get("endpoint"))
                if endpoint:
                    return endpoint
        return None

    def panel_endpoint(self, args, service, fallback=None):
        """共享发现入口：当前 DB 优先，可信旧记录补缺项，最后才逐项交互。

        URL 的主机名继续负责 HTTP Host/TLS SNI，connect 始终是本机 IP。
        反代 webURI 仅作为主机名线索，不能覆盖原生端口、路径或协议。
        首个携带 Token 的请求之前核验实际监听 PID，避免把凭据发给别的服务。
        """
        address = getattr(args, "sui_url", None)
        requested_connect = getattr(args, "sui_connect", None)
        if address:
            endpoint = sui_url(address, requested_connect or "127.0.0.1")
        else:
            values = self.native_panel_settings(service)
            fallback = self._saved_endpoint(asdict(fallback)) if fallback else self.saved_web_endpoint(service)
            host = values.get("webDomain") or (fallback.host if fallback else "")
            if not host and values.get("webURI"):
                try:
                    host = sui_url(values["webURI"]).host
                except ValueError:
                    pass
            host = host or ask("S-UI 面板的实际公网域名或 IP（用于 Host/SNI）")
            # 官方 webDomain 允许 [IPv6]，端点内部统一存放裸 IPv6，authority
            # 输出 URL 时再加一层方括号。畸形括号和 [IPv4] 不按域名猜测。
            if host.startswith("[") and host.endswith("]"):
                try:
                    host = str(ipaddress.IPv6Address(host[1:-1]))
                except ValueError:
                    raise ValueError("S-UI 面板 IPv6 主机地址格式错误。") from None
            number = port(values["webPort"] if "webPort" in values else
                          (fallback.port if fallback else ask("S-UI 原生面板端口")))
            path = sui_path(values["webPath"] if "webPath" in values else
                            (fallback.path if fallback else ask("S-UI 原生面板路径，例如 /8888/")))
            if (bool(values.get("webCertFile")) != bool(values.get("webKeyFile"))):
                raise ValueError("S-UI 面板证书与密钥只有一项配置；请先核对，未降级 HTTP。")
            if "webCertFile" in values and "webKeyFile" in values:
                scheme = "https" if values["webCertFile"] else "http"
            else:
                scheme = fallback.scheme if fallback else ask("S-UI 原生面板协议（http/https）")
            if requested_connect:
                connect = requested_connect
            elif "webListen" in values:
                listen = values["webListen"].strip("[]")
                connect = "127.0.0.1" if listen in ("", "0.0.0.0") else ("::1" if listen == "::" else listen)
            else:
                connect = fallback.connect if fallback else ask("S-UI 实际连接的本机 IP", "127.0.0.1")
            endpoint = sui_url(SuiEndpoint(scheme, host, number, path, connect).url, connect)
        if endpoint.connect not in self.local_addresses():
            raise ValueError("S-UI API 实际连接 IP 必须属于本机；未连接远程面板。")
        self.listeners(service, [endpoint])
        say("S-UI 原生面板：" + endpoint.url + "；本机连接：" + endpoint.connect)
        return endpoint

    def access_token(self, args, service):
        """显式凭据不读取旧缓存；自动复用必须先核对当前实例的月度回执。"""
        if (getattr(args, "sui_token_file", None) or getattr(args, "sui_new_token", False) or
                os.environ.get("SUI_API_TOKEN", "").strip()):
            return sui_token(args)
        config = self._monthly_access_record(service)
        return sui_token(args, default_file=config["token_file"] if config else None)

    def local_addresses(self):
        result = self.run(["ip", "-j", "address", "show"], quiet=True)
        addresses = {"127.0.0.1", "::1"}
        for interface in json.loads(result.stdout):
            for info in interface.get("addr_info", []):
                if info.get("local"):
                    addresses.add(str(ipaddress.ip_address(info["local"])))
        return addresses

    def endpoints(self, values, settings, preferred):
        addresses = self.local_addresses()
        if preferred not in addresses:
            raise ValueError("--sui-connect 必须是本机已配置的 IP，不能连接远程面板。")
        endpoints = []
        for prefix in ("web", "sub"):
            host = domain(values[prefix + "Domain"] or settings.domain)
            listen = values[prefix + "Listen"].strip("[]")
            if listen in ("", "0.0.0.0"):
                connect = preferred if ":" not in preferred or listen == "" else "127.0.0.1"
            elif listen == "::":
                connect = preferred if ":" in preferred else "::1"
            else:
                connect = str(ipaddress.ip_address(listen))
            if connect not in addresses:
                raise ValueError("S-UI 监听地址不在本机接口中，已停止配置。")
            endpoints.append(SuiEndpoint("https", host, port(values[prefix + "Port"]),
                                         sui_path(values[prefix + "Path"]), connect))
        return endpoints

    @staticmethod
    def listener_record(line, family):
        """解析明确家族的 ss 监听行；进程名称不参与 PID/套接字选项匹配。"""
        # ss -n 提供数字地址。去掉带引号的进程名，避免名称中的 pid= 或
        # v6only: 文本被误当成真正的进程/内核字段。
        details = re.sub(r'"(?:[^"\\]|\\.)*"', '""', line)
        fields = details.split()
        if len(fields) < 5 or fields[0] != "LISTEN":
            return None
        try:
            address, number = fields[3].rsplit(":", 1)
            if not number.isdecimal() or not 0 < int(number) <= 65535:
                return None
            address = address.strip("[]")
            if address == "*":
                address = "0.0.0.0" if family == 4 else "::"
            address = ipaddress.ip_address(address)
            if family == 4 and address.version != 4:
                return None
            if family == 6 and address.version == 4:
                # 部分 ss 版本把 IPv4-mapped IPv6 地址显示成 IPv4。
                # 地址家族来自独立的 ss -6 查询，而不是从显示格式猜测。
                address = ipaddress.IPv6Address("::ffff:" + str(address))
        except ValueError:
            return None
        options = re.findall(r"(?:^|\s)v6only:([01])(?=\s|$)", details)
        v6only = int(options[0]) if len(options) == 1 else None
        pids = {int(value) for value in re.findall(r"\bpid=(\d+)(?=[,)])", details)}
        return {"address": address, "port": int(number), "family": family,
                "pids": pids, "v6only": v6only}

    @staticmethod
    def listener_reaches(record, target):
        """True 是已证实可达；None 仅表示 IPv6 通配的双栈状态未知。"""
        address = record["address"]
        if target.version == 4:
            if record["family"] == 4:
                return address.is_unspecified or address == target
            mapped = address.ipv4_mapped
            if mapped is not None:
                # 显式绑定 mapped 地址本身是 IPv4 目标的证据；v6only:1
                # 与此矛盾时仍拒绝，不把显示相似当成可以连接。
                return record["v6only"] != 1 and mapped == target
            if address.is_unspecified:
                if record["v6only"] is None:
                    return None
                return record["v6only"] == 0
            return False
        if record["family"] != 6 or address.ipv4_mapped is not None:
            return False
        return address.is_unspecified or address == target

    def listeners(self, service, endpoints):
        # 两个家族分别查询，才能区分 ss 显示成 * 的 IPv4/IPv6 通配地址。
        # -e 请求内核的 v6only 信息；旧内核/旧 ss 不提供时保留未知状态。
        records = []
        for family in (4, 6):
            result = self.run(["ss", "-H", "-lntp", "-" + str(family), "-e"], quiet=True)
            for line in result.stdout.splitlines():
                record = self.listener_record(line, family)
                if record is not None:
                    records.append(record)
        for endpoint in endpoints:
            target = ipaddress.ip_address(endpoint.connect)
            if target.version == 6 and target.ipv4_mapped is not None:
                target = target.ipv4_mapped
            matches = [(record, self.listener_reaches(record, target)) for record in records
                       if record["port"] == endpoint.port]
            owned = [record for record, reaches in matches
                     if reaches is True and service.pid in record["pids"]]
            if not owned:
                if any(reaches is None and service.pid in record["pids"]
                       for record, reaches in matches):
                    raise RuntimeError("所选 S-UI 只有 IPv6 通配监听，但 ss 未提供 v6only 状态；"
                                       "请用 --sui-connect ::1 或实际本机 IPv6 地址，未假设它接受 IPv4。")
                raise RuntimeError("面板/订阅 TCP " + str(endpoint.connect) + ":" + str(endpoint.port) +
                                   " 未由所选 S-UI 进程监听，已停止配置。")
            # 同地址/端口被其他进程覆盖，或存在无法排除的双栈重叠时，
            # 不能只凭某一行含有选定 PID 就把请求发给可能的另一实例。
            if any(reaches is not False and record["pids"] != {service.pid}
                   for record, reaches in matches):
                raise RuntimeError("面板/订阅 TCP " + str(endpoint.connect) + ":" + str(endpoint.port) +
                                   " 存在其他进程或归属不明的重叠监听，未确认 API 属于所选 S-UI。")

    def validate(self, settings, endpoints, service=None):
        self.deployment.validate_certificate(settings)
        ca = self.paths.at("/etc/ssl/certs/ca-certificates.crt")
        if not ca.is_file():
            raise RuntimeError("缺少系统 CA 证书，不能严格验收 S-UI HTTPS。")
        for host in sorted({endpoint.host for endpoint in endpoints}):
            # 现有 webDomain/subDomain 也必须被证书覆盖；不偷偷修改它们。
            self.run(["openssl", "verify", "-purpose", "sslserver", "-verify_hostname", host,
                      "-CAfile", ca, "-untrusted", self.paths.cert, self.paths.cert], quiet=True)
        if service and service.user not in ("root", "0"):
            for path in (self.paths.cert, self.paths.key):
                result = self.run(["runuser", "-u", service.user, "--", "test", "-r", path],
                                  check=False, quiet=True)
                if result.returncode:
                    raise RuntimeError("S-UI 服务用户不能读取证书/密钥；请先配置必要读取权限，脚本未放宽私钥权限。")

    def fingerprint(self):
        match = re.search(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
                          self.paths.cert.read_text("ascii"), re.S)
        if not match:
            raise RuntimeError("证书文件缺少叶证书 PEM。")
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(match[0])).hexdigest()

    def probe(self, endpoints):
        expected = self.fingerprint()
        context = ssl.create_default_context(cafile=self.paths.at("/etc/ssl/certs/ca-certificates.crt"))
        for endpoint in endpoints:
            # 一次新 TLS 握手既触发 S-UI 原生 mtime 热加载，也验证真正发出的证书。
            with socket.create_connection((endpoint.connect, endpoint.port), timeout=5) as sock:
                with context.wrap_socket(sock, server_hostname=endpoint.host) as tls:
                    if hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest() != expected:
                        raise RuntimeError("S-UI 实际提供的证书与安装证书不一致。")

    @staticmethod
    def verify_values(actual, expected, *, all_settings=True, keys=None):
        keys = keys if keys is not None else (expected if all_settings else SUI_TLS_KEYS)
        if any(actual.get(key) != expected[key] for key in keys):
            raise RuntimeError("S-UI 设置读回不一致，已触发恢复；端口、路径和其他设置不得被改写。")

    def wait_api(self, api, expected, endpoints=None, *, all_settings=True, keys=None, listener_check=None):
        error = None
        for attempt in range(24):
            try:
                self.verify_values(api.settings(), expected, all_settings=all_settings, keys=keys)
                if endpoints is not None:
                    self.probe(endpoints)
                if listener_check is not None:
                    listener_check()
                return
            except (OSError, RuntimeError, ValueError, http.client.HTTPException) as caught:
                error = caught
                if attempt < 23:
                    self.sleep(1)
        raise RuntimeError("S-UI 重建后未通过本机读回/HTTPS 验收。") from error

    def official_backup(self, service, folder):
        destination = folder / "s-ui-before.db"
        self.run([service.binary, "backup", "-output", destination], quiet=True, timeout=60,
                 cwd=service.binary.parent, env_overrides={"SUI_DB_FOLDER": str(service.db_folder),
                                                         "SUI_API_TOKEN": ""})
        if not destination.is_file():
            raise RuntimeError("S-UI 官方备份未生成有效数据库；尚未绑定证书。")
        with destination.open("rb") as source:
            if source.read(16) != b"SQLite format 3\0":
                raise RuntimeError("S-UI 官方备份未生成有效数据库；尚未绑定证书。")
        destination.chmod(0o600)
        # 只做 SQLite 原生只读完整性检查，不依赖表结构或直接修改任何设置。
        with closing(sqlite3.connect(destination.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise RuntimeError("S-UI 官方备份完整性检查失败；尚未绑定证书。")
        return destination

    def restore_database(self, service, backup, folder, metadata):
        """API 已不可用时才恢复官方备份；停服务后保存故障文件，不编辑 schema。"""
        self.run(["systemctl", "stop", service.unit], quiet=True, timeout=60)
        if self.run(["systemctl", "is-active", "--quiet", service.unit],
                    check=False, quiet=True).returncode == 0:
            raise RuntimeError("S-UI 未停止，拒绝替换正在使用的数据库。")
        failed = folder / "failed-database"
        failed.mkdir(mode=0o700, exist_ok=True)
        failed.chmod(0o700)
        for path in (service.database, Path(str(service.database) + "-wal"),
                     Path(str(service.database) + "-shm")):
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise RuntimeError("数据库恢复路径类型异常，未覆盖：" + str(path))
            if path.is_file():
                shutil.copy2(path, failed / path.name)
                (failed / path.name).chmod(0o600)
        # 第一份备份是操作前状态；第二份必须纳入操作期间已提交到 WAL 的变更。
        # SQLite 原生 backup() 提供一致页快照，无需认识账号、流量或设置表结构。
        after = failed / "s-ui-after.db"
        write(after, b"", 0o600)
        deadline = time.monotonic() + 60
        def progress(status, remaining, total):
            if time.monotonic() > deadline:
                raise RuntimeError("故障状态的一致快照超时，拒绝覆盖原数据库。")
        with closing(sqlite3.connect(service.database.resolve().as_uri() + "?mode=ro",
                                     uri=True, timeout=5)) as source:
            with closing(sqlite3.connect(after)) as target:
                source.backup(target, pages=256, progress=progress, sleep=0.05)
                if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise RuntimeError("故障状态的一致快照未通过校验，拒绝覆盖原数据库。")
        after.chmod(0o600)
        say("本机 API 不可用，将恢复操作前数据库；操作期间已提交状态的一致快照：" + str(after))
        for path in (Path(str(service.database) + "-wal"), Path(str(service.database) + "-shm")):
            if path.is_file():
                # 旧 WAL/SHM 不能应用到恢复后的数据库；仅移动这两个确切文件。
                shutil.move(str(path), str(failed / (path.name + ".saved")))
        # 以 1 MiB 分块原样复制备份，避免在 512 MiB VPS 中把整个 DB 读入内存。
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=service.database.parent, delete=False) as output:
                temporary = Path(output.name)
                with backup.open("rb") as source:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
                output.flush()
                os.fsync(output.fileno())
            temporary.chmod(metadata.st_mode & 0o777)
            os.replace(temporary, service.database)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        if hasattr(os, "chown"):
            os.chown(service.database, metadata.st_uid, metadata.st_gid)
        self.run(["systemctl", "start", service.unit], quiet=True, timeout=60)

    def verify_panel_listener(self, service, number, listen):
        """核对应用后的 socket；数据库读回成功不代表延迟 SIGHUP 已完成。"""
        current = self.discover_service(service.unit)
        if current.binary != service.binary or current.db_folder != service.db_folder:
            raise RuntimeError("S-UI 服务身份在操作期间变化，已停止验收。")
        result = self.run(["ss", "-H", "-lntp"], quiet=True)
        observed = []
        for line in result.stdout.splitlines():
            fields = line.split()
            if (len(fields) >= 4 and fields[3].endswith(":" + str(number)) and
                    re.search(r"\bpid=" + str(current.pid) + r"(?:,|\))", line)):
                observed.append(fields[3].rsplit(":", 1)[0].strip("[]"))
        # Go 的 tcp 通配绑定可能由 ss 显示为 *、:: 或 0.0.0.0；具体 IP 仍严格核对。
        permitted = {"0.0.0.0", "::", "*"} if listen in ("", "0.0.0.0", "::") else {
            str(ipaddress.ip_address(listen))}
        normalized = [address if address == "*" else str(ipaddress.ip_address(address))
                      for address in observed]
        if not normalized or any(address not in permitted for address in normalized):
            raise RuntimeError("S-UI Web 端口尚未按目标地址监听，等待官方重建完成。")

    def recovery_endpoint(self, values, fallback):
        """回滚单键后跟随当前端口/路径，保留其他管理员同期提交的设置。"""
        listen = values["webListen"]
        if listen in ("", "0.0.0.0"):
            connect = fallback.connect if ":" not in fallback.connect else "127.0.0.1"
        elif listen == "::":
            connect = fallback.connect if ":" in fallback.connect else "::1"
        else:
            connect = str(ipaddress.ip_address(listen))
        if connect not in self.local_addresses():
            raise RuntimeError("恢复入口不在本机接口中，已保留故障状态。")
        scheme = "https" if values["webCertFile"] and values["webKeyFile"] else "http"
        return SuiEndpoint(scheme, values["webDomain"] or fallback.host, port(values["webPort"]),
                           sui_path(values["webPath"]), connect)

    def panel(self, settings, args, *, enabled):
        # 与无人值守月度任务共用同一把锁，切换监听时不能同时清零/延期用户。
        with SuiMonthlyManager(self.deployment).guard_existing(announce=False):
            return self._panel(settings, args, enabled=enabled)

    def _panel(self, settings, args, *, enabled):
        """仅修改 Web 的监听地址；订阅监听、账号与核心设置保持原值。"""
        saved = read_json(self.paths.sui_panel, {})
        if saved and saved.get("owner") != "reality-site-setup":
            raise RuntimeError("已有面板开关状态不属于本脚本，拒绝覆盖。")
        if enabled and not saved:
            raise RuntimeError("没有本脚本保存的原 Web 监听，无法猜测恢复地址；请先执行关闭公网面板。")
        service = self.discover_service(getattr(args, "sui_service", None) or saved.get("service"))
        if saved and not self._record_matches(saved, service):
            raise RuntimeError("面板开关记录与当前 S-UI 实例不一致，未修改监听。")
        check_pending_sui_restores(self.paths, service)
        old_endpoint = SuiEndpoint(**saved["endpoint"]) if saved else None
        initial = self.panel_endpoint(args, service, fallback=old_endpoint)
        preferred = initial.connect
        addresses = self.local_addresses()
        token = self.access_token(args, service)
        client_options = {"ca_file": getattr(args, "sui_ca_file", None),
                          "insecure": getattr(args, "sui_api_insecure", False)}
        old_api = self.api_factory(initial, token, **client_options)
        before = old_api.settings()
        number = port(before["webPort"])
        if initial.port != number or initial.path != sui_path(before["webPath"]):
            raise RuntimeError("提供的地址不是 S-UI 原生面板端口/路径。")
        # 实际已公网监听说明管理员在上次关闭后改过地址，新的实际值应成为
        # 下一次恢复基线；实际仍是回环时保留历史基线，重复关闭不能丢掉它。
        # 恢复菜单遇到已开放的实际监听保持该值，不把旧回执强行写回。
        live_listen = before["webListen"]
        live_address = ipaddress.ip_address(live_listen) if live_listen else None
        mapped = getattr(live_address, "ipv4_mapped", None)
        live_loopback = bool(live_address and (live_address.is_loopback or (mapped and mapped.is_loopback)))
        previous = (saved["previous_listen"] if saved and live_loopback
                    else live_listen)
        desired = (previous if live_loopback else live_listen) if enabled else "127.0.0.1"
        if desired:
            ipaddress.ip_address(desired)
        if desired in ("", "0.0.0.0"):
            connect = preferred if ":" not in preferred else "127.0.0.1"
        elif desired == "::":
            connect = preferred if ":" in preferred else "::1"
        else:
            connect = str(ipaddress.ip_address(desired))
        if connect not in addresses:
            raise RuntimeError("保存的恢复监听不在本机接口中，未修改 Web 配置。")
        endpoint = SuiEndpoint(initial.scheme, before["webDomain"] or initial.host, number,
                               sui_path(before["webPath"]), connect)
        new_api = self.api_factory(endpoint, token, **client_options)
        expected = dict(before, webListen=desired)
        if before["webListen"] == desired:
            self.verify_values(old_api.settings(), before)
            self.wait_api(new_api, expected, listener_check=lambda:
                          self.verify_panel_listener(service, number, desired))
            metadata = dict(saved) if saved else {}
            metadata.update(owner="reality-site-setup", version=VERSION, service=service.unit,
                binary=str(service.binary), db_folder=str(service.db_folder), previous_listen=previous,
                closed=not enabled, endpoint=asdict(endpoint),
                updated_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
            save_json(self.paths.sui_panel, metadata)
            SuiMonthlyManager(self.deployment).sync_endpoint(service, endpoint, token=token, announce=False)
            say("当前面板监听已符合本次目标；同步入口元数据，未创建备份或重建核心。")
            return
        begin_sui_operation(self.paths, "sui-panel", service, panel_settings=before, receipt=saved or None)
        snapshot = Snapshot(self.paths, "s-ui-panel-on" if enabled else "s-ui-panel-off")
        for path in (self.paths.state, self.paths.manager, self.paths.wrapper, self.paths.sui_panel,
                     self.paths.sui_monthly_config, self.paths.sui_monthly_state,
                     self.paths.sui_monthly_receipt):
            snapshot.capture(path)
        save_json(snapshot.folder / "s-ui-settings-before.json", before)
        metadata = service.database.stat()
        backup = self.official_backup(service, snapshot.folder)
        changed = False
        try:
            self.verify_values(old_api.settings(), before)
            if before["webListen"] != desired:
                changed = True
                old_api.save_panel_listen(desired)
                self.verify_values(old_api.settings(), expected)
                say("正在应用 S-UI Web 监听；官方重建会短暂重启 Web、订阅和核心。")
                old_api.restart()
            self.wait_api(new_api, expected, listener_check=lambda:
                          self.verify_panel_listener(service, number, desired))
            self.deployment.persist(settings, "s-ui-panel")
            save_json(self.paths.sui_panel, {
                "owner": "reality-site-setup", "version": VERSION, "service": service.unit,
                "binary": str(service.binary), "db_folder": str(service.db_folder),
                "previous_listen": previous, "closed": not enabled, "endpoint": asdict(endpoint),
                "backup": str(snapshot.folder),
                "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat()})
            SuiMonthlyManager(self.deployment).sync_endpoint(service, endpoint, token=token, announce=False)
        except Exception as error:
            snapshot.restore()
            if changed:
                restored = False
                for api in (old_api, new_api):
                    try:
                        api.settings()
                        api.save_panel_listen(before["webListen"])
                        current = api.settings()
                        # 只要求本动作负责的 webListen 恢复，不覆盖无关并发更新。
                        self.verify_values(current, before, keys=("webListen",))
                        restored_endpoint = self.recovery_endpoint(current, initial)
                        restored_api = self.api_factory(restored_endpoint, token, **client_options)
                        api.restart()
                        self.wait_api(restored_api, before, keys=("webListen",), listener_check=lambda:
                                      self.verify_panel_listener(service, restored_endpoint.port,
                                                                 before["webListen"]))
                        restored = True
                        SuiMonthlyManager(self.deployment).sync_after_recovery(
                            service, restored_endpoint, token=token)
                        break
                    except Exception:
                        continue
                if not restored:
                    try:
                        self.restore_database(service, backup, snapshot.folder, metadata)
                        self.wait_api(old_api, before, keys=("webListen",), listener_check=lambda:
                                      self.verify_panel_listener(service, number, before["webListen"]))
                    except Exception as recovery:
                        raise RuntimeError("面板监听切换失败且恢复未完成；官方备份：" + str(backup)) from recovery
                say("面板监听切换失败，原设置已恢复；备份：" + str(snapshot.folder))
            raise error
        if enabled:
            say("已恢复原 S-UI Web 监听：" + (desired or "空值（所有本机地址）"))
        else:
            say("已关闭 S-UI Web 的直接公网监听，仅监听 127.0.0.1；本机 Token API 保留。")
            say("原有面板专用反代或端口映射仍按原配置工作；本操作未改动它们。")
        say("面板端口、路径、证书、账号、订阅监听和核心配置保持原值；备份：" + str(snapshot.folder))

    def bind(self, settings, args):
        # 已配置月度计划时，证书切换和计划入口更新必须在同一把锁内完成。
        with SuiMonthlyManager(self.deployment).guard_existing(announce=False):
            return self._bind(settings, args)

    def _bind(self, settings, args):
        state = read_json(self.paths.state, {})
        if (state.get("owner") != "reality-site-setup" or
                "certificate" not in state.get("stages", []) or not self.paths.acme.is_file()):
            raise RuntimeError("请先通过本脚本申请并安装证书，再为已安装 S-UI 绑定。")
        old_binding = read_json(self.paths.sui_binding, {})
        if old_binding and old_binding.get("owner") != "reality-site-setup":
            raise RuntimeError("已有 S-UI 绑定状态不属于本脚本，拒绝覆盖。")
        service = self.discover_service(getattr(args, "sui_service", None))
        initial = self.panel_endpoint(args, service)
        preferred = initial.connect
        token = self.access_token(args, service)
        old_api = self.api_factory(initial, token, ca_file=getattr(args, "sui_ca_file", None),
                                   insecure=getattr(args, "sui_api_insecure", False))
        before = old_api.settings()
        if initial.port != port(before["webPort"]) or initial.path != sui_path(before["webPath"]):
            raise RuntimeError("提供的地址不是 S-UI 原生面板端口/路径；请填写直连地址。")
        endpoints = self.endpoints(before, settings, preferred)
        self.listeners(service, endpoints)
        self.validate(settings, endpoints, service)
        replacement = {key: str(self.paths.key if key.endswith("KeyFile") else self.paths.cert)
                       for key in SUI_TLS_KEYS}
        expected = dict(before, **replacement)
        previous_tls = {key: before[key] for key in SUI_TLS_KEYS}
        new_api = self.api_factory(endpoints[0], token,
                                   ca_file=str(self.paths.at("/etc/ssl/certs/ca-certificates.crt")))
        snapshot = Snapshot(self.paths, "s-ui-cert")
        for path in (self.paths.state, self.paths.manager, self.paths.wrapper,
                     self.paths.reload, self.paths.sui_binding, self.paths.sui_panel,
                     self.paths.sui_monthly_config, self.paths.sui_monthly_state,
                     self.paths.sui_monthly_receipt):
            snapshot.capture(path)
        save_json(snapshot.folder / "s-ui-settings-before.json", before)
        save_json(snapshot.folder / "s-ui-tls-before.json", previous_tls)
        metadata = service.database.stat()
        backup = self.official_backup(service, snapshot.folder)
        changed = False
        try:
            # 最后再读一次，发现其他管理员并发改设置时不继续写入。
            self.verify_values(old_api.settings(), before)
            changed = True  # 也涵盖服务器已提交、但客户端没收到成功响应的情况。
            old_api.save_tls(replacement)
            self.verify_values(old_api.settings(), expected)
            if previous_tls != replacement:
                say("正在重建 S-UI 面板和订阅 HTTPS；官方 SIGHUP 同时重建核心，连接可能短暂中断。")
                old_api.restart()
            self.wait_api(new_api, expected, endpoints)
            self.deployment.persist(settings, "s-ui-certificate")
            save_json(self.paths.sui_binding, {
                "owner": "reality-site-setup", "version": VERSION, "domain": settings.domain,
                "service": service.unit, "binary": str(service.binary), "db_folder": str(service.db_folder),
                "certificate": str(self.paths.cert), "key": str(self.paths.key),
                "web": asdict(endpoints[0]), "sub": asdict(endpoints[1]),
                "previous_tls": previous_tls, "backup": str(snapshot.folder),
                "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat()})
            # 先关闭 HTTP 面板后再绑定 HTTPS 时，恢复菜单的本机入口也要同步协议。
            # 仅更新同一实例的 endpoint，原监听与 closed 状态原样保留。
            panel = read_json(self.paths.sui_panel, {})
            if (panel.get("owner") == "reality-site-setup" and panel.get("service") == service.unit and
                    panel.get("db_folder") == str(service.db_folder)):
                panel["endpoint"] = asdict(endpoints[0])
                panel["version"] = VERSION
                panel["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                save_json(self.paths.sui_panel, panel)
            # 本动作已用系统 CA 验收新证书，月度计划不再继承旧自签名 CA。
            SuiMonthlyManager(self.deployment).sync_endpoint(service, endpoints[0], token=token,
                                                             replace_ca=True, announce=False)
        except Exception as error:
            snapshot.restore()
            if changed:
                restored = False
                for api in (old_api, new_api):
                    try:
                        api.settings()
                        api.save_tls(previous_tls)
                        current = api.settings()
                        self.verify_values(current, before, keys=SUI_TLS_KEYS)
                        # 证书四键恢复后也跟随当前原生入口，避免另一管理员改了端口/
                        # 路径时误认 API 不可用，继而整库还原覆盖无关的已提交更新。
                        restored_endpoint = self.recovery_endpoint(current, initial)
                        restored_api = self.api_factory(restored_endpoint, token,
                            ca_file=getattr(args, "sui_ca_file", None),
                            insecure=getattr(args, "sui_api_insecure", False))
                        api.restart()
                        self.wait_api(restored_api, before, keys=SUI_TLS_KEYS, listener_check=lambda:
                                      self.verify_panel_listener(service, restored_endpoint.port,
                                                                 current["webListen"]))
                        restored = True
                        SuiMonthlyManager(self.deployment).sync_after_recovery(
                            service, restored_endpoint, token=token)
                        break
                    except Exception:
                        continue
                if not restored:
                    try:
                        self.restore_database(service, backup, snapshot.folder, metadata)
                        self.wait_api(old_api, before, keys=SUI_TLS_KEYS, listener_check=lambda:
                                      self.verify_panel_listener(service, initial.port,
                                                                 before["webListen"]))
                    except Exception as recovery:
                        raise RuntimeError("S-UI 绑定失败且自动恢复未完成；官方备份位于 " +
                                           str(backup) + "，故障材料保存在同目录。") from recovery
                say("S-UI 绑定失败，原证书设置已恢复；备份：" + str(snapshot.folder))
            raise error
        say("面板 HTTPS：" + endpoints[0].url)
        say("订阅 HTTPS 基础路径：" + endpoints[1].url)
        say("已保留原面板/订阅端口、路径、账号和其他设置；备份：" + str(snapshot.folder))
        for key in ("webURI", "subURI"):
            if before.get(key, "").startswith("http://"):
                say("原 " + key + " 固定的 HTTP 地址已保留，请在面板中按实际 HTTPS 地址维护。")
        say("续期仍由 acme.sh 原有 cron 处理；S-UI 同路径证书通过握手热加载，不定时重启核心。")


def monthly_source():
    """正式包使用嵌入源码；工作目录和安装后的维护引擎可读取同目录助手。"""
    source = MONTHLY_RESET_SOURCE or Path(__file__).with_name("sui-monthly-reset.py").read_text("utf-8")
    if not source.strip():
        raise RuntimeError("自然月助手源码为空，未安装任务。")
    return source


def monthly_module():
    """独立执行助手定义，不运行其 CLI；按源码哈希缓存，支持维护源码更新。"""
    source = monthly_source()
    name = "_reality_site_monthly_" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__file__ = str(Path(__file__).with_name("sui-monthly-reset.py"))
        # dataclass 需要能在 sys.modules 找到定义模块，故必须先登记再执行定义。
        sys.modules[name] = module
        try:
            exec(compile(source, module.__file__, "exec"), module.__dict__)
        except Exception:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def monthly_ids(value):
    """用户 ID 必须明确列出；不把所有用户、通配符或重复项当作选择。"""
    if not isinstance(value, str) or not re.fullmatch(r"\s*\d+(?:\s*,\s*\d+)*\s*", value):
        raise ValueError("请填写明确的用户 ID，多个 ID 用逗号分隔，例如 1,3。")
    values = [int(part.strip()) for part in value.split(",")]
    if not values or len(values) > 1000 or len(set(values)) != len(values) or any(
            not 1 <= value <= (1 << 32) - 1 for value in values):
        raise ValueError("用户 ID 无效、重复或数量过多。")
    return sorted(values)


def monthly_calendars(config, module=None):
    """自然月日历，29/30 的二月和 31 的短月都按月底补齐，不使用固定 30 天。"""
    module = module or monthly_module()
    schedule = module.schedule_from_config(config)
    zone = config["timezone"]
    if not re.fullmatch(r"[A-Za-z0-9_+./-]+", zone):
        raise ValueError("时区不能包含 systemd 指令字符。")
    clock = schedule.clock.strftime("%H:%M:%S")
    if schedule.day == 31:
        # systemd 的 ~01 是从月末倒数第一天；正确语法是 *-*~01。
        return [f"*-*~01 {clock} {zone}"]
    result = [f"*-*-{schedule.day:02d} {clock} {zone}"]
    if schedule.day in (29, 30):
        # 闰年 29 日和二月末可能同刻，systemd 按事件触发一次，助手账本仍防重复。
        result.append(f"*-02~01 {clock} {zone}")
    return result


class SuiMonthlyManager:
    """安装/管理自然月助手；只在所选用户的账单边界清流量并延期。"""
    SERVICE = "reality-site-s-ui-monthly.service"
    TIMER = "reality-site-s-ui-monthly.timer"

    def __init__(self, deployment, *, binder=None, module=None, clock=None):
        self.deployment = deployment
        self.paths = deployment.paths
        self.run = deployment.run
        self.binder = binder or SuiBinder(deployment)
        self._module = module
        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))

    @property
    def module(self):
        if self._module is None:
            self._module = monthly_module()
        return self._module

    @staticmethod
    def private(path):
        """所有月度私有文件必须是 root 的单链接普通文件，不能通过软链接读写。"""
        path = Path(path)
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("月度私有文件不是普通文件：" + str(path))
        for parent in path.parents:
            if parent.is_symlink():
                raise RuntimeError("月度私有文件路径经过符号链接：" + str(path))
        metadata = path.stat()
        if (metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o077 or
                metadata.st_nlink != 1):
            raise RuntimeError("月度私有文件需 root 所有、0600 或更严格且只有一个硬链接。")

    def existing(self):
        path = self.paths.sui_monthly_config
        if not path.exists() and not path.is_symlink():
            return None
        self.private(path)
        config = read_json(path)
        if config.get("owner") != "reality-site-setup":
            raise RuntimeError("已有月度配置不属于本脚本，拒绝接管。")
        return self.module.validate_config(config)

    def existing_state(self, config):
        # 已安装计划必须有原账本；不能因文件丢失而猜成“从未重置”。
        self.private(self.paths.sui_monthly_state)
        state = read_json(self.paths.sui_monthly_state)
        # pure helper 允许调用者以 {} 显式初始化测试状态；已安装文件绝不能
        # 使用这个便利分支，否则空文件会抹去过去的完成/未决请求而再次清零。
        if not isinstance(state, dict) or not state:
            raise RuntimeError("已有月度账本为空或损坏；禁止初始化新账本后重复清零。")
        # 公共重绑定接口先核实原 plan_hash，不会修改原字典中的用户账本。
        self.module.rebind_endpoint(config, state, config["endpoint"])
        return state

    def timer_enabled(self):
        return self.run(["systemctl", "is-enabled", "--quiet", self.TIMER],
                        check=False, quiet=True).returncode == 0

    def post_lock_check(self, allowed, *, announce=True):
        """释放锁后安排一次补查，避免 Persistent/OnBoot 事件在持锁时被消费。

        start --no-block 不停止、重启正在写 API 的 oneshot。助手拿锁后重读
        配置，并依据日期和完整账本决定跳过/回读/重置；不能把补查理解成
        立即清零。既有停用计划及恢复同步失败的计划均不能被此兜底恢复。
        announce 只决定终端提示：非账单动作仍补查，正常信息留在账单菜单。
        """
        if not allowed or getattr(self.deployment, "sui_monthly_sync_failed", False):
            return
        try:
            if not self.timer_enabled():
                return
            config = self.existing()
            if config is None:
                return
            self.existing_state(config)
            self.private(self.paths.sui_monthly_receipt)
            receipt = read_json(self.paths.sui_monthly_receipt)
            if (receipt.get("owner") != "reality-site-setup" or
                    receipt.get("service") != config["service"] or
                    receipt.get("endpoint") != config["endpoint"] or
                    not receipt.get("binary") or not receipt.get("db_folder")):
                raise RuntimeError("月度安装记录与配置不一致。")
            # 停用操作可能发生在验收期间，再检查一次，绝不 enable 原已停用 timer。
            if not self.timer_enabled():
                return
            self.run(["systemctl", "start", "--no-block", self.SERVICE], quiet=True)
            if announce:
                say("已安排一次锁外账本补查：首日前跳过，逾期仅检查最近账期，未决请求不重新清零。")
        except Exception:
            # 这是附属调度；失败不能回滚已成功的证书/监听或覆盖管理员并发更新。
            if announce:
                say("锁外月度补查未能安排；请保留原账本，使用菜单 10 核对 timer 与连接。")

    @contextmanager
    def lock(self):
        """与独立助手使用同一 flock；不等待正在执行的月度请求或盲目停止它。"""
        if fcntl is None:
            raise RuntimeError("月度任务锁只支持 Linux，未执行任何用户更新。")
        path = self.paths.sui_monthly_lock
        path.parent.mkdir(parents=True, exist_ok=True)
        for parent in path.parents:
            if parent.is_symlink():
                raise RuntimeError("月度锁路径经过符号链接，拒绝操作。")
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        except OSError as error:
            raise RuntimeError("不能安全创建或读取月度任务锁。") from error
        try:
            metadata = os.fstat(fd)
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or
                    stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):
                raise RuntimeError("月度锁文件权限或类型异常。")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("已有月度任务运行；请等待本次请求完成后再操作。") from error
            yield
        finally:
            os.close(fd)

    @contextmanager
    def guard_existing(self, *, announce=True):
        # 未安装月度计划时，原有证书/面板功能完全按原流程执行。
        if not self.paths.sui_monthly_config.exists() and not self.paths.sui_monthly_config.is_symlink():
            yield
            return
        allowed = False
        try:
            with self.lock():
                config = self.existing()
                self.existing_state(config)
                self.deployment.sui_monthly_sync_failed = False
                allowed = self.timer_enabled()
                yield
        finally:
            # 包括管理员取消/操作回滚：持锁期间错过的到期事件仍需补查。
            self.post_lock_check(allowed, announce=announce)

    def check_instance(self, config, service):
        self.private(self.paths.sui_monthly_receipt)
        receipt = read_json(self.paths.sui_monthly_receipt)
        if (receipt.get("owner") != "reality-site-setup" or config["service"] != service.unit or
                receipt.get("service") != service.unit or receipt.get("binary") != str(service.binary) or
                receipt.get("db_folder") != str(service.db_folder)):
            raise RuntimeError("月度计划与当前 S-UI 实例不一致，未重绑定或清空账本。")
        return receipt

    def sync_endpoint(self, service, endpoint, *, token, ca_file=None, replace_ca=False, verify=True, announce=True):
        """调用者已持有月度锁：更新本机入口与 plan_hash，保留完成/未决记录。"""
        config = self.existing()
        if config is None:
            return
        receipt = self.check_instance(config, service)
        state = self.existing_state(config)
        target = asdict(endpoint)
        # 监听切换 URL 可以是 loopback，但不能把原计划的公网 HTTP Host 改成它。
        try:
            if not ipaddress.ip_address(endpoint.host).is_global:
                target["host"] = config["endpoint"]["host"]
        except ValueError:
            pass
        if ca_file:
            target["ca_file"] = str(ca_file)
        elif not replace_ca and config["endpoint"].get("ca_file"):
            target["ca_file"] = config["endpoint"]["ca_file"]
        new_config = self.module.rebind_endpoint(config, state, target)
        # TLS 的 SNI/HTTP Host 可能参与原生节点链接重建；在写计划前检查。
        if verify:
            api = self.module.API(new_config["endpoint"], token)
            self.module.preflight_selected(new_config, api)
        self.module.write_private_json(self.paths.sui_monthly_config, new_config)
        self.module.write_private_json(self.paths.sui_monthly_state, state)
        receipt["endpoint"] = new_config["endpoint"]
        receipt["updated_at"] = self.clock().isoformat()
        self.module.write_private_json(self.paths.sui_monthly_receipt, receipt)
        if announce:
            say("已同步月度任务的本机 API 入口，首次账单日和已有完成/未决账本保持原样。")

    def sync_after_recovery(self, service, endpoint, *, token):
        """S-UI 已完成 API 局部恢复；附属计划失败不能触发整库恢复覆盖并发设置。"""
        if not self.paths.sui_monthly_config.exists():
            return
        try:
            # 恢复入口已经通过 API/socket 验收；月度写前仍有自身的 links/Host 检查。
            self.sync_endpoint(service, endpoint, token=token, verify=False, announce=False)
        except Exception:
            self.deployment.sui_monthly_sync_failed = True
            try:
                stopped = self.run(["systemctl", "disable", "--now", self.TIMER],
                                   check=False, quiet=True).returncode == 0
            except Exception:
                stopped = False
            # systemctl 自身不可执行也只是附属失败，绝不能向上抛出触发整库恢复。
            say("S-UI 原生设置已恢复，但月度入口文件同步未完成；" +
                ("已停用后续月度 timer。" if stopped else "未能停用月度 timer，请人工核查。") +
                "请通过菜单 10 核对连接计划与原账本，不能删除账本后重试清零。")

    def units(self, config):
        calendars = monthly_calendars(config, self.module)
        service = f"""# {MARKER}
[Unit]
Description=S-UI natural monthly billing reset
Wants=network-online.target
After=network-online.target {config["service"]}
ConditionPathExists={self.paths.sui_monthly_config}
ConditionPathExists={self.paths.sui_monthly_token}

[Service]
Type=oneshot
User=root
UMask=0077
ExecStart=/usr/bin/python3 {self.paths.sui_monthly_helper} --config {self.paths.sui_monthly_config} --wait-lock 30
TimeoutStartSec=10min
Nice=10
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=read-only
ProtectSystem=strict
ReadWritePaths={self.paths.sui_monthly_state.parent} {self.paths.sui_monthly_lock.parent}
"""
        timer = f"""# {MARKER}
[Unit]
Description=S-UI calendar billing timer

[Timer]
Unit={self.SERVICE}
""" + "".join("OnCalendar=" + value + "\n" for value in calendars) + """# 仅每月账单边界及开机补查，不每分钟启动 Python。
OnBootSec=2min
Persistent=true
AccuracySec=1s
RandomizedDelaySec=0

[Install]
WantedBy=timers.target
"""
        return service, timer

    @staticmethod
    def public_host(endpoint):
        try:
            value = ipaddress.ip_address(endpoint.host)
        except ValueError:
            return  # sui_url 已检查域名语法；传输仍连接单独的本机 connect IP。
        if not value.is_global:
            raise ValueError("月度 API 的 Host 请填写真实公网域名/IP，不能默认使用 127.0.0.1。"
                             "实际连接地址仍可用 --sui-connect 127.0.0.1。")

    def endpoint(self, args, service, config=None):
        fallback = None
        if config is not None:
            self.check_instance(config, service)
            values = {key: config["endpoint"][key] for key in SuiEndpoint.__dataclass_fields__}
            fallback = SuiEndpoint(**values)
        endpoint = self.binder.panel_endpoint(args, service, fallback=fallback)
        self.public_host(endpoint)
        return endpoint

    def selected(self, api, ids):
        result = []
        for client_id in ids:
            rows = api.clients(client_id)
            if not isinstance(rows, list) or len(rows) != 1:
                raise RuntimeError(f"当前 S-UI 中找不到或不能唯一读取用户 ID {client_id}；请重新选择实际用户，未发送修改请求。")
            result.append(self.module.validate_client(rows[0], client_id))
        return result

    def show_plan(self, config, selected):
        schedule = self.module.schedule_from_config(config)
        say("\n所选 S-UI 用户的实际设置：")
        for client in selected:
            value = client["expiry"]
            expiry = (datetime.datetime.fromtimestamp(value, schedule.zone).isoformat()
                      if value else "未设置（0）")
            name = "".join(char for char in client["name"] if ord(char) >= 32 and ord(char) != 127)
            reset = (datetime.datetime.fromtimestamp(client["nextReset"], schedule.zone).isoformat()
                     if client["nextReset"] else "未设置（0）")
            say(f"  ID {client['id']} / {name} / 当前到期 {expiry} / 启用 {client['enable']}")
            say(f"    额度 {client['volume'] / 2**30:g} GiB / 当前已用 {(client['up'] + client['down']) / 2**30:g} GiB"
                f" / 原生自动重置 {client['autoReset']} / 延迟启动 {client['delayStart']} / 原生下次重置 {reset}")
        say("计划历史首次边界：" + schedule.first.isoformat())
        now = self.clock().astimezone(schedule.zone)
        boundary = schedule.at(now.year, now.month)
        if boundary <= now:
            boundary = schedule.next_after(boundary)
        if boundary < schedule.first:
            boundary = schedule.first
        say("当前下一账单边界：" + boundary.isoformat())
        due = schedule.due(now)
        if due is not None:
            say("配置安装本身不清零、不延期；启用的任务将按原账本核对最近到期边界 " +
                due.isoformat() + "，仅未完成且符合实际日期的请求可执行，完成后延至 " +
                schedule.next_after(due).isoformat() + "。")
        else:
            say("配置安装本身不清零、不延期；到首次边界后才按自然月执行。")
        say(f"原始账单日号 {schedule.day}，时区 {config['timezone']}；短月取月底，之后恢复原日号。")
        say("到期重置后重新启用所选停用用户：" +
            ("是（包括手动停用账号，仅选择自己的用户）" if config["reenable_disabled"] else "否（保留禁用）"))
        say("完整令牌将仅写入独立 root/0600 文件：" + str(self.paths.sui_monthly_token))

    def current_selection(self, args, api, old_config=None):
        """每次进入菜单读取实时库存；回车全选本次显示的用户，不沿用旧子集。"""
        rows = api.clients()
        if not isinstance(rows, list):
            raise RuntimeError("S-UI 用户列表不兼容。")
        if not rows:
            raise RuntimeError("当前 S-UI 没有可选用户；请先在用户管理中添加，未更新旧计划。")
        available = set()
        say("当前 S-UI 可选用户（实时读取 ID 与名称）：")
        for row in rows:
            if (not isinstance(row, dict) or isinstance(row.get("id"), bool) or
                    not isinstance(row.get("id"), int) or row["id"] < 1 or
                    not isinstance(row.get("name"), str) or row["id"] in available):
                raise RuntimeError("S-UI 实时用户库存含非法或重复 ID，未更新旧计划。")
            available.add(row["id"])
            name = "".join(char for char in row["name"] if ord(char) >= 32 and ord(char) != 127)
            say(f"  {row['id']}: {name}")
        previous_ids = old_config["client_ids"] if old_config else []
        missing = [value for value in previous_ids if value not in available]
        if missing:
            say("旧计划用户已不在当前面板中：" + ",".join(map(str, missing)) + "；请按上面的实时库存重新选择。")
        default = ",".join(str(row["id"]) for row in rows)
        entered = getattr(args, "sui_client_ids", None)
        if entered is None:
            entered = ask("选择用户 ID，多个用逗号分隔（回车全选上面实时列出的用户）", default)
            # ask 正常会应用默认；显式补足空输入，使调用边界与直接回车
            # 一致，也不让旧回执中已经消失的 ID 重新进入候选。
            if not str(entered).strip():
                entered = default
        ids = monthly_ids(entered)
        if set(ids) - available:
            raise RuntimeError("选择包含当前不存在的用户 ID；未更新旧计划或发送修改请求。")
        selected = self.selected(api, ids)
        return ids, selected

    def calendar_matches(self, config, selected):
        """正常自然月延期和短月月底不算漂移；不限期不能推导账单。"""
        schedule = self.module.schedule_from_config(config)
        for client in selected:
            if not client["expiry"]:
                return False
            local = datetime.datetime.fromtimestamp(client["expiry"], schedule.zone)
            if int(schedule.at(local.year, local.month).timestamp()) != client["expiry"]:
                return False
        return True

    def fresh_config(self, args, api, service, endpoint, *, ca_file=None, old_config=None):
        ids, selected = self.current_selection(args, api, old_config)
        target = asdict(endpoint)
        if getattr(args, "sui_ca_file", None):
            target["ca_file"] = str(Path(args.sui_ca_file).resolve())
        elif ca_file:
            target["ca_file"] = str(ca_file)
        date_input = any(getattr(args, key, None) is not None for key in
                         ("sui_first_reset", "sui_timezone", "sui_anchor_day"))
        if (old_config and ids == old_config["client_ids"] and not date_input and
                not getattr(args, "sui_new_plan", False) and self.calendar_matches(old_config, selected)):
            # 面板正常延期后保留原始 29/30/31 日号与历史 first，而不是把
            # 2 月 28 日误认成新账单日；名称、额度及凭据始终采用 API 当前对象。
            candidate = copy.deepcopy(old_config)
            candidate["endpoint"] = target
            choice = getattr(args, "sui_reenable", None)
            if choice is not None:
                if choice not in ("yes", "no"):
                    raise ValueError("重新启用策略只接受 yes 或 no。")
                candidate["reenable_disabled"] = choice == "yes"
            config = self.module.validate_config(candidate)
            selected = self.module.preflight_selected(config, api)
            if not self.calendar_matches(config, selected):
                raise RuntimeError("用户日期在核对期间改变，请重新进入菜单同步实际设置；未更新旧计划。")
            self.show_plan(config, selected)
            return config, selected
        if old_config:
            say("检测到用户选择或实际日期变化：下面以当前用户设置生成同步候选，保留已有账本。")
        zone = getattr(args, "sui_timezone", None) or ask(
            "IANA 账单时区", old_config["timezone"] if old_config else "Asia/Shanghai")
        try:
            tz = self.module.ZoneInfo(zone)
        except (ValueError, self.module.ZoneInfoNotFoundError) as error:
            raise ValueError("账单时区不存在，请核实系统 tzdata。") from error
        default = ""
        if selected and selected[0]["expiry"] and all(
                item["expiry"] == selected[0]["expiry"] for item in selected):
            default = datetime.datetime.fromtimestamp(selected[0]["expiry"], tz).replace(
                tzinfo=None).isoformat(timespec="seconds")
        first = getattr(args, "sui_first_reset", None) or ask(
            "本期账单/重置时间 YYYY-MM-DDTHH:MM:SS（当前用户已付截至日）", default)
        try:
            entered = datetime.datetime.fromisoformat(first)
            local = entered.replace(tzinfo=tz) if entered.tzinfo is None else entered.astimezone(tz)
        except ValueError as error:
            raise ValueError("首次账单时间格式错误。") from error
        default_day = local.day
        if old_config and zone == old_config["timezone"] and self.calendar_matches(old_config, selected):
            default_day = old_config["anchor_day"]
        day = getattr(args, "sui_anchor_day", None) or int(ask("原始账单日号（1–31）", str(default_day)))
        choice = getattr(args, "sui_reenable", None)
        if choice is None:
            say("重新启用策略：y 会连同手动停用账号一起重新启用；n 保留禁用。")
            choice = "yes" if confirm_yes_no("账单重置后是否重新启用所选停用用户") else "no"
        if choice not in ("yes", "no"):
            raise ValueError("重新启用策略只接受 yes 或 no。")
        config = self.module.validate_config({
            "owner": "reality-site-setup", "schema": 1, "service": service.unit,
            "endpoint": target, "token_file": "/etc/reality-site/s-ui-monthly.token",
            "state_file": "/var/lib/reality-site/s-ui-monthly-state.json",
            "lock_file": "/run/lock/reality-site-s-ui-monthly.lock", "client_ids": ids,
            "first_reset": first, "anchor_day": day, "anchor_time": local.strftime("%H:%M:%S"),
            "timezone": zone, "reenable_disabled": choice == "yes"})
        selected = self.module.preflight_selected(config, api)
        self.show_plan(config, selected)
        due = int(self.module.schedule_from_config(config).first.timestamp())
        if any(client["expiry"] != due for client in selected):
            raise RuntimeError("所选用户当前 expiry 与首次账单边界不一致；请先在 S-UI 填写本期已付截至日。"
                               "未清零或修改任何有效期，也不会缩短已有更长有效期。")
        if old_config is None and self.module.schedule_from_config(config).first <= self.clock():
            raise RuntimeError("首次账单边界必须尚未来到；不能在配置时追溯清流量。")
        return config, selected

    def rollback_flags(self, api, before, config):
        """配置安装失败只恢复原生开关，以当前完整模型保留并发流量/有效期。"""
        failed = []
        for original in before:
            try:
                current = self.selected(api, [original["id"]])[0]
                if (current["autoReset"], current["delayStart"]) == (
                        original["autoReset"], original["delayStart"]):
                    continue
                target = copy.deepcopy(current)
                target.update(autoReset=original["autoReset"], delayStart=original["delayStart"], up=1, down=0)
                # 原生到期任务可能在 GET/POST 之间改变 enable；恢复开关也不能绕过
                # 同一套 Host/Addrs 写前核查，以免 editbulk 临时重建错误节点链接。
                self.module.preflight_selected(config, api)
                api.save_client(target)
                checked = self.selected(api, [original["id"]])[0]
                if (checked["autoReset"], checked["delayStart"]) != (
                        original["autoReset"], original["delayStart"]):
                    raise RuntimeError("开关未恢复")
            except Exception:
                failed.append(original["id"])
        return failed

    def durable_token(self, token):
        """令牌只保存在独立普通文件；原子替换后同步目录，不写 JSON 或 unit。"""
        path = self.paths.sui_monthly_token
        write(path, token + "\n", 0o600)
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def setup(self, settings, args):
        self._setup_catchup = False
        try:
            return self._setup(settings, args)
        finally:
            self.post_lock_check(self._setup_catchup)

    def _setup(self, settings, args):
        if getattr(args, "sui_api_insecure", False):
            raise ValueError("无人值守月度任务必须验证 HTTPS，不能使用 --sui-api-insecure。")
        if not self.paths.at("/usr/share/zoneinfo/UTC").is_file():
            self.deployment.packages(["tzdata"])
        with self.lock():
            old_config = self.existing()
            old_state = self.existing_state(old_config) if old_config else None
            self.deployment.sui_monthly_sync_failed = False
            # 只有本次真实状态核验、确认和保存全部完成后才允许锁外补查。
            # API 失败、旧 ID 删除、用户取消均不能调度未核验的旧计划。
            # 不接管残留的未知令牌/账本，也不把软链接或公开私有文件替换成新文件。
            for path in (self.paths.sui_monthly_token, self.paths.sui_monthly_state,
                         self.paths.sui_monthly_receipt):
                if path.exists() or path.is_symlink():
                    self.private(path)
                    if old_config is None:
                        raise RuntimeError("月度私有文件存在但没有本脚本的完整计划，请先人工核对；未覆盖文件。")
            service = self.binder.discover_service(getattr(args, "sui_service", None) or
                                                   (old_config["service"] if old_config else None))
            if old_config:
                self.check_instance(old_config, service)
            check_pending_sui_restores(self.paths, service)
            endpoint = self.endpoint(args, service, old_config)
            token = self.binder.access_token(args, service)
            ca_file = (getattr(args, "sui_ca_file", None) or
                       (old_config["endpoint"].get("ca_file") if old_config else None))
            api = self.module.API(asdict(endpoint), token, ca_file=ca_file)
            current_settings = api.settings()
            if endpoint.port != port(current_settings["webPort"]) or endpoint.path != sui_path(
                    current_settings["webPath"]):
                raise RuntimeError("月度地址不是 S-UI 原生面板端口/路径，未安装计划。")
            replace = bool(getattr(args, "sui_new_plan", False))
            if old_state and replace and any(entry.get("status") != "complete"
                                            for entry in old_state["clients"].values()):
                raise RuntimeError("原月度账本仍有未决/未知请求；请先核查并通过菜单 10 确认，"
                                   "不能建立新计划抹去这些记录。")
            config, selected = self.fresh_config(args, api, service, endpoint, ca_file=ca_file,
                                                  old_config=old_config)
            if old_config:
                state = copy.deepcopy(old_state)
                config = self.module.reconcile_plan(old_config, state, config)
                if (any(entry["status"] != "complete" for entry in state["clients"].values()) and
                        any(client["autoReset"] or client["delayStart"] for client in selected)):
                    raise RuntimeError("未决请求存在且原生开关已改变；请先核查原请求，未重发或覆盖旧意图。")
            else:
                state = self.module.initial_state(config)
            was_enabled = self.timer_enabled()
            should_enable = old_config is None or was_enabled
            say("安装后 timer 状态：" + ("启用。" if should_enable else "保留停用，不自动恢复。"))
            if old_config and replace:
                say("这是明确更新月度计划；已完成记录及周期水位保留，旧配置和完整账本另存 root 私有备份。")
                if not confirm_yes_no("确认替换为以上新计划"):
                    say("已取消，原计划保持原样。")
                    return
            elif not confirm_yes_no("确认以上所选用户和账单计划"):
                say("已取消，没有发送用户修改请求。")
                return
            for path in (self.paths.sui_monthly_helper, self.paths.sui_monthly_service,
                         self.paths.sui_monthly_timer):
                guarded(path)
            # 确认期间若操作者停用了旧 timer，也保留最新停用状态。
            was_enabled = self.timer_enabled()
            should_enable = old_config is None or was_enabled
            units = self.units(config)
            same_files = all(path.is_file() and path.read_text("utf-8") == content for path, content in
                ((self.paths.sui_monthly_helper, MARKER + "\n" + monthly_source()),
                 (self.paths.sui_monthly_service, units[0]), (self.paths.sui_monthly_timer, units[1])))
            same_token = self.paths.sui_monthly_token.is_file() and self.paths.sui_monthly_token.read_text("utf-8").strip() == token
            if (old_config is not None and config == old_config and same_files and same_token and
                    not any(client["autoReset"] or client["delayStart"] for client in selected)):
                # 即使受管文件无需重写，也必须在确认之后再核对实际日期和
                # 原生开关。管理员在交互期间修改用户时，不能调度旧候选。
                current_selected = self.module.preflight_selected(config, api)
                if (not self.calendar_matches(config, current_selected) or
                        any(current["expiry"] != before["expiry"] for current, before in
                            zip(current_selected, selected)) or
                        any(client["autoReset"] or client["delayStart"] for client in current_selected)):
                    raise RuntimeError("确认期间用户实际到期或原生开关改变，请重新同步；未保存计划或安排补查。")
                # 本锁可能消耗 Persistent/OnBoot 事件；已核验的无变化计划也
                # 应在释放锁后补查一次。补查仍由完整账本决定跳过/回读，不能
                # 重复清零；这里不重写文件、不建备份、不重新启用停用 timer。
                self._setup_catchup = should_enable
                say("月度计划、原生开关、令牌及受管文件已与实际一致；未创建重复备份。")
                return
            begin_sui_operation(self.paths, "sui-monthly", service,
                                monthly_config=old_config, timer_enabled=was_enabled)
            snapshot = Snapshot(self.paths, "s-ui-monthly-setup")
            for path in (self.paths.state, self.paths.manager, self.paths.wrapper,
                         self.paths.sui_monthly_config, self.paths.sui_monthly_token,
                         self.paths.sui_monthly_state, self.paths.sui_monthly_receipt,
                         self.paths.sui_monthly_helper, self.paths.sui_monthly_service,
                         self.paths.sui_monthly_timer):
                snapshot.capture(path)
            save_json(snapshot.folder / "selected-users-before.json", selected)
            flags_may_have_changed = False
            try:
                service_text, timer_text = self.units(config)
                # 安装前让本机 systemd 真正解析 calendar；解析失败不会改用户。
                for calendar in monthly_calendars(config, self.module):
                    self.run(["systemd-analyze", "calendar", calendar], quiet=True, timeout=10)
                for parent in (self.paths.sui_monthly_config.parent, self.paths.sui_monthly_state.parent):
                    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    parent.chmod(0o700)
                write(self.paths.sui_monthly_helper, MARKER + "\n" + monthly_source(), 0o755)
                write(self.paths.sui_monthly_service, service_text)
                write(self.paths.sui_monthly_timer, timer_text)
                self.run(["systemd-analyze", "verify", self.paths.sui_monthly_service,
                          self.paths.sui_monthly_timer], quiet=True, timeout=20)
                # 提交原生开关之前再核对当前日期，避免操作者在确认期间修改
                # 面板有效期后，本次仍保存旧日历。仅修复已有计划允许已到期边界。
                current_selected = self.module.preflight_selected(config, api)
                if old_config is None and self.module.schedule_from_config(config).first <= self.clock():
                    raise RuntimeError("确认期间首次账单边界已到达，首次安装仍须尚未来到；未发送修改请求。")
                if (not self.calendar_matches(config, current_selected) or
                        any(current["expiry"] != before["expiry"] for current, before in
                            zip(current_selected, selected))):
                    raise RuntimeError("确认期间用户实际到期时间改变，请重新同步；未发送修改请求。")
                if (any(entry["status"] != "complete" for entry in state["clients"].values()) and
                        any(client["autoReset"] or client["delayStart"] for client in current_selected)):
                    raise RuntimeError("确认期间原生开关改变且存在未决请求；未重发或覆盖旧意图。")
                selected = current_selected
                if any(client["autoReset"] or client["delayStart"] for client in selected):
                    flags_may_have_changed = True  # 包括服务端提交后成功响应丢失的情形。
                    self.module.prepare_selected(config, api, now=self.clock(), allow_elapsed=bool(old_config))
                self.durable_token(token)
                self.module.write_private_json(self.paths.sui_monthly_config, config)
                self.module.write_private_json(self.paths.sui_monthly_state, state)
                self.module.write_private_json(self.paths.sui_monthly_receipt, {
                    "owner": "reality-site-setup", "version": VERSION, "service": service.unit,
                    "binary": str(service.binary), "db_folder": str(service.db_folder),
                    "endpoint": config["endpoint"], "backup": str(snapshot.folder),
                    "updated_at": self.clock().isoformat()})
                self.deployment.persist(settings, "s-ui-monthly")
                self.run(["systemctl", "daemon-reload"], quiet=True)
                # 首次确认安装时启用；更新连接/Token 或更换计划均保留原停用状态。
                # 锁释放后才安排一次受账本守卫保护的补查，不能在本锁内清零。
                self.run(["systemctl", "enable" if should_enable else "disable", "--now", self.TIMER],
                         quiet=True)
                active = self.run(["systemctl", "is-active", "--quiet", self.TIMER],
                                  check=False, quiet=True).returncode == 0
                if self.timer_enabled() != should_enable or active != should_enable:
                    raise RuntimeError("月度 timer 状态没有按计划保存。")
                self._setup_catchup = should_enable
            except Exception:
                failed = self.rollback_flags(api, selected, config) if flags_may_have_changed else []
                snapshot.restore()
                self.run(["systemctl", "daemon-reload"], check=False, quiet=True)
                self.run(["systemctl", "enable" if was_enabled else "disable", "--now", self.TIMER],
                         check=False, quiet=True)
                if failed:
                    say("以下用户的原生开关尚需在面板人工核查：" + ",".join(map(str, failed)))
                say("安装未完成；原配置/账本与所选用户备份：" + str(snapshot.folder))
                raise
            say("自然月计划已保存；配置安装未清零或延期，timer " +
                ("已启用。" if should_enable else "保持停用。"))
            say("查看：reality-site sui-monthly-status；停用后续任务：reality-site sui-monthly-stop")
            say("配置：" + str(self.paths.sui_monthly_config) + "；私有账本：" + str(self.paths.sui_monthly_state))

    def status(self, args=None):
        config = self.existing()
        if config is None:
            say("尚未安装本脚本的月度计划。")
            return
        say("已保存的月度计划与账本（历史记录，下面另行核对当前面板）：")
        self.run(["python3", self.paths.sui_monthly_helper, "--config",
                  self.paths.sui_monthly_config, "--status"])
        self.run(["systemctl", "list-timers", self.TIMER, "--no-pager"], check=False)
        # 状态动作也发现当前原生端口/路径，但不修改计划、用户或账本。
        # 旧 Host 仅用于补全域名；实际连接仍先核实本机 S-UI 监听所属。
        args = args or parser().parse_args(["sui-monthly-status"])
        service = self.binder.discover_service(getattr(args, "sui_service", None) or config["service"])
        endpoint = self.endpoint(args, service, config)
        if (not getattr(args, "sui_token_file", None) and not getattr(args, "sui_new_token", False) and
                not os.environ.get("SUI_API_TOKEN", "").strip()):
            self.private(self.paths.sui_monthly_token)
        token = self.binder.access_token(args, service)
        api = self.module.API(asdict(endpoint), token, ca_file=getattr(args, "sui_ca_file", None) or
                              config["endpoint"].get("ca_file"))
        actual = api.settings()
        if endpoint.port != port(actual["webPort"]) or endpoint.path != sui_path(actual["webPath"]):
            raise RuntimeError("状态查询地址与实际 S-UI 原生端口/路径不一致；未改动计划。")
        rows = api.clients()
        if not isinstance(rows, list):
            raise RuntimeError("当前 S-UI 用户库存格式不兼容；未改动计划。")
        available = set()
        say("当前 S-UI 用户库存（只读）：")
        for row in rows:
            if (not isinstance(row, dict) or isinstance(row.get("id"), bool) or
                    not isinstance(row.get("id"), int) or row["id"] < 1 or
                    not isinstance(row.get("name"), str) or row["id"] in available):
                raise RuntimeError("当前用户库存含非法或重复 ID；未改动计划。")
            available.add(row["id"])
            name = "".join(char for char in row["name"] if ord(char) >= 32 and ord(char) != 127)
            say(f"  {row['id']}: {name}")
        missing = sorted(set(config["client_ids"]) - available)
        if missing:
            say("旧计划所选用户已不存在：" + ",".join(map(str, missing)) + "；请在配置菜单按实际库存重新选择。")
        selected = self.selected(api, [value for value in config["client_ids"] if value in available])
        if selected:
            self.show_plan(config, selected)
            if not self.calendar_matches(config, selected):
                say("实际到期日期已偏离保存的账单日历；请进入月度配置菜单同步，旧任务将拒绝覆盖。")
        if asdict(endpoint) != {key: config["endpoint"][key] for key in SuiEndpoint.__dataclass_fields__}:
            say("实际 API 入口已变化；本次仅展示，进入月度配置菜单后可同步保存。")

    def stop(self):
        config = self.existing()
        if config is None:
            raise RuntimeError("没有本脚本保存的月度配置，未改动任何定时任务。")
        guarded(self.paths.sui_monthly_timer)
        if self.timer_enabled():
            service = self.binder.discover_service(config["service"])
            begin_sui_operation(self.paths, "sui-monthly", service,
                                monthly_config=config, timer_enabled=True)
        self.run(["systemctl", "disable", "--now", self.TIMER], quiet=True)
        say("已停用后续月度调度，配置/令牌/完成与未决账本保留，S-UI 服务继续运行。")
        if self.run(["systemctl", "is-active", "--quiet", self.SERVICE],
                    check=False, quiet=True).returncode == 0:
            say("已有一次月度请求正在执行，将继续完成；未强行终止或重发该请求。")

    def acknowledge(self, args):
        config = self.existing()
        if config is None:
            raise RuntimeError("尚未安装月度计划。")
        client_id = getattr(args, "sui_ack_client", None) or int(ask("待人工确认的用户 ID"))
        if client_id not in config["client_ids"]:
            raise ValueError("该用户不在此月度计划中。")
        if not getattr(args, "sui_confirm_core_applied", False):
            say("请先在面板与实际节点核实这次请求已清零、延期并应用到核心；本动作只记录确认，不再次清零。")
            if not confirm_yes_no("确认已完成上述人工核查"):
                say("已取消，未改账本。")
                return
        self.run(["python3", self.paths.sui_monthly_helper, "--config", self.paths.sui_monthly_config,
                  "--acknowledge-client", client_id, "--confirm-core-applied"])


@dataclass(frozen=True)
class DebianPackage:
    """dpkg 的完整安装记录；不把 rc（只剩配置）当作可启动内核。"""
    name: str
    version: str
    architecture: str
    status: str


def parse_dpkg_packages(text):
    """固定使用制表符和机器字段，避免解析 dpkg -l 的截断名称或本地化描述。"""
    packages = {}
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) != 4:
            raise ValueError("无法解析 dpkg 安装清单，已停止内核操作。")
        name, version, architecture, status = fields
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", name):
            raise ValueError("dpkg 返回了非法软件包名称。")
        if status in ("ii ", "hi "):
            if not re.fullmatch(r"[0-9][A-Za-z0-9.+:~\-]*", version):
                raise ValueError("dpkg 返回了非法软件包版本。")
            key = (name, architecture)
            if key in packages:
                raise ValueError("dpkg 返回了重复的软件包记录。")
            packages[key] = DebianPackage(name, version, architecture, status)
        elif status[:2] not in ("rc", "un", "pn"):
            # 半安装、待配置和其他不完整状态不能作为安全删除的前提。
            raise RuntimeError("软件包处于不完整状态：" + name + " " + status)
    return packages


def parse_apt_policy(text):
    """提取候选版本及每个版本的索引来源；/var/lib/dpkg/status 不算下载源。"""
    installed = candidate = None
    versions = {}
    current = None
    for line in text.splitlines():
        clean = line.strip()
        if clean.startswith("Installed:"):
            installed = clean.split(":", 1)[1].strip()
        elif clean.startswith("Candidate:"):
            candidate = clean.split(":", 1)[1].strip()
        else:
            match = re.fullmatch(r"(?:\*\*\*\s+)?(\S+)\s+(-?\d+)", clean)
            if match:
                current = match.group(1)
                versions.setdefault(current, [])
            elif current and re.match(r"^-?\d+\s+\S+", clean):
                source = clean.split(None, 1)[1]
                if source != "/var/lib/dpkg/status":
                    versions[current].append(source)
    if candidate in (None, "(none)"):
        raise RuntimeError("官方仓库没有可用候选版本。")
    return {"installed": None if installed in (None, "(none)") else installed,
            "candidate": candidate, "sources": versions}


def validate_official_candidate(policy, version, codename, architecture):
    """源列表已隔离，仍逐个检查计划安装版本，防止来源解析错误或发行版混入。"""
    sources = policy["sources"].get(version, [])
    if not sources:
        raise RuntimeError("无法证明计划版本来自当前 Debian 官方索引：" + version)
    allowed = {
        ("https://deb.debian.org/debian", codename + "/main"),
        ("https://deb.debian.org/debian", codename + "-updates/main"),
        ("https://security.debian.org/debian-security", codename + "-security/main"),
    }
    for source in sources:
        fields = source.split()
        if (len(fields) != 4 or fields[3] != "Packages" or
                (fields[0].rstrip("/"), fields[1]) not in allowed or
                fields[2] != architecture):
            raise RuntimeError("计划版本含非当前发行版的官方源：" + source)


def parse_apt_simulation(text):
    """只解析 apt 模拟产生的具体 dpkg 操作；汇总中的 autoremove 提示不执行。"""
    installs, removals, configurations = {}, {}, {}
    package_name = r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?"
    for line in text.splitlines():
        if re.match(r"^(Inst|Conf|Remv|Purg)\b", line):
            match = re.match(r"^(Inst|Conf|Remv|Purg)\s+(" + package_name + r")(?:\s|$)", line)
            if not match:
                raise ValueError("无法解析 apt 模拟操作：" + line)
            action, name = match.groups()
            if action in ("Remv", "Purg"):
                old = re.search(r"\[([^\]\s]+)\]", line)
                if name in removals:
                    raise ValueError("apt 模拟清单含重复删除。")
                removals[name] = old.group(1) if old else None
            else:
                new = re.search(r"\((\S+)", line)
                if not new:
                    raise ValueError("apt 模拟清单缺少计划版本。")
                target = installs if action == "Inst" else configurations
                if name in target:
                    raise ValueError("apt 模拟清单含重复安装/配置。")
                target[name] = new.group(1)
    return {"installs": installs, "removals": removals, "configurations": configurations}


def validate_apt_transaction(text, expected):
    """执行前的 APT Version 3 守卫；apt 持有事务锁后才会调用此检查。

    模拟会关闭锁，因此不能仅凭较早的模拟结果就无条件 apt purge -y。
    守卫检查 apt 实际交给 dpkg 的整个操作清单：名字、架构、旧版本、
    新版本都必须与操作者已审阅的计划一致。它只添加安全检查，不清除
    系统原有 APT 钩子，也不替代 Debian 的 initramfs/引导器原生钩子。
    """
    lines = text.splitlines()
    if not lines or lines[0] != "VERSION 3":
        raise RuntimeError("APT 未提供 Version 3 事务信息，拒绝执行。")
    try:
        separator = lines.index("", 1)
    except ValueError as error:
        raise RuntimeError("APT 事务信息缺少配置结束标记。") from error
    seen_install, seen_remove = set(), set()
    for line in lines[separator + 1:]:
        if not line:
            continue
        fields = line.split()
        if len(fields) != 9:
            raise RuntimeError("APT 事务信息字段数量异常。")
        name, old, old_arch, old_multi, direction, new, new_arch, new_multi, action = fields
        if direction not in ("<", ">", "="):
            raise RuntimeError("APT 事务包含异常版本方向：" + name)
        if action == "**REMOVE**":
            record = expected["removals"].get(name)
            if (record is None or [old, old_arch] != record or new != "-" or new_arch != "-" or
                    direction != ">"):
                raise RuntimeError("APT 事务包含计划外删除或版本改变：" + name)
            if name in seen_remove:
                raise RuntimeError("APT 事务包含重复删除：" + name)
            seen_remove.add(name)
        elif action == "**CONFIGURE**":
            record = expected["installs"].get(name)
            if direction == ">" or record is None or [new, new_arch] != record["new"]:
                raise RuntimeError("APT 事务包含计划外配置：" + name)
        else:
            record = expected["installs"].get(name)
            if (direction == ">" or not action.endswith(".deb") or record is None or
                    [old, old_arch] != record["old"] or [new, new_arch] != record["new"]):
                raise RuntimeError("APT 事务包含计划外安装或版本改变：" + name)
            if name in seen_install:
                raise RuntimeError("APT 事务包含重复安装：" + name)
            seen_install.add(name)
    if seen_install != set(expected["installs"]) or seen_remove != set(expected["removals"]):
        raise RuntimeError("APT 实际事务与已确认的完整计划不一致。")


def kernel_release(package):
    """版本化 image 才是清理对象；linux-image-amd64 等元包永远不匹配。"""
    match = re.fullmatch(r"linux-image-(\d[A-Za-z0-9.+~\-]*?)(?:-unsigned)?", package)
    return match.group(1) if match else None


def kernel_flavor(release, architecture):
    # 按最长后缀匹配，支持 Debian 12 的 6.1.0-XX 命名和 Debian 13 的新 ABI 命名。
    flavors = {
        "amd64": ("cloud-amd64", "rt-amd64", "amd64"),
        "arm64": ("cloud-arm64", "rt-arm64", "arm64"),
        "i386": ("686-pae", "686"),
        "armhf": ("armmp-lpae", "armmp"),
        "ppc64el": ("powerpc64le",),
        "s390x": ("s390x",),
        "riscv64": ("riscv64",),
    }
    for flavor in flavors.get(architecture, ()):
        if release.endswith("-" + flavor):
            return flavor
    raise RuntimeError("无法自动识别当前 Debian 内核风格，请用 --kernel-package 指定官方 image 元包。")


def kernel_meta_dependencies(text):
    """读取元包的直接版本化内核依赖；复杂替代依赖交给操作者明确核查。

    元包候选未变化也可能有同 ABI 的 image/headers 补丁，必须独立检查
    这些包的官方候选。通用依赖仍交给 apt 求解，不主动更新无关包。
    """
    fields, active = {}, None
    for line in text.splitlines():
        if line[:1].isspace() and active:
            fields[active] += " " + line.strip()
        elif ":" in line:
            active, value = line.split(":", 1)
            fields[active] = value.strip()
        else:
            active = None
    output = set()
    for field in ("Depends", "Pre-Depends"):
        for group in fields.get(field, "").split(","):
            if re.search(r"\blinux-(?:image|headers)-\d", group):
                if "|" in group:
                    raise RuntimeError("内核元包含替代内核依赖，停止自动选择。")
                match = re.match(r"\s*(linux-(?:image|headers)-\d[A-Za-z0-9.+~\-]*)"
                                 r"(?:\s*\([^()]+\))?\s*$", group)
                if not match:
                    raise RuntimeError("无法唯一解析内核元包的版本化依赖。")
                output.add(match.group(1))
    if not output:
        raise RuntimeError("官方候选不是可识别的内核元包，未找到版本化内核依赖。")
    return sorted(output)


class KernelManager:
    """独立内核维护动作，不加载 BBR、不写 sysctl、不改变 Swap，不自动重启。"""
    DPKG_FORMAT = "${Package}\t${Version}\t${Architecture}\t${db:Status-Abbrev}\n"
    SAFETY_OPTIONS = [
        "-o", "APT::Get::AutomaticRemove=false",
        "-o", "APT::Get::AllowUnauthenticated=false",
        "-o", "Acquire::AllowInsecureRepositories=false",
        "-o", "Acquire::AllowDowngradeToInsecureRepositories=false",
        "-o", "APT::Get::allow-Downgrades=false",
        "-o", "APT::Get::allow-Change-Held-Packages=false",
        "-o", "APT::Get::allow-Remove-Essential=false",
    ]

    def __init__(self, paths=None, runner=run, confirmer=ask):
        self.paths = paths or Paths()
        self.run = runner
        self.confirm = confirmer

    def environment(self):
        values = {}
        for line in self.paths.at("/etc/os-release").read_text("utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                key, value = line.split("=", 1)
                # 使用 shlex 解引号，不执行 os-release 中的 shell 表达式。
                parsed = shlex.split(value)
                values[key] = parsed[0] if len(parsed) == 1 else ""
        codename = values.get("VERSION_CODENAME", "")
        if values.get("ID") != "debian" or not re.fullmatch(r"[a-z]+", codename):
            raise RuntimeError("内核维护仅支持带 VERSION_CODENAME 的 Debian 官方发行版。")
        container = self.run(["systemd-detect-virt", "--container"], check=False, quiet=True)
        if container.returncode == 0 and container.stdout.strip() not in ("", "none"):
            raise RuntimeError("容器共享宿主内核，已停止内核维护。")
        architecture = self.run(["dpkg", "--print-architecture"], quiet=True).stdout.strip()
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", architecture):
            raise RuntimeError("无法识别 dpkg 系统架构。")
        current = self.run(["uname", "-r"], quiet=True).stdout.strip()
        if not re.fullmatch(r"\d[A-Za-z0-9.+~\-]*", current):
            raise RuntimeError("无法识别当前运行内核。")
        audit = self.run(["dpkg", "--audit"], quiet=True)
        if audit.stdout.strip() or audit.stderr.strip():
            raise RuntimeError("dpkg 状态不完整，请先检查原生包管理状态：\n" + audit.stdout + audit.stderr)
        packages = parse_dpkg_packages(self.run(["dpkg-query", "-W", "-f=" + self.DPKG_FORMAT],
                                               quiet=True).stdout)
        held = set(self.run(["apt-mark", "showhold"], quiet=True).stdout.split())
        automatic = set(self.run(["apt-mark", "showauto"], quiet=True).stdout.split())
        return {"codename": codename, "architecture": architecture,
                "current": current, "packages": packages, "held": held, "automatic": automatic}

    def compare(self, left, right):
        """让 dpkg 处理 epoch、~、ABI 等 Debian 版本语义，不能用字符串排序。"""
        if left == right:
            return 0
        result = self.run(["dpkg", "--compare-versions", left, "lt", right], check=False, quiet=True)
        if result.returncode not in (0, 1):
            raise RuntimeError("dpkg 无法比较内核版本。")
        return -1 if result.returncode == 0 else 1

    def image_evidence(self, release, current):
        """验证本地启动材料与可见引导条目；真实启动成功仍需操作者重启验证。"""
        boot = self.paths.at("/boot")
        images = [boot / ("vmlinuz-" + release), boot / ("vmlinux-" + release)]
        image_ok = any(p.is_file() and p.stat().st_size > 0 for p in images)
        initrd = boot / ("initrd.img-" + release)
        modules = self.paths.at("/lib/modules") / release
        modules_ok = modules.is_dir() and any((modules / name).is_file()
                                              for name in ("modules.dep", "modules.dep.bin"))
        if not (image_ok and initrd.is_file() and initrd.stat().st_size > 0 and modules_ok):
            return False, "内核镜像、initramfs 或 modules 索引不完整"
        if release == current:
            return True, "正在运行且本地启动材料完整"
        grub = boot / "grub/grub.cfg"
        entries = ([grub] if grub.is_file() else []) + list((boot / "loader/entries").glob("*.conf"))
        pattern = r"(?:vmlinuz-|vmlinux-)" + re.escape(release) + r"(?![A-Za-z0-9.+~\-])"
        if any(re.search(pattern, entry.read_text("utf-8", errors="replace")) for entry in entries):
            return True, "启动材料完整且有可见 GRUB/BLS 条目"
        return False, "未找到可验证的 GRUB/BLS 启动条目"

    @contextmanager
    def official_apt(self, environment):
        """只在临时目录下载官方索引和包，不改写系统的源、pin、缓存或索引。

        显式使用 Debian archive keyring 校验官方发行版/updates/security。
        不加入 backports、testing、第三方内核；每次查询都刷新独立索引。
        元包与其必要依赖仍安装进真实 dpkg 数据库，保留正常 apt/dpkg 日志。
        """
        keyring = self.paths.at("/usr/share/keyrings/debian-archive-keyring.gpg")
        if not keyring.is_file():
            raise RuntimeError("缺少 Debian 官方 archive keyring，请先用系统包管理器核查。")
        with tempfile.TemporaryDirectory(prefix="reality-site-kernel-apt-") as folder:
            root = Path(folder)
            root.chmod(0o755)  # 让 apt 的 _apt 下载用户可穿过目录，仍由 root 控制写入。
            lists, cache = root / "lists", root / "cache"
            for path in (lists, cache):
                path.mkdir(mode=0o755)
            source, preferences = root / "sources.list", root / "preferences"
            codename, architecture = environment["codename"], environment["architecture"]
            write(preferences, "")
            qualifier = "[arch=" + architecture + " signed-by=" + str(keyring) + "]"
            write(source, "\n".join([
                f"deb {qualifier} https://deb.debian.org/debian {codename} main",
                f"deb {qualifier} https://deb.debian.org/debian {codename}-updates main",
                f"deb {qualifier} https://security.debian.org/debian-security {codename}-security main",
            ]) + "\n")
            options = [*self.SAFETY_OPTIONS,
                "-o", "Dir::Etc::sourcelist=" + str(source),
                "-o", "Dir::Etc::sourceparts=-",
                "-o", "Dir::Etc::preferences=" + str(preferences),
                "-o", "Dir::Etc::preferencesparts=-",
                "-o", "Dir::State::lists=" + str(lists),
                "-o", "Dir::Cache=" + str(cache),
                "-o", "APT::Default-Release=",
                "-o", "Acquire::Languages=none",
                "-o", "Acquire::Check-Valid-Until=true",
                "-o", "APT::Update::Error-Mode=any"]
            self.run(["apt-get", *options, "update"], quiet=True, timeout=600)
            yield options

    def metapackages(self, environment, requested=None):
        native = environment["architecture"]
        flavor = kernel_flavor(environment["current"], native) if not requested else None
        image = requested or "linux-image-" + flavor
        if not re.fullmatch(r"linux-image-[a-z][a-z0-9-]*", image):
            raise ValueError("--kernel-package 必须是官方 image 元包，例如 linux-image-amd64。")
        names = [image]
        headers = image.replace("linux-image-", "linux-headers-", 1)
        packages = environment["packages"]
        # 原来有 headers 元包，或存在 DKMS 时一并维护对应 headers，避免丢掉构建入口。
        if (headers, native) in packages or ("dkms", "all") in packages or ("dkms", native) in packages:
            names.append(headers)
        if any(name in environment["held"] or name + ":" + native in environment["held"] for name in names):
            raise RuntimeError("内核元包已被 apt-mark hold；保留该策略，停止升级。")
        return names

    def policy(self, options, name):
        result = self.run(["apt-cache", *options, "policy", name], quiet=True)
        return parse_apt_policy(result.stdout)

    def package_architecture(self, options, name, version):
        text = self.run(["apt-cache", *options, "show", name + "=" + version], quiet=True).stdout
        architectures = set(re.findall(r"^Architecture:\s*(\S+)$", text, re.M))
        if len(architectures) != 1:
            raise RuntimeError("无法唯一确定计划安装包的架构：" + name)
        return architectures.pop()

    def upgrade_plan(self, environment, options, requested=None):
        pins, candidates = [], {}
        metas = self.metapackages(environment, requested)
        for name in metas:
            policy = self.policy(options, name)
            version = policy["candidate"]
            validate_official_candidate(policy, version, environment["codename"], environment["architecture"])
            candidates[name] = policy
            comparison = self.compare(policy["installed"], version) if policy["installed"] else -1
            if comparison < 0:
                pins.append(name + "=" + version)
            if comparison <= 0:
                metadata = self.run(["apt-cache", *options, "show", name + "=" + version], quiet=True).stdout
                for dependency in kernel_meta_dependencies(metadata):
                    child = self.policy(options, dependency)
                    candidates[dependency] = child
                    candidate = child["candidate"]
                    validate_official_candidate(child, candidate, environment["codename"], environment["architecture"])
                    if child["installed"] is None or self.compare(child["installed"], candidate) < 0:
                        if dependency in environment["held"] or \
                                dependency + ":" + environment["architecture"] in environment["held"]:
                            raise RuntimeError("版本化内核包已被 hold，停止升级：" + dependency)
                        pin = dependency + "=" + candidate
                        if pin not in pins:
                            pins.append(pin)
        # 这里没有根据 uname 主版本或 BBR 是否启用提前返回：官方候选检查永远独立。
        if not pins:
            return {"pins": [], "candidates": candidates, "installs": {},
                    "removals": {}, "configurations": {}, "restore_auto": [],
                    "transaction": {"installs": {}, "removals": {}}}
        simulation = self.run(["apt-get", *options, "--simulate", "--no-remove",
                               "--no-install-recommends", "install", *pins], quiet=True)
        plan = parse_apt_simulation(simulation.stdout)
        if plan["removals"]:
            raise RuntimeError("内核升级模拟要求删除软件包，已停止。")
        transaction = {"installs": {}, "removals": {}}
        for name, version in plan["installs"].items():
            bare = name.split(":", 1)[0]
            policy = self.policy(options, name)
            validate_official_candidate(policy, version, environment["codename"], environment["architecture"])
            architecture = self.package_architecture(options, name, version)
            if architecture not in ("all", environment["architecture"]):
                raise RuntimeError("升级模拟包含非本机架构软件包：" + name)
            old = environment["packages"].get((bare, architecture))
            if old and self.compare(old.version, version) > 0:
                raise RuntimeError("升级模拟包含降级软件包：" + name)
            if bare in transaction["installs"]:
                raise RuntimeError("升级模拟包含同名不同架构，停止自动维护。")
            transaction["installs"][bare] = {"old": [old.version, old.architecture] if old else ["-", "-"],
                                               "new": [version, architecture]}
        if (not plan["installs"] or
                any(pin.split("=", 1)[0] not in transaction["installs"] for pin in pins) or
                any(name not in plan["installs"] for name in plan["configurations"])):
            raise RuntimeError("升级模拟缺少计划内核包操作或包含无关的待配置包。")
        # apt install 明确列出的包会变为 manual。恢复原来为 auto 的包，以及
        # 新增的版本化依赖；新元包保持 manual，原有 manual 内核也保持 manual。
        explicit = {pin.split("=", 1)[0] for pin in pins}
        restore_auto = [name for name in explicit if name in environment["automatic"] or
                        name + ":" + environment["architecture"] in environment["automatic"] or
                        (name not in metas and not any(record.name == name
                         for record in environment["packages"].values()))]
        return dict(plan, pins=pins, candidates=candidates, transaction=transaction,
                    restore_auto=sorted(restore_auto))

    @contextmanager
    def transaction_guard(self, expected):
        """临时守卫由 root 写入；最终 apt 事务匹配失败时在调用 dpkg 之前退出。"""
        with tempfile.TemporaryDirectory(prefix="reality-site-kernel-guard-") as folder:
            root = Path(folder)
            manifest, guard, source = root / "plan.json", root / "guard.py", root / "manager.py"
            save_json(manifest, expected)
            write(source, Path(__file__).read_text("utf-8"), 0o600)
            write(guard, """#!/usr/bin/env python3
import json, sys
from manager import validate_apt_transaction
try:
    with open(sys.argv[1], encoding="utf-8") as file:
        validate_apt_transaction(sys.stdin.read(), json.load(file))
except Exception as error:
    print("内核事务守卫拒绝执行：" + str(error), file=sys.stderr)
    sys.exit(1)
""", 0o755)
            command = shlex.join([str(guard), str(manifest)])
            # apt 2.6 根据命令的第一个空格前缀查询 Tools::Options。
            # 使用本次专属 guard 路径，避免改变系统其他 Python 钩子的协议。
            option_key = command.split(" ", 1)[0]
            config = root / "guard.conf"
            write(config, "DPkg {\n  Pre-Install-Pkgs { " + nginx_quote(command) + "; };\n" +
                  "  Tools { Options { " + nginx_quote(option_key) +
                  ' { Version "3"; InfoFD "0"; }; }; };\n};\n', 0o600)
            yield ["-c", str(config)]

    def print_environment(self, environment):
        say("Debian " + environment["codename"] + " / " + environment["architecture"] +
            "；当前运行内核：" + environment["current"])
        for key in ("net.ipv4.tcp_congestion_control", "net.core.default_qdisc"):
            result = self.run(["sysctl", "-n", key], check=False, quiet=True)
            say(key + " = " + (result.stdout.strip() if result.returncode == 0 else "读取失败"))

    def upgrade(self, *, apply=False, requested=None, check_only=False):
        environment = self.environment()
        self.print_environment(environment)
        say("正在查询当前发行版的 Debian 官方内核候选……")
        with self.official_apt(environment) as options:
            plan = self.upgrade_plan(environment, options, requested)
            for name, policy in plan["candidates"].items():
                say(name + "：已安装 " + str(policy["installed"] or "无") + "；官方候选 " + policy["candidate"])
            if not plan["pins"]:
                say("当前发行版的官方元包没有更高候选版本，保留现状。")
                return False
            say("计划安装/升级的全部软件包（含元包必要依赖）：")
            for name, record in sorted(plan["transaction"]["installs"].items()):
                say("  " + name + ": " + record["old"][0] + " → " + record["new"][0] +
                    " [" + record["new"][1] + "]")
            if check_only or not apply:
                say("已完成查询与模拟。实际安装请运行 kernel-upgrade --apply。")
                return False
            if not confirm_yes_no("确认执行以上完整内核升级计划", asker=self.confirm):
                say("已取消内核升级。")
                return False
            # 确认后再次获取 dpkg 状态；若别的包管理进程改变了状态，重新审阅而非追赶执行。
            if self.environment() != environment:
                raise RuntimeError("确认期间系统包状态已改变，请重新运行并审阅升级计划。")
            begin_host_operation(self.paths)
            with self.transaction_guard(plan["transaction"]) as guard:
                self.run(["apt-get", *guard, *options, "--no-remove", "--no-install-recommends",
                          "-y", "install", *plan["pins"]], timeout=None, live=True,
                         env_overrides={"NEEDRESTART_MODE": "l"})
            if plan["restore_auto"]:
                self.run(["apt-mark", "auto", *plan["restore_auto"]], quiet=True)
        after = self.environment()
        for name, record in plan["transaction"]["installs"].items():
            installed = after["packages"].get((name, record["new"][1]))
            if installed is None or installed.version != record["new"][0]:
                raise RuntimeError("内核事务后包版本核验失败：" + name)
            release = kernel_release(name)
            if release:
                ready, reason = self.image_evidence(release, after["current"])
                if not ready:
                    raise RuntimeError("内核包已安装，但启动核验未通过：" + release + "；" + reason +
                                       "。保留现有内核，请先检查引导器。")
        say("官方内核包安装及本地启动材料核验完成；当前仍运行 " + after["current"] + "。")
        say("请在合适的维护时间手动重启，再核验 uname -r 和业务。")
        return True

    def cleanup_plan(self, environment):
        packages, native, current = environment["packages"], environment["architecture"], environment["current"]
        images = [record for record in packages.values() if kernel_release(record.name)
                  and record.architecture == native]
        releases = {kernel_release(record.name) for record in images}
        if current not in releases:
            raise RuntimeError("当前运行内核没有匹配的已安装 Debian image 包，停止自动清理。")
        evidence = {release: self.image_evidence(release, current) for release in releases}
        protected = {current: {"当前运行内核"}}
        ready_by_flavor = {}
        for release in releases:
            if not evidence[release][0]:
                protected.setdefault(release, set()).add(evidence[release][1] + "，保守保留")
                continue
            try:
                flavor = kernel_flavor(release, native)
            except RuntimeError:
                protected.setdefault(release, set()).add("内核风格无法识别，保守保留")
                continue
            ready_by_flavor.setdefault(flavor, []).append(release)
        # 每个已经安装的风格都保留最新和至少一个旧回退；当前运行版本另外保护。
        # 只有一个可验证版本的风格不能自动清理，避免人为制造“没有回退”的状态。
        for flavor, candidates in ready_by_flavor.items():
            ordered = sorted(candidates, key=cmp_to_key(self.compare), reverse=True)
            for index, release in enumerate(ordered[:2]):
                protected.setdefault(release, set()).add("最新可验证启动内核" if index == 0 else "旧回退内核")
            if len(ordered) < 2:
                for release in releases:
                    if release.endswith("-" + flavor):
                        protected.setdefault(release, set()).add("该风格缺少可验证旧回退，暂停清理")
        for record in images:
            release = kernel_release(record.name)
            associated = (record.name, "linux-headers-" + release)
            if any(name in environment["held"] or name + ":" + native in environment["held"]
                   for name in associated):
                protected.setdefault(release, set()).add("对应 image/headers 已被 hold")
        removals = {}
        for record in packages.values():
            release = kernel_release(record.name)
            if release is None and record.name.startswith("linux-headers-"):
                release = record.name[len("linux-headers-"):]
            if record.architecture == native and release in releases and release not in protected:
                removals[record.name] = [record.version, record.architecture]
        return {"protected": protected, "removals": removals}

    def cleanup(self, *, apply=False):
        environment = self.environment()
        self.print_environment(environment)
        plan = self.cleanup_plan(environment)
        say("保留的内核及原因（所有内核元包、共享 headers/kbuild 同样保留）：")
        for release, reasons in sorted(plan["protected"].items()):
            say("  " + release + "：" + "；".join(sorted(reasons)))
        names = sorted(plan["removals"])
        if not names:
            say("没有满足保护条件的旧内核软件包可删除。")
            return False
        simulation = self.run(["apt-get", *self.SAFETY_OPTIONS, "--simulate", "purge", *names], quiet=True)
        actual = parse_apt_simulation(simulation.stdout)
        if (actual["installs"] or actual["configurations"] or
                set(actual["removals"]) != set(names) or
                any(actual["removals"][name] != plan["removals"][name][0] for name in names)):
            raise RuntimeError("apt purge 模拟包含计划外删除/安装/配置或版本变化，已停止。")
        say("apt 模拟将精确 purge 以下旧内核软件包：")
        for name in names:
            say("  " + name + " " + plan["removals"][name][0] + " [" + plan["removals"][name][1] + "]")
        if not apply:
            say("这是预演。实际删除请运行 kernel-cleanup --apply，并审阅后确认。")
            return False
        if not confirm_yes_no("确认清理以上完整旧内核包列表", asker=self.confirm):
            say("已取消旧内核清理。")
            return False
        refreshed = self.environment()
        if refreshed != environment or self.cleanup_plan(refreshed) != plan:
            raise RuntimeError("确认期间系统包或启动材料已改变，请重新运行并审阅清理计划。")
        begin_host_operation(self.paths)
        with self.transaction_guard({"installs": {}, "removals": plan["removals"]}) as guard:
            self.run(["apt-get", *guard, *self.SAFETY_OPTIONS, "-y", "purge", *names], timeout=None, live=True,
                     env_overrides={"NEEDRESTART_MODE": "l"})
        after = self.environment()
        if any((name, native) in after["packages"] for name, (_, native) in plan["removals"].items()):
            raise RuntimeError("清理后仍存在计划删除的软件包，请核查 apt/dpkg 输出。")
        for release in plan["protected"]:
            if not any(kernel_release(record.name) == release for record in after["packages"].values()):
                raise RuntimeError("清理后保护内核的软件包核验失败：" + release)
        say("已完成精确旧内核清理；当前、最新、旧回退和元包保留。")
        return True


def fetch(url, destination):
    request = urllib.request.Request(url, headers={"User-Agent": "Reality-Site-Setup/" + VERSION})
    with urllib.request.urlopen(request, timeout=60) as response, Path(destination).open("wb") as output:
        total = 0
        while True:
            piece = response.read(65536)
            if not piece:
                break
            total += len(piece)
            if total > 32 * 1024 * 1024:
                raise ValueError("安装器下载内容超过预期大小。")
            output.write(piece)


def require_system():
    if platform.system() != "Linux" or os.geteuid() != 0:
        raise RuntimeError("请在 Debian/Ubuntu 服务器上使用 root 执行。")
    if not Path("/proc/1/comm").is_file() or Path("/proc/1/comm").read_text().strip() != "systemd":
        raise RuntimeError("需要使用 systemd 的 Debian/Ubuntu。")
    if not shutil.which("apt-get"):
        raise RuntimeError("当前脚本支持 Debian/Ubuntu 的 apt 软件包。")


def parser():
    result = argparse.ArgumentParser(description="精简 OpenList + acme.sh + Nginx + S-UI 管理 + 系统设置与独立网络测试调优")
    result.add_argument("action", nargs="?", default="menu", choices=[
        "menu", "site", "acme", "nginx", "status", "ports", "hostname", "timezone-shanghai",
        "kernel-check", "kernel-upgrade", "kernel-cleanup",
        "sui-route", "sui-route-remove", "sui-youtube", "sui-youtube-remove",
        "sui-panel-off", "sui-panel-on", "sui-monthly-menu", "sui-monthly-setup",
        "sui-monthly-status", "sui-monthly-stop", "sui-monthly-acknowledge", "sui-socks", "network-tune",
        "dns-unlock", "dns-normal", "github-ipv6-enable", "github-ipv6-disable", "ipv6-allocate", "backup-restore"])
    result.add_argument("--domain", help="网站域名与 REALITY SNI")
    result.add_argument("--email", help="ACME 账户邮箱")
    result.add_argument("--hostname", type=system_hostname, help="新静态/瞬态主机名；仅用于 hostname 动作，未提供时交互输入")
    result.add_argument("--site-port", type=port, help="OpenList 回环端口，默认 5244")
    result.add_argument("--reality-port", type=port, help="REALITY 回环端口，默认 1443")
    result.add_argument("--tls-port", type=port, help="Nginx 本机 TLS 端口，默认 8443")
    result.add_argument("--legacy-port", type=port, help="原有 Nginx HTTPS 复用后端，默认 9443")
    result.add_argument("--sni-backend", action="append", help="其他 TLS 服务映射，例如 app.example.com=127.0.0.1:9444，可重复")
    result.add_argument("--remove-sni-backend", action="append", help="移除一条手工 SNI 映射，填写域名，可重复")
    result.add_argument("--apply", action="store_true", help="实际执行内核升级/清理；先显示完整计划并要求确认")
    result.add_argument("--kernel-package", help="官方 image 元包，例如 linux-image-amd64；仅用于内核检查/升级")
    result.add_argument("--sui-service", type=sui_unit, help="已运行 S-UI 的 systemd 服务名；多实例或重命名时明确指定")
    result.add_argument("--sui-url", help="现有 S-UI 原生面板完整地址，保留原协议、端口和路径")
    result.add_argument("--sui-connect", help="覆盖实际连接的本机 IP；自动发现跟随原生 webListen，只接受本机接口地址")
    result.add_argument("--sui-token-file", help="root 所有且权限 0600 的完整 API 令牌文件；也可用 SUI_API_TOKEN")
    result.add_argument("--sui-new-token", action="store_true", help="跳过已保存令牌和环境令牌，重新隐藏输入；不与 --sui-token-file 混用")
    result.add_argument("--sui-ca-file", help="仅用于验证现有 S-UI API HTTPS 的 CA 文件；新证书始终验证系统 CA")
    result.add_argument("--sui-api-insecure", action="store_true", help="明确允许本机旧 API 自签名/过期证书；不用于新 HTTPS 验收")
    result.add_argument("--sui-client-ids", help="月度计划所选用户 ID，例如 1,3；未提供时交互，回车全选实时列表")
    result.add_argument("--sui-first-reset", help="本期已付截至日/首次重置时间，例如 2026-12-20T00:00:00")
    result.add_argument("--sui-timezone", help="自然月账单的 IANA 时区，交互默认 Asia/Shanghai")
    result.add_argument("--sui-anchor-day", type=int, help="原始账单日号 1–31，短月取月底但保持原号")
    result.add_argument("--sui-reenable", choices=["yes", "no"], help="到期后是否重新启用所选停用用户；yes 包括手动停用")
    result.add_argument("--sui-new-plan", action="store_true", help="明确重新审核月度日历，保留并备份旧账本，最后使用 y/n 确认")
    result.add_argument("--sui-ack-client", type=int, help="人工核查后确认一个已观察到提交的月度未决用户 ID")
    result.add_argument("--sui-confirm-core-applied", action="store_true", help="明确表示已人工核实本次月度请求及核心状态")
    result.add_argument("--sui-inbound-tags", help="回国屏蔽或 YouTube 路由的代理入站 tag；未提供时交互，回车全选实时列表")
    result.add_argument("--sui-probe-outbound", help="连通性检测使用的现有 direct 出站 tag")
    result.add_argument("--sui-probe-domains", help="额外允许的精确检测域名，多个用逗号分隔；不接受整个域名后缀")
    result.add_argument("--sui-route-checker", help="可选已安装的同版本 sing-box 绝对路径，用于新增规则片段语法检查")
    result.add_argument("--sui-music-outbound", help="YouTube 配置中 Music 使用的现有无 detour direct 出站 tag")
    result.add_argument("--sui-youtube-outbound", help="YouTube 使用的现有 Direct 或代理出站 tag；代理出口位置需自行确认")
    result.add_argument("--sui-youtube-app", choices=["youtube", "music"],
                        help="仅配置所选应用的出站；缺少时直接 CLI 保留同时配置两者的行为")
    result.add_argument("--dns-servers", help="DNS 动作的完整新 IPv4/IPv6 上游列表，逗号分隔；缺少时交互输入")
    result.add_argument("--dns-interface", help="DNS 动作要修改的当前默认路由接口；多默认路由时须明确选择")
    result.add_argument("--dns-sui", action="store_true", help="明确同时修改 S-UI 核心 DNS；默认 DNS 菜单只修改系统 DNS")
    result.add_argument("--dns-sui-tags", help="启用 --dns-sui 时修改的现有核心 DNS server tag；缺少时回车全选实时列表")
    result.add_argument("--ipv6-interface", help="IPv6 分配的实际网卡；缺少时读取出口与 Preferred 地址，多个候选才询问")
    result.add_argument("--ipv6-prefix", help="服务商允许使用的完整公网 /64；缺少时从原生接口检测，仍需最终确认权限")
    result.add_argument("--ipv6-address", help="IPv6 分配起始地址；缺少时交互输入，回车选择当前前缀内的空闲地址")
    result.add_argument("--ipv6-count", type=int, help="本次连续分配数量 1–32；缺少时交互，默认 1，累计最多管理 256 个")
    result.add_argument("--socks-listen", help="SOCKS5 本机监听 IP；未提供时交互，默认 127.0.0.1")
    result.add_argument("--socks-port", type=port, help="SOCKS5 独立 TCP 端口；未提供时交互，默认 1080")
    result.add_argument("--socks-tag", help="新 SOCKS5 入站唯一标签；未提供时交互")
    result.add_argument("--socks-username", help="新专用 S-UI 用户名，同时作为 SOCKS5 认证用户名")
    result.add_argument("--socks-server", help="SOCKS5 客户端连接地址，填写域名或 IP；未提供时交互")
    result.add_argument("--socks-password-file", help="新 SOCKS5 密码的 root/0600 普通私有文件；未提供时隐藏输入两次")
    result.add_argument("--tune-vps-mbps", type=float, help="VPS 带宽上限，单位 Mbps；仅用于 network-tune")
    result.add_argument("--tune-down-mbps", type=float, help="本地宽带下行上限，单位 Mbps；仅用于 network-tune")
    result.add_argument("--tune-up-mbps", type=float, help="本地宽带上行上限，单位 Mbps；仅用于 network-tune")
    result.add_argument("--tune-devices", type=int, help="预计同时使用的设备数；仅用于 network-tune")
    result.add_argument("--tune-address4", help="供配套客户端连接的本机公网 IPv4；仅用于 network-tune")
    result.add_argument("--tune-address6", help="供配套客户端连接的本机公网 IPv6；仅用于 network-tune")
    result.add_argument("--tune-seconds", type=int, help="单项测试秒数 5–30，未提供时为 10；仅用于 network-tune")
    result.add_argument("--tune-join-timeout", type=int, help="等待配套客户端加入的秒数 30–900，未提供时为 300；仅用于 network-tune")
    result.add_argument("--tune-no-swap", action="store_true", help="不新增 Swap；仅用于 network-tune")
    result.add_argument("--tune-skip-compare", action="store_true", help="跳过候选算法比较；仅用于 network-tune")
    result.add_argument("--tune-dry-run", action="store_true", help="只测试并生成报告，不应用持久调优；仅用于 network-tune")
    result.add_argument("--tune-no-fallback", action="store_true", help="不复测参考脚本的缓冲备选；仅用于 network-tune")
    result.add_argument("--version", action="version", version=VERSION)
    return result


def route_guard_module():
    """从单文件中的完整源码加载路由助手，维护源码运行时读取同目录文件。"""
    name = "reality_site_route_guard"
    if name in sys.modules:
        return sys.modules[name]
    source = ROUTE_GUARD_SOURCE or Path(__file__).with_name("sui-route-guard.py").read_text("utf-8")
    module = types.ModuleType(name)
    module.__file__ = str(Path(__file__).with_name("sui-route-guard.py"))
    # dataclass 等标准库需要先能找到模块身份；失败时移除未完整初始化的模块。
    sys.modules[name] = module
    try:
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def install_sui_route_guard(deployment, settings, args):
    """交给独立助手管理所选代理入站规则；不对全机防火墙或账号进行修改。"""
    return route_guard_module().RouteGuard(deployment, sys.modules[__name__]).setup(settings, args)


def youtube_module():
    """完整加载媒体路由助手，并显式注入同版本的事务/回执实现。"""
    source = YOUTUBE_SOURCE or Path(__file__).with_name("sui-youtube.py").read_text("utf-8")
    if not source.strip():
        raise RuntimeError("YouTube 路由助手源码为空，未修改配置。")
    name = "reality_site_youtube_" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__file__ = str(Path(__file__).with_name("sui-youtube.py"))
        module.__dict__["GUARD_MODULE"] = route_guard_module()
        sys.modules[name] = module
        try:
            exec(compile(source, module.__file__, "exec"), module.__dict__)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def bundled_helper(constant, filename, dependencies=None):
    """只加载完整内嵌的固定模块；按源码和依赖指纹缓存，拒绝空助手。"""
    source = globals()[constant] or Path(__file__).with_name(filename).read_text("utf-8")
    if not source.strip():
        raise RuntimeError(filename + " 助手源码为空，未执行操作。")
    dependencies = dependencies or {}
    material = source + "".join(name + getattr(module, "__name__", "") for name, module in dependencies.items())
    name = "reality_site_helper_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__file__ = str(Path(__file__).with_name(filename))
        module.__dict__.update(dependencies)
        sys.modules[name] = module
        try:
            exec(compile(source, module.__file__, "exec"), module.__dict__)
            module.__dict__.update(dependencies)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def backup_module():
    return bundled_helper("BACKUP_RESTORE_SOURCE", "backup-restore.py")


def dns_module():
    return bundled_helper("DNS_UNLOCK_SOURCE", "dns-unlock.py",
                          {"BACKUP_MODULE": backup_module(), "GUARD_MODULE": route_guard_module()})


def sui_restore_module():
    return bundled_helper("SUI_RESTORE_SOURCE", "sui-restore.py",
                          {"BACKUP_MODULE": backup_module(), "GUARD_MODULE": route_guard_module(),
                           "YOUTUBE_MODULE": youtube_module()})


def host_restore_module():
    return bundled_helper("HOST_RESTORE_SOURCE", "host-restore.py",
                          {"BACKUP_MODULE": backup_module()})


def network_restore_module():
    return bundled_helper("NETWORK_RESTORE_SOURCE", "network-restore.py",
                          {"BACKUP_MODULE": backup_module(), "TUNE_MODULE": network_tune_module()})


def github_ipv6_module():
    return bundled_helper("GITHUB_IPV6_SOURCE", "github-ipv6.py", {"BACKUP_MODULE": backup_module()})


def ipv6_address_module():
    """从单文件加载完整 IPv6 助手，使用同版本受控备份及恢复实现。"""
    return bundled_helper("IPV6_ADDRESS_SOURCE", "ipv6-address.py", {"BACKUP_MODULE": backup_module()})


def operation_backup_store(paths):
    """只读本机当前回执和账本引用；读取不明时暂停轮换，不跨 API 或调度任务。"""
    module = backup_module()
    root = paths.at("/var/lib/reality-site/backup-history")

    def protected():
        records = []
        for path in paths.at("/var/lib/reality-site").glob("*.json"):
            if path.is_symlink():
                raise RuntimeError("回执引用经过符号链接，暂停备份轮换：" + str(path))
            try:
                if path.stat().st_size > 16 * 1024 * 1024:
                    raise RuntimeError("回执过大，暂停备份轮换。")
                records.append(read_json(path))
            except (OSError, ValueError) as error:
                raise RuntimeError("无法核验当前回执引用，暂停备份轮换：" + str(path)) from error
        # 网络助手的 latest/未决事务不在根目录；它们引用的在用回退材料
        # 也必须参与保护。来源无法只读核验时向上传递，不能当作没有引用。
        records.extend(network_restore_module().protection_documents(types.SimpleNamespace(paths=paths)))
        return store.references_in_documents(records)

    store = module.BackupStore(root, protector=protected, native_root=paths.backups)
    return store


class OperationHistory:
    """当前动作的惰性备份；无修改/取消不建历史，失败保留未决材料。"""
    def __init__(self, feature, args):
        self.feature, self.args = feature, args
        self.store = self.scope = self.scope_context = None
        self.prepared_payload = None

    def ensure(self, paths, *, payload=None, restorable=None, summary=None):
        if self.scope is not None:
            return self.scope.record
        if payload is None and self.prepared_payload is not None:
            payload = copy.deepcopy(self.prepared_payload)
        if payload is None:
            deployment = Deployment(paths)
            if self.feature == "network-tune":
                helper = network_restore_module()
            elif self.feature.startswith("sui-"):
                raise RuntimeError("S-UI 备份缺少本轮实时状态，未使用缓存或整库替代。")
            else:
                helper = host_restore_module()
            payload = helper.capture_payload(self.feature, deployment, sys.modules[__name__], self.args)
            if restorable is None:
                restorable = (helper.payload_restorable(self.feature, payload)
                              if hasattr(helper, "payload_restorable") else True)
            if summary is None:
                summary = (helper.capture_note(self.feature, payload)
                           if hasattr(helper, "capture_note") else (self.feature + " 修改前配置",))
        self.store = operation_backup_store(paths)
        record = self.store.create(self.feature, payload, summary=summary or (self.feature + " 修改前配置",),
                                   operation=self.args.action, restorable=restorable is not False)
        self.scope_context = self.store.native_operation(record)
        self.scope = self.scope_context.__enter__()
        return self.scope.record

    def finish(self, status, *, result=None):
        if self.scope is None:
            return
        try:
            outcome = self.store.finish(self.scope.record, status=status, result=result or {})
            if outcome.get("rotation_error"):
                say("本功能备份轮换暂缓：" + str(outcome["rotation_error"]))
        finally:
            self.scope_context.__exit__(None, None, None)
            self.scope = None


def begin_sui_operation(paths, feature, service, **state):
    """S-UI 在 y+实时 CAS 后传入有限实时状态；不会缓存用户密码或整库。"""
    current = ACTIVE_OPERATION_HISTORY.get()
    if current is None:
        return None
    key = {"cn-route": "sui-cn-route", "youtube": "sui-youtube"}.get(feature, feature)
    if key != current.feature:
        raise RuntimeError("备份功能与本次 S-UI 动作不一致。")
    payload = sui_restore_module().capture_payload(key, service=service, **state)
    helper = sui_restore_module()
    restorable = (helper.payload_restorable(key, payload) if hasattr(helper, "payload_restorable") else True)
    return current.ensure(paths, payload=payload, restorable=restorable, summary=(key + " 修改前配置",))


def begin_host_operation(paths):
    current = ACTIVE_OPERATION_HISTORY.get()
    return current.ensure(paths) if current is not None else None


def prepare_network_operation(deployment):
    """临时试验前只在内存捕获原状态，候选通过并持久修改时才落备份。"""
    current = ACTIVE_OPERATION_HISTORY.get()
    if current is not None and current.feature == "network-tune":
        current.prepared_payload = network_restore_module().capture_payload(
            "network-tune", deployment, sys.modules[__name__], current.args)


def check_pending_sui_restores(paths, service):
    """恢复也可能失去确认；其未决状态不能被其他菜单的新配置覆盖。"""
    for filename, field, states in (("s-ui-panel.json", "restore_status", ("pending",)),
                                   ("s-ui-monthly-restore.json", "status", ("pending", "recovery_pending"))):
        path = paths.at("/var/lib/reality-site/" + filename)
        if not path.exists() and not path.is_symlink():
            continue
        record = route_guard_module().private_read(path)
        if not isinstance(record, dict) or record.get("owner") != "reality-site-setup":
            raise RuntimeError("S-UI 恢复回执归属异常，未覆盖：" + str(path))
        if record.get(field) in states:
            if record.get("service") != service.unit or record.get("db_folder") != str(service.db_folder):
                raise RuntimeError("S-UI 未决恢复回执与当前实例不一致，未猜测处理。")
            raise RuntimeError("S-UI 仍有未决恢复，请先只读核验原操作；未提交新配置：" + str(path))


def restore_backups(deployment, args):
    """主菜单入口只列本机备份，选定功能才实时读取其原生来源。"""
    module = backup_module()
    store = operation_backup_store(deployment.paths)
    registry = module.FeatureRegistry()
    for helper in (dns_module(), github_ipv6_module(), ipv6_address_module(), sui_restore_module(),
                   host_restore_module(), network_restore_module()):
        helper.register_handlers(registry, deployment, sys.modules[__name__], args)
    return module.RestoreMenu(store, registry, ask=ask, say=say, confirmer=confirm_yes_no).run()


def network_tune_module():
    """加载完整网络助手定义，不执行独立 CLI；按源码指纹缓存维护更新。"""
    source = NETWORK_TUNE_SOURCE or Path(__file__).with_name("network-tune.py").read_text("utf-8")
    if not source.strip():
        raise RuntimeError("网络测试与调优助手源码为空，未执行测试或修改。")
    name = "reality_site_network_tune_" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__file__ = str(Path(__file__).with_name("network-tune.py"))
        # dataclass 等定义需要先登记模块身份；失败必须移除未初始化的模块，
        # 不能让下一次菜单操作误用部分加载的助手或跳过原始加载异常。
        sys.modules[name] = module
        try:
            exec(compile(source, module.__file__, "exec"), module.__dict__)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def tuning_arguments_supplied(args):
    """显式的零值、空地址和默认秒数也算调优参数，不能按真值过滤。"""
    return (any(getattr(args, key, None) is not None for key in TUNE_VALUE_ARGUMENTS) or
            any(getattr(args, key, False) for key in TUNE_FLAG_ARGUMENTS))


def socks_module():
    """从单文件内嵌源码加载 SOCKS 管理助手，维护运行时才读取同目录源码。"""
    name = "reality_site_socks"
    if name in sys.modules:
        return sys.modules[name]
    source = SOCKS_SOURCE or Path(__file__).with_name("sui-socks.py").read_text("utf-8")
    module = types.ModuleType(name)
    module.__file__ = str(Path(__file__).with_name("sui-socks.py"))
    sys.modules[name] = module
    try:
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def _execute_action(args, *, interactive=False):
    """只执行一项动作；其事务、回滚与 finally 完成后才把控制权交回菜单。"""
    if args.action != "network-tune" and tuning_arguments_supplied(args):
        raise ValueError("--tune-* 参数只用于独立 network-tune 动作。")
    if args.action != "ipv6-allocate" and any(getattr(args, key, None) is not None for key in IPV6_ADDRESS_ARGUMENTS):
        raise ValueError("--ipv6-* 参数只用于独立 ipv6-allocate 动作。")
    if getattr(args, "hostname", None) is not None and args.action != "hostname":
        raise ValueError("--hostname 只用于 hostname 动作。")
    if args.action != "sui-socks" and any(getattr(args, key, None) is not None for key in SOCKS_ARGUMENTS):
        raise ValueError("--socks-* 参数只用于独立 sui-socks 动作。")
    sui_actions = ("sui-route", "sui-route-remove", "sui-youtube", "sui-youtube-remove",
                   "sui-panel-off", "sui-panel-on", "sui-monthly-setup",
                   "sui-monthly-status", "sui-monthly-stop", "sui-monthly-acknowledge", "sui-socks",
                   "dns-unlock", "dns-normal", "backup-restore")
    sui_keys = ("sui_service", "sui_url", "sui_connect", "sui_token_file", "sui_new_token", "sui_ca_file", "sui_api_insecure",
                "sui_client_ids", "sui_first_reset", "sui_timezone", "sui_anchor_day", "sui_reenable",
                "sui_new_plan", "sui_ack_client", "sui_confirm_core_applied", "sui_inbound_tags",
                "sui_probe_outbound", "sui_probe_domains", "sui_route_checker",
                "sui_music_outbound", "sui_youtube_outbound", "sui_youtube_app")
    if args.action not in sui_actions and any(getattr(args, key) for key in sui_keys):
        raise ValueError("--sui-* 参数只用于独立 S-UI 路由、面板开关、自然月或 SOCKS5 动作。")
    if args.sui_new_token and args.sui_token_file:
        raise ValueError("--sui-new-token 与 --sui-token-file 不能同时使用。")
    if args.action != "sui-monthly-setup" and any(getattr(args, key) is not None for key in
            ("sui_client_ids", "sui_first_reset", "sui_timezone", "sui_anchor_day", "sui_reenable")):
        raise ValueError("月度用户/日期参数只用于 sui-monthly-setup。")
    if args.action != "sui-monthly-setup" and args.sui_new_plan:
        raise ValueError("--sui-new-plan 只用于 sui-monthly-setup。")
    if args.action != "sui-monthly-acknowledge" and (args.sui_ack_client is not None or args.sui_confirm_core_applied):
        raise ValueError("月度人工确认参数只用于 sui-monthly-acknowledge。")
    if args.action not in ("sui-route", "sui-youtube") and args.sui_inbound_tags is not None:
        raise ValueError("入站选择参数只用于 sui-route / sui-youtube 安装动作。")
    if args.action not in ("sui-route", "sui-youtube", "dns-unlock", "dns-normal", "backup-restore") and args.sui_route_checker is not None:
        raise ValueError("规则检查参数只用于 S-UI 路由、DNS 或备份恢复动作。")
    if args.action != "sui-route" and any(getattr(args, key) is not None for key in
            ("sui_probe_outbound", "sui_probe_domains")):
        raise ValueError("连通性检测参数只用于 sui-route。")
    if args.action != "sui-youtube" and any(getattr(args, key) is not None for key in
            ("sui_music_outbound", "sui_youtube_outbound", "sui_youtube_app")):
        raise ValueError("Music/YouTube 出站参数只用于 sui-youtube 安装动作。")
    if args.action not in ("dns-unlock", "dns-normal") and any(getattr(args, key, None) is not None
            for key in ("dns_servers", "dns_interface", "dns_sui_tags")):
        raise ValueError("--dns-* 参数只用于独立 DNS 开启/关闭动作。")
    if args.dns_sui and args.action not in ("dns-unlock", "dns-normal", "backup-restore"):
        raise ValueError("--dns-sui 只用于 DNS 开启/关闭或明确恢复旧复合 DNS 备份。")
    if args.action in ("dns-unlock", "dns-normal") and not args.dns_sui:
        # 不能因主机安装了 S-UI 或曾保存令牌就扩大系统 DNS 菜单的修改范围。
        # 命令行混入核心参数时先报错，交互菜单则只传播本项系统参数。
        if args.dns_sui_tags is not None or any(getattr(args, key) for key in
                ("sui_service", "sui_url", "sui_connect", "sui_token_file", "sui_new_token",
                 "sui_ca_file", "sui_api_insecure", "sui_route_checker")):
            raise ValueError("系统 DNS 动作不使用 S-UI 参数；确需联动请显式添加 --dns-sui。")
    if args.action == "ipv6-allocate":
        if args.apply or args.kernel_package:
            raise ValueError("--apply / --kernel-package 只用于独立内核维护动作。")
        # 只读取当前网卡、路由及原生 ifupdown 来源；不加载网站、S-UI 或账本。
        # helper 在确认、锁和实时 CAS 后自行备份，不再套一层 OperationHistory。
        deployment = Deployment()
        ipv6_address_module().IPv6AddressManager(deployment, sys.modules[__name__],
            backup_store=operation_backup_store(deployment.paths)).setup(args)
        return 0
    if args.action in ("github-ipv6-enable", "github-ipv6-disable"):
        # 只进入本项的受限 hosts/TLS 检测，不加载网站、S-UI 凭据或账本。
        # helper 自身在确认与实时 CAS 后建立有限备份，不能套用 host history。
        deployment = Deployment()
        github_ipv6_module().GitHubIPv6Manager(deployment, sys.modules[__name__],
            backup_store=operation_backup_store(deployment.paths)).setup(
                args, enable=args.action == "github-ipv6-enable")
        return 0
    if args.action in ("dns-unlock", "dns-normal", "backup-restore"):
        deployment = Deployment()
        if args.action == "backup-restore":
            restore_backups(deployment, args)
        else:
            dns_module().DNSManager(deployment, sys.modules[__name__],
                backup_store=operation_backup_store(deployment.paths)).setup(args, unlock=args.action == "dns-unlock")
        return 0
    if args.action == "network-tune":
        if args.apply or args.kernel_package:
            raise ValueError("--apply / --kernel-package 只用于独立内核维护动作。")
        # 仅借用 Deployment 的路径和执行器，不读站点/证书/S-UI 状态，
        # 也不进入账单锁；坏网站配置不能阻止从头测绘当前 VPS 的网络。
        deployment = Deployment()
        deployment.history_host = sys.modules[__name__]
        network_tune_module().NetworkTuner(deployment, sys.modules[__name__]).setup(Settings(), args)
        say("本项操作已结束。")
        return 0
    if args.action in ("kernel-check", "kernel-upgrade", "kernel-cleanup"):
        if args.action == "kernel-check" and args.apply:
            raise ValueError("kernel-check 只查询与模拟，不接受 --apply。")
        if args.action == "kernel-cleanup" and args.kernel_package:
            raise ValueError("--kernel-package 只用于内核检查/升级。")
        manager = KernelManager()
        if args.action == "kernel-cleanup":
            manager.cleanup(apply=args.apply)
        else:
            manager.upgrade(apply=args.apply, requested=args.kernel_package, check_only=args.action == "kernel-check")
        return 0
    if args.apply or args.kernel_package:
        raise ValueError("--apply / --kernel-package 只用于独立内核维护动作。")
    if args.action in ("hostname", "timezone-shanghai"):
        # 基础系统设置直接走原生命令，不要求输入网站域名或加载站点/S-UI 状态。
        manager = SystemSettingsManager()
        if args.action == "hostname":
            manager.hostname(getattr(args, "hostname", None))
        else:
            manager.timezone_shanghai()
        say("本项操作已结束。")
        return 0
    if args.action == "sui-socks":
        # 独立 SOCKS 管理直接定位已运行的面板；不读取无关网站/证书的旧状态，
        # 不因为 Nginx 或 OpenList 配置问题要求填写网站域名。
        deployment = Deployment()
        socks_module().SocksInstaller(deployment, sys.modules[__name__]).install(args)
        say("本项操作已结束。")
        return 0
    if args.action in ("sui-route-remove", "sui-youtube", "sui-youtube-remove"):
        # 这些菜单只操作已运行 S-UI 的原生 base config；不能被无关网站
        # 域名、证书或 Nginx 的历史状态阻断，也不加载未使用的站点设置。
        deployment = Deployment()
        if args.action == "sui-route-remove":
            route_guard_module().RouteGuard(deployment, sys.modules[__name__]).remove(Settings(), args)
        else:
            youtube_module().YouTubeRouter(deployment, sys.modules[__name__]).setup(
                Settings(), args, remove=args.action == "sui-youtube-remove")
        say("本项操作已结束。")
        return 0
    deployment = Deployment()
    # S-UI 菜单只从对应实例/API读取配置，不读取或校验无关站点缓存。
    settings = Settings() if args.action.startswith("sui-") else (
        deployment.settings(args, interactive=True) if interactive and args.action == "acme" else deployment.settings(args))
    if args.action in ("site", "acme", "nginx"):
        # 快照只用于显示与发现冲突；真正变更前仍执行各动作原有的占用复核。
        # ss 无监听不等于不存在 DNAT、Docker 或未来动态端口，不能据此停用其他服务。
        deployment.audit_ports(settings, scope=args.action)
    if interactive and args.action == "nginx":
        extra = ask("其他 TLS 服务的 SNI 映射（域名=127.0.0.1:端口，多条用逗号分隔；回车跳过）")
        if extra:
            for value in extra.split(","):
                host, target = sni_backend(value)
                settings.sni_backends[host] = target
            settings.validate()
    if args.action == "status":
        deployment.status()
    elif args.action == "site":
        deployment.install_site(settings)
    elif args.action == "acme":
        deployment.certificate(settings)
    elif args.action == "nginx":
        deployment.configure_nginx(settings)
    elif args.action == "ports":
        deployment.audit_ports(settings)
    elif args.action == "sui-route":
        install_sui_route_guard(deployment, settings, args)
    elif args.action in ("sui-panel-off", "sui-panel-on"):
        SuiBinder(deployment).panel(settings, args, enabled=args.action == "sui-panel-on")
    elif args.action == "sui-monthly-setup":
        SuiMonthlyManager(deployment).setup(settings, args)
    elif args.action == "sui-monthly-status":
        SuiMonthlyManager(deployment).status(args)
    elif args.action == "sui-monthly-stop":
        SuiMonthlyManager(deployment).stop()
    elif args.action == "sui-monthly-acknowledge":
        SuiMonthlyManager(deployment).acknowledge(args)
    say("本项操作已结束。")
    return 0


def execute_action(args, *, interactive=False):
    """只在有关修改动作建立惰性上下文；状态查询与菜单展示不备份。"""
    features = {"site": "site", "acme": "acme", "nginx": "nginx", "hostname": "hostname",
                "timezone-shanghai": "timezone-shanghai", "kernel-upgrade": "kernel-upgrade",
                "kernel-cleanup": "kernel-cleanup", "network-tune": "network-tune",
                "sui-route": "sui-cn-route", "sui-route-remove": "sui-cn-route",
                "sui-youtube": "sui-youtube", "sui-youtube-remove": "sui-youtube",
                "sui-panel-off": "sui-panel", "sui-panel-on": "sui-panel",
                "sui-monthly-setup": "sui-monthly", "sui-monthly-stop": "sui-monthly"}
    feature = features.get(args.action)
    if feature is None:
        return _execute_action(args, interactive=interactive)
    context = OperationHistory(feature, args)
    token = ACTIVE_OPERATION_HISTORY.set(context)
    try:
        result = _execute_action(args, interactive=interactive)
    except BaseException as error:
        context.finish("recovery_pending", result={"verified": False, "error_type": type(error).__name__})
        raise
    else:
        context.finish("complete", result={"verified": True})
        return result
    finally:
        ACTIVE_OPERATION_HISTORY.reset(token)


def menu_arguments(base, action):
    """每次从解析器默认值重建参数，只传递当前动作相关的显式输入。"""
    args = parser().parse_args([action])
    common = ("domain", "email", "site_port", "reality_port", "tls_port", "legacy_port",
              "sni_backend", "remove_sni_backend")
    sui = ("sui_service", "sui_url", "sui_connect", "sui_token_file", "sui_new_token", "sui_ca_file", "sui_api_insecure")
    keys = [] if action.startswith("sui-") or action in ("network-tune", "sui-socks", "sui-route-remove",
                            "sui-youtube", "sui-youtube-remove", "dns-unlock", "dns-normal",
                            "backup-restore", "github-ipv6-enable", "github-ipv6-disable", "ipv6-allocate") else list(common)
    if action == "ipv6-allocate":
        keys.extend(IPV6_ADDRESS_ARGUMENTS)
    if action == "network-tune":
        keys.extend(TUNE_VALUE_ARGUMENTS + TUNE_FLAG_ARGUMENTS)
    if action.startswith("sui-") or action == "backup-restore" or (
            action in ("dns-unlock", "dns-normal") and base.dns_sui):
        keys.extend(sui)
    if action in ("kernel-check", "kernel-upgrade"):
        keys.append("kernel_package")
    if action == "hostname":
        keys.append("hostname")
    if action == "sui-monthly-setup":
        keys.extend(("sui_client_ids", "sui_first_reset", "sui_timezone", "sui_anchor_day",
                     "sui_reenable", "sui_new_plan"))
    if action == "sui-monthly-acknowledge":
        keys.extend(("sui_ack_client", "sui_confirm_core_applied"))
    if action == "sui-route":
        keys.extend(("sui_inbound_tags", "sui_probe_outbound", "sui_probe_domains", "sui_route_checker"))
    if action == "sui-youtube":
        keys.extend(("sui_inbound_tags", "sui_music_outbound", "sui_youtube_outbound",
                     "sui_youtube_app", "sui_route_checker"))
    if action == "sui-socks":
        keys.extend(SOCKS_ARGUMENTS)
    if action in ("dns-unlock", "dns-normal"):
        keys.extend(("dns_servers", "dns_interface", "dns_sui"))
        if base.dns_sui:
            keys.extend(("dns_sui_tags", "sui_route_checker"))
    if action == "backup-restore":
        keys.extend(("sui_route_checker", "dns_sui"))
    for key in keys:
        setattr(args, key, copy.deepcopy(getattr(base, key)))
    # 交互内核动作仍先预演并由原生确认流程决定是否修改；不向后续动作传播 apply。
    args.apply = action in ("kernel-upgrade", "kernel-cleanup")
    return args


def run_menu_action(base, action):
    """一般操作错误回菜单；终端已失效则退出，避免无输入时无限刷屏。"""
    try:
        with menu_interrupts():
            return execute_action(menu_arguments(base, action), interactive=True)
    except TerminalInputError:
        raise
    except OperationInterrupted:
        say("当前操作已中止，返回菜单；请按本项输出核对操作状态。")
    except KeyboardInterrupt:
        say("当前操作已中止，返回菜单。")
    except Exception as error:
        print("本项操作失败：" + str(error), file=sys.stderr, flush=True)
    return 1


def monthly_menu(base):
    """月度子菜单持续运行，0 只返回调用它的上一层。"""
    choices = {"1": "sui-monthly-setup", "2": "sui-monthly-status",
               "3": "sui-monthly-stop", "4": "sui-monthly-acknowledge"}
    while True:
        say("\nS-UI 自然月计划\n1. 配置/更新计划\n2. 查看日期、账本与 timer\n3. 停用自动任务\n4. 人工确认未决请求\n0. 返回上一层\n")
        try:
            selected = ask("请选择")
        except KeyboardInterrupt:
            say("输入 0 返回上一层。")
            continue
        if selected == "0":
            return 0
        if selected not in choices:
            say("无效选择，请输入菜单中的编号。")
            continue
        run_menu_action(base, choices[selected])


def youtube_menu(base):
    """仅 YouTube 项有应用选择；每次操作仍重新读取实际配置，0 返回主菜单。"""
    while True:
        say("\nYouTube 配置\n1. YouTube\n2. YouTube Music\n0. 返回上一层\n")
        try:
            selected = ask("请选择")
        except KeyboardInterrupt:
            say("输入 0 返回上一层。")
            continue
        if selected == "0":
            return 0
        if selected not in ("1", "2"):
            say("无效选择，请输入菜单中的编号。")
            continue
        current = copy.deepcopy(base)
        current.sui_youtube_app = "youtube" if selected == "1" else "music"
        run_menu_action(current, "sui-youtube")


def main():
    base = parser().parse_args()
    # 主菜单可以携带选项供第 15 项使用；其他直接入口（含月度子菜单）
    # 必须在请求输入或实例化业务管理器之前拒绝不属于当前动作的调优选项。
    if base.action not in ("menu", "network-tune") and tuning_arguments_supplied(base):
        raise ValueError("--tune-* 参数只用于独立 network-tune 动作。")
    if base.action not in ("menu", "ipv6-allocate") and any(
            getattr(base, key, None) is not None for key in IPV6_ADDRESS_ARGUMENTS):
        raise ValueError("--ipv6-* 参数只用于独立 ipv6-allocate 动作。")
    if base.action != "sui-socks" and any(getattr(base, key, None) is not None for key in SOCKS_ARGUMENTS):
        raise ValueError("--socks-* 参数只用于独立 sui-socks 动作。")
    require_system()
    if base.action == "sui-monthly-menu":
        return monthly_menu(base)
    if base.action != "menu":
        # 自动化调用明确动作时保持单次执行及原错误退出码，不进入交互循环。
        return execute_action(base)
    choices = {"1": "site", "2": "acme", "3": "nginx", "4": "sui-route", "5": "sui-route-remove",
               "6": "sui-youtube", "7": "sui-youtube-remove", "8": "sui-panel-off", "9": "sui-panel-on",
               "11": "dns-unlock", "12": "dns-normal", "13": "github-ipv6-enable", "14": "github-ipv6-disable",
               "15": "network-tune", "16": "kernel-check", "17": "kernel-upgrade", "18": "kernel-cleanup",
               "19": "hostname", "20": "timezone-shanghai", "21": "ipv6-allocate",
               "22": "ports", "23": "status", "24": "backup-restore"}
    while True:
        say("\nReality Site 管理\n"
            "1. 安装伪装站\n2. 申请/安装证书\n3. 配置 Nginx\n"
            "4. 屏蔽回国流量\n5. 取消回国屏蔽\n6. 配置 YouTube / Music\n7. 取消整组 YouTube / Music 配置\n"
            "8. 关闭公网面板\n9. 恢复公网面板\n10. 自然月计划\n"
            "11. 开启 DNS 解锁\n12. 关闭解锁（普通 DNS）\n"
            "13. 开启 GitHub IPv6 访问\n14. 取消 GitHub IPv6 访问\n"
            "15. 测试与调优\n16. 检查内核更新\n17. 升级内核\n18. 清理旧内核\n"
            "19. 修改主机名\n20. 设置上海时区\n"
            "21. 分配 IPv6\n22. 检查在用端口\n23. 查看状态\n24. 恢复功能备份\n0. 退出\n")
        try:
            selected = ask("请选择")
        except KeyboardInterrupt:
            say("输入 0 退出脚本。")
            continue
        if selected == "0":
            return 0
        if selected == "10":
            monthly_menu(base)
        elif selected == "6":
            youtube_menu(base)
        elif selected in choices:
            run_menu_action(base, choices[selected])
        else:
            say("无效选择，请输入菜单中的编号。")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        say("已中止。")
        sys.exit(130)
    except Exception as error:
        print("错误：" + str(error), file=sys.stderr)
        sys.exit(1)
