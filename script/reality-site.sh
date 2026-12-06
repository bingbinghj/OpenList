#!/usr/bin/env bash
# OpenList Lite + acme.sh + Nginx deployment tool; MIT license.
# The embedded Python source is maintained separately for review and tests.
[ -n "${BASH_VERSION:-}" ] || exec /bin/bash "$0" "$@"
set -Eeuo pipefail
if [[ "${1:-}" == --version ]]; then
    printf '%s\n' '1.0.0'
    exit 0
fi
if [[ "${1:-}" == --help || "${1:-}" == -h || "${1:-}" == --version ]]; then
    if ! command -v python3 >/dev/null; then
        printf '%s\n' '支持 systemd Debian/Ubuntu；以 root 执行。动作：site/acme/nginx/all/status。'
        exit 0
    fi
else
    [[ "$(uname -s)" == Linux && "$EUID" == 0 ]] || { echo '请在 Linux 服务器上以 root 执行。' >&2; exit 1; }
    [[ -f /proc/1/comm && "$(cat /proc/1/comm)" == systemd ]] || { echo '需要 systemd。' >&2; exit 1; }
    command -v apt-get >/dev/null || { echo '当前脚本支持 Debian/Ubuntu。' >&2; exit 1; }
    if ! command -v python3 >/dev/null || ! command -v curl >/dev/null || ! command -v openssl >/dev/null || ! command -v ss >/dev/null || [[ ! -s /etc/ssl/certs/ca-certificates.crt ]]; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get update
        apt-get install -y --no-install-recommends python3 curl openssl ca-certificates iproute2
    fi
