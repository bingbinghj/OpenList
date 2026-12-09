#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Debian 附加 IPv6 地址：实时来源、少量 /128、原生 DAD 与有限恢复。

本助手不把网卡上的 /64 当成服务商已分配整段的证明。唯一的真实接口和
前缀自动读取；有多个候选才选择，无法读取时才要求手工填写。最终 y/n
确认同时要求用户已确认服务商允许使用这段地址，不使用额外确认关键词。

首版确认当前 ifupdown 配置图的实际 iface 来源，但持久地址统一写入原生
if-up.d 受管 hook；cloud-init 的生成文件保持只读。networkd、Netplan 和
NetworkManager 不猜测持久配置。所有原生网络命令只使用固定 argv，不
执行备份内的命令。单元测试显式注入假后端；改变网络命名空间不是无痕
测速，本功能的正式应用确实修改宿主配置和附加地址。
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import copy
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time

try:
    import fcntl
except ImportError:  # Windows 仅运行 mock 测试，正式操作要求 Linux/root。
    fcntl = None

FEATURE = "ipv6-address"
OWNER = "reality-site-ipv6-address"
KIND = "ipv6-address-state"
SCHEMA = 1
MAX_BATCH = 32
MAX_MANAGED = 256
MAX_FILE = 512 * 1024
MAX_GRAPH_FILES = 64
MAX_GRAPH_BYTES = 2 * 1024 * 1024
RECEIPT = "/var/lib/reality-site/ipv6-addresses.json"
HOOK = "/etc/network/if-up.d/reality-ipv6"
LOCK = "/run/reality-site/ipv6-address.lock"
BACKUP_MODULE = None
PROBES = (("cloudflare-dns.com", "https://cloudflare-dns.com/dns-query"),
          ("www.google.com", "https://www.google.com/generate_204"))
IFACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}\Z")
SOURCE = re.compile(r"/etc/network/(?:interfaces|interfaces\.d/[A-Za-z0-9_.-]+)\Z")
GLOBAL_SPACE = ipaddress.IPv6Network("2000::/3")
EUI64_ANYCAST_START = 0xfdffffffffffff80
EUI64_ANYCAST_END = 0xfdffffffffffffff


class IPv6AddressError(RuntimeError):
    """来源、归属或运行状态不足时停止，不追赶旧配置。"""


def canonical(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def interface_name(value):
    if not isinstance(value, str) or not IFACE.fullmatch(value) or value == "lo":
        raise IPv6AddressError("网卡名称不合法，不能分配到回环接口。")
    return value


def prefix_value(value):
    """只接受完整的公网 /64；不从一个 /128 自动推断整段归属。"""
    try:
        result = ipaddress.IPv6Network(value, strict=True)
    except (ValueError, TypeError) as error:
        raise IPv6AddressError("请输入完整且对齐的 IPv6 /64 前缀，例如 2001:db8:1234:5678::/64。") from error
    if result.prefixlen != 64 or not result.subnet_of(GLOBAL_SPACE):
        raise IPv6AddressError("本功能仅接受服务商分配的公网单播 /64 前缀。")
    # 文档地址只用于测试和示例。生产调用另核实接口/路由，不在菜单自动
    # 给真实主机分配 documentation 前缀；mock 可以使用它避免泄露真实 IP。
    return result


def address_value(value, prefix, *, allow_documentation=True):
    """接受完整地址或 ::100 这样的主机后缀，拒绝子网 anycast/保留尾段。"""
    network = prefix_value(str(prefix))
    if not isinstance(value, str) or not value.strip() or any(char in value for char in "%/[]"):
        raise IPv6AddressError("地址请输入完整 IPv6 或 ::100 形式后缀，不附端口、/128 或接口范围。")
    text = value.strip()
    try:
        parsed = ipaddress.IPv6Address(text)
    except ValueError as error:
        raise IPv6AddressError("IPv6 地址或后缀格式错误。") from error
    if text.startswith("::") and int(parsed) < 1 << 64:
        parsed = ipaddress.IPv6Address(int(network.network_address) + int(parsed))
    if parsed not in network:
        raise IPv6AddressError("新增地址必须位于所选 /64 内。")
    host = int(parsed) - int(network.network_address)
    if host == 0 or host >= (1 << 64) - 128 or EUI64_ANYCAST_START <= host <= EUI64_ANYCAST_END:
        raise IPv6AddressError("不能使用子网路由器 anycast、RFC 2526 保留接口标识或预留尾段。")
    if not allow_documentation and parsed in ipaddress.IPv6Network("2001:db8::/32"):
        raise IPv6AddressError("2001:db8::/32 是说明用地址，不能用于真实 VPS。")
    return str(parsed)


def requested_addresses(prefix, first, count, occupied, *, random_bits=None):
    """只生成本次数量的候选，不枚举 /64、不逐一扫描远端邻居。"""
    network = prefix_value(str(prefix))
    if type(count) is not int or not 1 <= count <= MAX_BATCH:
        raise IPv6AddressError("一次分配数量应为 1–" + str(MAX_BATCH) + "；可分批操作。")
    occupied = {str(ipaddress.IPv6Address(item)) for item in occupied}
    random_bits = random_bits or secrets.randbits
    result = []
    start = int(ipaddress.IPv6Address(address_value(first, network))) if first else None
    attempts = 0
    while len(result) < count:
        attempts += 1
        if attempts > MAX_BATCH * 128:
            raise IPv6AddressError("未能生成不冲突的少量候选，请手工指定起始后缀。")
        if start is None:
            host = random_bits(64)
            if host == 0 or host >= (1 << 64) - 128 or EUI64_ANYCAST_START <= host <= EUI64_ANYCAST_END:
                continue
            address = str(ipaddress.IPv6Address(int(network.network_address) + host))
        else:
            address = address_value(str(ipaddress.IPv6Address(start)), network)
            start += 1
        if address in occupied or address in result:
            if first and count == 1:
                raise IPv6AddressError("该地址已经在本机或网关中使用，未修改。")
            continue
        result.append(address)
    return result


def xattrs(path):
    """逐项读取扩展属性；Linux ACL/安全标签读取失败时不丢弃元数据继续。"""
    if not hasattr(os, "listxattr"):
        return {}
    return {name: os.getxattr(path, name) for name in sorted(os.listxattr(path))}


def file_identity(row, raw, attributes):
    return {"device": row.st_dev, "inode": row.st_ino, "bytes": len(raw),
            "mtime_ns": row.st_mtime_ns, "ctime_ns": row.st_ctime_ns,
            "uid": row.st_uid, "gid": row.st_gid, "mode": stat.S_IMODE(row.st_mode),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "xattrs": {name: hashlib.sha256(value).hexdigest() for name, value in attributes.items()}}


def read_file(path, *, optional=False, private=False, executable=False):
    """不跟随符号链接/硬链接；身份包含原字节 SHA、owner、mode 和 inode。"""
    path = Path(path)
    for parent in path.parents:
        if parent.is_symlink():
            raise IPv6AddressError("IPv6 配置来源父目录包含符号链接。")
    try:
        before = path.lstat()
    except FileNotFoundError:
        if optional:
            return None, {"absent": True}
        raise IPv6AddressError("IPv6 实际配置来源不存在：" + str(path))
    mode = stat.S_IMODE(before.st_mode)
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != 0 or
            before.st_size > MAX_FILE or (os.name != "nt" and (mode & 0o022 or
            (private and mode != 0o600) or (executable and mode != 0o700)))):
        raise IPv6AddressError("IPv6 来源须为 root 管理的受限普通文件。")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise IPv6AddressError("IPv6 来源在打开期间改变。")
        raw = os.read(descriptor, MAX_FILE + 1)
        attributes = xattrs(descriptor)
        after = path.lstat()
    finally:
        os.close(descriptor)
    fields = lambda row: (row.st_dev, row.st_ino, row.st_size, row.st_mtime_ns,
                          row.st_ctime_ns, row.st_uid, row.st_gid, stat.S_IMODE(row.st_mode), row.st_nlink)
    if len(raw) > MAX_FILE or len(raw) != before.st_size or fields(before) != fields(after):
        raise IPv6AddressError("IPv6 来源在读取期间改变。")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise IPv6AddressError("IPv6 来源不是 UTF-8，未尝试重编码整个文件。") from error
    return text, file_identity(before, raw, attributes)


