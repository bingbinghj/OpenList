#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""修改实际 DNS 配置来源的交互助手；临时校验在私有目录，保留原生网络设置。

本模块不把运行时 resolvectl 命令当成持久配置，不解引用覆盖 resolv.conf。
Netplan 只编辑真正生效的 YAML；native networkd 编辑原 .network 文件；
NetworkManager 通过当前 keyfile connection 的原生属性保存；独立 resolved
使用受管 drop-in。不能证明来源时停止，而不是任选一种文件写入。
DNS 服务器可达与媒体地区解锁是两件事，验证结果不承诺某个媒体已经解锁。
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack, nullcontext
import copy
from dataclasses import dataclass, field
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import tempfile
import time
import urllib.parse

OWNER = "reality-site-setup"
SCHEMA = 1
FEATURE = "dns"
BACKUP_MODULE = None
GUARD_MODULE = None
NETPLAN_DNS_LEAVES = (("nameservers", "addresses"), ("dhcp4-overrides", "use-dns"),
                      ("dhcp6-overrides", "use-dns"), ("ra-overrides", "use-dns"))
NETWORKD_DNS_FIELDS = {"dns": ("Network", "DNS"), "dhcp": ("DHCP", "UseDNS"),
                       "dhcp4": ("DHCPv4", "UseDNS"), "dhcp6": ("DHCPv6", "UseDNS"),
                       "ra": ("IPv6AcceptRA", "UseDNS")}


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode("utf-8")).hexdigest()