fi
reality_site_engine=$(mktemp /tmp/reality-site-engine.XXXXXX.py)
trap 'rm -f -- "$reality_site_engine"' EXIT
cat > "$reality_site_engine" <<'REALITY_SITE_PYTHON_EOF'
#!/usr/bin/env python3
"""OpenList Lite / acme.sh / Nginx deployment helper. MIT license."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import datetime
import glob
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
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

VERSION = "1.0.0"
MARKER = "# Managed by reality-site-setup"
INCLUDE_HTTP = "# reality-site-setup HTTP include"
INCLUDE_STREAM = "# reality-site-setup stream include"
OPENLIST_INSTALLER = "https://raw.githubusercontent.com/bingbinghj/OpenList/main/script/v4.sh"
ACME_SOURCE = "https://codeload.github.com/acmesh-official/acme.sh/tar.gz/master"


def say(message):
    print(message, flush=True)


def run(args, *, check=True, quiet=False, timeout=180, cwd=None):
    command = [str(arg) for arg in args]
    env = dict(os.environ, LC_ALL="C", DEBIAN_FRONTEND="noninteractive")
    result = subprocess.run(command, capture_output=True, text=True, errors="replace",
                            timeout=timeout, cwd=cwd, env=env)
    if check and result.returncode:
        raise RuntimeError("执行失败：" + shlex.join(command) + "\n" +
                           result.stderr.strip() + "\n" + result.stdout.strip())
    if not quiet and result.stdout.strip():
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


def ask(prompt, default=""):
    suffix = " [" + str(default) + "]" if default != "" else ""
    try:
        if sys.stdin.isatty():
            result = input(prompt + suffix + "：").strip()
        else:
            with open("/dev/tty", "r+", encoding="utf-8") as terminal:
                terminal.write(prompt + suffix + "：")
                terminal.flush()
                result = terminal.readline().strip()
    except (EOFError, OSError) as error:
        raise ValueError("非交互运行请通过参数提供域名、邮箱和动作；使用 --help 查看。") from error
    return result or str(default)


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


def parse_file(path):
    text = Path(path).read_text("utf-8")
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


class Deployment:
    def __init__(self, paths=None, runner=run):
        self.paths = paths or Paths()
        self.run = runner
        self.nginx_version = (1, 26, 0)

    def settings(self, args):
        stored = read_json(self.paths.state, {})
        if stored and stored.get("owner") != "reality-site-setup":
            raise RuntimeError("已有状态文件不属于本工具，拒绝覆盖。")
        values = stored.get("settings", {})
        settings = Settings(**{k: v for k, v in values.items() if k in Settings.__dataclass_fields__})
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
        settings.ipv6 = socket.has_ipv6 and interfaces.is_file() and bool(interfaces.read_text().strip())
        if args.action not in ("site", "status") and not settings.domain:
            settings.domain = ask("网站域名，例如 files.example.com")
        if settings.domain:
            settings.domain = domain(settings.domain)
        if stored and values.get("domain") and settings.domain != values["domain"]:
            raise ValueError("已有站点的域名不同。为保护原证书与网站，请在另一台服务器部署或先手工迁移。")
        return settings.validate()

    def persist(self, settings, stage):
        for path in (self.paths.manager, self.paths.wrapper):
            guarded(path)
        old = read_json(self.paths.state, {})
        stages = old.get("stages", [])
        if stage not in stages:
            stages.append(stage)
        text = Path(__file__).read_text("utf-8")
        if MARKER not in text:
            text = MARKER + "\n" + text
        write(self.paths.manager, text, 0o755)
        write(self.paths.wrapper, "#!/bin/sh\n" + MARKER + "\nexec python3 " +
              shlex.quote(str(self.paths.manager)) + ' "$@"\n', 0o755)
        self.paths.state.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.paths.state.parent.chmod(0o700)
        save_json(self.paths.state, {"owner": "reality-site-setup", "version": VERSION,
                  "settings": asdict(settings), "stages": stages,
                  "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat()})

    def active(self):
        return self.run(["systemctl", "is-active", "--quiet", "nginx"],
                        check=False, quiet=True).returncode == 0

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
            self.packages(["nginx", "libnginx-mod-stream", "openssl", "curl", "ca-certificates"])
        else:
            version = self.run(["nginx", "-V"], quiet=True)
            build = version.stdout + version.stderr
            if "--with-stream" not in build:
                raise RuntimeError("当前自编译 Nginx 没有 stream 功能；请先安装支持 stream 的版本。")
            if "--with-stream=dynamic" in build and not self.paths.at("/usr/lib/nginx/modules/ngx_stream_module.so").exists():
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
        self.paths.webroot.mkdir(parents=True, exist_ok=True)
        self.paths.webroot.chmod(0o755)
        challenge = self.paths.webroot / ".well-known/acme-challenge"
        challenge.mkdir(parents=True, exist_ok=True)
        challenge.chmod(0o755)
        config = http_config(settings, self.paths, default=not other_http)
        if self.paths.http.is_file():
            previous = self.paths.http.read_text("utf-8")
            if "# BEGIN REALITY SITE HTTPS" in previous:
                config += "\n# BEGIN REALITY SITE HTTPS" + previous.split("# BEGIN REALITY SITE HTTPS", 1)[1]
        was_active = self.active()
        snapshot = Snapshot(self.paths, "acme-http")
        for path in (self.paths.state, self.paths.manager, self.paths.wrapper):
            snapshot.capture(path)
        try:
            snapshot.replace(self.paths.http, config)
            for path, text in self.include_changes(graph, False).items():
                snapshot.replace(path, text, path.stat().st_mode & 0o777)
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
            self.run(["systemctl", "enable", "nginx"], quiet=True)
        except Exception:
            self.restore_nginx(snapshot, was_active)
            raise
        say("HTTP-01 本机验证路径已就绪；备份：" + str(snapshot.folder))

    def install_site(self, settings):
        marker = self.paths.at("/opt/openlist-lite/.install.json")
        if marker.is_file():
            installed = read_json(marker, {})
            if installed.get("owner") != "openlist-lite" or installed.get("service") != "openlist-lite":
                raise RuntimeError("已有 OpenList 安装标记不匹配。")
            saved_port = installed.get("port", 5244)
            if saved_port != settings.site_port:
                raise RuntimeError("已有 OpenList Lite 端口为 " + str(saved_port) +
                                   "，请使用 --site-port 指定它，脚本不替换原账号配置。")
            self.run(["systemctl", "start", "openlist-lite"], quiet=True)
            say("已使用现有 OpenList Lite 安装。")
        else:
            with tempfile.TemporaryDirectory(prefix="reality-site-openlist-") as folder:
                installer = Path(folder) / "v4.sh"
                fetch(OPENLIST_INSTALLER, installer)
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

    def install_acme(self, settings):
        if not shutil.which("crontab"):
            self.packages(["cron"])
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
                self.run(["sh", scripts[0], "--install", *home_options, "--no-profile",
                          "--accountemail", settings.email], quiet=True, cwd=scripts[0].parent)
        # Official acme.sh performs an idempotent cron installation for its home.
        self.run(["sh", self.paths.acme, "--install-cronjob", *home_options], quiet=True)
        guarded(self.paths.reload)
        hook = ("#!/bin/sh\n" + MARKER + "\nset -eu\n/usr/sbin/nginx -t\n"
                "if /usr/bin/systemctl is-active --quiet nginx; then\n"
                "    /usr/bin/systemctl reload nginx\nfi\n")
        write(self.paths.reload, hook, 0o755)

    def certificate(self, settings):
        if settings.http_port != 80:
            raise ValueError("公开 HTTP-01 验证必须使用 TCP 80。")
        settings.email = email(settings.email or ask("ACME 账户邮箱"))
        try:
            resolved = sorted({record[4][0] for record in socket.getaddrinfo(settings.domain, 80,
                               type=socket.SOCK_STREAM)})
        except socket.gaierror as error:
            raise RuntimeError("域名尚未解析，请先设置 A/AAAA 记录再申请证书。") from error
        say("域名当前解析：" + ", ".join(resolved))
        say("请确保这些地址的公网 TCP 80 能到达本机；错误的 AAAA 或 CDN 代理可能导致验证失败。")
        self.bootstrap(settings)
        self.install_acme(settings)
        issued = self.run(["sh", self.paths.acme, "--issue", "--server", "letsencrypt",
                           "-d", settings.domain, "--webroot", self.paths.webroot,
                           "--keylength", "ec-256", "--home", self.paths.acme_home,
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
        changes = apply_edits(edits)
        other_http = [node for server, children in graph.http_servers if server.path.resolve() not in managed
                      for node in children if listen_port(node) == settings.http_port]
        was_active = self.active()
        snapshot = Snapshot(self.paths, "nginx")
        for path in (self.paths.state, self.paths.manager, self.paths.wrapper, self.paths.patch):
            snapshot.capture(path)
        try:
            snapshot.replace(self.paths.http, http_config(settings, self.paths, default=not other_http) +
                             tls_config(settings, self.paths, self.nginx_version))
            snapshot.replace(self.paths.stream, stream_config(settings))
            for path, content in changes.items():
                snapshot.replace(path, content, path.stat().st_mode & 0o777)
            self.reload_nginx()
            self.persist(settings, "nginx")
            save_json(self.paths.patch, {
                "listen": "127.0.0.1", "listen_port": settings.reality_port,
                "tls": {"enabled": True, "server_name": settings.domain,
                        "reality": {"enabled": True, "handshake": {
                            "server": "127.0.0.1", "server_port": settings.tls_port}}}})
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
        say(json.dumps(state, ensure_ascii=False, indent=2))
        self.run(["systemctl", "is-active", "nginx", "openlist-lite", "cron"], check=False)
        self.run(["ss", "-lntup"], check=False)
        if self.paths.cert.is_file():
            self.run(["openssl", "x509", "-in", self.paths.cert, "-noout", "-subject", "-issuer", "-dates"], check=False)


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
    result = argparse.ArgumentParser(description="精简 OpenList + acme.sh + Nginx 一键配置")
    result.add_argument("action", nargs="?", default="menu", choices=["menu", "site", "acme", "nginx", "all", "status"])
    result.add_argument("--domain", help="网站域名与 REALITY SNI")
    result.add_argument("--email", help="ACME 账户邮箱")
    result.add_argument("--site-port", type=port, help="OpenList 回环端口，默认 5244")
    result.add_argument("--reality-port", type=port, help="REALITY 回环端口，默认 1443")
    result.add_argument("--tls-port", type=port, help="Nginx 本机 TLS 端口，默认 8443")
    result.add_argument("--legacy-port", type=port, help="原有 Nginx HTTPS 复用后端，默认 9443")
    result.add_argument("--sni-backend", action="append", help="其他 TLS 服务映射，例如 app.example.com=127.0.0.1:9444，可重复")
    result.add_argument("--remove-sni-backend", action="append", help="移除一条手工 SNI 映射，填写域名，可重复")
    result.add_argument("--version", action="version", version=VERSION)
    return result


def main():
    args = parser().parse_args()
    require_system()
    interactive = args.action == "menu"
    if interactive:
        say("\n精简 OpenList / ACME / Nginx\n1. 一键安装伪装站\n2. 安装 acme.sh、申请并安装证书\n3. 一键配置 Nginx\n4. 按顺序全部执行\n5. 查看状态\n0. 退出\n")
        selected = ask("请选择", "4")
        if selected == "0":
            return 0
        choices = {"1": "site", "2": "acme", "3": "nginx", "4": "all", "5": "status"}
        if selected not in choices:
            raise ValueError("无效菜单选项。")
        args.action = choices[selected]
    deployment = Deployment()
    settings = deployment.settings(args)
    if interactive and args.action in ("nginx", "all"):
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
    elif args.action == "all":
        # Input and domain validation happen before installations are started.
        settings.email = email(settings.email or ask("ACME 账户邮箱"))
        deployment.listener_preflight(settings)
        deployment.install_site(settings)
        deployment.certificate(settings)
        deployment.configure_nginx(settings)
    say("完成。再次管理可运行：reality-site")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        say("已中止。")
        sys.exit(130)
    except Exception as error:
        print("错误：" + str(error), file=sys.stderr)
        sys.exit(1)
REALITY_SITE_PYTHON_EOF
python3 "$reality_site_engine" "$@"