def stanza_rows(text):
    rows = []
    lines = text.splitlines(keepends=True)
    offsets, cursor = [], 0
    for line in lines:
        offsets.append(cursor)
        cursor += len(line)
    for index, line in enumerate(lines):
        clean = line.split("#", 1)[0].strip()
        if not clean.startswith("iface "):
            continue
        values = clean.split()
        if len(values) != 4:
            raise IPv6AddressError("iface 行存在未知参数，不能证明局部写入范围。")
        name, family, method = values[1:]
        end = len(text)
        for later in range(index + 1, len(lines)):
            candidate = lines[later].split("#", 1)[0].strip()
            if candidate and candidate.split()[0] in ("iface", "auto", "allow-auto", "allow-hotplug", "mapping", "source", "source-directory"):
                end = offsets[later]
                break
        rows.append({"interface": name, "family": family, "method": method,
                     "start": offsets[index], "header_end": offsets[index] + len(line), "end": end})
    return rows


def native_lines(text):
    """原生 ifupdown 支持续行但不支持行尾注释；不把禁脚本行误拆丢弃。"""
    pending = ""
    for line in text.splitlines():
        stripped = line.rstrip()
        if not pending and line.lstrip().startswith("#"):
            if stripped.endswith("\\"):
                raise IPv6AddressError("ifupdown 整行注释以续行符结尾，原生解释存在歧义，未继续推断 hook。")
            continue
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        value = pending + line
        pending = ""
        if value.lstrip().startswith("#"):
            continue
        if "#" in value:
            raise IPv6AddressError("ifupdown 原生配置含不支持的行尾注释，无法可靠证明 hook/来源图。")
        if value.strip():
            yield value.strip()
    if pending:
        raise IPv6AddressError("ifupdown 配置续行未完成，未猜测实际来源。")


def block_text(interface, addresses, newline="\n"):
    name = interface_name(interface)
    if not addresses:
        return ""
    lines = ["    # BEGIN " + OWNER + " " + name]
    for address in sorted(addresses, key=lambda value: int(ipaddress.IPv6Address(value))):
        # 后续原生 ifup 只在全机没有同值地址时 add；已有地址须恰好是
        # 本接口的健康 global /128，才允许幂等通过。所有值均先验证，
        # 以下是本工具生成的固定命令模板，不执行备份中的任意 shell。
        # 不用 replace 改写管理员地址，不加 pre-down 自动删除；显式撤销
        # 由受控恢复负责，原生 ifdown 的地址清理行为仍完整保留。
        check = ("{split($4,a,\"/\"); if($3==\"inet6\" && a[1]==\"" + address +
                 "\") {n++; if($2==\"" + name + "\" && a[2]==\"128\" && $5==\"scope\" && "
                 "$6==\"global\" && $0 !~ /(^|[[:space:]])(tentative|dadfailed|deprecated|dynamic|temporary)([[:space:]]|$)/ "
                 "&& $0 !~ /preferred_lft 0sec/) good++}} END{if(n==0)exit 2; exit(n==1 && good==1 ? 0 : 1)}")
        lines.append("    post-up rows=$(/usr/sbin/ip -o -6 address show) || exit 1; "
                     "printf '%s\\n' \"$rows\" | /usr/bin/awk '" + check + "'; state=$?; "
                     "case \"$state\" in 0) : ;; 2) /usr/sbin/ip -6 address add " +
                     address + "/128 dev " + name + " ;; *) exit 1 ;; esac")
    lines.append("    # END " + OWNER + " " + name)
    return newline.join(lines) + newline


def managed_block(text, stanza):
    segment = text[stanza["header_end"]:stanza["end"]]
    marker = "# BEGIN " + OWNER + " " + stanza["interface"]
    end_marker = "# END " + OWNER + " " + stanza["interface"]
    lines = segment.splitlines(keepends=True)
    starts = [index for index, line in enumerate(lines) if marker in line]
    ends = [index for index, line in enumerate(lines) if end_marker in line]
    if not starts and not ends:
        if OWNER in segment:
            raise IPv6AddressError("iface 中存在未知的 IPv6 受管标记。")
        return [], None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise IPv6AddressError("IPv6 受管块重复或不完整。")
    actual = "".join(lines[starts[0]:ends[0] + 1])
    addresses = []
    for line in lines[starts[0] + 1:ends[0]]:
        match = re.search(r";; 2\) /usr/sbin/ip -6 address add ([0-9a-f:]+)/128 dev " + re.escape(stanza["interface"]) + r" ;; \*\) exit 1 ;; esac\r?\n?\Z", line)
        if match:
            address = str(ipaddress.IPv6Address(match.group(1)))
            if address != match.group(1) or address in addresses:
                raise IPv6AddressError("IPv6 受管地址重复或不是规范形式。")
            addresses.append(address)
    newline = "\r\n" if "\r\n" in actual else "\n"
    if not addresses or actual != block_text(stanza["interface"], addresses, newline):
        raise IPv6AddressError("IPv6 受管块包含外来编辑，未执行其中的命令或覆盖。")
    start = stanza["header_end"] + sum(len(line) for line in lines[:starts[0]])
    return addresses, (start, start + len(actual))


def patch_block(text, stanza, addresses):
    """仅替换目标 iface 的本工具块，保留所有非目标原字节。"""
    _, span = managed_block(text, stanza)
    newline = "\r\n" if "\r\n" in text else "\n"
    replacement = block_text(stanza["interface"], addresses, newline)
    if span:
        candidate = text[:span[0]] + replacement + text[span[1]:]
    else:
        insert = stanza["header_end"]
        if insert and not text[:insert].endswith(("\n", "\r")):
            replacement = newline + replacement
        candidate = text[:insert] + replacement + text[insert:]
    rows = [row for row in stanza_rows(candidate) if row["interface"] == stanza["interface"] and row["family"] == stanza["family"]]
    if len(rows) != 1 or set(managed_block(candidate, rows[0])[0]) != set(addresses):
        raise IPv6AddressError("IPv6 局部候选未读回一致。")
    return candidate