def addresses(value):
    """DNS 输入是完整的新上游列表；空输入不能悄悄加入旧普通/解锁 DNS。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("请输入至少一个 DNS IP 地址，多个使用逗号或空格分隔。")
    result = []
    for item in re.split(r"[,\s]+", value.strip()):
        try:
            address = ipaddress.ip_address(item)
        except ValueError as error:
            raise ValueError("DNS 需填写 IPv4/IPv6 地址，不填写协议、端口或域名：" + item) from error
        if address.is_unspecified or address.is_loopback or address.is_multicast or address.is_link_local:
            raise ValueError("DNS 地址不能是空地址、回环、组播或无接口范围的链路本地地址：" + item)
        if str(address) not in result:
            result.append(str(address))
    return result


def yaml_document(content):
    """拒绝重复键、合并键和别名；否则一个地址节点可能实际关联多个接口。"""
    try:
        import yaml
    except ImportError as error:
        raise RuntimeError("Netplan 来源校验需要 python3-yaml；请安装此原生依赖后重试。") from error
    for token in yaml.scan(content):
        if isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken)):
            raise ValueError("Netplan YAML 含别名、锚点或显式标签，不能证明局部编辑范围。")

    class UniqueLoader(yaml.SafeLoader):
        pass

    def mapping(loader, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            if key_node.value == "<<":
                raise ValueError("Netplan YAML 含合并键。")
            key = loader.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key == "<<" or key in result:
                raise ValueError("Netplan YAML 含重复、非字符串或合并键。")
            result[key] = loader.construct_object(value_node, deep=deep)
        return result

    UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
    value = yaml.load(content, Loader=UniqueLoader)
    if not isinstance(value, dict):
        raise ValueError("Netplan YAML 顶层不是映射。")
    return yaml, value, yaml.compose(content, Loader=UniqueLoader)


def yaml_patch(content, changes):
    """依照 AST 的字符区间替换叶节点，保留不相关原文、缩进、注释及顺序。

    PyYAML 的 end_mark 对 block sequence 包含末尾换行和下一字段前的缩进，
    不能直接把整区间替换成 flow list 后拼接下一 key。逐节点检查原区间的
    尾部换行并补回同一缩进，再用完整语义比较证明只改允许的叶字段。
    """
    yaml, original, _ = yaml_document(content)
    expected = copy.deepcopy(original)
    for path, value in changes.items():
        cursor = expected
        for key in path[:-1]:
            if key not in cursor:
                cursor[key] = {}
            if not isinstance(cursor[key], dict):
                raise ValueError("Netplan 目标父节点不是映射：" + ".".join(path))
            cursor = cursor[key]
        cursor[path[-1]] = copy.deepcopy(value)

    for path, value in changes.items():
        _, _, root = yaml_document(content)
        node = root
        remaining = list(path)
        while remaining:
            if not isinstance(node, yaml.nodes.MappingNode) or node.flow_style:
                raise ValueError("Netplan 目标需要普通 block mapping，不编辑内联或异常映射。")
            matches = [(key, child) for key, child in node.value if key.value == remaining[0]]
            if not matches:
                break
            key_node, child = matches[0]
            remaining.pop(0)
            if not remaining:
                start, end = child.start_mark.index, child.end_mark.index
                old = content[start:end]
                replacement = json.dumps(value, ensure_ascii=False)
                if (isinstance(child, yaml.nodes.SequenceNode) and not child.flow_style and
                        child.start_mark.line > key_node.start_mark.line and
                        child.start_mark.column <= key_node.start_mark.column):
                    # YAML允许 "- item" 与父key同缩进，flow值不允许；保留
                    # 原父key行，只把替代flow值增加到合法的下一层缩进。
                    replacement = " " * (key_node.start_mark.column + 2 - child.start_mark.column) + replacement
                if "\n" in old:
                    # 仅恢复此节点原本占用的换行/下一 key 缩进；不吞并下一字段。
                    tail = re.search(r"\n([ \t]*)$", old)
                    replacement += "\n" + (tail.group(1) if tail else "")
                content = content[:start] + replacement + content[end:]
                break
            node = child
        else:
            continue
        if remaining:
            nested = copy.deepcopy(value)
            for key in reversed(remaining):
                nested = {key: nested}
            fragment = yaml.safe_dump(nested, sort_keys=False, allow_unicode=True).rstrip("\n")
            indent = node.start_mark.column
            fragment = "\n".join(" " * indent + line for line in fragment.splitlines()) + "\n"
            # 插入位置在下一同级字段行首，不能插到它已有的前导空格中间。
            end = node.end_mark.index
            line_start = content.rfind("\n", 0, end) + 1
            if content[line_start:end].strip():
                line_start = end
                fragment = "\n" + fragment
            content = content[:line_start] + fragment + content[line_start:]
    _, actual, _ = yaml_document(content)
    if actual != expected:
        raise RuntimeError("Netplan 局部编辑改变了非目标字段；未保存候选。")
    return content


def yaml_drop(content, path):
    """只删除一个 DNS 叶键；空父映射显式保留为 {}，避免 YAML 解析成 null。

    不把完整旧 YAML 回放到生产来源。管理员后来增添的 search、use-routes、
    地址、路由和注释继续保留；内联映射不能证明行范围时明确停止。
    """
    yaml, before, node = yaml_document(content)
    data = before
    for key in path[:-1]:
        if not isinstance(data, dict) or key not in data:
            return content
        if not isinstance(node, yaml.nodes.MappingNode) or node.flow_style:
            raise ValueError("Netplan 删除目标不是可局部编辑的 block mapping。")
        pairs = [(name, value) for name, value in node.value if name.value == key]
        if len(pairs) != 1:
            raise ValueError("Netplan 删除目标身份不唯一。")
        node, data = pairs[0][1], data[key]
    if not isinstance(data, dict) or path[-1] not in data:
        return content
    if not isinstance(node, yaml.nodes.MappingNode) or node.flow_style:
        raise ValueError("Netplan 删除目标不是可局部编辑的 block mapping。")
    if len(data) == 1 and len(path) > 1:
        return yaml_patch(content, {path[:-1]: {}})
    pairs = [(key, value) for key, value in node.value if key.value == path[-1]]
    if len(pairs) != 1:
        raise ValueError("Netplan 删除目标身份不唯一。")
    key, child = pairs[0]
    start = content.rfind("\n", 0, key.start_mark.index) + 1
    if content[start:key.start_mark.index].strip():
        raise ValueError("Netplan DNS 键与其他内容共用一行，未尝试删除。")
    end = child.end_mark.index
    line_start = content.rfind("\n", 0, end) + 1
    if line_start > start and not content[line_start:end].strip():
        end = line_start
    else:
        newline = content.find("\n", end)
        end = len(content) if newline < 0 else newline + 1
    result = content[:start] + content[end:]
    expected = copy.deepcopy(before)
    parent = expected
    for part in path[:-1]:
        parent = parent[part]
    parent.pop(path[-1])
    if yaml_document(result)[1] != expected:
        raise RuntimeError("Netplan DNS 删除改变了其他字段，未保存。")
    return result


def netplan_dns_fields(definition):
    """备份仅记录四个 DNS 叶的原值/存在性，不捕获整个 override 映射。"""
    result = []
    for parent_name, key in NETPLAN_DNS_LEAVES:
        parent = definition.get(parent_name, {})
        if not isinstance(parent, dict):
            raise ValueError("Netplan DNS 父节点不是映射。")
        result.append({"path": [parent_name, key], "parent_present": parent_name in definition,
                       "present": key in parent, "value": copy.deepcopy(parent.get(key))})
    return result


def validate_netplan_fields(fields):
    if not isinstance(fields, list) or len(fields) != len(NETPLAN_DNS_LEAVES):
        raise ValueError("Netplan DNS 备份缺少完整的有限字段描述。")
    result = []
    for expected, item in zip(NETPLAN_DNS_LEAVES, fields):
        if (not isinstance(item, dict) or set(item) != {"path", "parent_present", "present", "value"} or
                item["path"] != list(expected) or type(item["parent_present"]) is not bool or
                type(item["present"]) is not bool or (item["present"] and not item["parent_present"])):
            raise ValueError("Netplan DNS 备份的字段范围或存在性异常。")
        if not item["present"]:
            if item["value"] is not None:
                raise ValueError("缺省 DNS 字段不能携带值。")
        elif expected[-1] == "addresses":
            if not isinstance(item["value"], list) or not all(isinstance(value, str) for value in item["value"]):
                raise ValueError("Netplan DNS 地址备份不是列表。")
            if item["value"] and addresses(",".join(item["value"])) != item["value"]:
                raise ValueError("Netplan DNS 地址备份不是明确、去重的 IP 列表。")
        elif type(item["value"]) is not bool:
            raise ValueError("Netplan use-dns 备份必须为布尔值。")
        result.append(copy.deepcopy(item))
    return result


def restore_netplan_fields(content, prefix, fields):
    """应用旧 DNS 叶到本轮源；新出现的非 DNS 父键从不整块覆盖。"""
    for item in validate_netplan_fields(fields):
        path = prefix + tuple(item["path"])
        content = (yaml_patch(content, {path: item["value"]}) if item["present"] else yaml_drop(content, path))
        # 原先不存在的父映射仅在本轮也没有任何其他键时移除。管理员新增
        # 的 use-routes/search 等会让此分支保留父节点，不被旧存在性吞掉。
        _, current, _ = yaml_document(content)
        definition = current
        for key in prefix:
            definition = definition[key]
        parent = item["path"][0]
        if not item["parent_present"] and parent in definition and definition[parent] == {}:
            content = yaml_drop(content, prefix + (parent,))
    return content


def capture_ini_fields(content, fields):
    values = ini_values(content)
    return {name: [value for section, key, value in values if (section, key) == pair]
            for name, pair in fields.items()}


def validate_ini_fields(fields, expected):
    """只允许固定 DNS 键的有限单行值，不让备份新增 section 或注入命令。"""
    if not isinstance(fields, dict) or set(fields) != set(expected):
        raise ValueError("DNS INI 备份的字段范围异常。")
    for name, values in fields.items():
        if (not isinstance(values, list) or len(values) > 128 or
                any(not isinstance(value, str) or len(value) > 1024 or
                    any(ord(char) < 32 for char in value) for value in values)):
            raise ValueError("DNS INI 备份不是有限的普通单行值。")
        if name != "dns" and expected is NETWORKD_DNS_FIELDS and any(
                value.lower() not in ("", "yes", "no", "true", "false", "1", "0") for value in values):
            raise ValueError("UseDNS 备份不是原生布尔值。")
    return copy.deepcopy(fields)


def ini_values(content):
    """读取 networkd/resolved/keyfile 的有效键序列，保留重复键的顺序语义。"""
    section = None
    result = []
    for line in content.splitlines():
        value = line.strip()
        if not value or value.startswith(("#", ";")):
            continue
        if value.startswith("[") and value.endswith("]"):
            section = value[1:-1]
        elif "=" in value and section:
            key, field_value = value.split("=", 1)
            result.append((section, key.strip(), field_value.strip()))
        else:
            raise ValueError("配置包含不能安全解释的 continuation 或 INI 语法。")
    return result


def network_without_dns(content):
    return [(section, key, value) for section, key, value in ini_values(content)
            if not (section == "Network" and key == "DNS")
            and not (section in ("DHCP", "DHCPv4", "DHCPv6", "IPv6AcceptRA") and key == "UseDNS")]


def ini_patch(content, fields):
    """仅替换指定 section/key；保留其余原文，并以空值清空旧累加 DNS。"""
    lines = content.splitlines(keepends=True)
    result, section, emitted, found_sections = [], None, set(), set()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1]
            found_sections.add(section)
            result.append(line)
            for (target_section, key), values in fields.items():
                if target_section == section and (section, key) not in emitted:
                    result.extend(key + "=" + value + "\n" for value in values)
                    emitted.add((section, key))
            continue
        if section and "=" in stripped and not stripped.startswith(("#", ";")):
            key = stripped.split("=", 1)[0].strip()
            if (section, key) in fields:
                continue
        result.append(line)
    for (section, key), values in fields.items():
        if (section, key) in emitted:
            continue
        if not values:
            continue
        if result and not result[-1].endswith("\n"):
            result[-1] += "\n"
        result.append("\n[" + section + "]\n")
        result.extend(key + "=" + value + "\n" for value in values)
        emitted.add((section, key))
    candidate = "".join(result)
    allowed = set(fields)
    before = [(s, k, v) for s, k, v in ini_values(content) if (s, k) not in allowed]
    after = [(s, k, v) for s, k, v in ini_values(candidate) if (s, k) not in allowed]
    if before != after:
        raise RuntimeError("INI DNS 编辑改变了非目标键，未保存。")
    return candidate


def file_snapshot(path):
    """同一文件描述符读取正文和身份；读取期间换源或改写即拒绝。

    DNS 候选、有限字段备份和 staging 必须来自这一份正文，不能分别
    再读文件后把旧定义、新候选及第三份哈希拼成一个可提交计划。
    """
    path = Path(path)
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise RuntimeError("权威 DNS 配置不能是未核验的符号链接：" + str(path))
    if not path.exists():
        return {"absent": True}, None
    def signature(metadata):
        return (metadata.st_dev, metadata.st_ino, metadata.st_nlink, metadata.st_size,
                metadata.st_mtime_ns, metadata.st_ctime_ns, metadata.st_mode,
                metadata.st_uid, metadata.st_gid)
    initial = path.lstat()
    if not stat.S_ISREG(initial.st_mode) or initial.st_nlink != 1:
        raise RuntimeError("权威 DNS 配置需要普通单链接文件：" + str(path))
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        metadata = os.fstat(source.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1 or
                signature(initial) != signature(metadata)):
            raise RuntimeError("权威 DNS 配置需要普通单链接文件：" + str(path))
        content = source.read()
        after = os.fstat(source.fileno())
        current = path.lstat()
        if (path.is_symlink() or any(parent.is_symlink() for parent in path.parents) or
                signature(metadata) != signature(after) or
                signature(metadata) != signature(current)):
            raise RuntimeError("DNS 配置在读取期间被改写或替换，未使用混合快照：" + str(path))
    return {"sha256": digest(content), "mode": stat.S_IMODE(metadata.st_mode),
            "uid": metadata.st_uid, "gid": metadata.st_gid}, content


def file_identity(path):
    return file_snapshot(path)[0]


def resolv_link(path):
    """链接身份只记录原链接字符串；从不把 /run 的目标写回 /etc。"""
    if path.is_symlink():
        return {"link": os.readlink(path)}
    return file_identity(path)


def dns_status(content):
    result = {}
    for line in content.splitlines():
        match = re.match(r"\s*(?:Link\s+\d+\s+\(([^)]+)\)|(Global)):\s*(.*)$", line)
        if not match:
            if line.strip():
                raise ValueError("resolvectl dns 输出格式不兼容。")
            continue
        values = []
        for item in match[3].split():
            # resolved 支持 DNS#TLS-name；显示保留原信息，地址比较单独处理。
            address_part = item.partition("#")[0]
            try:
                ipaddress.ip_address(address_part)
            except ValueError as error:
                raise ValueError("resolvectl 包含非普通 DNS 地址；需完整端点配置：" + item) from error
            values.append(item)
        result[match[1] or "global"] = values
    return result


def stable_network(link, addr, routes):
    """排除自然倒计时和统计计数；地址、路由、MTU及管理状态必须保持原语义。"""
    links = [{key: item.get(key) for key in ("ifname", "mtu", "flags", "operstate", "master", "link_type")}
             for item in link]
    addrs = []
    for item in addr:
        for entry in item.get("addr_info", []):
            addrs.append({"ifname": item.get("ifname"), **{key: entry.get(key)
                for key in ("family", "local", "prefixlen", "scope", "label", "flags")}})
    route_values = [{key: item.get(key) for key in
        ("dst", "gateway", "dev", "table", "metric", "protocol", "scope", "type", "pref", "nexthops")}
        for item in routes]
    order = lambda value: json.dumps(value, sort_keys=True, ensure_ascii=False)
    return {"links": sorted(links, key=order), "addresses": sorted(addrs, key=order),
            "routes": sorted(route_values, key=order)}


def dns_server_fields(server):
    """仅捕获 DNS 端点字段；detour/strategy/其他路由策略不属于恢复范围。"""
    keys = ("address", "server", "server_port", "path")
    result = {key: {"present": key in server, "value": copy.deepcopy(server.get(key))} for key in keys}
    tls = server.get("tls", {})
    if not isinstance(tls, dict):
        raise ValueError("DNS TLS 配置不是对象。")
    result["tls"] = {key: {"present": key in tls, "value": copy.deepcopy(tls.get(key))}
                     for key in ("enabled", "server_name")}
    return result


def validate_sui_payload(value):
    """只接收同实例的选中 DNS 端点；历史字段不能新增出站、规则或用户。"""
    if (not isinstance(value, dict) or set(value) != {"service", "db_folder", "servers"} or
            not isinstance(value["service"], str) or not re.fullmatch(r"[A-Za-z0-9_.@:-]+\.service", value["service"]) or
            not isinstance(value["db_folder"], str) or not Path(value["db_folder"]).is_absolute() or
            not isinstance(value["servers"], list) or not 0 < len(value["servers"]) <= 128):
        raise ValueError("DNS 复合备份的 S-UI 实例或端点列表异常。")
    tags = []
    for item in value["servers"]:
        if (not isinstance(item, dict) or set(item) != {"tag", "type", "fields"} or
                not isinstance(item["tag"], str) or not item["tag"] or len(item["tag"]) > 256 or
                any(ord(char) < 32 for char in item["tag"]) or item["type"] not in
                (None, "udp", "tcp", "https", "tls") or not isinstance(item["fields"], dict) or
                set(item["fields"]) != {"address", "server", "server_port", "path", "tls"}):
            raise ValueError("DNS 备份的 server 类型或字段范围异常。")
        tags.append(item["tag"])
        fields = item["fields"]
        if not isinstance(fields["tls"], dict) or set(fields["tls"]) != {"enabled", "server_name"}:
            raise ValueError("DNS TLS 备份超出允许字段。")
        for key, field in list((key, fields[key]) for key in ("address", "server", "server_port", "path")) + list(fields["tls"].items()):
            if not isinstance(field, dict) or set(field) != {"present", "value"} or type(field["present"]) is not bool:
                raise ValueError("DNS 端点备份缺少字段存在性。")
            value_part = field["value"]
            if not field["present"]:
                if value_part is not None:
                    raise ValueError("缺省 DNS 端点字段不能携带值。")
            elif key == "server_port":
                if type(value_part) is not int or not 1 <= value_part <= 65535:
                    raise ValueError("DNS 端点端口备份无效。")
            elif key == "enabled":
                if type(value_part) is not bool:
                    raise ValueError("DNS TLS enabled 备份需为布尔值。")
            elif not isinstance(value_part, str) or len(value_part) > 4096 or any(ord(char) < 32 for char in value_part):
                raise ValueError("DNS 端点备份不是普通单行字符串。")
    if len(tags) != len(set(tags)):
        raise ValueError("DNS 端点备份 tag 重复。")
    return copy.deepcopy(value)


def sui_component_payload(context, *, target=False):
    if target:
        servers = context["plan"]["managed"]["dns_servers"]
        rows = [{"tag": server["tag"], "type": server.get("type"), "fields": dns_server_fields(server)}
                for server in servers]
    else:
        rows = context["before"]
    return {"service": context["service"].unit, "db_folder": str(context["service"].db_folder),
            "servers": copy.deepcopy(rows)}


def patch_dns_servers(config, selected, targets, *, encrypted=None, restore=None):
    """在最新 DNS 的选中 server tag 上只改端点；规则、final、detour 等原样保留。"""
    result = copy.deepcopy(config)
    dns = result.get("dns", {})
    servers = dns.get("servers", [])
    if not isinstance(dns, dict) or not isinstance(servers, list):
        raise ValueError("S-UI DNS 配置格式不兼容。")
    if not all(isinstance(server, dict) and isinstance(server.get("tag"), str) for server in servers):
        raise ValueError("S-UI DNS server 缺少可证明身份的唯一 tag。")
    tags = [server["tag"] for server in servers]
    if len(set(tags)) != len(tags) or any(tag not in tags for tag in selected):
        raise ValueError("DNS server tag 重复或所选 tag 已不存在。")
    changed, before = [], []
    for server in servers:
        if server["tag"] not in selected:
            continue
        tag, kind = server["tag"], server.get("type")
        before.append({"tag": tag, "type": kind, "fields": dns_server_fields(server)})
        if restore is not None:
            entries = [entry for entry in restore if entry.get("tag") == tag and entry.get("type") == kind]
            if len(entries) != 1:
                raise RuntimeError("DNS server 类型或身份改变，未回放旧端点。")
            fields = entries[0]["fields"]
            for key in ("address", "server", "server_port", "path"):
                field = fields[key]
                if field["present"]:
                    server[key] = copy.deepcopy(field["value"])
                else:
                    server.pop(key, None)
            tls = copy.deepcopy(server.get("tls", {}))
            for key in ("enabled", "server_name"):
                field = fields["tls"][key]
                if field["present"]:
                    tls[key] = copy.deepcopy(field["value"])
                else:
                    tls.pop(key, None)
            if tls:
                server["tls"] = tls
            else:
                server.pop("tls", None)
        elif kind in ("udp", "tcp"):
            server["server"] = targets[0]
        elif kind in ("https", "tls"):
            value = (encrypted or {}).get(tag)
            parsed = urllib.parse.urlsplit(value or "")
            scheme = "https" if kind == "https" else "tls"
            if (parsed.scheme != scheme or not parsed.hostname or parsed.username or parsed.password or
                    parsed.query or parsed.fragment or (kind == "tls" and parsed.path not in ("", "/"))):
                raise ValueError("加密 DNS 需要完整 " + scheme + "://域名端点；不能只替换IP并保留旧TLS身份。")
            try:
                ipaddress.ip_address(parsed.hostname)
            except ValueError:
                hostname = parsed.hostname.encode("idna").decode("ascii")
            else:
                raise ValueError("加密 DNS 端点需提供证书匹配的域名；不猜测IP对应的TLS server_name。")
            server["server"] = hostname
            server["server_port"] = parsed.port or (443 if kind == "https" else 853)
            if kind == "https":
                server["path"] = parsed.path or "/dns-query"
            tls = copy.deepcopy(server.get("tls", {}))
            tls.update(enabled=True, server_name=hostname)
            server["tls"] = tls
        elif kind is None:
            raw = server.get("address")
            if not isinstance(raw, str) or raw in ("local", "") or raw.startswith(("rcode://", "dhcp://")):
                raise ValueError("所选 legacy DNS 不是普通远程UDP/TCP上游。")
            parsed = urllib.parse.urlsplit(raw if "://" in raw else "udp://" + raw)
            if parsed.scheme not in ("udp", "tcp"):
                raise ValueError("legacy 加密 DNS 需要完整协议迁移；首版不猜测端点。")
            value = "[" + targets[0] + "]" if ":" in targets[0] else targets[0]
            suffix = ":" + str(parsed.port) if parsed.port else ""
            server["address"] = (parsed.scheme + "://" if "://" in raw else "") + value + suffix
        elif kind == "local":
            # local 直接读取系统解析器；其 tag、规则和字段都不改。
            continue
        else:
            raise ValueError("所选 DNS 类型不能安全按输入IP修改：" + str(kind))
        changed.append(copy.deepcopy(server))
    return result, before, changed


def sui_router(deployment, host, binder=None):
    """复用已有 CAS/单次保存/核心重建，避免写 S-UI 原生整库。"""
    if GUARD_MODULE is None:
        raise RuntimeError("缺少完整 S-UI 路由事务模块，未修改 DNS。")
    guard = GUARD_MODULE

    class Router(guard.RouteGuard):
        feature = "dns"

        def __init__(self):
            super().__init__(deployment, host, binder=binder)
            self.receipt_path = self.paths.at("/var/lib/reality-site/s-ui-dns-unlock.json")

        def complete(self, receipt, observation):
            result = copy.deepcopy(receipt)
            result.update(status="active", verified_at=self.clock().isoformat(),
                          observed_core=observation["status"])
            guard.private_json(self.receipt_path, result)
            self.say("S-UI 所选 DNS 端点已读回一致，并观察到核心重建；原 DNS 路由及出站保持。")
            return result

        def rollback(self, api, receipt):
            if getattr(self, "restoring_dns", False):
                raise RuntimeError("DNS 恢复结果未确认，保留本轮候选和未决回执，未回放旧 base。")
            return super().rollback(api, receipt)

        def prepare_dns(self, args, targets, *, restore=None):
            previous, service, endpoint, api = self.connect(args)
            self.other_pending(service)
            if previous and previous["status"] in ("pending", "rollback-unconfirmed"):
                if restore is not None:
                    raise RuntimeError("S-UI DNS 仍有未决请求，恢复不会回放或重新发送旧请求。")
                self.resume_pending(api, previous)
                raise RuntimeError("原 DNS 请求已核验；本轮没有重复发送，请重新进入菜单审核新配置。")
            snapshot, inventory, status = guard.load_snapshot(api), guard.load_inventory(api), guard.core_status(api)
            if not status["running"] or status["maintenance"]:
                raise RuntimeError("S-UI 核心未运行或维护中，尚未修改系统或 S-UI DNS。")
            dns = snapshot.config.get("dns", {})
            if not isinstance(dns, dict) or not isinstance(dns.get("servers", []), list):
                raise ValueError("S-UI DNS 不是兼容对象。")
            servers = dns.get("servers", [])
            remote = [server for server in servers if isinstance(server, dict) and
                      server.get("type") != "local" and server.get("address") != "local"]
            if not remote:
                if restore:
                    raise RuntimeError("备份中的显式 DNS 上游已不存在或类型改变，未忽略复合恢复的 S-UI 部分。")
                self.say("S-UI DNS 使用 local/系统解析；本次系统来源切换即可生效，保留其原规则。")
                return None
            if not all(isinstance(server.get("tag"), str) for server in remote):
                raise RuntimeError("S-UI 有未命名 DNS 上游，无法证明应编辑对象。")
            if restore is not None:
                selected = [entry["tag"] for entry in restore]
                encrypted = {}
            else:
                self.say("S-UI 显式 DNS 上游（未选项保留其原端点）：")
                for index, server in enumerate(remote, 1):
                    self.say(f"  {index}: {guard.clean_label(server['tag'])} / " +
                             str(server.get("type") or server.get("address", "")))
                given = getattr(args, "dns_sui_tags", None)
                if given is not None:
                    selected = [tag.strip() for tag in given.split(",") if tag.strip()]
                else:
                    default = ",".join(str(index) for index in range(1, len(remote) + 1))
                    value = host.ask("选择 DNS 上游序号（回车全选本轮实时列表）", default) or default
                    if not re.fullmatch(r"\d+(?:\s*,\s*\d+)*", value):
                        raise ValueError("请输入本轮 DNS 上游序号。")
                    indices = list(dict.fromkeys(int(item.strip()) for item in value.split(",")))
                    if any(index < 1 or index > len(remote) for index in indices):
                        raise ValueError("所选 DNS 上游序号不存在。")
                    selected = [remote[index - 1]["tag"] for index in indices]
                encrypted = {}
                for server in remote:
                    if server["tag"] in selected and server.get("type") in ("https", "tls"):
                        encrypted[server["tag"]] = host.ask("DNS " + server["tag"] +
                            " 使用的完整新加密端点（" +
                            ("https://dns.example.com/dns-query" if server["type"] == "https" else "tls://dns.example.com") + "）")
            if not selected:
                raise ValueError("需明确选择当前 DNS 上游；未使用旧缓存选择。")
            candidate, before, managed_servers = patch_dns_servers(snapshot.config, selected, targets,
                encrypted=encrypted, restore=restore)
            parameters = {"core_version": status["core_version"], "probe_outbound": "reality-site-dns-check",
                          "server_tags": selected}
            plan = {"config": candidate, "managed": {"rules": [], "rule_sets": [],
                    "dns_servers": managed_servers}, "parameters": parameters}
            if restore is None:
                self.say("S-UI 本次端点：普通 UDP/TCP 使用 " + targets[0] +
                         "；其余输入IP只用于系统完整上游列表。")
            else:
                self.say("S-UI 恢复选中上游的原 DNS 端点；不替换其他上游或路由策略。")
            for server in managed_servers:
                self.say("  " + server["tag"] + " → " + str(server.get("server") or server.get("address")))
            return {"previous": previous, "service": service, "endpoint": endpoint, "api": api, "args": args,
                    "snapshot": snapshot, "inventory": inventory, "status": status, "plan": plan, "before": before,
                    "restoring": restore is not None}

        def assert_current(self, context):
            latest = guard.load_snapshot(context["api"])
            if (latest.config != context["snapshot"].config or latest.stamp != context["snapshot"].stamp or
                    guard.load_inventory(context["api"]) != context["inventory"] or self.existing() != context["previous"]):
                raise RuntimeError("S-UI 实际配置或回执在确认期间改变，未提交旧 DNS 计划。")
            self.other_pending(context["service"])

        def check_dns(self, context):
            # DNS 部分检查使用原 DNS 引用及有限 dummy 出站；不把它称作整库
            # 合成的核心配置。保留所有 detour/server tag 可检查原生引用关系。
            fragment = {"dns": copy.deepcopy(context["plan"]["config"].get("dns", {})),
                        "outbounds": [{"type": "direct", "tag": row["tag"]}
                                      for row in context["inventory"]["outbounds"]],
                        "route": {"rule_set": copy.deepcopy(context["snapshot"].config.get("route", {}).get("rule_set", []))}}
            with tempfile.TemporaryDirectory(prefix="reality-site-dns-core-check-") as temporary:
                with self.matching_checker(args=context["args"], version=context["status"]["core_version"]) as binary:
                    path = Path(temporary) / "dns-syntax-fragment.json"
                    guard.private_json(path, fragment)
                    self.run([binary, "check", "-c", path], quiet=True, timeout=30)

        def apply_dns(self, context):
            self.assert_current(context)
            if context["snapshot"].config == context["plan"]["config"]:
                self.say("S-UI DNS 端点已经与本轮一致，无需保存或重建。")
                return {"status": "active"}
            # 审核材料先放草稿；submit_plan 在最终 CAS 之后创建、认领唯一
            # 原生备份目录。不把已认领 marker 复制到第二个原生目录。
            folder = self.folder()
            guard.private_json(folder / "base-before.json", context["snapshot"].config)
            guard.private_json(folder / "base-candidate.json", context["plan"]["config"])
            guard.private_json(folder / "receipt-before.json", context["previous"] or {})

            class ApprovedHost:
                # 只有完整计划已经确认后才实例化，普通菜单仍遵循默认n。
                SKIP_OPERATION_HISTORY = True
                def __getattr__(self, key):
                    return getattr(host, key)
                def confirm_yes_no(self, prompt):
                    return True

            original_host = self.host
            self.host = ApprovedHost()
            self.restoring_dns = context.get("restoring", False)
            try:
                return self.submit_plan(context["api"], context["snapshot"], context["inventory"],
                    context["status"], context["plan"], context["previous"], folder,
                    context["service"], context["endpoint"])
            finally:
                self.host = original_host
                self.restoring_dns = False
                self.cleanup_drafts()

    return Router()


@dataclass
class DNSPlan:
    kind: str
    interface: str | None
    source: str
    current: list[str]
    desired: list[str]
    changes: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)
    identities: dict = field(default_factory=dict)
    generated: dict = field(default_factory=dict)
    runtime: dict = field(default_factory=dict)
    details: dict = field(default_factory=dict)
    source_documents: dict = field(default_factory=dict)


class DNSManager:
    def __init__(self, deployment, host, *, sleeper=None, binder=None, backup_store=None):
        self.deployment, self.host = deployment, host
        self.paths, self.run = deployment.paths, deployment.run
        self.sleep = sleeper or time.sleep
        self.binder = binder
        self.store = backup_store
        self.receipt = self.paths.at("/var/lib/reality-site/dns-unlock.json")
        self.lock_path = self.paths.at("/run/lock/reality-site-dns.lock")

    def say(self, text):
        self.host.say(text)

    def active(self, unit):
        return self.run(["systemctl", "is-active", unit], quiet=True, check=False, timeout=10).returncode == 0

    def json_run(self, args):
        value = json.loads(self.run(args, quiet=True, timeout=15).stdout)
        if not isinstance(value, list):
            raise RuntimeError("网络原生命令未返回 JSON 列表。")
        return value

    def network(self):
        return stable_network(self.json_run(["ip", "-j", "link", "show"]),
            self.json_run(["ip", "-j", "addr", "show"]),
            self.json_run(["ip", "-j", "-4", "route", "show", "table", "all"]) +
            self.json_run(["ip", "-j", "-6", "route", "show", "table", "all"]))

    def resolved_dns(self):
        if not self.active("systemd-resolved.service"):
            return {}
        return dns_status(self.run(["resolvectl", "dns"], quiet=True, timeout=10).stdout)

    @contextmanager
    def lock(self):
        if self.host.fcntl is None:
            raise RuntimeError("正式 DNS 配置需要 Linux flock；测试须注入临时锁。")
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(self.lock_path, flags, 0o600), "w") as output:
            self.host.fcntl.flock(output.fileno(), self.host.fcntl.LOCK_EX)
            yield

    def interface(self, requested=None):
        candidates = set()
        for family in ("-4", "-6"):
            for route in self.json_run(["ip", "-j", family, "route", "show", "default"]):
                if route.get("dev"):
                    candidates.add(route["dev"])
        if requested:
            if requested not in candidates:
                raise ValueError("所选接口不在本轮实际默认路由列表中：" + requested)
            return requested
        if len(candidates) == 1:
            return next(iter(candidates))
        if not candidates:
            return None
        self.say("本轮存在多个默认路由接口：" + ", ".join(sorted(candidates)))
        selected = self.host.ask("请选择要修改 DNS 的接口名（其余接口及 DNS 域路由保留）")
        if selected not in candidates:
            raise ValueError("多个接口需要明确选择；未修改 DNS。")
        return selected

    def netplan_sources(self):
        """同名文件按 lib→etc→run 覆盖；不同名文件仍按 Netplan 的合并规则核验。"""
        sources = {}
        for directory in ("/lib/netplan", "/etc/netplan", "/run/netplan"):
            folder = self.paths.at(directory)
            if not folder.exists():
                continue
            for path in sorted(folder.glob("*.yaml")):
                file_identity(path)
                sources[path.name] = path
        return [sources[key] for key in sorted(sources)]

    def netplan(self, interface, network_file, desired, *, restore=None):
        identifier = Path(network_file).name.removeprefix("10-netplan-").removesuffix(".network")
        matches, all_files = [], self.netplan_sources()
        identities, documents = {}, {}
        for path in all_files:
            metadata, content = file_snapshot(path)
            if content is None:
                raise RuntimeError("Netplan 来源在读取期间消失，未生成候选。")
            identities[str(path)] = metadata
            documents[str(path)] = content.decode("utf-8")
            text = documents[str(path)]
            _, data, _ = yaml_document(text)
            network = data.get("network", {})
            if not isinstance(network, dict):
                raise ValueError("Netplan network 节点异常。")
            for category in ("ethernets", "bridges", "bonds", "vlans", "wifis", "tunnels"):
                collection = network.get(category, {})
                if not isinstance(collection, dict):
                    raise ValueError("Netplan 接口集合异常。")
                for key, value in collection.items():
                    if key == identifier:
                        if not isinstance(value, dict):
                            raise ValueError("Netplan 接口节点异常。")
                        matches.append((path, category, key, value))
        if len(matches) != 1:
            raise RuntimeError("Netplan 接口定义不唯一或有多文件合并；未猜测要修改的 YAML。")
        source, category, key, definition = matches[0]
        if source.parent != self.paths.at("/etc/netplan"):
            raise RuntimeError("Netplan 当前 YAML 不是唯一 /etc 持久来源；生成型来源需先修改其上游。")
        renderer = definition.get("renderer")
        if renderer and renderer != "networkd":
            raise RuntimeError("当前 Netplan renderer 不是 networkd；不能套用 networkd 重载。")
        name = definition.get("set-name", key)
        if name != interface and definition.get("match", {}).get("name") != interface:
            raise RuntimeError("Netplan 定义与当前默认路由接口身份不一致。")
        current = definition.get("nameservers", {}).get("addresses", [])
        if not isinstance(current, list) or not all(isinstance(value, str) for value in current):
            raise ValueError("Netplan 当前 nameservers.addresses 格式异常。")
        prefix = ("network", category, key)
        changes = {prefix + ("nameservers", "addresses"): list(desired)}
        # DHCP 或明确启用 RA 的接口须同时停止自动加入其他 DNS。其地址/路由、
        # use-routes、search/route domains 等其他键不改；不支持的版本由 generate
        # 在私有 staging root 拒绝，不能先写生产来源再尝试。
        for family in (4, 6):
            if definition.get("dhcp" + str(family)) is True:
                changes[prefix + ("dhcp" + str(family) + "-overrides", "use-dns")] = False
        if definition.get("accept-ra") is True or "ra-overrides" in definition:
            changes[prefix + ("ra-overrides", "use-dns")] = False
        source_text = documents[str(source)]
        before_fields = netplan_dns_fields(definition)
        candidate = (restore_netplan_fields(source_text, prefix, restore["fields"])
                     if restore is not None else yaml_patch(source_text, changes))
        automatic = any(definition.get("dhcp" + str(family)) is True and
            definition.get("dhcp" + str(family) + "-overrides", {}).get("use-dns") is not False
            for family in (4, 6)) or (definition.get("accept-ra") is True and
                definition.get("ra-overrides", {}).get("use-dns") is not False)
        plan = DNSPlan("netplan", interface, str(source), list(current), list(desired),
            changes={"/".join(path): value for path, value in changes.items()},
            files={str(source): candidate},
            identities=identities, source_documents=documents,
            details={"network_file": network_file, "category": category, "id": key,
                     "source_files": [str(path) for path in all_files], "before_fields": before_fields,
                     "before_runtime_exact": not automatic,
                     "runtime_exact": True if restore is None else restore["runtime_exact"]})
        self.check_netplan_sources(plan)
        self.stage_netplan(plan)
        return plan

    def check_netplan_sources(self, plan):
        current = [str(path) for path in self.netplan_sources()]
        if current != plan.details["source_files"]:
            raise RuntimeError("Netplan 权威来源集合在确认期间改变，未提交旧 DNS 计划。")
        for value, expected in plan.identities.items():
            if file_identity(value) != expected:
                raise RuntimeError("Netplan 权威来源在确认期间改变，未使用混合快照：" + value)

    def netplan_generated_files(self, folder):
        """完整枚举 networkd 的 Netplan 生成文件，辅助设备/链路也不能遗漏。"""
        files = sorted(Path(folder).glob("*netplan*"))
        for path in files:
            if path.suffix not in (".network", ".netdev", ".link") or not path.is_file():
                raise RuntimeError("Netplan 存在不支持的辅助生成物，未猜测其网络影响：" + str(path))
            file_identity(path)
        return files

    def stage_netplan(self, plan):
        """在临时 root generate；不执行 netplan apply，不触碰宿主 /run 生成物。"""
        # TemporaryDirectory 清理由 context 自动完成；测试、候选检查没有留存下载、
        # 系统服务或新的路由。正式备份仅在用户同意相关操作后创建。
        temp_parent = self.paths.at("/dev/shm")
        if not temp_parent.is_dir():
            temp_parent = None
        with tempfile.TemporaryDirectory(prefix="reality-site-dns-check-", dir=temp_parent) as folder:
            root = Path(folder)
            for value in plan.details["source_files"]:
                path = Path(value)
                relative = path.relative_to(self.paths.root)
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(plan.source_documents[value].encode("utf-8"))
                target.chmod(0o600)
            for value, content in plan.files.items():
                target = root / Path(value).relative_to(self.paths.root)
                target.write_bytes(content.encode("utf-8"))
            self.run(["netplan", "generate", "--root-dir", root], quiet=True, timeout=30)
            staged = root / "run/systemd/network"
            if not staged.is_dir():
                raise RuntimeError("Netplan staging 未生成可核验的 networkd 配置。")
            staged_files = self.netplan_generated_files(staged)
            actual_files = self.netplan_generated_files(self.paths.at("/run/systemd/network"))
            if {path.name for path in staged_files} != {path.name for path in actual_files}:
                raise RuntimeError("Netplan staging 将新增或删除当前生成接口集合，未修改来源。")
            plan.details["generated_identities"] = {}
            for candidate in staged_files:
                relative = candidate.relative_to(root).as_posix()
                actual = self.paths.at("/" + relative)
                if not actual.is_file() or actual.is_symlink():
                    raise RuntimeError("Netplan staging 与当前生效生成物集合不同；未修改来源。")
                metadata, content = file_snapshot(actual)
                plan.details["generated_identities"][str(actual)] = metadata
                before, after = content.decode("utf-8"), candidate.read_text("utf-8")
                if actual.suffix == ".network":
                    if network_without_dns(before) != network_without_dns(after):
                        raise RuntimeError("Netplan generate 将改变地址、路由或其他网络字段，未保存 DNS 候选。")
                    if str(actual) != str(self.paths.at(plan.details["network_file"])):
                        if ini_values(before) != ini_values(after):
                            raise RuntimeError("Netplan generate 将改变其他接口的 DNS，未保存。")
                elif before != after:
                    raise RuntimeError("Netplan generate 将改变辅助设备或链路生成物，未保存 DNS 候选。")
                plan.generated[str(actual)] = after
            target = str(self.paths.at(plan.details["network_file"]))
            if target not in plan.generated:
                raise RuntimeError("没有找到所选接口的 staging network 配置。")
            final_dns = [value for section, key, value in ini_values(plan.generated[target])
                         if section == "Network" and key == "DNS" and value]
            if final_dns != plan.desired:
                raise RuntimeError("Netplan 实际生成的 DNS 与完整目标列表不一致。")
            self.check_netplan_sources(plan)

    def native_networkd(self, interface, network_file, desired, *, restore=None):
        source = self.paths.at(network_file)
        if not network_file.startswith("/etc/systemd/network/"):
            raise RuntimeError("networkd 配置来自生成目录或发行版来源，无法证明持久源；未改运行时文件。")
        metadata, content = file_snapshot(source)
        if content is None:
            raise RuntimeError("native networkd 持久来源不存在，未提交 DNS 候选。")
        # 其他 drop-in 可能覆盖 DNS，先识别完整来源；首版不猜测多个作者的合并意图。
        dropins = []
        for directory in ("/usr/lib/systemd/network", "/run/systemd/network", "/etc/systemd/network"):
            dropins.extend(self.paths.at(directory).joinpath(source.name + ".d").glob("*.conf"))
        if dropins:
            raise RuntimeError("native networkd 有额外 drop-in，需先核验合并来源；未覆盖其 DNS。")
        text = content.decode("utf-8")
        before_fields = capture_ini_fields(text, NETWORKD_DNS_FIELDS)
        fields = {("Network", "DNS"): ["", *desired],
                  ("DHCPv4", "UseDNS"): ["no"], ("DHCPv6", "UseDNS"): ["no"],
                  ("IPv6AcceptRA", "UseDNS"): ["no"]}
        if restore is not None:
            values = validate_ini_fields(restore["fields"], NETWORKD_DNS_FIELDS)
            fields = {pair: values[name] for name, pair in NETWORKD_DNS_FIELDS.items()}
        candidate = ini_patch(text, fields)
        current = [value for section, key, value in ini_values(text)
                   if section == "Network" and key == "DNS" and value]
        return DNSPlan("networkd", interface, str(source), current, list(desired),
            files={str(source): candidate}, identities={str(source): metadata},
            details={"network_file": network_file, "before_fields": before_fields,
                     "before_runtime_exact": all(before_fields[name] and
                         before_fields[name][-1].lower() in ("no", "false", "0") for name in ("dhcp4", "dhcp6", "ra")),
                     "runtime_exact": True if restore is None else restore["runtime_exact"]})

    def networkmanager(self, interface, desired, *, restore=None):
        uuid = self.run(["nmcli", "-g", "GENERAL.CON-UUID", "device", "show", interface],
                        quiet=True, timeout=10).stdout.strip()
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", uuid):
            return None
        candidates, profiles = [], {}
        for directory in ("/etc/NetworkManager/system-connections", "/run/NetworkManager/system-connections"):
            for path in self.paths.at(directory).glob("*.nmconnection"):
                identity, raw = file_snapshot(path)
                if raw is None:
                    raise RuntimeError("NetworkManager profile 在读取期间消失，未生成候选。")
                profiles[path] = (identity, raw.decode("utf-8"))
                if any(section == "connection" and key == "uuid" and value == uuid
                       for section, key, value in ini_values(profiles[path][1])):
                    candidates.append(path)
        if len(candidates) != 1 or "/run/" in str(candidates[0]):
            raise RuntimeError("NetworkManager profile 不在唯一持久 keyfile；生成型 profile 必须修改其上游来源。")
        source = candidates[0]
        metadata, source_text = profiles[source]
        properties = self.run(["nmcli", "-g", "ipv4.dns,ipv6.dns,ipv4.ignore-auto-dns,ipv6.ignore-auto-dns",
                               "connection", "show", uuid], quiet=True, timeout=10).stdout.splitlines()
        if len(properties) != 4 or any(value not in ("yes", "no") for value in properties[2:]):
            raise RuntimeError("NetworkManager DNS 属性格式不兼容。")
        current = [item for value in properties[:2] for item in re.split(r"[,;\s]+", value) if item]
        new = [",".join(value for value in desired if ipaddress.ip_address(value).version == family)
               for family in (4, 6)] + ["yes", "yes"]
        if restore is not None:
            if restore.get("uuid") != uuid:
                raise RuntimeError("NetworkManager connection UUID 改变，未回放旧 DNS 属性。")
            new = list(restore["properties"])
        return DNSPlan("networkmanager", interface, str(source), current, list(desired),
            identities={str(source): metadata}, details={"uuid": uuid, "before_properties": properties,
                                                       "properties": new,
                "source_non_dns": [(section, key, value) for section, key, value in ini_values(source_text)
                    if not (section in ("ipv4", "ipv6") and key in ("dns", "ignore-auto-dns"))
                    and not (section == "connection" and key == "timestamp")],
                "before_runtime_exact": properties[2:] == ["yes", "yes"],
                "runtime_exact": True if restore is None else restore["runtime_exact"]})

    def independent_resolved(self, desired, status, *, restore=None):
        if any(values for key, values in status.items() if key != "global"):
            raise RuntimeError("resolved 正在使用每链路 DNS；全局 DNS 不能替代它们，需要核验链路权威来源。")
        source = self.paths.at("/etc/systemd/resolved.conf.d/zz-reality-site-dns.conf")
        metadata, content = file_snapshot(source)
        old_text = content.decode("utf-8") if content is not None else ""
        if content is not None and "# Managed by reality-site-setup" not in old_text:
            raise RuntimeError("resolved 受管 drop-in 路径已有其他配置，未覆盖。")
        for directory in ("/usr/lib/systemd/resolved.conf.d", "/run/systemd/resolved.conf.d",
                          "/etc/systemd/resolved.conf.d"):
            for path in self.paths.at(directory).glob("*.conf"):
                if path.name > source.name and any(key in ("DNS", "FallbackDNS")
                    for section, key, _ in ini_values(path.read_text("utf-8")) if section == "Resolve"):
                    raise RuntimeError("resolved 存在更晚的 DNS 覆盖来源，未猜测全局有效配置。")
        candidate = ini_patch(old_text or "# Managed by reality-site-setup\n[Resolve]\n",
                              {("Resolve", "DNS"): ["", " ".join(desired)],
                               ("Resolve", "FallbackDNS"): [""]})
        fields = {"dns": ("Resolve", "DNS"), "fallback": ("Resolve", "FallbackDNS")}
        before_fields = capture_ini_fields(old_text, fields)
        if restore is not None:
            values = validate_ini_fields(restore["fields"], fields)
            candidate = ini_patch(old_text, {pair: values[name] for name, pair in fields.items()})
            if not restore["source_present"] and not ini_values(candidate):
                candidate = None
        return DNSPlan("resolved", None, str(source), list(status.get("global", [])), list(desired),
            files={str(source): candidate}, identities={str(source): metadata},
            details={"before_fields": before_fields, "before_source_present": content is not None,
                     "before_runtime_exact": content is not None and bool(before_fields["dns"]),
                     "runtime_exact": True if restore is None else restore["runtime_exact"]})

    def regular_resolv(self, desired):
        path = self.paths.at("/etc/resolv.conf")
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("resolv.conf 是生成链接或未知来源；不会解引用后覆盖。")
        metadata, content = file_snapshot(path)
        if content is None:
            raise RuntimeError("静态 resolv.conf 在读取期间消失，未提交 DNS 候选。")
        text = content.decode("utf-8")
        if re.search(r"(?im)^\s*#.*(?:generated|dynamic|resolvconf|networkmanager|dhclient)", text):
            raise RuntimeError("resolv.conf 声明由其他服务生成，需识别其权威来源。")
        current, kept = [], []
        for line in text.splitlines(keepends=True):
            words = line.partition("#")[0].split()
            if words and words[0] == "nameserver":
                if len(words) != 2:
                    raise ValueError("当前 resolv.conf nameserver 格式异常。")
                current.append(words[1])
            else:
                kept.append(line)
        candidate = "".join("nameserver " + value + "\n" for value in desired) + "".join(kept)
        return DNSPlan("resolv.conf", None, str(path), current, list(desired),
            files={str(path): candidate}, identities={str(path): metadata})

    def prepare(self, desired, *, interface=None, restore=None):
        interface = self.interface(interface)
        status = self.resolved_dns()
        network_file = ""
        if interface and self.active("NetworkManager.service"):
            plan = self.networkmanager(interface, desired, restore=restore)
            if plan:
                return self.with_runtime(plan, status)
        if interface and self.active("systemd-networkd.service"):
            output = self.run(["networkctl", "status", interface, "--no-pager", "--no-legend"],
                              quiet=True, check=False, timeout=10).stdout
            match = re.search(r"(?m)^\s*Network File:\s+(/\S+)\s*$", output)
            if match:
                network_file = match[1]
                if Path(network_file).name.startswith("10-netplan-"):
                    plan = self.netplan(interface, network_file, desired, restore=restore)
                else:
                    plan = self.native_networkd(interface, network_file, desired, restore=restore)
                return self.with_runtime(plan, status)
            raise RuntimeError("networkd 已管理默认路由，但没有可核验 Network File；未改其他配置。")
        if self.active("systemd-resolved.service"):
            return self.with_runtime(self.independent_resolved(desired, status, restore=restore), status)
        return self.with_runtime(self.regular_resolv(desired), status)

    def with_runtime(self, plan, status):
        key = plan.interface or "global"
        # 原来源允许自动上游或本轮原生列表不同于静态值时，恢复不能把旧
        # 租约 DNS 固定成新的静态配置；只核验 DNS 字段、网络身份和解析。
        plan.details["before_runtime_exact"] = (plan.details.get("before_runtime_exact", True) and
            (not status or status.get(key, []) == plan.current))
        plan.runtime = {"network": self.network(), "resolved": status,
                        "resolv": resolv_link(self.paths.at("/etc/resolv.conf"))}
        return plan

    def probe(self, values):
        """直接询问每个目标上游的 UDP/TCP DNS；IPv6 不可达时不伪造 IPv4 映射。"""
        for value in values:
            for tcp in (False, True):
                for kind in ("A", "AAAA"):
                    command = ["dig", "@" + value, "example.com", kind, "+time=3", "+tries=1", "+nocookie"]
                    if tcp:
                        command.append("+tcp")
                    result = self.run(command, quiet=True, check=False, timeout=8)
                    if (result.returncode or not re.search(r"status:\s*NOERROR", result.stdout) or
                            not re.search(r"\sIN\s+" + kind + r"\s+\S+", result.stdout)):
                        raise RuntimeError("目标 DNS " + value + " 的 " + ("TCP" if tcp else "UDP") +
                                           "/" + kind + " 查询未通过；尚未修改系统。")

    def cas(self, plan):
        if plan.kind == "netplan":
            self.check_netplan_sources(plan)
            generated = [str(path) for path in self.netplan_generated_files(self.paths.at("/run/systemd/network"))]
            if set(generated) != set(plan.details.get("generated_identities", {})):
                raise RuntimeError("Netplan 生成物集合在确认期间改变，未提交旧计划。")
        for value, identity in plan.identities.items():
            if file_identity(value) != identity:
                raise RuntimeError("DNS 权威来源在确认期间被修改，未提交旧计划：" + value)
        for value, identity in plan.details.get("generated_identities", {}).items():
            if file_identity(value) != identity:
                raise RuntimeError("Netplan 当前生成物在确认期间被修改，未覆盖：" + value)
        if self.network() != plan.runtime["network"]:
            raise RuntimeError("地址、路由或接口状态在确认期间改变，未提交旧 DNS 计划。")
        if resolv_link(self.paths.at("/etc/resolv.conf")) != plan.runtime["resolv"]:
            raise RuntimeError("resolv.conf 来源在确认期间改变，未提交。")
        if self.resolved_dns() != plan.runtime["resolved"]:
            raise RuntimeError("有效 DNS 在确认期间被修改，未提交旧计划。")

    def reload(self, plan):
        if plan.kind in ("netplan", "networkd"):
            if plan.kind == "netplan":
                self.run(["netplan", "generate"], quiet=True, timeout=30)
                if plan.generated and {str(path) for path in self.netplan_generated_files(
                        self.paths.at("/run/systemd/network"))} != set(plan.generated):
                    raise RuntimeError("生产 Netplan 生成物集合与已核验候选不一致。")
                for value, expected in plan.generated.items():
                    actual = Path(value).read_text("utf-8")
                    if (Path(value).suffix != ".network" and actual != expected) or (
                            Path(value).suffix == ".network" and ini_values(actual) != ini_values(expected)):
                        raise RuntimeError("生产 Netplan 生成物与已核验候选不一致。")
            self.run(["networkctl", "reload"], quiet=True, timeout=15)
            status = self.resolved_dns()
            if not (plan.details.get("runtime_exact", True) and status.get(plan.interface) == plan.desired):
                self.run(["networkctl", "reconfigure", plan.interface], quiet=True, timeout=30)
        elif plan.kind == "networkmanager":
            if plan.details.get("rollback_source"):
                self.run(["nmcli", "connection", "reload"], quiet=True, timeout=20)
            else:
                arguments = ["nmcli", "connection", "modify", plan.details["uuid"]]
                for key, value in zip(("ipv4.dns", "ipv6.dns", "ipv4.ignore-auto-dns", "ipv6.ignore-auto-dns"),
                                      plan.details["properties"]):
                    arguments += [key, value]
                self.run(arguments, quiet=True, timeout=20)
                plan.details["written_identity"] = file_identity(plan.source)
            self.run(["nmcli", "device", "reapply", plan.interface], quiet=True, timeout=30)
        elif plan.kind == "resolved":
            self.run(["systemctl", "restart", "systemd-resolved.service"], quiet=True, timeout=20)
        if self.active("systemd-resolved.service"):
            self.run(["resolvectl", "flush-caches"], quiet=True, timeout=10)

    def verify(self, plan):
        if self.network() != plan.runtime["network"]:
            raise RuntimeError("DNS 应用后地址、路由、MTU或接口状态改变，需要核验；未声明成功。")
        if plan.kind != "resolv.conf" and resolv_link(self.paths.at("/etc/resolv.conf")) != plan.runtime["resolv"]:
            raise RuntimeError("DNS 应用后 resolv.conf 来源改变，未声明成功。")
        for value, content in plan.files.items():
            if (content is None and Path(value).exists()) or (content is not None and
                    (not Path(value).is_file() or Path(value).read_text("utf-8") != content)):
                raise RuntimeError("DNS 权威源读回与目标不一致：" + value)
        if plan.kind == "networkmanager":
            properties = self.run(["nmcli", "-g", "ipv4.dns,ipv6.dns,ipv4.ignore-auto-dns,ipv6.ignore-auto-dns",
                                   "connection", "show", plan.details["uuid"]], quiet=True, timeout=10).stdout.splitlines()
            if properties != plan.details["properties"]:
                raise RuntimeError("NetworkManager 持久 DNS 属性与目标不一致。")
            non_dns = [(section, key, value) for section, key, value in ini_values(Path(plan.source).read_text("utf-8"))
                       if not (section in ("ipv4", "ipv6") and key in ("dns", "ignore-auto-dns"))
                       and not (section == "connection" and key == "timestamp")]
            if non_dns != plan.details["source_non_dns"]:
                raise RuntimeError("NetworkManager 保存改变了非 DNS 网络属性，未声明成功。")
        status = self.resolved_dns()
        if status:
            key = plan.interface if plan.kind in ("netplan", "networkd", "networkmanager") else "global"
            actual = status.get(key, [])
            if plan.details.get("runtime_exact", True) and actual != plan.desired:
                raise RuntimeError("运行中的完整 DNS 列表与目标不一致（含旧 DNS 或自动上游）；未声明成功。")
            for other, values in plan.runtime["resolved"].items():
                if other != key and status.get(other, []) != values:
                    raise RuntimeError("其他链路或域路由 DNS 发生变化，需要核验。")
        try:
            results = socket.getaddrinfo("example.com", 443, type=socket.SOCK_STREAM)
        except socket.gaierror as error:
            raise RuntimeError("系统实际解析查询失败，未声明 DNS 配置成功。") from error
        if not results:
            raise RuntimeError("系统实际解析没有地址，未声明成功。")
        return True

    def capture_payload(self, plan):
        """有限功能描述供恢复；不把完整 YAML/网络快照作为可回放命令。"""
        details = {"runtime_exact": plan.details.get("before_runtime_exact", True)}
        if plan.kind in ("netplan", "networkd", "resolved"):
            details["fields"] = copy.deepcopy(plan.details["before_fields"])
        if plan.kind == "resolved":
            details["source_present"] = plan.details["before_source_present"]
        if plan.kind == "networkmanager":
            details.update(uuid=plan.details["uuid"], properties=list(plan.details["before_properties"]))
        return {"schema": SCHEMA, "kind": plan.kind, "interface": plan.interface, "source": plan.source,
                "addresses": list(plan.current), "details": details}

    def validate_payload(self, payload):
        """只接受已定义 DNS 字段，源路径仍由本轮原生发现决定，备份不能扩展写入范围。"""
        if (not isinstance(payload, dict) or set(payload) - {"schema", "kind", "interface", "source", "addresses", "details", "sui"} or
                not set(payload) >= {"schema", "kind", "interface", "source", "addresses", "details"} or
                payload["schema"] != SCHEMA or payload["kind"] not in
                ("netplan", "networkd", "networkmanager", "resolved", "resolv.conf") or
                not isinstance(payload["source"], str) or
                (payload["interface"] is not None and not isinstance(payload["interface"], str)) or
                not isinstance(payload["addresses"], list) or
                not all(isinstance(value, str) for value in payload["addresses"]) or
                not isinstance(payload["details"], dict) or type(payload["details"].get("runtime_exact")) is not bool):
            raise ValueError("DNS 备份不是兼容的有限来源描述。")
        result = copy.deepcopy(payload)
        if payload["addresses"] and addresses(",".join(payload["addresses"])) != payload["addresses"]:
            raise ValueError("DNS 备份地址不是明确、去重的完整 IP 列表。")
        details, kind = result["details"], result["kind"]
        keys = {"runtime_exact"}
        if kind == "netplan":
            keys.add("fields")
            details["fields"] = validate_netplan_fields(details.get("fields"))
            static = details["fields"][0]["value"] if details["fields"][0]["present"] else []
            if static != payload["addresses"]:
                raise ValueError("Netplan 静态 DNS 字段与地址描述不一致。")
        elif kind == "networkd":
            keys.add("fields")
            details["fields"] = validate_ini_fields(details.get("fields"), NETWORKD_DNS_FIELDS)
        elif kind == "resolved":
            keys.update(("fields", "source_present"))
            details["fields"] = validate_ini_fields(details.get("fields"),
                {"dns": ("Resolve", "DNS"), "fallback": ("Resolve", "FallbackDNS")})
            if type(details.get("source_present")) is not bool:
                raise ValueError("resolved 备份缺少原受管来源存在性。")
        elif kind == "networkmanager":
            keys.update(("uuid", "properties"))
            values = details.get("properties")
            if (not isinstance(details.get("uuid"), str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", details["uuid"]) or
                    not isinstance(values, list) or len(values) != 4 or
                    not all(isinstance(value, str) for value in values) or values[2:] not in
                    (["yes", "yes"], ["yes", "no"], ["no", "yes"], ["no", "no"])):
                raise ValueError("NetworkManager 备份的 DNS 属性不兼容。")
            static = [item for value in values[:2] for item in re.split(r"[,;\s]+", value) if item]
            if static != payload["addresses"]:
                raise ValueError("NetworkManager 静态 DNS 与原生属性不一致。")
        if set(details) != keys:
            raise ValueError("DNS 备份含范围外的来源字段。")
        if "sui" in result:
            result["sui"] = validate_sui_payload(result["sui"])
        return result

    def prepare_restore(self, payload):
        payload = self.validate_payload(payload)
        if (self.receipt.exists() or self.receipt.is_symlink()) and self.private_receipt()["status"] == "pending":
            raise RuntimeError("系统 DNS 仍有未决操作，未创建新恢复或覆盖当前来源。")
        current = self.prepare(payload["addresses"], interface=payload["interface"], restore=payload["details"])
        if current.kind != payload["kind"] or current.source != payload["source"]:
            raise RuntimeError("DNS 权威来源已经迁移，未向另一后端回放旧备份。")
        return current

    def candidate_payload(self, plan):
        """从本轮局部候选生成有限目标；父节点里后加的非 DNS 字段继续存在。"""
        result = self.capture_payload(plan)
        result["addresses"] = list(plan.desired)
        result["details"]["runtime_exact"] = plan.details.get("runtime_exact", True)
        if plan.kind == "netplan":
            definition = yaml_document(plan.files[plan.source])[1]["network"][plan.details["category"]][plan.details["id"]]
            result["details"]["fields"] = netplan_dns_fields(definition)
        elif plan.kind == "networkd":
            result["details"]["fields"] = capture_ini_fields(plan.files[plan.source], NETWORKD_DNS_FIELDS)
        elif plan.kind == "resolved":
            content = plan.files[plan.source]
            result["details"].update(source_present=content is not None,
                fields=capture_ini_fields(content or "", {"dns": ("Resolve", "DNS"), "fallback": ("Resolve", "FallbackDNS")}))
            if not result["details"]["runtime_exact"]:
                result["addresses"] = list(plan.current)
        elif plan.kind == "networkmanager":
            result["details"]["properties"] = list(plan.details["properties"])
        return result

    def apply_plan(self, plan, *, approved=False, operation="unlock"):
        if not approved:
            raise RuntimeError("DNS 事务缺少本轮确认；不会修改。")
        self.cas(plan)
        if self.unchanged(plan):
            self.say("系统 DNS 来源和本轮目标完全一致，无需写入或创建备份。")
            return {"status": "active", "unchanged": True}
        previous = self.private_receipt()
        if previous and previous.get("status") == "pending":
            raise RuntimeError("DNS 回执仍有未决操作；未覆盖。")
        if self.store is None:
            # RestoreCoordinator 或复合 DNS 菜单已经提供当前 native context。
            return self._apply_plan(plan, approved=True, operation=operation)
        history = self.store.create(FEATURE, self.capture_payload(plan),
            summary=(plan.kind + " " + plan.source, "DNS：" + ", ".join(plan.current)), operation=operation)
        with self.store.native_operation(history) as scope:
            return self._apply_plan(plan, approved=True, operation=operation, native_scope=scope)

    def _apply_plan(self, plan, *, approved=False, operation="unlock", native_scope=None):
        if not approved:
            raise RuntimeError("DNS 事务缺少本轮确认；不会修改。")
        self.cas(plan)
        if self.unchanged(plan):
            self.say("系统 DNS 来源和本轮目标完全一致，无需写入或创建备份。")
            return {"status": "active", "unchanged": True}
        previous = self.private_receipt()
        if previous and previous.get("status") == "pending":
            raise RuntimeError("DNS 回执仍有未决操作；未覆盖。")
        snapshot = self.host.Snapshot(self.paths, "dns-" + operation)
        for value in plan.files:
            snapshot.capture(value)
        if plan.kind == "networkmanager":
            snapshot.capture(plan.source)
        record = {"owner": OWNER, "schema": SCHEMA, "status": "pending", "operation": operation,
                  "kind": plan.kind, "interface": plan.interface, "source": plan.source,
                  "desired": plan.desired, "backup": str(snapshot.folder),
                  "created_at": self.host.datetime.datetime.now(self.host.datetime.timezone.utc).isoformat()}
        self.host.save_json(self.receipt, record)
        history = native_scope.record if native_scope is not None else None
        applied = {}
        try:
            for value, content in plan.files.items():
                identity = plan.identities[value]
                if file_identity(value) != identity:
                    raise RuntimeError("DNS 来源在写入前被修改，未覆盖。")
                if content is None:
                    Path(value).unlink(missing_ok=True)
                else:
                    snapshot.replace(value, content, identity.get("mode", 0o644))
                applied[value] = content
            self.reload(plan)
            self.verify(plan)
        except Exception:
            # 只能恢复本次仍未被并发编辑的来源。未知 API 请求另有 S-UI 回执，
            # 本分支不覆盖它，也不因系统回滚而重新发送 S-UI 保存请求。
            conflict = any((content is None and Path(value).exists()) or (content is not None and
                (not Path(value).is_file() or Path(value).read_text("utf-8") != content))
                for value, content in applied.items())
            if plan.kind == "netplan":
                conflict = conflict or any(file_identity(value) != plan.identities[value]
                    for value in plan.details["source_files"] if value not in applied)
            if plan.kind == "networkmanager":
                conflict = conflict or file_identity(plan.source) != plan.details.get("written_identity", plan.identities[plan.source])
            if conflict:
                if history:
                    self.store.finish(native_scope.record, status="recovery_pending",
                                      result={"reason": "source-conflict"})
                raise RuntimeError("DNS 来源已被并发修改，保留未决回执和备份，未覆盖新来源。")
            try:
                snapshot.restore()
                reverse = copy.deepcopy(plan)
                reverse.desired = list(plan.current)
                reverse.generated = {}
                if plan.kind == "netplan":
                    self.run(["netplan", "generate"], quiet=True, timeout=30)
                    reverse.kind = "networkd"
                if plan.kind == "networkmanager":
                    reverse.details["properties"] = list(plan.details["before_properties"])
                    reverse.details["rollback_source"] = True
                self.reload(reverse)
                if self.network() != plan.runtime["network"]:
                    raise RuntimeError("恢复后的地址/路由不一致。")
                record["status"] = "failed"
                self.host.save_json(self.receipt, record)
                if history:
                    self.store.finish(native_scope.record, status="failed", result={"rolled_back": True})
            except Exception as rollback_error:
                if history:
                    self.store.finish(native_scope.record, status="recovery_pending", result={"rolled_back": False})
                raise RuntimeError("DNS 局部恢复未确认，保留未决回执和备份：" + str(snapshot.folder)) from rollback_error
            raise
        record["status"] = "active"
        record["verified_at"] = self.host.datetime.datetime.now(self.host.datetime.timezone.utc).isoformat()
        self.host.save_json(self.receipt, record)
        if history:
            self.store.finish(native_scope.record, status="complete", result={"source_verified": True, "runtime_verified": True})
        self.say("DNS 已修改实际来源并读回、运行核验通过；地址、路由、MTU和 resolv.conf 来源保持。")
        self.say("该结果仅证明 DNS 配置及查询，不承诺 YouTube、Netflix 等地区已经解锁。")
        return record

    def unchanged(self, plan):
        return (all((not Path(value).exists() if content is None else
                    Path(value).is_file() and Path(value).read_text("utf-8") == content)
                    for value, content in plan.files.items())
                and (plan.kind != "networkmanager" or
                     plan.details["properties"] == plan.details["before_properties"])
                and (not plan.details.get("runtime_exact", True) or not plan.runtime["resolved"] or
                     plan.runtime["resolved"].get(plan.interface if plan.interface else "global", []) == plan.desired))

    def private_receipt(self):
        if not self.receipt.exists() and not self.receipt.is_symlink():
            return None
        if GUARD_MODULE is None:
            raise RuntimeError("DNS 私有回执校验模块缺失，未读取未知文件。")
        value = GUARD_MODULE.private_read(self.receipt)
        if (not isinstance(value, dict) or value.get("owner") != OWNER or value.get("schema") != SCHEMA or
                value.get("status") not in ("active", "pending", "failed")):
            raise RuntimeError("DNS 回执归属、版本或状态异常；未覆盖。")
        return value

    def setup(self, args, *, unlock):
        operation = "unlock" if unlock else "normal"
        desired_text = getattr(args, "dns_servers", None)
        if desired_text is None:
            desired_text = self.host.ask("请输入" + ("解锁" if unlock else "普通") +
                " DNS 的完整 IP 列表（逗号分隔；不自动混入其他 DNS）")
        desired = addresses(desired_text)
        self.deployment.packages(["dnsutils", "python3-yaml"])
        with ExitStack() as stack:
            stack.enter_context(self.lock())
            if self.receipt.exists() or self.receipt.is_symlink():
                existing = self.private_receipt()
                if existing.get("status") == "pending":
                    raise RuntimeError("上次 DNS 操作仍未决；先核对来源与运行 DNS，未重新应用旧请求。")
            plan = self.prepare(desired, interface=getattr(args, "dns_interface", None))
            # 系统 DNS 菜单只修改本轮识别的原生来源，不能因为安装了 S-UI
            # 就自动进入面板 API。只有明确指定 --dns-sui 的调用才联动核心
            # 显式上游；其 DoH/DoT/UDP/TCP 和 local 语义仍由既有助手校验。
            router, context = None, None
            if getattr(args, "dns_sui", False):
                binder = self.binder or self.host.SuiBinder(self.deployment)
                service = binder.discover_service(getattr(args, "sui_service", None))
                router = sui_router(self.deployment, self.host, binder)
                stack.enter_context(router.shared_lock())
                actual_args = copy.copy(args)
                actual_args.sui_service = service.unit
                context = router.prepare_dns(actual_args, desired)
            self.say("实际 DNS 来源：" + plan.kind + " / " + plan.source)
            if plan.interface:
                self.say("本次接口：" + plan.interface + "；其他接口/域 DNS 保留。")
            self.say("原 DNS：" + (", ".join(plan.current) or "无静态列表"))
            self.say("新 DNS（完整列表）：" + ", ".join(plan.desired))
            self.probe(desired)
            if context is not None:
                router.check_dns(context)
            if self.unchanged(plan) and (context is None or context["snapshot"].config == context["plan"]["config"]):
                self.say(("系统与所选 S-UI DNS" if context is not None else "系统 DNS") +
                         "已符合本轮目标，未创建备份或重建服务。")
                return {"status": "active", "unchanged": True}
            if not self.host.confirm_yes_no("确认" + ("开启解锁 DNS" if unlock else "切换普通 DNS")):
                self.say("已取消；未修改配置来源，未创建操作备份。")
                return None
            if context is None:
                return self.apply_plan(plan, approved=True, operation=operation)
            router.assert_current(context)
            # 一份有限功能备份覆盖本菜单的系统和所选核心 DNS 端点；两个组件
            # 分开保存原生回退证据，任何未知结果都标记未决，不称全部成功。
            history = None
            if self.store is not None:
                payload = self.capture_payload(plan)
                payload["sui"] = sui_component_payload(context)
                history = self.store.create(FEATURE, payload,
                    summary=("实际来源：" + plan.source, "原 DNS：" + ", ".join(plan.current)),
                    operation=operation)
            original_store, self.store = self.store, None
            native_context = original_store.native_operation(history) if history else nullcontext()
            with native_context as native_scope:
                try:
                    result = self.apply_plan(plan, approved=True, operation=operation)
                    sui_result = router.apply_dns(context)
                    if sui_result.get("status") != "active":
                        raise RuntimeError("S-UI DNS 应用尚未核验。")
                except Exception as error:
                    if history:
                        original_store.finish(native_scope.record, status="recovery_pending",
                            result={"error_type": type(error).__name__, "components_verified": False})
                    raise
                finally:
                    self.store = original_store
                if history:
                    original_store.finish(native_scope.record, status="complete", result={"components_verified": True})
                return result


def register_handlers(registry, deployment, host, args):
    """复合恢复同时检查系统与选中核心 DNS，两个组件都不能被静默省略。"""
    if BACKUP_MODULE is None:
        raise RuntimeError("DNS 恢复缺少完整备份模块，未执行。")
    manager = DNSManager(deployment, host)
    applied_context = {}
    restore_scope = {"sui": False, "confirmed": bool(getattr(args, "dns_sui", False))}

    def confirm_sui_restore():
        """旧复合快照不能静默降级，也不能在用户了解范围前索取面板令牌。

        交互恢复明确展示两个组件，y 才允许读取 API；无人值守 --apply
        必须显式带 --dns-sui。确认在本次 handler 中保留，复核和提交前的
        CAS 重读不会重复弹问或把一次拒绝转换成授权。
        """
        if restore_scope["confirmed"]:
            return
        if getattr(args, "apply", False):
            raise RuntimeError("该历史 DNS 备份同时包含系统与 S-UI DNS；自动完整恢复需显式 --dns-sui，未读取 API 或修改配置。")
        if not host.confirm_yes_no("此历史备份同时包含系统 DNS 和 S-UI DNS，确认完整恢复两部分（将连接面板 API）"):
            raise RuntimeError("已取消复合 DNS 恢复；未读取 S-UI API，未修改配置或创建备份。")
        restore_scope["confirmed"] = True

    def components(payload):
        payload = manager.validate_payload(payload)
        if "sui" in payload:
            confirm_sui_restore()
        system = manager.prepare_restore(payload)
        if system.desired and system.details.get("runtime_exact", True):
            manager.probe(system.desired)
        before, candidate = manager.capture_payload(system), manager.candidate_payload(system)
        identity = {"kind": system.kind, "source": system.source, "files": system.identities,
                    "generated": system.details.get("generated_identities", {}),
                    "runtime": system.runtime, "system_receipt": manager.private_receipt()}
        summary = ["实际来源：" + system.source, "恢复静态 DNS：" +
                   (", ".join(system.desired) or "恢复原先无静态列表"),
                   "同时恢复原 DNS 的自动获取字段；地址、路由及其他原生键保留。"]
        router, context = None, None
        if "sui" in payload:
            # 同实例的原端点必须仍存在。不能在 S-UI 被卸载、改类型或
            # 查询失败时把复合恢复降级成仅系统来源成功。
            router = sui_router(deployment, host)
            context = router.prepare_dns(args, system.desired, restore=payload["sui"]["servers"])
            if context is None or (context["service"].unit != payload["sui"]["service"] or
                    str(context["service"].db_folder) != payload["sui"]["db_folder"]):
                raise RuntimeError("DNS 复合备份的 S-UI 实例已改变，未提交任何组件。")
            router.check_dns(context)
            before["sui"], candidate["sui"] = sui_component_payload(context), sui_component_payload(context, target=True)
            identity["sui"] = {"service": context["service"].unit, "binary": str(context["service"].binary),
                               "db_folder": str(context["service"].db_folder),
                               "base_hash": GUARD_MODULE.fingerprint(context["snapshot"].config),
                               "target_hash": GUARD_MODULE.fingerprint(context["plan"]["config"]),
                               "stamp": context["snapshot"].stamp,
                               "inventory_hash": GUARD_MODULE.fingerprint(context["inventory"]),
                               "receipt_hash": GUARD_MODULE.fingerprint(context["previous"]),
                               "core_version": context["status"]["core_version"]}
            summary.append("S-UI 同时恢复选中端点：" + ", ".join(row["tag"] for row in candidate["sui"]["servers"]))
            summary.append("核心 DNS 的 detour、strategy、rules、final、其他上游和用户数据保留。")
        if manager.unchanged(system) and (context is None or context["snapshot"].config == context["plan"]["config"]):
            # 实际源字段及运行状态已经符合目标；纯存在性/默认值表示差异
            # 不应让 Coordinator 为没有任何写入的恢复动作生成一份备份。
            candidate = copy.deepcopy(before)
        return BACKUP_MODULE.RestorePlan(before, candidate, tuple(summary), identity), (system, router, context)

    def prepare(payload):
        plan = components(payload)[0]
        # Coordinator 在准备后才获取功能锁；只有此次审核的复合恢复需要
        # S-UI 共享锁。纯系统备份不实例化面板 router 或触发月度账本逻辑。
        restore_scope["sui"] = "sui" in plan.before
        return plan

    def apply(plan):
        fresh, (system, router, context) = components(plan.candidate)
        if fresh.fingerprint() != plan.fingerprint():
            raise RuntimeError("DNS 来源在恢复准备后改变，未执行。")
        manager.cas(system)
        if context is not None:
            router.assert_current(context)
        # Coordinator 已建立唯一的当前 before 备份与 native context；本
        # handler 不另外创建历史，不重发失败/未知 S-UI 请求，不恢复整库。
        result = manager.apply_plan(system, approved=True, operation="restore")
        if not isinstance(result, dict) or result.get("status") != "active":
            raise RuntimeError("系统 DNS 恢复尚未核验。")
        if context is not None:
            sui_result = router.apply_dns(context)
            if not isinstance(sui_result, dict) or sui_result.get("status") != "active":
                raise RuntimeError("S-UI DNS 恢复尚未核验。")
        applied_context.update(plan_hash=plan.fingerprint(), system=system, router=router, sui=context)
        return {"status": "active", "system_verified": True, "sui_verified": context is not None}

    def verify(plan, result):
        if (not isinstance(result, dict) or result.get("status") != "active" or
                applied_context.get("plan_hash") != plan.fingerprint()):
            return False
        manager.verify(applied_context["system"])
        context, router = applied_context["sui"], applied_context["router"]
        if context is not None:
            actual, core = GUARD_MODULE.load_snapshot(context["api"]), GUARD_MODULE.core_status(context["api"])
            if (actual.config != context["plan"]["config"] or not core["running"] or core["maintenance"] or
                    core["core_version"] != plan.identity["sui"]["core_version"] or router.existing().get("status") != "active"):
                return False
        return True

    @contextmanager
    def restore_lock():
        # 顺序与 DNS 普通菜单相同；没有持有 BackupStore 的文件锁跨 API。
        with manager.lock():
            if restore_scope["sui"]:
                with sui_router(deployment, host).shared_lock():
                    yield
            else:
                yield

    registry.register(FEATURE, BACKUP_MODULE.RestoreHandler(prepare, apply, verify, restore_lock))