def native_hook(interfaces):
    """只渲染本工具拥有的有限 /128；原生 ifupdown 调用，不修改 cloud-init。

    原生 hook 可以被 IPv4/IPv6 各调用一次，也有 --all/meta 事件。未知
    接口和 stop/meta 事件不操作，受管接口在固定私有运行锁下仅 add。
    自身失败只打印标准错误，原生主接口仍按原规则完成启动。
    """
    if not interfaces:
        return None
    names = sorted(interface_name(name) for name in interfaces)
    lines = ["#!/bin/sh", "# " + OWNER + ": canonical native ifupdown hook",
             "# 只附加受管 IPv6；不替换主地址，不修改 RA/网关/MTU，不在 ifdown 删除。",
             "# meta、未知接口和停止事件跳过；重复调用只接受健康且唯一的 exact /128。",
             "umask 077", '[ "${MODE-}" = "start" ] || exit 0',
             '[ "${PHASE-}" = "post-up" ] || exit 0',
             'case "${ADDRFAM-}" in inet|inet6) ;; *) exit 0 ;; esac',
             'case "${IFACE-}" in ' + "|".join(names) + ') ;; *) exit 0 ;; esac',
             "# 私有 /run 目录防止锁符号链接；最多等 10 秒，不无限阻塞原生网络启动。",
             '[ ! -L /run/reality-site ] || exit 0',
             '/usr/bin/mkdir -p /run/reality-site || exit 0',
             '[ "$(/usr/bin/stat -c \'%u:%a\' /run/reality-site)" = "0:700" ] || exit 0',
             '[ ! -L ' + LOCK + ' ] || exit 0',
             'if [ -e ' + LOCK + ' ]; then',
             '    [ -f ' + LOCK + ' ] || exit 0',
             '    [ "$(/usr/bin/stat -c \'%u:%a:%h\' ' + LOCK + ')" = "0:600:1" ] || exit 0',
             'fi', 'exec 9>' + LOCK + ' || exit 0',
             '/usr/bin/flock -w 10 9 || exit 0',
             'ensure_address() {',
             '    iface="$1"; address="$2"',
             '    rows=$(/usr/sbin/ip -o -6 address show) || return 1',
             '    printf \'%s\\n\' "$rows" | /usr/bin/awk -v interface="$iface" -v address="$address" \'',
             '        {split($4,a,"/"); if($3=="inet6" && a[1]==address) {n++;',
             '          if($2==interface && a[2]=="128" && $5=="scope" && $6=="global" &&',
             '             $0 !~ /(^|[[:space:]])(tentative|dadfailed|deprecated|dynamic|temporary)([[:space:]]|$)/ &&',
             '             $0 !~ /preferred_lft 0sec/) good++}}',
             '        END{if(n==0)exit 2; exit(n==1 && good==1 ? 0 : 1)}\'',
             '    state=$?',
             '    case "$state" in',
             '        0) return 0 ;;',
             '        2) /usr/sbin/ip -6 address add "$address/128" dev "$iface" ;;',
             '        *) return 1 ;;',
             '    esac', '}', 'case "$IFACE" in']
    for name in names:
        lines.append('    ' + name + ')')
        for address in sorted(interfaces[name]["addresses"], key=lambda value: int(ipaddress.IPv6Address(value))):
            network = ipaddress.IPv6Network(address + "/64", strict=False)
            if address_value(address, network) != address:
                raise IPv6AddressError("原生 hook 候选地址不是规范的有限公网 /128。")
            lines.append('        ensure_address ' + name + ' ' + address +
                         ' || printf \'reality-ipv6: conflict or add failure for %s\\n\' ' + address + ' >&2')
        lines.append('        ;;')
    lines.extend(['esac', 'exit 0'])
    return "\n".join(lines) + "\n"


def validate_payload(payload):
    if (not isinstance(payload, dict) or set(payload) != {"schema", "kind", "owner", "machine", "scope", "managed", "active"} or
            payload["schema"] != SCHEMA or type(payload["schema"]) is not int or payload["kind"] != KIND or payload["owner"] != OWNER):
        raise IPv6AddressError("IPv6 备份格式不兼容。")
    machine, scope = payload["machine"], payload["scope"]
    if (not isinstance(machine, dict) or set(machine) != {"machine_id_sha256", "root_device", "root_inode"} or
            not re.fullmatch(r"[0-9a-f]{64}", str(machine["machine_id_sha256"])) or
            any(type(machine[key]) is not int or machine[key] < 0 for key in ("root_device", "root_inode"))):
        raise IPv6AddressError("IPv6 备份实例身份不兼容。")
    if (not isinstance(scope, dict) or set(scope) != {"interface", "prefix", "source", "iface_source", "family"} or
            scope["source"] != HOOK or not SOURCE.fullmatch(str(scope["iface_source"])) or scope["family"] not in ("inet", "inet6")):
        raise IPv6AddressError("IPv6 备份来源不是本功能的有限 ifupdown 范围。")
    interface_name(scope["interface"])
    prefix = prefix_value(scope["prefix"])
    if str(prefix) != scope["prefix"]:
        raise IPv6AddressError("IPv6 备份前缀不规范。")
    for key in ("managed", "active"):
        rows = payload[key]
        if (not isinstance(rows, list) or len(rows) > MAX_MANAGED or not all(isinstance(row, str) for row in rows) or len(set(rows)) != len(rows) or
                any(address_value(row, prefix) != row for row in rows)):
            raise IPv6AddressError("IPv6 备份地址列表不规范。")
    if not set(payload["active"]) <= set(payload["managed"]):
        raise IPv6AddressError("IPv6 备份不能恢复外来运行地址。")
    return copy.deepcopy(payload)


@dataclass(frozen=True)
class Plan:
    before: dict
    candidate: dict
    identity: dict
    sources: dict
    receipt_text: str | None

    def fingerprint(self):
        return fingerprint({"before": self.before, "candidate": self.candidate, "identity": self.identity})


class IPv6AddressManager:
    def __init__(self, deployment, host, *, backup_store=None, native_guard=None,
                 monotonic=None, sleep=None, random_bits=None):
        self.deployment, self.host, self.paths = deployment, host, deployment.paths
        self.run, self.say, self.store = deployment.run, host.say, backup_store
        self.native_guard = native_guard or self.require_native
        self.monotonic, self.sleep = monotonic or time.monotonic, sleep or time.sleep
        self.random_bits = random_bits or secrets.randbits
        self.receipt = self.paths.at(RECEIPT)
        self.hook = self.paths.at(HOOK)

    def require_native(self):
        if os.name != "posix" or os.geteuid() != 0 or self.paths.root.resolve() != Path("/"):
            raise IPv6AddressError("IPv6 应用要求真实 Debian/Linux root；测试 root 只能使用显式假后端。")

    def command(self, argv, *, timeout=15, check=True):
        try:
            result = self.run(argv, check=False, quiet=True, timeout=timeout)
        except FileNotFoundError as error:
            raise IPv6AddressError("缺少本项必要的 Debian 原生命令：" + argv[0]) from error
        if check and result.returncode != 0:
            raise IPv6AddressError("原生命令未成功：" + " ".join(argv[:4]) + "（状态 " + str(result.returncode) + "）。")
        return result

    def json_command(self, argv):
        try:
            value = json.loads(self.command(argv).stdout)
        except (ValueError, TypeError) as error:
            raise IPv6AddressError("原生 ip 未返回兼容 JSON，未猜测网络状态。") from error
        if not isinstance(value, list):
            raise IPv6AddressError("原生 ip JSON 不是列表。")
        return value

    def machine(self):
        text, _ = read_file(self.paths.at("/etc/machine-id"))
        value = text.strip()
        if not re.fullmatch(r"[0-9a-f]{32}", value):
            raise IPv6AddressError("无法验证当前机器身份。")
        root = self.paths.root.stat()
        return {"machine_id_sha256": hashlib.sha256(value.encode("ascii")).hexdigest(),
                "root_device": root.st_dev, "root_inode": root.st_ino}

    def boot_id(self):
        """固定 proc 路径有界读取；proc 虚拟文件的 st_size=0 不代表空内容。"""
        path = self.paths.at("/proc/sys/kernel/random/boot_id")
        if any(parent.is_symlink() for parent in path.parents):
            raise IPv6AddressError("boot_id 固定读取路径含链接。")
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            row = os.fstat(descriptor)
            if not stat.S_ISREG(row.st_mode) or row.st_uid != 0:
                raise IPv6AddressError("boot_id 原生读取对象不兼容。")
            raw = os.read(descriptor, 128)
        finally:
            os.close(descriptor)
        try:
            value = raw.decode("ascii").strip()
        except UnicodeDecodeError as error:
            raise IPv6AddressError("boot_id 不是 ASCII UUID。") from error
        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value):
            raise IPv6AddressError("boot_id 原生 UUID 不兼容。")
        return value

    def runtime(self, interface=None):
        argv = ["ip", "-j", "-6", "address", "show"] + (["dev", interface] if interface else [])
        rows = self.json_command(argv)
        result = []
        for row in rows:
            name = row.get("ifname")
            if not isinstance(name, str) or not IFACE.fullmatch(name):
                raise IPv6AddressError("原生 ip 网卡名称不兼容。")
            info = []
            for item in row.get("addr_info", []):
                if item.get("family") != "inet6":
                    continue
                try:
                    address = str(ipaddress.IPv6Address(item["local"]))
                except (KeyError, ValueError) as error:
                    raise IPv6AddressError("原生 IPv6 地址行不兼容。") from error
                flags = set(item.get("flags", []))
                flags.update(key for key in ("tentative", "dadfailed", "deprecated", "dynamic", "temporary") if item.get(key) is True)
                preferred = ("tentative" not in flags and "dadfailed" not in flags and "deprecated" not in flags and item.get("preferred_life_time", 1) != 0)
                info.append({"address": address, "prefixlen": item.get("prefixlen"), "scope": item.get("scope"),
                             "flags": sorted(flags), "protocol": item.get("protocol"), "preferred": preferred})
            result.append({"interface": name, "ifindex": row.get("ifindex"), "mtu": row.get("mtu"),
                           "operstate": row.get("operstate"), "link_address": row.get("address"),
                           "addresses": sorted(info, key=lambda item: int(ipaddress.IPv6Address(item["address"])))})
        if interface and (len(result) != 1 or result[0]["interface"] != interface):
            raise IPv6AddressError("所选网卡不存在或原生返回不唯一。")
        if len({row["interface"] for row in result}) != len(result):
            raise IPv6AddressError("原生 ip 返回重复接口，未继续推断全机地址占用。")
        return sorted(result, key=lambda row: row["interface"])

    def routes(self):
        rows = self.json_command(["ip", "-j", "-6", "route", "show", "table", "main"])
        # RA 剩余寿命自然减少，不作为 CAS 的状态变化；网关、接口、规则、
        # metric 和协议仍参与确认。没有修改或关闭 RA。
        return sorted([{key: copy.deepcopy(value) for key, value in row.items() if key not in ("expires", "cache")}
                       for row in rows], key=fingerprint)

    def graph(self):
        """遵循实际 source/source-directory 图，不把闲置 .d 文件当有效来源。"""
        if self.command(["systemctl", "is-active", "networking.service"], check=False).stdout.strip() != "active":
            raise IPv6AddressError("未确认 ifupdown networking 为实际管理器；本版不猜持久来源。")
        for service in ("systemd-networkd.service", "NetworkManager.service"):
            if self.command(["systemctl", "is-active", service], check=False).stdout.strip() == "active":
                raise IPv6AddressError("检测到 networkd/NetworkManager；本版暂不自动写该管理器的 IPv6 来源。")
        for binary in ("ifup", "ifquery"):
            result = self.command([binary, "--version"])
            if not re.search(r"(?m)^" + binary + r" version [0-9]+(?:\.[0-9]+){1,2}(?:[-+][^\s]+)?\s*$", result.stdout + "\n" + result.stderr):
                raise IPv6AddressError("未确认传统 ifupdown 实现；ifupdown2/未知实现不套用本机 hook 模板。")
        startup = self.command(["systemctl", "show", "networking.service", "--property=ExecStart", "--value"]).stdout.strip()
        starts = re.findall(r"\{\s*path=(\S+)\s*;\s*argv\[\]=(.*?)\s*;", startup)
        if (len(starts) != 1 or starts[0][0] not in ("/sbin/ifup", "/usr/sbin/ifup") or
                starts[0][1].split() != [starts[0][0], "-a", "--read-environment"]):
            raise IPv6AddressError("networking 实际 ExecStart 不是受支持的原生 ifup 模板；不接受禁脚本、替代 -i 或包装器。")
        if list(self.paths.at("/etc/netplan").glob("*.yaml")):
            raise IPv6AddressError("检测到 Netplan YAML；本版不修改其生成的 ifupdown/networkd 结果。")
        sources, stack = {}, set()

        def visit(logical):
            if not SOURCE.fullmatch(logical):
                raise IPv6AddressError("ifupdown 包含本版无法可靠写入的来源路径。")
            if logical in stack:
                raise IPv6AddressError("ifupdown source 图存在循环。")
            if logical in sources:
                raise IPv6AddressError("ifupdown 同一来源被重复引用。")
            text, identity = read_file(self.paths.at(logical))
            # cloud-init 生成的 ifupdown 文件只作为权威 iface 依赖读取/CAS；
            # 附加地址写原生 if-up.d hook，不关闭或改写 cloud-init 数据源。
            sources[logical] = (text, identity)
            if len(sources) > MAX_GRAPH_FILES or sum(len(value[0].encode("utf-8")) for value in sources.values()) > MAX_GRAPH_BYTES:
                raise IPv6AddressError("ifupdown 来源图过大，未继续自动修改。")
            stack.add(logical)
            for clean in native_lines(text):
                parts = clean.split()
                if parts[0] not in ("source", "source-directory"):
                    continue
                if len(parts) != 2 or not parts[1].startswith("/etc/network/") or any(char in parts[1] for char in "$`\\;|{}"):
                    raise IPv6AddressError("ifupdown source 不是可证明的单个普通路径/glob。")
                local = self.paths.at(parts[1])
                if parts[0] == "source-directory":
                    if local.is_symlink() or not local.is_dir():
                        raise IPv6AddressError("ifupdown source-directory 不存在或为链接。")
                    files = sorted((path for path in local.iterdir() if re.fullmatch(r"[A-Za-z0-9_-]+", path.name)), key=str)
                else:
                    import glob
                    files = [Path(value) for value in sorted(glob.glob(str(local)))]
                for file in files:
                    visit("/" + file.relative_to(self.paths.root).as_posix())
            stack.remove(logical)

        visit("/etc/network/interfaces")
        names = self.command(["ifquery", "--list"]).stdout.split()
        if not names:
            raise IPv6AddressError("ifquery 未确认有效 iface，未写持久配置。")
        automatic = self.command(["ifquery", "--list", "--allow=auto"]).stdout.split()
        return sources, set(names) & set(automatic)

    def source_for(self, interface, sources, active_names):
        if interface not in active_names:
            raise IPv6AddressError("所选网卡不在原生 ifquery auto 启动列表中，无法证明重启时 ifup -a 会执行持久 hook。")
        rows = []
        for path, (text, _) in sources.items():
            import fnmatch
            for line in native_lines(text):
                values = line.split()
                if not values:
                    continue
                if values[0] in ("no-scripts", "mapping"):
                    if len(values) < 2 or any(fnmatch.fnmatchcase(interface, value) for value in values[1:]):
                        raise IPv6AddressError("实际 ifupdown 来源禁用脚本或映射所选接口，无法证明原生 hook 会按该物理接口执行。")
                if values[0] == "rename":
                    if any("=" not in value or any(fnmatch.fnmatchcase(interface, side) for side in value.split("=", 1)) for value in values[1:]):
                        raise IPv6AddressError("实际 ifupdown 来源会重命名所选接口，未猜测原生 hook 的物理接口。")
            rows.extend(dict(row, path=path) for row in stanza_rows(text) if row["interface"] == interface)
        if any(row["family"] not in ("inet", "inet6") for row in rows):
            raise IPv6AddressError("iface 包含未知地址族，不能证明附加钩子范围。")
        preferred = [row for row in rows if row["family"] == "inet6"] or [row for row in rows if row["family"] == "inet"]
        if len(preferred) != 1:
            raise IPv6AddressError("实际 iface 来源不唯一；未任选闲置配置覆盖。")
        # 同一接口/地址族的多 iface 语义复杂，保留原功能并要求先人工整理。
        for family in ("inet", "inet6"):
            if sum(row["family"] == family for row in rows) > 1:
                raise IPv6AddressError("同一网卡地址族有多个 iface 定义，未自动改写。")
        return preferred[0]

    def receipt_value(self, sources, machine):
        text, identity = read_file(self.receipt, optional=True, private=True)
        hook_text, hook_identity = read_file(self.hook, optional=True, executable=True)
        if text is None:
            if hook_text is not None:
                raise IPv6AddressError("固定 if-up.d 路径已有脚本但缺少本机归属回执，未认领或覆盖。")
            return {"schema": SCHEMA, "owner": OWNER, "machine": machine, "status": "active", "interfaces": {}}, text, identity, hook_text, hook_identity
        try:
            value = json.loads(text)
        except ValueError as error:
            raise IPv6AddressError("IPv6 归属回执不是有效 JSON。") from error
        if (not isinstance(value, dict) or set(value) != {"schema", "owner", "machine", "status", "interfaces"} or
                value["schema"] != SCHEMA or type(value["schema"]) is not int or value["owner"] != OWNER or
                value["machine"] != machine or value["status"] != "active" or not isinstance(value["interfaces"], dict)):
            raise IPv6AddressError("IPv6 实际来源与本机回执不一致或存在未决修改，未沿用旧数据。")
        count = 0
        for name, row in value["interfaces"].items():
            interface_name(name)
            if (not isinstance(row, dict) or set(row) != {"iface_source", "family", "addresses"} or
                    not SOURCE.fullmatch(str(row["iface_source"])) or row["family"] not in ("inet", "inet6") or
                    not isinstance(row["addresses"], list) or not row["addresses"] or
                    not all(isinstance(address, str) for address in row["addresses"])):
                raise IPv6AddressError("IPv6 回执接口或有限地址范围不兼容。")
            actual_sources = [dict(stanza, path=path) for path, (source_text, _) in sources.items()
                              for stanza in stanza_rows(source_text) if stanza["interface"] == name and stanza["family"] == row["family"]]
            if len(actual_sources) != 1 or actual_sources[0]["path"] != row["iface_source"]:
                raise IPv6AddressError("IPv6 受管接口的实际 ifupdown 来源已迁移，未复用旧归属。")
            try:
                canonical_addresses = sorted(set(row["addresses"]), key=lambda address: int(ipaddress.IPv6Address(address)))
                for address in row["addresses"]:
                    prefix = ipaddress.IPv6Network(address + "/64", strict=False)
                    if address_value(address, prefix) != address:
                        raise IPv6AddressError("IPv6 回执地址不规范。")
            except ValueError as error:
                raise IPv6AddressError("IPv6 回执地址不兼容。") from error
            if row["addresses"] != canonical_addresses:
                raise IPv6AddressError("IPv6 回执地址有重复或顺序不规范。")
            count += len(row["addresses"])
        if count > MAX_MANAGED or hook_text != native_hook(value["interfaces"]):
            raise IPv6AddressError("实际 if-up.d hook 与回执不是逐字一致的本机模板，未执行未知脚本或覆盖。")
        return value, text, identity, hook_text, hook_identity

    def choose_scope(self, args=None):
        runtime, routes = self.runtime(), self.routes()
        candidates = []
        defaults = [row for row in routes if row.get("dst") == "default" and row.get("dev")]
        preferred_interfaces = {row["dev"] for row in defaults if row.get("metric", 0) == min((value.get("metric", 0) for value in defaults), default=0)}
        for row in runtime:
            if row["interface"] == "lo" or row["operstate"] not in (None, "UP", "UNKNOWN"):
                continue
            prefixes = set()
            for item in row["addresses"]:
                address = ipaddress.IPv6Address(item["address"])
                if item["preferred"] and item["scope"] == "global" and item["prefixlen"] == 64 and address in GLOBAL_SPACE:
                    prefixes.add(str(ipaddress.IPv6Network(item["address"] + "/64", strict=False)))
            candidates.extend((row["interface"], prefix) for prefix in sorted(prefixes))
        if preferred_interfaces:
            preferred = [row for row in candidates if row[0] in preferred_interfaces]
            candidates = preferred or candidates
        requested_interface = getattr(args, "ipv6_interface", None) if args is not None else None
        requested_prefix = getattr(args, "ipv6_prefix", None) if args is not None else None
        if requested_interface:
            interface_name(requested_interface)
            if not any(row["interface"] == requested_interface for row in runtime):
                raise IPv6AddressError("手工指定的网卡在本机不存在。")
            candidates = [row for row in candidates if row[0] == requested_interface]
        if requested_prefix:
            prefix = str(prefix_value(requested_prefix))
            candidates = [row for row in candidates if row[1] == prefix]
        if len(candidates) == 1:
            interface, prefix = candidates[0]
            self.say("自动读取：网卡 " + interface + "；IPv6 前缀 " + prefix + "。")
            return interface, prefix
        if candidates:
            self.say("检测到多个实际出口/前缀：")
            for index, (interface, prefix) in enumerate(candidates, 1):
                self.say("  " + str(index) + ": " + interface + " / " + prefix)
            choice = self.host.ask("选择一个序号", "1")
            if not str(choice).isdigit() or not 1 <= int(choice) <= len(candidates):
                raise IPv6AddressError("IPv6 接口/前缀序号无效。")
            return candidates[int(choice) - 1]
        interface = requested_interface
        if not interface:
            names = sorted({row["interface"] for row in runtime if row["interface"] != "lo"})
            if len(names) == 1:
                interface = names[0]
                self.say("自动读取网卡：" + interface + "；未检测到可用的全局 /64。")
            else:
                interface = self.host.ask("未读取到唯一 IPv6 出口网卡，请输入实际网卡名", "")
        interface_name(interface)
        if not any(row["interface"] == interface for row in runtime):
            raise IPv6AddressError("输入网卡在本机不存在。")
        prefix = requested_prefix or self.host.ask("未读取到 /64，请输入服务商明确分配的完整 /64 前缀", "")
        return interface, str(prefix_value(prefix))

    def capture(self, interface, prefix):
        interface_name(interface)
        prefix = prefix_value(prefix)
        machine = self.machine()
        sources, names = self.graph()
        source = self.source_for(interface, sources, names)
        receipt, receipt_text, receipt_identity, hook_text, hook_identity = self.receipt_value(sources, machine)
        owned = receipt["interfaces"].get(interface, {}).get("addresses", [])
        managed = sorted((value for value in owned if ipaddress.IPv6Address(value) in prefix), key=lambda value: int(ipaddress.IPv6Address(value)))
        all_runtime = self.runtime()
        selected = [row for row in all_runtime if row["interface"] == interface]
        if len(selected) != 1:
            raise IPv6AddressError("所选网卡不存在或原生返回不唯一。")
        runtime = selected[0]
        active = []
        for row in runtime["addresses"]:
            if row["address"] in managed:
                if row["prefixlen"] != 128 or {"dynamic", "temporary"} & set(row["flags"]) or row["scope"] != "global" or not row["preferred"]:
                    raise IPv6AddressError("受管地址的运行归属/状态已改变，未删除或覆盖。")
                active.append(row["address"])
        payload = {"schema": SCHEMA, "kind": KIND, "owner": OWNER, "machine": machine,
                   "scope": {"interface": interface, "prefix": str(prefix), "source": HOOK,
                             "iface_source": source["path"], "family": source["family"]},
                   "managed": managed, "active": sorted(active, key=lambda value: int(ipaddress.IPv6Address(value)))}
        validate_payload(payload)
        identity = {"machine": machine, "boot_id": self.boot_id(), "sources": {key: value[1] for key, value in sources.items()},
                    "receipt": receipt_identity, "runtime": runtime, "all_runtime": all_runtime,
                    "routes": self.routes(), "source": source, "hook": hook_identity,
                    "hook_text": hook_text, "managed_interfaces": receipt["interfaces"]}
        return payload, sources, receipt_text, identity

    def prepare(self, interface, prefix, *, additions=None, restore=None):
        before, sources, receipt_text, identity = self.capture(interface, prefix)
        candidate = copy.deepcopy(before)
        if restore is not None:
            old = validate_payload(restore)
            if old["machine"] != before["machine"] or old["scope"] != before["scope"]:
                raise IPv6AddressError("IPv6 备份属于其他实例或实际 iface 来源已迁移，未套用旧来源。")
            candidate["managed"], candidate["active"] = old["managed"], old["active"]
        else:
            additions = additions or []
            if not 1 <= len(additions) <= MAX_BATCH:
                raise IPv6AddressError("本次新增地址数量不合法。")
            for value in additions:
                if address_value(value, prefix) != value:
                    raise IPv6AddressError("新增 IPv6 地址不是规范形式。")
            candidate["managed"] = sorted(set(before["managed"]) | set(additions), key=lambda value: int(ipaddress.IPv6Address(value)))
            candidate["active"] = sorted(set(before["active"]) | set(additions), key=lambda value: int(ipaddress.IPv6Address(value)))
        validate_payload(candidate)
        total_managed = sum(len(row["addresses"]) for row in identity["managed_interfaces"].values())
        if len(candidate["managed"]) + total_managed - len(before["managed"]) > MAX_MANAGED:
            raise IPv6AddressError("本工具附加地址总量超过 " + str(MAX_MANAGED) + "，请先整理已有配置。")
        occupied = {row["address"] for device in identity["all_runtime"] for row in device["addresses"]}
        for value in set(candidate["active"]) - set(before["active"]):
            if value in occupied:
                raise IPv6AddressError("候选与管理员已有地址冲突，未认领该地址。")
        fresh = self.capture(interface, prefix)
        if fresh[0] != before or fresh[3] != identity:
            raise IPv6AddressError("IPv6 预检读取期间来源或运行态改变。")
        return Plan(before, candidate, identity, sources, receipt_text)

    def assert_current(self, plan):
        scope = plan.before["scope"]
        payload, _, _, identity = self.capture(scope["interface"], scope["prefix"])
        if payload != plan.before or identity != plan.identity:
            raise IPv6AddressError("确认期间 IPv6 实际来源/运行态改变，请重新进入本菜单。")

    def runtime_guard(self, plan, own_changed):
        """仅所选接口的自身 DAD/附加 /128 可以变化，全机其他地址继续 CAS。"""
        interface = plan.before["scope"]["interface"]
        current = self.runtime()
        before = copy.deepcopy(plan.identity["all_runtime"])
        for devices in (current, before):
            for device in devices:
                if device["interface"] == interface:
                    device["addresses"] = [row for row in device["addresses"] if row["address"] not in own_changed]
        if current != before:
            raise IPv6AddressError("原有地址/网卡状态在本项操作期间改变，未覆盖。")
        routes = self.routes()
        def without_own(rows):
            return [row for row in rows if not (row.get("protocol") == "kernel" and row.get("dst", "").removesuffix("/128") in own_changed)]
        if without_own(routes) != without_own(plan.identity["routes"]):
            raise IPv6AddressError("IPv6 原有路由在本项操作期间改变，未修改网关。")

    def wait_dad(self, interface, values):
        deadline = self.monotonic() + 12
        remaining = set(values)
        while remaining:
            rows = {row["address"]: row for row in self.runtime(interface)[0]["addresses"]}
            for value in list(remaining):
                row = rows.get(value)
                if row is None or row["prefixlen"] != 128 or "dadfailed" in row["flags"]:
                    raise IPv6AddressError("新增地址缺失、前缀改变或重复地址检测失败：" + value)
                if row["preferred"]:
                    remaining.remove(value)
            if remaining:
                if self.monotonic() >= deadline:
                    raise IPv6AddressError("新增地址 DAD 超时，未禁用 DAD：" + ", ".join(sorted(remaining)))
                self.sleep(0.2)

    def probe_address(self, interface, address):
        for host, url in PROBES:
            result = self.command(["curl", "-q", "-6", "--noproxy", "*", "--interface", address,
                "--connect-timeout", "5", "--max-time", "12", "--output", os.devnull,
                "--write-out", "%{http_code}\t%{local_ip}\t%{remote_ip}\t%{ssl_verify_result}", url], timeout=15, check=False)
            values = result.stdout.strip().split("\t")
            if result.returncode != 0 or len(values) != 4:
                continue
            code, local, remote, tls = values
            try:
                target = ipaddress.IPv6Address(remote)
                if ipaddress.IPv6Address(local) != ipaddress.IPv6Address(address):
                    continue
            except ValueError:
                continue
            if not code.isdigit() or not 200 <= int(code) <= 499 or tls != "0" or target not in GLOBAL_SPACE:
                continue
            routes = self.json_command(["ip", "-j", "-6", "route", "get", str(target), "from", address])
            if len(routes) != 1 or routes[0].get("dev") != interface or routes[0].get("type") in ("unreachable", "blackhole", "prohibit"):
                continue
            return {"address": address, "probe_host": host, "source_verified": True, "tls_verified": True}
        raise IPv6AddressError("新增 IPv6 的指定源 HTTPS/路由均未通过，未宣称该地址可用：" + address)

    def write_file(self, path, text, expected, *, private=False, executable=False, on_commit=None):
        """原子替换并记录提交身份，再进行可失败的读回核验。

        os.replace 已完成而读回临时失败时，调用方仍知道自己的新 inode、
        已知字节 SHA 和扩展属性，可以进行完整 CAS 后的有限回撤。若文件
        被他人同期修改，实际身份不匹配便保留现场，不覆盖管理员内容。
        """
        if read_file(path, optional=True, private=private, executable=executable)[1] != expected:
            raise IPv6AddressError("IPv6 来源在写入前已改变。")
        for parent in Path(path).parents:
            if parent.is_symlink():
                raise IPv6AddressError("IPv6 写入父路径含链接。")
        if text is None:
            # 最后一项受管地址移除时才删除本工具完整规范 hook/回执。
            # absence 同样作为提交身份记录；管理员随后新建的文件不会被回撤覆盖。
            if not expected.get("absent"):
                Path(path).unlink()
                if on_commit is not None:
                    on_commit({"absent": True})
            if read_file(path, optional=True, private=private, executable=executable)[1] != {"absent": True}:
                raise IPv6AddressError("IPv6 自有文件删除后被并发创建，未认领外来内容。")
            return {"absent": True}
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=".reality-ipv6-", dir=Path(path).parent)
        temporary = Path(name)
        try:
            mode = 0o600 if private else 0o700 if executable else expected.get("mode", 0o644)
            raw = text.encode("utf-8")
            with os.fdopen(descriptor, "wb") as stream:
                if hasattr(os, "fchmod"):
                    os.fchmod(stream.fileno(), mode)
                else:
                    temporary.chmod(mode)
                if hasattr(os, "fchown"):
                    os.fchown(stream.fileno(), expected.get("uid", 0), expected.get("gid", 0))
                if not expected.get("absent") and hasattr(os, "listxattr"):
                    original_attributes = xattrs(path)
                    for attribute in set(xattrs(temporary)) - set(original_attributes):
                        os.removexattr(temporary, attribute)
                    for attribute, value in original_attributes.items():
                        os.setxattr(temporary, attribute, value)
                    if xattrs(temporary) != original_attributes:
                        raise IPv6AddressError("IPv6 原生来源扩展属性未完整保留，未提交。")
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
                temporary_identity = os.fstat(stream.fileno())
                committed_attributes = xattrs(temporary)
                if os.name != "nt" and (stat.S_IMODE(temporary_identity.st_mode) != mode or
                        temporary_identity.st_uid != expected.get("uid", 0) or temporary_identity.st_gid != expected.get("gid", 0)):
                    raise IPv6AddressError("IPv6 原生来源 owner/mode 未完整保留，未提交。")
            if read_file(path, optional=True, private=private, executable=executable)[1] != expected:
                raise IPv6AddressError("IPv6 来源在原子提交前改变。")
            os.replace(temporary, path)
            committed = Path(path).lstat()
            if (committed.st_dev, committed.st_ino) != (temporary_identity.st_dev, temporary_identity.st_ino):
                raise IPv6AddressError("IPv6 原子提交后目标被并发替换，未认领新的外来文件。")
            committed_identity = file_identity(committed, raw, committed_attributes)
            if on_commit is not None:
                on_commit(committed_identity)
        finally:
            temporary.unlink(missing_ok=True)
        actual_text, identity = read_file(path, private=private, executable=executable)
        if (actual_text != text or identity != committed_identity or (os.name != "nt" and
                (identity["mode"] != mode or identity["uid"] != expected.get("uid", 0) or identity["gid"] != expected.get("gid", 0)))):
            raise IPv6AddressError("IPv6 来源提交后未读回候选。")
        return identity

    def verify(self, plan):
        scope = plan.candidate["scope"]
        current, _, _, identity = self.capture(scope["interface"], scope["prefix"])
        if current != plan.candidate:
            raise IPv6AddressError("IPv6 运行态与持久受管地址未读回一致。")
        if identity["sources"] != plan.identity["sources"]:
            raise IPv6AddressError("IPv6 只读原生 iface 来源在提交后改变，未覆盖。")
        return True

    def apply(self, plan, *, approved=False, operation="allocate"):
        if approved is not True:
            return {"status": "cancelled", "unchanged": True}
        self.native_guard()
        self.assert_current(plan)
        if plan.before == plan.candidate:
            return {"status": "unchanged", "unchanged": True, "verified": True}
        scope = plan.before["scope"]
        interface, path = scope["interface"], self.paths.at(scope["source"])
        # 配置写入不是 namespace 沙箱。备份在第一条 ip add/del 之前保存，
        # 未决/运行态未知也留证据；外部 RestoreCoordinator 已备份时 store=None。
        history = self.store.create(FEATURE, plan.before,
            summary=("附加 IPv6 /128；保留原主地址、RA、网关和非受管配置。",), operation=operation) if self.store is not None else None
        context = self.store.native_operation(history) if history else nullcontext()
        added, removed, attempted_add, attempted_del, written, probes = [], [], [], [], {}, []
        before_text = plan.identity["hook_text"]
        original_receipt = plan.receipt_text
        new_values = sorted(set(plan.candidate["active"]) - set(plan.before["active"]))
        del_values = sorted(set(plan.before["active"]) - set(plan.candidate["active"]))
        own_changed = set(new_values) | set(del_values)
        with context as history_scope:
            try:
                for address in new_values:
                    self.runtime_guard(plan, set(added))
                    self.say("正在添加并验证 IPv6：" + address + "/128。")
                    attempted_add.append(address)
                    self.command(["ip", "-6", "address", "add", address + "/128", "dev", interface])
                    added.append(address)
                self.wait_dad(interface, added)
                for address in added:
                    probes.append(self.probe_address(interface, address))
                self.runtime_guard(plan, set(added))
                # 来源 graph/回执仍使用确认前的 identities，不能在新增后
                # capture 并认领管理员的并发编辑。只原样核对权威来源文件。
                sources, names = self.graph()
                if {key: value[1] for key, value in sources.items()} != plan.identity["sources"]:
                    raise IPv6AddressError("IPv6 源文件在验证期间被编辑。")
                receipt, _, receipt_identity, _, hook_identity = self.receipt_value(sources, plan.before["machine"])
                if receipt_identity != plan.identity["receipt"]:
                    raise IPv6AddressError("IPv6 回执在验证期间被编辑。")
                if hook_identity != plan.identity["hook"]:
                    raise IPv6AddressError("IPv6 原生 hook 在验证期间被编辑。")
                stanza = self.source_for(interface, sources, names)
                if stanza["path"] != scope["iface_source"] or stanza["family"] != scope["family"]:
                    raise IPv6AddressError("IPv6 原生 iface 来源在验证期间迁移。")
                all_owned = receipt["interfaces"].get(interface, {}).get("addresses", [])
                other = [value for value in all_owned if ipaddress.IPv6Address(value) not in prefix_value(scope["prefix"])]
                all_candidate = sorted(set(other) | set(plan.candidate["managed"]), key=lambda value: int(ipaddress.IPv6Address(value)))
                if all_candidate:
                    receipt["interfaces"][interface] = {"iface_source": scope["iface_source"], "family": scope["family"], "addresses": all_candidate}
                else:
                    receipt["interfaces"].pop(interface, None)
                candidate_text = native_hook(receipt["interfaces"])
                if candidate_text != before_text:
                    written["source"] = self.write_file(path, candidate_text, plan.identity["hook"], executable=True,
                        on_commit=lambda value: written.update(source=value))
                receipt_candidate = canonical(receipt).decode("utf-8") if receipt["interfaces"] else None
                if receipt_candidate != original_receipt:
                    written["receipt"] = self.write_file(self.receipt, receipt_candidate, plan.identity["receipt"], private=True,
                        on_commit=lambda value: written.update(receipt=value))
                self.command(["ifquery", "--list"])
                if candidate_text is not None:
                    listed = self.command(["run-parts", "--test", "/etc/network/if-up.d"]).stdout.splitlines()
                    if HOOK not in listed:
                        raise IPv6AddressError("原生 run-parts 未列出可执行的固定 IPv6 hook，未宣称持久配置可用。")
                for address in del_values:
                    self.runtime_guard(plan, set(added) | set(removed))
                    rows = {row["address"]: row for row in self.runtime(interface)[0]["addresses"]}
                    if address not in rows or rows[address]["prefixlen"] != 128 or not rows[address]["preferred"]:
                        raise IPv6AddressError("恢复要撤销的附加地址已被他人修改，未执行删除。")
                    attempted_del.append(address)
                    self.command(["ip", "-6", "address", "del", address + "/128", "dev", interface])
                    removed.append(address)
                self.runtime_guard(plan, own_changed)
                self.verify(plan)
            except BaseException as error:
                try:
                    self.runtime_guard(plan, own_changed)
                    runtime_now = {row["address"]: row for row in self.runtime(interface)[0]["addresses"]}
                    # 命令异常/非零退出之后出现的未确认地址也可能是并发
                    # 管理员写入，不能凭“曾尝试 add”就认领并删除。反之，
                    # del 的结果未知且地址消失也不自动重发；保留未决备份。
                    if any(value in runtime_now for value in set(attempted_add) - set(added)) or any(
                            value not in runtime_now for value in set(attempted_del) - set(removed)):
                        raise IPv6AddressError("原生地址命令结果未知，保留当前状态，未把并发地址当作自有回撤。")
                    # 只回撤仍等于本轮候选的自有文件；未写来源也要保持原
                    # 身份，管理员的同期修改不会被旧整份文件覆盖。
                    for logical, (_, expected) in plan.sources.items():
                        current_identity = read_file(self.paths.at(logical))[1]
                        if current_identity != expected:
                            raise IPv6AddressError("IPv6 失败期间来源被他人修改。")
                    if read_file(self.hook, optional=True, executable=True)[1] != written.get("source", plan.identity["hook"]):
                        raise IPv6AddressError("IPv6 失败期间原生 hook 被他人修改。")
                    if read_file(self.receipt, optional=True, private=True)[1] != written.get("receipt", plan.identity["receipt"]):
                        raise IPv6AddressError("IPv6 失败期间回执被他人修改。")
                    for address in removed:
                        self.command(["ip", "-6", "address", "add", address + "/128", "dev", interface])
                    self.wait_dad(interface, removed)
                    for address in added:
                        rows = {row["address"]: row for row in self.runtime(interface)[0]["addresses"]}
                        if address in rows:
                            if rows[address]["prefixlen"] != 128 or {"dynamic", "temporary"} & set(rows[address]["flags"]):
                                raise IPv6AddressError("新增地址的运行归属已改变。")
                            self.command(["ip", "-6", "address", "del", address + "/128", "dev", interface])
                    if "source" in written:
                        self.write_file(path, before_text, written["source"], executable=True)
                    if "receipt" in written:
                        self.write_file(self.receipt, original_receipt, written["receipt"], private=True)
                    final = self.capture(interface, scope["prefix"])[0]
                    if final != plan.before:
                        raise IPv6AddressError("IPv6 有限回撤未读回原状态。")
                    self.runtime_guard(plan, set())
                except BaseException as rollback_error:
                    if history:
                        self.store.finish(history_scope.record, status="recovery_pending", result={"verified": False, "error_type": type(error).__name__})
                    raise IPv6AddressError("IPv6 回撤尚未确认；保留相关备份与当前来源。") from rollback_error
                if history:
                    self.store.finish(history_scope.record, status="failed", result={"rolled_back": True, "error_type": type(error).__name__})
                raise
            if history:
                self.store.finish(history_scope.record, status="complete", result={"verified": True, "added": added, "removed": removed})
        if added:
            self.say("新增 IPv6 已通过 DAD、指定源 IPv6 路由与 HTTPS 出站检查；已保存原生 hook。")
        else:
            self.say("受管 IPv6 恢复已核对地址与实际原生 hook。")
        self.say("重启后持久性与外部 TCP/UDP 入站需另行验收。")
        return {"status": "active", "verified": True, "added": added, "removed": removed,
                "source": scope["source"], "probes": probes, "reboot_verified": False,
                "external_inbound_verified": False}

    @contextmanager
    def lock(self):
        """只在最终确认后取得功能锁；prepare 不创建锁/备份/临时地址。"""
        if fcntl is None:
            raise IPv6AddressError("正式 IPv6 功能锁需要 Linux flock。")
        path = self.paths.at(LOCK)
        for parent in path.parents:
            if parent.is_symlink():
                raise IPv6AddressError("IPv6 锁父路径含链接。")
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        parent_stat = path.parent.stat()
        if parent_stat.st_uid != 0 or stat.S_IMODE(parent_stat.st_mode) != 0o700:
            raise IPv6AddressError("IPv6 私有运行锁目录身份异常。")
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            row = os.fstat(descriptor)
            if not stat.S_ISREG(row.st_mode) or row.st_nlink != 1 or row.st_uid != 0 or stat.S_IMODE(row.st_mode) != 0o600:
                raise IPv6AddressError("IPv6 锁文件身份异常。")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise IPv6AddressError("IPv6 地址菜单当前有另一项操作。") from error
            if path.stat().st_ino != row.st_ino:
                raise IPv6AddressError("IPv6 锁在取得期间被替换。")
            yield
        finally:
            os.close(descriptor)

    def setup(self, args=None):
        self.native_guard()
        interface, prefix = self.choose_scope(args)
        before, _, _, identity = self.capture(interface, prefix)
        count_value = getattr(args, "ipv6_count", None) if args is not None else None
        if count_value is None:
            count_value = self.host.ask("本次新增数量（每次 1–" + str(MAX_BATCH) + "）", "1")
        if not str(count_value).isdigit():
            raise IPv6AddressError("新增数量需为整数。")
        count = int(count_value)
        first = getattr(args, "ipv6_address", None) if args is not None else None
        if first is None:
            first = self.host.ask("起始完整 IPv6 或 ::100 后缀（回车自动随机生成）", "")
        occupied = {row["address"] for device in identity["all_runtime"] for row in device["addresses"]}
        occupied.update(row["gateway"] for row in identity["routes"] if row.get("gateway"))
        additions = requested_addresses(prefix, first, count, occupied, random_bits=self.random_bits)
        if self.paths.root.resolve() == Path("/"):
            for value in additions:
                address_value(value, prefix, allow_documentation=False)
        plan = self.prepare(interface, prefix, additions=additions)
        self.say("将新增 " + str(len(additions)) + " 个 /128；实际持久 hook：" + plan.before["scope"]["source"] + "。")
        self.say("已核实的原生 iface 来源（只读保留）：" + plan.before["scope"]["iface_source"] + "。")
        for value in additions:
            self.say("  " + value + "/128")
        self.say("接口显示 /64 不证明整段归属；确认前请已核实服务商允许使用所选整段。")
        if self.host.confirm_yes_no("确认已获整段地址分配并执行 IPv6 新增与持久配置") is not True:
            self.say("已取消；未增加地址、未写配置、未创建相关备份。")
            return {"status": "cancelled", "unchanged": True}
        if self.store is None or BACKUP_MODULE is None:
            raise IPv6AddressError("IPv6 配置缺少统一操作备份，未执行地址修改。")
        with self.lock():
            self.assert_current(plan)
            if self.store is not None:
                for record in self.store.list(FEATURE):
                    if record.manifest["status"] in BACKUP_MODULE.PROTECTED_STATUSES:
                        raise IPv6AddressError("IPv6 功能存在未决操作，须先核实相关运行状态。")
            return self.apply(plan, approved=True)


def register_handlers(registry, deployment, host, args=None):
    """统一恢复菜单调用；只合并本功能块和归属 /128，不执行历史 hooks。"""
    if BACKUP_MODULE is None:
        raise IPv6AddressError("IPv6 恢复缺少统一备份协议。")
    manager = IPv6AddressManager(deployment, host)
    applied = {}

    def prepare(payload):
        value = validate_payload(payload)
        scope = value["scope"]
        current = manager.prepare(scope["interface"], scope["prefix"], restore=value)
        return BACKUP_MODULE.RestorePlan(current.before, current.candidate,
            ("仅恢复本机所选前缀的受管附加 /128 与原生 if-up.d 钩子中的对应条目；原 iface 来源保持只读。",
             "保留当前其他前缀、外来地址、原主 IPv6、RA、默认网关和原生网络功能。"), current.identity)

    def apply(plan):
        scope = plan.candidate["scope"]
        current = manager.prepare(scope["interface"], scope["prefix"], restore=plan.candidate)
        fresh = BACKUP_MODULE.RestorePlan(current.before, current.candidate, plan.summary, current.identity)
        if fresh.fingerprint() != plan.fingerprint():
            raise IPv6AddressError("IPv6 恢复前来源或地址已改变。")
        result = manager.apply(current, approved=True, operation="restore")
        applied.update(fingerprint=plan.fingerprint(), current=current)
        return result

    def verify(plan, result):
        return (isinstance(result, dict) and result.get("verified") is True and
                applied.get("fingerprint") == plan.fingerprint() and manager.verify(applied["current"]))

    registry.register(FEATURE, BACKUP_MODULE.RestoreHandler(prepare, apply, verify, manager.lock))
