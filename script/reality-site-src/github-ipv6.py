#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在真实配置来源中为三个 GitHub 主机名添加有限 IPv6 映射。

这里不安装代理软件、不改 WARP、不改全局 DNS，也不关闭 HTTPS 校验。
首选地址是 Danwin 官方发布的 TCP 透传入口与 GitHub 官方资产 IPv6；
API 共享出口限额或连接失败时，仅为 api.github.com 显式查询固定
DNS64 服务并验证有限 NAT64 候选。任何地址都必须完成 API、官方 raw
脚本和 SHA256SUMS 的正常 TLS 验证，写入后再经系统 NSS 验证同一链路。

映射备份只包含这三个域名的有限映射和本功能的取消状态；独立的
候选目录备份只包含本机固定候选文件。恢复重新读取实际来源，保留
其他域名、主机名、注释及管理员编辑，保留缓存原有到期时间；绝不把
旧的 /etc/hosts 整文件覆盖回去，也不重新解析或验证候选目录中的地址。
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import copy
from dataclasses import dataclass
import datetime
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

BACKUP_MODULE = globals().get("BACKUP_MODULE")
FEATURE = "github-ipv6"
OWNER = "reality-site-setup-github-ipv6"
SCHEMA = 2
LEGACY_SCHEMA = 1
MAX_FILE = 1024 * 1024
DOMAINS = ("api.github.com", "github.com", "release-assets.githubusercontent.com")
MAPPINGS = (
    ("api.github.com", "2a01:4f8:c010:d56::3"),
    ("github.com", "2a01:4f8:c010:d56::2"),
    ("release-assets.githubusercontent.com", "2606:50c0:8000::133"),
)
API = "https://api.github.com/repos/alireza0/s-ui/releases/latest"
RAW = "https://raw.githubusercontent.com/alireza0/s-ui/main/install.sh"
MARKER = "__REALITY_GITHUB_CURL_RESULT_4ab1893e__"
PRIVATE_STATUSES = frozenset(("active", "disabled", "pending", "failed"))
STAGES = {"api": "S-UI 版本 API", "checksum": "发布校验和下载", "raw": "官方安装脚本"}
SAFE_HEADERS = frozenset(("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset",
                          "x-ratelimit-resource", "x-github-request-id", "retry-after",
                          "cf-ray", "cf-mitigated"))
# 官方服务清单只保存成候选目录，不把 DNS64 设成系统 DNS，也不把
# 同一域名的所有地址堆进 hosts。多个解析器可能返回同一 NAT64 网关。
# 来源：https://nat64.net/public-providers 及其链接的官方技术说明。
DNS64_SERVERS = ("2a01:4ff:f0:9876::1", "2a00:1098:2c::1", "2a01:4f9:c010:3f02::1",
                 "2a00:1098:2b::1", "2a01:4f8:c2c:123f::1")
STATIC_NAT64_PREFIXES = tuple(ipaddress.IPv6Network(value) for value in (
    "2a00:1098:2b::/96", "2a00:1098:2c:1::/96",
    "2a01:4f8:c2c:123f:64::/96", "2a01:4f9:c010:3f02:64::/96"))
# 保留 1.9.1 已核验并可能存在于回执/备份的 DNS64 动态前缀，再增加
# 官方提供的静态前缀。只接受其中内嵌公网 IPv4 的 API 地址。
NAT64_PREFIXES = tuple(ipaddress.IPv6Network(value) for value in (
    "2a00:1098:2b::1:0:0/96", "2a00:1098:2c::5:0:0/96", "2a01:4f8:c2c:123f:64:5::/96")) + STATIC_NAT64_PREFIXES
# 每个查询和 HTTPS 请求都有独立时间预算，备用总次数也必须有限，
# 避免故障服务返回大量地址时把一个菜单动作拖成长时间无反馈的重试。
MAX_FALLBACK_ATTEMPTS = 6
POOL_SCHEMA = 1
POOL_BACKUP_KIND = "github-candidate-pool"
MAX_POOL_CANDIDATES = 32
MAX_CACHE_TTL = 300
POOL_SOURCES = ("https://danwin1210.de/github-ipv6-proxy.php",
                "https://nat64.net/public-providers", "https://v6tools.kasperd.dk/nat64handoff/service",
                "https://www.nat64.net", "http://www.trex.fi/2011/dns64.html",
                "https://level66.services/services/nat64/", "https://www.ztvi.org/posts/nat64-service/",
                "https://developers.google.com/speed/public-dns/docs/dns64",
                "https://developers.cloudflare.com/1.1.1.1/ipv6-networks/")
# 页面上公布的服务目录与当前经过限制的运行入口分开保存。此前只保存
# nat64.net 自身的五个解析器，遗漏了它在 providers 页面列出的其他服务。
# 完整目录不等于全部服务都可从本 VPS 使用，更不能将 DNS-only 解析器
# 返回的 64:ff9b::/96 当成已经存在的公网 NAT64 网关。
PROVIDER_SERVICES = (
    {"provider": "nat64.net", "source": "https://nat64.net/public-providers",
     "dns64_addresses": list(DNS64_SERVERS), "dns64_hostnames": [],
     "nat64_prefixes": [str(value) for value in STATIC_NAT64_PREFIXES],
     "nat64_scope": None, "dynamic_prefix": True, "public_nat64": True,
     "requires_own_nat64": False, "fallback_enabled": True},
    {"provider": "Trex", "source": "http://www.trex.fi/2011/dns64.html",
     "dns64_addresses": ["2001:67c:2b0::4", "2001:67c:2b0::6"], "dns64_hostnames": ["dns64.trex.fi"],
     "nat64_prefixes": [], "nat64_scope": "2001:67c:2b0::/48",
     "dynamic_prefix": True, "public_nat64": True,
     "requires_own_nat64": False, "fallback_enabled": False},
    {"provider": "level66", "source": "https://level66.services/services/nat64/",
     "dns64_addresses": ["2001:67c:2960::64", "2001:67c:2960::6464"], "dns64_hostnames": [],
     "nat64_prefixes": ["2001:67c:2960:6464::/96"], "nat64_scope": None,
     "dynamic_prefix": False, "public_nat64": True,
     "requires_own_nat64": False, "fallback_enabled": False},
    {"provider": "ZTVI.org", "source": "https://www.ztvi.org/posts/nat64-service/",
     "dns64_addresses": [],
     "dns64_hostnames": ["dns64.fm2.ztvi.org", "dns64.abq.ztvi.org", "dns64.cmi.ztvil.org"],
     "nat64_prefixes": [], "nat64_scope": None,
     "dynamic_prefix": True, "public_nat64": True,
     "requires_own_nat64": False, "fallback_enabled": False},
    {"provider": "Google", "source": "https://developers.google.com/speed/public-dns/docs/dns64",
     "dns64_addresses": ["2001:4860:4860::64", "2001:4860:4860::6464"], "dns64_hostnames": [],
     "nat64_prefixes": ["64:ff9b::/96"], "nat64_scope": None,
     "dynamic_prefix": False, "public_nat64": False,
     "requires_own_nat64": True, "fallback_enabled": False},
    {"provider": "Cloudflare", "source": "https://developers.cloudflare.com/1.1.1.1/ipv6-networks/",
     "dns64_addresses": ["2606:4700:4700::6400", "2606:4700:4700::64"], "dns64_hostnames": [],
     "nat64_prefixes": ["64:ff9b::/96"], "nat64_scope": None,
     "dynamic_prefix": False, "public_nat64": False,
     "requires_own_nat64": True, "fallback_enabled": False},
)
# ZTVI 页面只发布主机名，没有稳定的 IPv6 地址或 NAT64 /96。上面的
# cmi.ztvil.org 保留原页面拼写，仅作为目录资料；不替作者猜测更正，
# 不把本机临时解析结果永久硬编码，也不向未核验主机发送备用查询。
# Danwin 页面公布的所有地址及别名也完整保存，但 hosts 仍只处理
# DOMAINS 中原先获授权的三个主机，防止目录补齐扩大系统修改范围。
DANWIN_SERVICE_MAPPINGS = (
    {"address": "2a01:4f8:c010:d56::2", "hosts": ["github.com"]},
    {"address": "2a01:4f8:c010:d56::3", "hosts": ["api.github.com"]},
    {"address": "2a01:4f8:c010:d56::4", "hosts": ["codeload.github.com"]},
    {"address": "2a01:4f8:c010:d56::6", "hosts": ["ghcr.io"]},
    {"address": "2a01:4f8:c010:d56::7",
     "hosts": ["pkg.github.com", "npm.pkg.github.com", "maven.pkg.github.com", "nuget.pkg.github.com",
               "rubygems.pkg.github.com"]},
    {"address": "2a01:4f8:c010:d56::8", "hosts": ["uploads.github.com"]},
    {"address": "2606:50c0:8000::133",
     "hosts": ["objects.githubusercontent.com", "www.objects.githubusercontent.com",
               "release-assets.githubusercontent.com", "gist.githubusercontent.com",
               "repository-images.githubusercontent.com", "camo.githubusercontent.com",
               "private-user-images.githubusercontent.com", "avatars0.githubusercontent.com",
               "avatars1.githubusercontent.com", "avatars2.githubusercontent.com", "avatars3.githubusercontent.com",
               "cloud.githubusercontent.com", "desktop.githubusercontent.com", "support.github.com"]},
    {"address": "2606:50c0:8000::154",
     "hosts": ["support-assets.githubassets.com", "opengraph.githubassets.com",
               "github-registry-files.githubusercontent.com", "github-cloud.githubusercontent.com"]},
)
LEGACY_CATALOGUE_KEYS = frozenset(("sources", "dns64_servers", "static_nat64_prefixes",
                                  "accepted_nat64_prefixes", "danwin_mappings", "domains"))


def candidate_catalogue():
    """保存全部官方资料；固定运行白名单与资料目录分别明确标注。

    DNS64 地址全部列在 dns64_servers；只有当前受限且已接入验证流程的
    解析器属于 fallback_dns64_servers。providers 保留 DNS-only、动态
    服务和原官方主机名，不能因保存这些资料而自动扩大运行查询范围。
    """
    providers = copy.deepcopy(list(PROVIDER_SERVICES))
    all_dns64 = list(dict.fromkeys(address for provider in providers for address in provider["dns64_addresses"]))
    public_prefixes = list(dict.fromkeys(prefix for provider in providers if provider["public_nat64"]
                                       for prefix in provider["nat64_prefixes"]))
    return {"sources": list(POOL_SOURCES), "dns64_servers": all_dns64,
            "static_nat64_prefixes": public_prefixes,
            "accepted_nat64_prefixes": [str(value) for value in NAT64_PREFIXES],
            "danwin_mappings": enabled_entries(), "domains": list(DOMAINS),
            "fallback_dns64_servers": list(DNS64_SERVERS), "provider_services": providers,
            "danwin_service_mappings": copy.deepcopy(list(DANWIN_SERVICE_MAPPINGS))}


def validate_pool_catalogue(value):
    """只迁移官方有限目录的旧子集，未知 DNS、前缀或域名仍拒绝。

    旧目录允许缺少后来增加的已知项；它不能指定额外查询服务，也不能
    修改三个受管域名或 Danwin 映射。归一只发生在内存，确认前不落盘。
    """
    current = candidate_catalogue()
    if (not isinstance(value, dict) or not LEGACY_CATALOGUE_KEYS <= set(value) or
            not set(value) <= set(current) or
            value["domains"] != current["domains"] or
            value["danwin_mappings"] != current["danwin_mappings"]):
        raise GitHubIPv6Error("GitHub 候选配置与固定服务目录不兼容。")
    for key in ("sources", "dns64_servers", "static_nat64_prefixes", "accepted_nat64_prefixes"):
        rows = value[key]
        if (not isinstance(rows, list) or not all(isinstance(row, str) for row in rows) or
                len(rows) > len(current[key]) or len(set(rows)) != len(rows) or
                any(row not in current[key] for row in rows) or
                (key in ("sources", "dns64_servers") and not rows)):
            raise GitHubIPv6Error("GitHub 候选配置与固定服务目录不兼容。")
    # schema 1 的既有六字段目录/备份继续可读和原样恢复；新增的服务
    # 能力表若存在则必须与固定目录完全一致，不能用编辑 metadata 的方式
    # 将 DNS-only 服务伪装成可用 NAT64 或扩张运行白名单。
    for key in ("fallback_dns64_servers", "provider_services", "danwin_service_mappings"):
        if key in value and _canonical(value[key]) != _canonical(current[key]):
            raise GitHubIPv6Error("GitHub 候选配置与固定服务目录不兼容。")
    return copy.deepcopy(value)


def validate_pool_value(saved, machine):
    """校验私有目录/缓存和有限恢复 payload，共用相同的域名及地址边界。"""
    keys = {"owner", "schema", "machine", "catalogue", "candidates", "failures", "last_success"}
    if (not isinstance(saved, dict) or set(saved) != keys or saved["owner"] != OWNER or
            type(saved["schema"]) is not int or saved["schema"] != POOL_SCHEMA or
            saved["machine"] != machine or not isinstance(saved["candidates"], list) or
            len(saved["candidates"]) > MAX_POOL_CANDIDATES or
            not isinstance(saved["failures"], dict) or len(saved["failures"]) > MAX_POOL_CANDIDATES + 1):
        raise GitHubIPv6Error("GitHub 候选配置与本机或固定服务目录不兼容。")
    validate_pool_catalogue(saved["catalogue"])
    now = int(time.time())
    for row in saved["candidates"]:
        if (not isinstance(row, dict) or set(row) != {"address", "provider", "expires_at"} or
                not approved_api_address(row.get("address", "")) or row["address"] == MAPPINGS[0][1] or
                row["provider"] not in DNS64_SERVERS or type(row["expires_at"]) is not int or
                not 0 <= row["expires_at"] <= now + MAX_CACHE_TTL):
            raise GitHubIPv6Error("GitHub 候选缓存包含未知地址、解析器或有效期。")
    if len({row["address"] for row in saved["candidates"]}) != len(saved["candidates"]):
        raise GitHubIPv6Error("GitHub 候选缓存的地址重复。")
    for address, row in saved["failures"].items():
        if (not approved_api_address(address) or not isinstance(row, dict) or
                set(row) != {"retry_at", "http_status", "curl_status", "ssl_verify_result"} or
                type(row["retry_at"]) is not int or not 0 <= row["retry_at"] <= now + 3600 or
                any(value is not None and (type(value) is not int or value < 0 or value > 99999)
                    for key, value in row.items() if key != "retry_at")):
            raise GitHubIPv6Error("GitHub 候选失败记录包含未知字段。")
    if saved["last_success"] is not None and not approved_api_address(saved["last_success"]):
        raise GitHubIPv6Error("GitHub 候选的上次成功地址无效。")
    return copy.deepcopy(saved)


def dns64_answer(output):
    """读取有 TTL 的有限 DNS 答案，缓存不超过实际 TTL 或五分钟。

    不用 +short 猜测过期时间；只沿 api.github.com 的有限 CNAME 链接受
    AAAA。非公网 IPv4、未知前缀和不属于本查询的记录不能进入候选池。
    """
    if not isinstance(output, str) or len(output) > 4096:
        return []
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if len(lines) > 12:
        return []
    known, records, cname_ttl = {"api.github.com"}, [], MAX_CACHE_TTL
    for line in lines:
        fields = line.split()
        if len(fields) != 5 or fields[2] != "IN" or not fields[1].isdigit():
            return []
        name, ttl, _, kind, value = fields
        ttl = min(int(ttl), MAX_CACHE_TTL)
        name = name.rstrip(".").lower()
        if name not in known or ttl <= 0:
            continue
        if kind == "CNAME":
            target = value.rstrip(".").lower()
            if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", target):
                return []
            known.add(target)
            cname_ttl = min(cname_ttl, ttl)
        elif kind == "AAAA":
            try:
                address = str(ipaddress.IPv6Address(value))
            except ValueError:
                return []
            if address == MAPPINGS[0][1] or not approved_api_address(address):
                return []
            records.append((address, min(ttl, cname_ttl)))
    return records


def gateway_group(value):
    """按转换网关而非 DNS64 地址区分额度；相同 /64 的旧/新前缀归一。

    这只是保守去重，不承诺不同组一定使用不同 GitHub 配额出口。
    同组的多个目标 IPv4 不会在一次菜单动作中反复试探已耗尽额度。
    """
    if value == MAPPINGS[0][1]:
        return "danwin-api"
    address = ipaddress.IPv6Address(value)
    for index, group in enumerate(("nat64-amsterdam", "nat64-london", "nat64-nuremberg")):
        if address in NAT64_PREFIXES[index] or address in STATIC_NAT64_PREFIXES[index]:
            return group
    if address in STATIC_NAT64_PREFIXES[3]:
        return "nat64-helsinki"
    return str(ipaddress.IPv6Network((int(address), 64), strict=False))


class GitHubIPv6Error(RuntimeError):
    """配置身份或连通性未确认；调用方应保留原配置，不猜测成功。"""

    def __init__(self, message, *, diagnostic=None):
        super().__init__(message)
        # 仅由下面的固定字段生成器填写；不附原始 body/header/签名 URL。
        self.diagnostic = diagnostic


def http_parts(output):
    """解析 curl --include 的有限响应头块，只返回最终响应的允许字段。

    重定向 Location、Set-Cookie、Authorization 及其他头不会进入返回
    状态。解析仅处理请求结果文本，绝不执行服务器给出的内容。
    """
    body = output
    final_status, selected = None, {}
    count, header_bytes = 0, 0
    while body.startswith("HTTP/"):
        match = re.search(r"\r?\n\r?\n", body)
        if match is None:
            raise GitHubIPv6Error("GitHub 验证的 HTTP 响应头不完整。")
        block, body = body[:match.start()], body[match.end():]
        count += 1
        header_bytes += len(block.encode("utf-8"))
        if count > 8 or header_bytes > 65536:
            raise GitHubIPv6Error("GitHub HTTP 响应头超出有限预算。")
        lines = block.splitlines()
        status = re.fullmatch(r"HTTP/(?:1\.[01]|2(?:\.\d)?|3(?:\.\d)?) ([1-5][0-9]{2})(?: [^\r\n]*)?",
                              lines[0])
        if status is None:
            raise GitHubIPv6Error("GitHub HTTP 状态行格式无效。")
        final_status = int(status[1])
        values = {}
        for line in lines[1:]:
            name, separator, value = line.partition(":")
            name = name.strip().lower()
            if separator and name in SAFE_HEADERS:
                values.setdefault(name, set()).add(value.strip())
        selected = {}
        for name, alternatives in values.items():
            if len(alternatives) != 1:
                continue
            value = next(iter(alternatives))
            if name in ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset", "retry-after"):
                valid = re.fullmatch(r"[0-9]{1,20}", value)
            else:
                valid = re.fullmatch(r"[A-Za-z0-9:._-]{1,120}", value)
            if valid:
                selected[name] = value
    return body, final_status, selected


def failure_diagnostic(stage, code, *, http=None, headers=None, ssl=None):
    """错误展示只包含有限阶段、状态及公开的 GitHub 限额/请求编号。"""
    if stage not in STAGES:
        raise GitHubIPv6Error("未知的 GitHub 验证阶段，未发起请求。")
    headers = {name: value for name, value in (headers or {}).items() if name in SAFE_HEADERS}
    diagnostic = {"stage": stage, "curl_status": code, "http_status": http,
                  "ssl_verify_result": ssl, "headers": headers}
    parts = ["阶段：" + STAGES[stage]]
    parts.append("HTTP " + str(http) if http is not None else "未获得完整 HTTP 响应")
    if code is not None:
        parts.append("curl 状态 " + str(code))
    if ssl not in (None, 0):
        parts.append("TLS 校验状态 " + str(ssl))
    if stage == "api":
        labels = (("x-ratelimit-remaining", "API 剩余额度"),
                  ("x-ratelimit-reset", "API 重置时间（Unix 秒）"),
                  ("retry-after", "建议等待秒数"),
                  ("x-github-request-id", "GitHub 请求 ID"))
        for name, label in labels:
            if name in headers:
                parts.append(label + "：" + headers[name])
        if http in (403, 429) and headers.get("x-ratelimit-remaining") == "0":
            parts.append("官方 API 额度已耗尽")
    if headers.get("cf-mitigated") == "challenge":
        parts.append("响应包含 Cloudflare challenge 标记")
    return GitHubIPv6Error("官方 GitHub IPv6 HTTPS 验证失败（" + "；".join(parts) +
                          "），原配置保持。", diagnostic=diagnostic)


def _canonical(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _hash(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _name(value):
    return value.lower().rstrip(".") if isinstance(value, str) else ""


def _rows(text):
    """仅识别 hosts 的地址和域名字段；不解析或执行模板中的其他内容。"""
    if not isinstance(text, str) or "\x00" in text:
        raise GitHubIPv6Error("hosts 来源必须为无 NUL 的 UTF-8 文本。")
    result = []
    for line in text.splitlines(keepends=True):
        body = line.split("#", 1)[0]
        tokens = list(re.finditer(r"\S+", body))
        selected = [token for token in tokens[1:] if _name(token.group()) in DOMAINS]
        if not selected:
            result.append((line, tokens, ()))
            continue
        try:
            address = str(ipaddress.ip_address(tokens[0].group()))
        except (IndexError, ValueError) as error:
            raise GitHubIPv6Error("GitHub 域名所在 hosts 行的 IP 格式错误，未覆盖。") from error
        result.append((line, tokens, tuple((token, address) for token in selected)))
    return result


def projection(text):
    """保存每行的有限地址/域名关系及顺序，不保存可回放的任意路径。"""
    entries = []
    for _, _, selected in _rows(text):
        if selected:
            entries.append({"address": selected[0][1],
                            "hosts": [_name(token.group()) for token, _ in selected]})
    return entries


def validate_entries(entries):
    if not isinstance(entries, list) or len(entries) > 128:
        raise GitHubIPv6Error("GitHub 映射备份结构或数量无效。")
    for row in entries:
        if not isinstance(row, dict) or set(row) != {"address", "hosts"}:
            raise GitHubIPv6Error("GitHub 映射只允许 address/hosts 字段。")
        try:
            address = str(ipaddress.ip_address(row["address"]))
        except (ValueError, TypeError) as error:
            raise GitHubIPv6Error("备份地址不是有效 IP。") from error
        if address != row["address"] or (not isinstance(row["hosts"], list) or
                not 1 <= len(row["hosts"]) <= 16 or
                any(name not in DOMAINS for name in row["hosts"])):
            raise GitHubIPv6Error("备份只允许三个明确 GitHub 主机名及规范 IP。")
    return copy.deepcopy(entries)


def enabled_entries():
    return [{"address": address, "hosts": [name]} for name, address in MAPPINGS]


def approved_api_address(value):
    if not isinstance(value, str):
        return False
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if address.version != 6 or str(address) != value:
        return False
    if str(address) == MAPPINGS[0][1]:
        return True
    return (any(address in prefix for prefix in NAT64_PREFIXES) and
            ipaddress.IPv4Address(int(address) & 0xffffffff).is_global)


def validate_active(entries):
    """安装态只允许 API 的受信备用前缀；另两个域名的入口保持固定。"""
    entries = validate_entries(entries)
    if (len(entries) != len(DOMAINS) or
            any(row["hosts"] != [name] for row, name in zip(entries, DOMAINS)) or
            not approved_api_address(entries[0]["address"]) or
            entries[1:] != enabled_entries()[1:]):
        raise GitHubIPv6Error("GitHub 安装态不在有限 API/固定下载入口范围内。")
    return entries


def patch_projection(text, entries):
    """从当前文件移走三个受管域名，再追加有限候选，其他别名原位保留。

    同一行若包含主机名或其他别名，只移除目标域名的 token；若一行仅
    包含目标域名则保留它的注释。取消和恢复不需要原文件仍保持相同
    格式，也不会把管理员后来添加的普通域名删除。
    """
    entries = validate_entries(entries)
    if projection(text) == entries:
        return text
    output = []
    for line, tokens, selected in _rows(text):
        if not selected:
            output.append(line)
            continue
        indices = {token.start() for token, _ in selected}
        other_hosts = [token for token in tokens[1:] if token.start() not in indices]
        if not other_hosts:
            comment_at = line.find("#")
            if comment_at >= 0:
                output.append(line[:len(line) - len(line.lstrip())] + line[comment_at:])
            continue
        # 删除每个目标 token 以及紧随它的空白；倒序编辑不移动前方索引。
        edits = []
        body_end = line.find("#")
        if body_end < 0:
            body_end = len(line.rstrip("\r\n"))
        for token, _ in selected:
            end = token.end()
            while end < body_end and line[end] in " \t":
                end += 1
            start = token.start()
            if end == token.end() and start > 0 and line[start - 1] in " \t":
                start -= 1
            edits.append((start, end))
        for start, end in sorted(edits, reverse=True):
            line = line[:start] + line[end:]
        output.append(line)
    base = "".join(output)
    if entries and base and not base.endswith(("\n", "\r")):
        base += "\n"
    base += "".join(row["address"] + " " + " ".join(row["hosts"]) + "\n" for row in entries)
    if projection(base) != entries:
        raise GitHubIPv6Error("有限 hosts 候选的域名关系未读回一致。")
    return base


def read_source(path, *, optional=False, private=False):
    """不跟随链接，有限读取；身份含 inode、原始字节 SHA 和权限，供 CAS。"""
    path = Path(path)
    for parent in path.parents:
        if parent.is_symlink():
            raise GitHubIPv6Error("GitHub 配置来源的父目录包含符号链接。")
    try:
        before = path.lstat()
    except FileNotFoundError:
        if optional:
            return None, {"absent": True}
        raise GitHubIPv6Error("GitHub 配置来源不存在：" + str(path))
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != 0 or
            before.st_size > MAX_FILE or (os.name != "nt" and
            (stat.S_IMODE(before.st_mode) & 0o022 or
             (private and stat.S_IMODE(before.st_mode) != 0o600)))):
        raise GitHubIPv6Error("GitHub 配置来源须为 root 管理的受限普通文件。")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise GitHubIPv6Error("GitHub 来源在打开期间改变。")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            raw = stream.read(MAX_FILE + 1)
        after = path.lstat()
        identity = lambda value: (value.st_dev, value.st_ino, value.st_size,
                                  value.st_mtime_ns, value.st_ctime_ns,
                                  value.st_uid, value.st_gid, stat.S_IMODE(value.st_mode))
        if len(raw) > MAX_FILE or identity(before) != identity(after):
            raise GitHubIPv6Error("GitHub 来源在读取期间改变。")
    finally:
        os.close(descriptor)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise GitHubIPv6Error("GitHub 配置来源不是 UTF-8。") from error
    return text, {"device": before.st_dev, "inode": before.st_ino,
                  "bytes": len(raw), "mtime_ns": before.st_mtime_ns,
                  "ctime_ns": before.st_ctime_ns, "uid": before.st_uid,
                  "gid": before.st_gid, "mode": stat.S_IMODE(before.st_mode),
                  "sha256": hashlib.sha256(raw).hexdigest()}


def _cloud_option(text):
    """Cloud-init 的根级标量按配置文件顺序合并；复杂表达式明确拒绝。"""
    if re.search(r"^<<:", text, re.M):
        raise GitHubIPv6Error("Cloud-init 根级 YAML 合并会隐藏 hosts 来源，未猜测。")
    pattern = r"""^(?:manage_etc_hosts|'manage_etc_hosts'|"manage_etc_hosts")[ \t]*:[ \t]*([^#\r\n]*)(?:#.*)?$"""
    matches = re.findall(pattern, text, re.M)
    if len(matches) > 1:
        raise GitHubIPv6Error("Cloud-init 的 manage_etc_hosts 根键重复。")
    if not matches:
        # YAML 流式根、嵌套或其他不支持表达不能被当作“没有来源”。
        uncommented = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        if re.search(r"""(?:manage_etc_hosts|'manage_etc_hosts'|"manage_etc_hosts")[ \t]*:""", uncommented):
            raise GitHubIPv6Error("Cloud-init hosts 键不在明确的根级标量格式，未猜测。")
        return None
    value = matches[0].strip().lower()
    if value in ("'localhost'", '"localhost"'):
        return "localhost"
    if value in ("false", "no", "off", "0"):
        return False
    if value in ("true", "yes", "on", "1"):
        return True
    if value == "localhost":
        return "localhost"
    raise GitHubIPv6Error("Cloud-init hosts 来源不是受支持的明确标量，未猜测。")


def validate_receipt_state(value, roles, *, legacy=False):
    keys = {"enabled", "before"} if legacy else {"enabled", "before", "active"}
    if not isinstance(value, dict) or set(value) != keys or type(value["enabled"]) is not bool:
        raise GitHubIPv6Error("GitHub 取消状态结构不兼容。")
    if value["enabled"]:
        if not isinstance(value["before"], dict) or set(value["before"]) != set(roles):
            raise GitHubIPv6Error("GitHub 取消状态的来源集合不一致。")
        before = {role: validate_entries(entries) for role, entries in value["before"].items()}
        # 旧版没有显式安装态，仅能推导当时固定的 Danwin 组，不能把
        # 当前未知的 hosts 投影误认成旧版已受管的安装结果。
        active = enabled_entries() if legacy else validate_active(value["active"])
    elif value["before"] is None:
        before = None
        active = None
        if not legacy and value["active"] is not None:
            raise GitHubIPv6Error("关闭状态不得带入安装态地址。")
    else:
        raise GitHubIPv6Error("关闭状态不得带入旧取消目标。")
    return {"enabled": value["enabled"], "before": before, "active": active}


def canonical_enabled(payload):
    return payload["state"]["enabled"] and all(
        rows == payload["state"]["active"] for rows in payload["mappings"].values())


@dataclass
class Plan:
    before: dict
    candidate: dict
    sources: dict
    identity: dict
    receipt_before: dict | None

    def fingerprint(self):
        return _hash({"before": self.before, "candidate": self.candidate,
                      "identity": self.identity, "receipt_before": self.receipt_before})


@dataclass(frozen=True)
class PoolPlan:
    before: dict
    candidate: dict
    identity: dict
    original_text: str | None


class GitHubIPv6Manager:
    def __init__(self, deployment, host, *, backup_store=None):
        self.deployment, self.host = deployment, host
        self.paths, self.run = deployment.paths, deployment.run
        self.store = backup_store
        self.receipt = self.paths.at("/var/lib/reality-site/github-ipv6.json")
        self.pool_path = self.paths.at("/var/lib/reality-site/github-ipv6-candidates.json")
        self.lock_path = self.paths.at("/run/lock/reality-site-github-ipv6.lock")
        self.dependencies_changed = False
        self.pool_work = None
        self.pool_identity = None
        self.pool_snapshot = None

    def say(self, value):
        self.host.say(value)

    def candidate_pool(self):
        """缓存仅影响确认前择址，不参与 apply/verify/restore 的固定目标。

        官方旧目录子集只在内存补齐。明确开启后才能写完整目录；损坏、
        未知服务或其他 VPS 的配置仍停止，不能借迁移扩大查询范围。
        """
        if self.pool_work is not None:
            return self.pool_work
        before, identity, text = self.capture_pool()
        machine = before["machine"]
        self.pool_snapshot = (before, identity, text)
        self.pool_identity = identity["pool"]
        pool = {"owner": OWNER, "schema": POOL_SCHEMA, "machine": machine,
                "catalogue": candidate_catalogue(), "candidates": [], "failures": {},
                "last_success": None}
        if before["pool"] is not None:
            pool = copy.deepcopy(before["pool"])
            pool["catalogue"] = candidate_catalogue()
        self.pool_work = pool
        return pool

    def capture_pool(self):
        """固定候选路径与 machine-id 的只读快照，不创建文件或目录。"""
        machine_text, machine_identity = read_source(self.paths.at("/etc/machine-id"))
        machine_value = machine_text.strip()
        if not re.fullmatch(r"[0-9a-f]{32}", machine_value) or machine_value == "0" * 32:
            raise GitHubIPv6Error("本机 machine-id 缺失或无效，无法绑定候选配置。")
        machine = hashlib.sha256(machine_value.encode("ascii")).hexdigest()
        text, pool_identity = read_source(self.pool_path, optional=True, private=True)
        pool = None
        if text is not None:
            try:
                pool = validate_pool_value(json.loads(text), machine)
            except ValueError as error:
                raise GitHubIPv6Error("GitHub 候选配置不是有效 JSON，未使用未知缓存。") from error
        payload = {"owner": OWNER, "schema": POOL_SCHEMA, "kind": POOL_BACKUP_KIND,
                   "machine": machine, "pool": pool}
        return payload, {"machine": machine_identity, "pool": pool_identity}, text

    def needs_pool_catalogue(self):
        self.candidate_pool()
        saved = self.pool_snapshot[0]["pool"]
        return saved is None or saved["catalogue"] != candidate_catalogue()

    def prepare_pool_update(self, active):
        """hosts 有效时，目录缺失/旧也属于实际配置变更，单独确认及备份。"""
        active = validate_active(active)
        pool = copy.deepcopy(self.candidate_pool())
        pool["last_success"] = active[0]["address"]
        before, identity, text = self.pool_snapshot
        candidate = copy.deepcopy(before)
        candidate["pool"] = validate_pool_value(pool, before["machine"])
        return PoolPlan(copy.deepcopy(before), candidate, copy.deepcopy(identity), text)

    def validate_pool_payload(self, payload):
        if (not isinstance(payload, dict) or set(payload) != {"owner", "schema", "kind", "machine", "pool"} or
                payload["owner"] != OWNER or type(payload["schema"]) is not int or
                payload["schema"] != POOL_SCHEMA or payload["kind"] != POOL_BACKUP_KIND or
                not isinstance(payload["machine"], str) or not re.fullmatch(r"[0-9a-f]{64}", payload["machine"])):
            raise GitHubIPv6Error("GitHub 候选目录备份不在固定配置范围内。")
        result = copy.deepcopy(payload)
        if result["pool"] is not None:
            result["pool"] = validate_pool_value(result["pool"], result["machine"])
        return result

    def prepare_pool_restore(self, payload):
        before, identity, text = self.capture_pool()
        candidate = self.validate_pool_payload(payload)
        if candidate["machine"] != before["machine"]:
            raise GitHubIPv6Error("GitHub 候选目录备份属于不同的 VPS。")
        return PoolPlan(before, candidate, identity, text)

    def assert_pool_current(self, plan=None):
        """目录事务核对计划；无变化分支也核对本轮初始目录及机器身份。"""
        if plan is None:
            self.candidate_pool()
            expected, expected_identity, _ = self.pool_snapshot
        else:
            expected, expected_identity = plan.before, plan.identity
        before, identity, _ = self.capture_pool()
        if before != expected or identity != expected_identity:
            raise GitHubIPv6Error("确认期间候选配置或 machine-id 已改变，未覆盖。")

    def remember_failure(self, address, error):
        pool, now = self.candidate_pool(), int(time.time())
        diagnostic = getattr(error, "diagnostic", None) or {}
        http = diagnostic.get("http_status")
        # 明确额度重置时间才使用它；不盲信任极远时间或服务器任意文本。
        retry = now + (60 if http in (403, 429) else 30)
        reset = diagnostic.get("headers", {}).get("x-ratelimit-reset")
        if http in (403, 429) and isinstance(reset, str) and reset.isdigit():
            retry = max(retry, min(int(reset), now + 3600))
        pool["failures"][address] = {"retry_at": retry, "http_status": http,
            "curl_status": diagnostic.get("curl_status"), "ssl_verify_result": diagnostic.get("ssl_verify_result")}
        # 只保留仍在冷却期的有限公开状态，不落盘原始响应、签名 URL 或头。
        pool["failures"] = {key: value for key, value in pool["failures"].items() if value["retry_at"] > now}
        while len(pool["failures"]) > MAX_POOL_CANDIDATES + 1:
            del pool["failures"][next(iter(pool["failures"]))]

    def cooling_down(self, address):
        now, pool = int(time.time()), self.candidate_pool()
        group = gateway_group(address)
        return any(value["retry_at"] > now and gateway_group(key) == group
                   for key, value in pool["failures"].items())

    def remember_candidates(self, provider, records):
        pool, now = self.candidate_pool(), int(time.time())
        pool["candidates"] = [row for row in pool["candidates"] if row["expires_at"] > now]
        added = []
        # DNS64 的实时 AAAA 先保留；随后用已验证的内嵌公网 IPv4 生成官网
        # 全部四个静态 NAT64 前缀候选。生成不是连通验证，不立即写 hosts。
        expanded = list(records)
        for address, ttl in records:
            ipv4 = int(ipaddress.IPv6Address(address)) & 0xffffffff
            for prefix in STATIC_NAT64_PREFIXES:
                expanded.append((str(ipaddress.IPv6Address(int(prefix.network_address) | ipv4)), ttl))
        for address, ttl in expanded:
            if len(pool["candidates"]) >= MAX_POOL_CANDIDATES:
                break
            if not any(row["address"] == address for row in pool["candidates"]):
                pool["candidates"].append({"address": address, "provider": provider,
                                           "expires_at": now + min(ttl, MAX_CACHE_TTL)})
                added.append(address)
        return added

    def save_candidate_pool(self):
        """仅成功且确认过的启用操作写一次缓存；取消/失败/无变化不写。

        缓存原子替换前后 CAS；失败不把已验证的 hosts 操作改称失败，
        而是保留原缓存并报告缓存未保存。它不改变现有备份轮转数量。
        """
        if self.pool_work is None:
            return
        _, self.pool_identity = self.write_pool_value(self.pool_work, expected=self.pool_identity)

    def write_pool_value(self, value, *, expected, raw_text=None):
        """候选文件固定为 root/0600，原子提交前后 CAS；恢复不接受任意路径。

        None 只表示恢复到原先没有候选文件的状态。失败回撤可使用本轮
        已校验的原始 JSON 字节，保留管理员原来的排版，不执行其内容。
        """
        current_text, current_identity = read_source(self.pool_path, optional=True, private=True)
        if current_identity != expected:
            raise GitHubIPv6Error("候选缓存被其他操作修改，未覆盖。")
        if value is None:
            if raw_text is not None:
                raise GitHubIPv6Error("不存在的候选配置不能携带文件内容。")
            if current_text is not None:
                self.pool_path.unlink()
            result = read_source(self.pool_path, optional=True, private=True)
            if result[0] is not None:
                raise GitHubIPv6Error("候选配置删除后出现外部版本，未继续删除。")
            return result
        machine = hashlib.sha256(read_source(self.paths.at("/etc/machine-id"))[0].strip().encode("ascii")).hexdigest()
        value = validate_pool_value(value, machine)
        text = _canonical(value).decode("utf-8") if raw_text is None else raw_text
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_FILE or json.loads(text) != value:
            raise GitHubIPv6Error("候选配置提交内容与有限目标不一致。")
        if current_text == text:
            return current_text, current_identity
        self.pool_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".reality-github-pool-", dir=self.pool_path.parent)
        temporary = Path(temporary)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, 0o600)
            else:
                temporary.chmod(0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(text.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            if read_source(self.pool_path, optional=True, private=True)[1] != expected:
                raise GitHubIPv6Error("候选缓存在提交期间改变，未覆盖。")
            os.replace(temporary, self.pool_path)
        finally:
            temporary.unlink(missing_ok=True)
        actual_text, actual_identity = read_source(self.pool_path, private=True)
        if actual_text != text:
            raise GitHubIPv6Error("候选缓存写入后未读回一致。")
        return actual_text, actual_identity

    def verify_pool(self, plan, *, expected=None):
        current, identity, _ = self.capture_pool()
        if (current != plan.candidate or identity["machine"] != plan.identity["machine"] or
                (expected is not None and identity["pool"] != expected)):
            raise GitHubIPv6Error("GitHub 候选目录未从实际配置读回一致。")
        return True

    def apply_pool(self, plan, *, approved=False, operation="enable-catalogue", hosts_plan=None):
        """目录独立事务：确认、复核、相关备份、写入与读回，不重写 hosts。

        取消和预检失败没有永久写入。提交后的故障只回撤仍属于本轮的
        候选文件；管理员并发编辑会保留，并用受保护历史记录未决状态。
        """
        if approved is not True:
            return {"status": "cancelled", "unchanged": True}
        self.assert_pool_current(plan)
        if plan.before == plan.candidate:
            return {"status": "unchanged", "unchanged": True}
        if hosts_plan is not None:
            self.assert_current(hosts_plan)
            self.health(direct=False, active=hosts_plan.candidate["state"]["active"])
            self.assert_current(hosts_plan)
        self.assert_pool_current(plan)
        history = self.store.create(FEATURE, plan.before,
            summary=("GitHub IPv6 候选目录；hosts、模板及取消回执保持。",),
            operation=operation) if self.store is not None else None
        context = self.store.native_operation(history) if history else nullcontext()
        written = None
        with context as scope:
            try:
                self.assert_pool_current(plan)
                if hosts_plan is not None:
                    self.assert_current(hosts_plan)
                written = self.write_pool_value(plan.candidate["pool"], expected=plan.identity["pool"])
                self.verify_pool(plan, expected=written[1])
                if hosts_plan is not None:
                    self.assert_current(hosts_plan)
            except BaseException as error:
                try:
                    current = read_source(self.pool_path, optional=True, private=True)
                    if written is None:
                        if current[1] != plan.identity["pool"]:
                            raise GitHubIPv6Error("候选提交状态不明或出现管理员的新文件。")
                    else:
                        if current != written:
                            raise GitHubIPv6Error("候选文件已被管理员修改，未覆盖。")
                        self.write_pool_value(plan.before["pool"], expected=written[1], raw_text=plan.original_text)
                        if self.capture_pool()[0] != plan.before:
                            raise GitHubIPv6Error("候选配置局部回撤未确认。")
                except BaseException as rollback_error:
                    if history:
                        self.store.finish(scope.record, status="recovery_pending",
                            result={"verified": False, "error_type": type(error).__name__})
                    raise GitHubIPv6Error("GitHub 候选目录回撤未确认；保留备份及外部编辑。") from rollback_error
                if history:
                    self.store.finish(scope.record, status="failed", result={"rolled_back": written is not None})
                raise
            if history:
                self.store.finish(scope.record, status="complete", result={"candidate_config_verified": True})
        self.pool_identity = written[1]
        self.pool_work, self.pool_snapshot = None, None
        return {"status": "active" if operation == "enable-catalogue" else "restored", "verified": True,
                "changes": {"candidate_config_verified": True, "hosts_changed": False}}

    @contextmanager
    def lock(self):
        if self.host.fcntl is None:
            raise GitHubIPv6Error("正式 GitHub 配置需要 Linux flock。")
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        for parent in self.lock_path.parents:
            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                raise GitHubIPv6Error("GitHub 锁路径经过链接或非目录。")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.lock_path, flags, 0o600)
        try:
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                    info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600):
                raise GitHubIPv6Error("GitHub 锁须为 root 的 0600 普通单链接文件。")
            self.host.fcntl.flock(descriptor, self.host.fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def bindings(self):
        """Cloud-init 重生成 hosts 时同时修改模板，避免只改生成结果。

        默认 Debian 模板属于明确白名单。若用户改用了复杂 Cloud-init
        模板选择或不支持的发行版，不把任意配置路径当作写入目标。
        """
        hosts = self.paths.at("/etc/hosts")
        text, identity = read_source(hosts)
        sources = {"hosts": (hosts, text, identity)}
        evidence = {}
        machine, machine_info = read_source(self.paths.at("/etc/machine-id"))
        machine_value = machine.strip()
        if not re.fullmatch(r"[0-9a-f]{32}", machine_value) or machine_value == "0" * 32:
            raise GitHubIPv6Error("本机 machine-id 缺失或无效，无法绑定有限备份。")
        evidence["machine"] = hashlib.sha256(machine_value.encode("ascii")).hexdigest()
        evidence["machine_source"] = machine_info
        cloud = self.paths.at("/etc/cloud")
        paths = [cloud / "cloud.cfg"]
        folder = cloud / "cloud.cfg.d"
        if folder.is_symlink():
            raise GitHubIPv6Error("Cloud-init 配置目录经过符号链接。")
        if folder.exists():
            paths += sorted(folder.glob("*.cfg"))
        value = False
        known_cloud_source = False
        distros = []
        custom_template = False
        for path in paths:
            content, info = read_source(path, optional=True)
            evidence[str(path)] = info
            if content is not None:
                known_cloud_source = True
                result = _cloud_option(content)
                if result is not None:
                    value = result
                if re.search(r"^\s*hosts_template:\s*\S", content, re.M):
                    custom_template = True
                distros += re.findall(r"^\s+distro:[ \t]*([^#\r\n]+)", content, re.M)
        # 保存来源集合，后续 CAS 还会比较新增或删除的 Cloud-init 配置。
        evidence["cloud_paths"] = [str(path) for path in paths]
        evidence["manage_etc_hosts"] = value
        if value is True and custom_template:
            raise GitHubIPv6Error("检测到自定义 hosts_template，未向默认模板写入。")
        if value is True and any(part.strip().strip("'\"") != "debian" for part in distros):
            raise GitHubIPv6Error("Cloud-init distro 与 Debian 模板不一致，未猜测。")
        nss = self.paths.at("/etc/nsswitch.conf")
        nss_text, nss_info = read_source(nss)
        lines = re.findall(r"^\s*hosts:\s*([^#\r\n]+)", nss_text, re.M)
        if len(lines) != 1:
            raise GitHubIPv6Error("NSS hosts 查询顺序不明确，未修改。")
        first = lines[0].split()[0] if lines[0].split() else ""
        if first != "files":
            raise GitHubIPv6Error("NSS hosts 首个来源不是 files，有限 hosts 映射无法保证生效。")
        evidence["nss"] = nss_info
        if value is True:
            release, release_info = read_source(self.paths.at("/etc/os-release"))
            if not re.search(r'^ID=(?:"debian"|debian)\s*$', release, re.M):
                raise GitHubIPv6Error("当前 Cloud-init hosts 模板只支持明确的 Debian 来源。")
            evidence["os_release"] = release_info
            template = cloud / "templates" / "hosts.debian.tmpl"
            template_text, template_info = read_source(template)
            sources["cloud-template"] = (template, template_text, template_info)
        elif "cloud-init" in text.lower() and value is False and not known_cloud_source:
            raise GitHubIPv6Error("hosts 标明由 Cloud-init 生成，但缺少实际来源配置。")
        return sources, evidence

    def current_receipt(self, roles):
        text, identity = read_source(self.receipt, optional=True, private=True)
        if text is None:
            return None, identity
        try:
            value = json.loads(text)
        except ValueError as error:
            raise GitHubIPv6Error("GitHub 私有回执不是 JSON。") from error
        if (not isinstance(value, dict) or value.get("owner") != OWNER or
                type(value.get("schema")) is not int or
                value.get("schema") not in (SCHEMA, LEGACY_SCHEMA) or
                value.get("status") not in PRIVATE_STATUSES or set(value) !=
                {"owner", "schema", "status", "state", "created_at", "machine"}):
            raise GitHubIPv6Error("GitHub 回执归属、结构或状态异常，未覆盖。")
        machine = read_source(self.paths.at("/etc/machine-id"))[0].strip()
        if value["machine"] != hashlib.sha256(machine.encode("ascii")).hexdigest():
            raise GitHubIPv6Error("GitHub 回执属于不同的 machine-id，未应用旧取消目标。")
        value["state"] = validate_receipt_state(value["state"], roles, legacy=value["schema"] == LEGACY_SCHEMA)
        value["schema"] = SCHEMA
        if value["status"] == "pending":
            raise GitHubIPv6Error("GitHub 上次操作仍未决；需先手动核对私有回执和来源，暂不自动重发或恢复。")
        return value, identity

    def capture(self):
        sources, evidence = self.bindings()
        roles = tuple(sources)
        receipt, receipt_identity = self.current_receipt(roles)
        state = receipt["state"] if receipt else {"enabled": False, "before": None, "active": None}
        payload = {"owner": OWNER, "schema": SCHEMA, "kind": "github-hosts",
                   "machine": evidence["machine"], "roles": list(roles),
                   "mappings": {role: projection(value[1]) for role, value in sources.items()},
                   "state": copy.deepcopy(state)}
        identity = {"sources": {role: value[2] for role, value in sources.items()},
                    "binding": evidence, "receipt": receipt_identity}
        return payload, sources, identity, receipt

    def validate_payload(self, payload):
        if (not isinstance(payload, dict) or set(payload) !=
                {"owner", "schema", "kind", "machine", "roles", "mappings", "state"} or
                payload["owner"] != OWNER or type(payload["schema"]) is not int or
                payload["schema"] not in (SCHEMA, LEGACY_SCHEMA) or
                payload["kind"] != "github-hosts" or
                payload["roles"] not in (["hosts"], ["hosts", "cloud-template"]) or
                not isinstance(payload.get("machine"), str) or
                not re.fullmatch(r"[0-9a-f]{64}", payload["machine"]) or
                not isinstance(payload["mappings"], dict) or
                set(payload["mappings"]) != set(payload["roles"])):
            raise GitHubIPv6Error("GitHub 有限备份的来源或字段不兼容。")
        result = copy.deepcopy(payload)
        result["mappings"] = {role: validate_entries(rows) for role, rows in payload["mappings"].items()}
        result["state"] = validate_receipt_state(payload["state"], payload["roles"],
                                                 legacy=payload["schema"] == LEGACY_SCHEMA)
        result["schema"] = SCHEMA
        # 管理员可能改过已开启实例的映射。历史须能恢复这个真实局部
        # 状态；它仍不能扩大域名白名单，也不会被称为连通性已经验证。
        return result

    def prepare(self, *, enable=None, restore=None):
        before, sources, identity, receipt = self.capture()
        if restore is not None:
            candidate = self.validate_payload(restore)
            if candidate["machine"] != before["machine"]:
                raise GitHubIPv6Error("GitHub 备份的 machine-id 与当前 VPS 不同，未回放。")
            if candidate["roles"] != before["roles"]:
                raise GitHubIPv6Error("hosts 实际来源集合已改变，未恢复到另一配置后端。")
        elif enable is True:
            candidate = copy.deepcopy(before)
            current_is_owned = canonical_enabled(before)
            active = copy.deepcopy(before["state"]["active"]) if current_is_owned else enabled_entries()
            candidate["mappings"] = {role: copy.deepcopy(active) for role in before["roles"]}
            candidate["state"] = (copy.deepcopy(before["state"]) if current_is_owned else
                {"enabled": True, "before": copy.deepcopy(before["mappings"]), "active": active})
        elif enable is False:
            candidate = copy.deepcopy(before)
            if before["state"]["enabled"]:
                if not canonical_enabled(before):
                    raise GitHubIPv6Error("受管 GitHub 映射已被修改，取消不会覆盖管理员的新映射。")
                candidate["mappings"] = copy.deepcopy(before["state"]["before"])
                candidate["state"] = {"enabled": False, "before": None, "active": None}
        else:
            raise GitHubIPv6Error("需要明确开启、取消或受控恢复。")
        self.validate_payload(candidate)
        return Plan(before, candidate, sources, identity, receipt)

    def with_active(self, plan, active):
        """确认前把已验证地址变成显式候选；before/CAS 身份不随测速结果变。"""
        active = validate_active(active)
        candidate = copy.deepcopy(plan.candidate)
        if not candidate["state"]["enabled"]:
            raise GitHubIPv6Error("关闭候选不能设置 GitHub 安装态。")
        candidate["state"]["active"] = active
        candidate["mappings"] = {role: copy.deepcopy(active) for role in candidate["roles"]}
        return Plan(plan.before, candidate, plan.sources, plan.identity, plan.receipt_before)

    def assert_current(self, plan):
        current = self.capture()
        if (current[0] != plan.before or current[2] != plan.identity or current[3] != plan.receipt_before):
            raise GitHubIPv6Error("确认期间 hosts 实际来源或回执已经改变，未覆盖新配置。")

    def curl(self, url, *, direct=True, redirects=0, stage=None, active=None):
        """只请求代码内固定官方 URL；代理、curlrc 和 HTTPS 降级均禁用。"""
        stage = stage or ("api" if url == API else "raw" if url == RAW else "checksum")
        if stage not in STAGES:
            raise GitHubIPv6Error("未知 GitHub 验证阶段，未发起请求。")
        active = validate_active(active if active is not None else enabled_entries())
        targets = {row["hosts"][0]: row["address"] for row in active}
        args = ["curl", "-q", "-6", "--noproxy", "*", "--proxy", "", "--fail", "--include",
                "--silent", "--show-error", "--connect-timeout", "5", "--max-time", "25",
                "--max-filesize", str(MAX_FILE), "--proto", "=https", "--proto-redir", "=https",
                "--max-redirs", str(redirects), "--cacert",
                str(self.paths.at("/etc/ssl/certs/ca-certificates.crt"))]
        if redirects:
            args.append("--location")
        if direct:
            for name, address in targets.items():
                args += ["--resolve", name + ":443:[" + address + "]"]
        args += ["--write-out", "\n" + MARKER +
                 "%{http_code}\t%{url_effective}\t%{remote_ip}\t%{num_redirects}\t%{ssl_verify_result}", url]
        try:
            result = self.run(args, check=False, quiet=True, timeout=30)
        except subprocess.TimeoutExpired as error:
            raise failure_diagnostic(stage, None) from error
        # curl --fail 的状态 22 仍会生成 --write-out。先读取受控 HTTP
        # 证据，才能区分 API 403、下载 404 和没有 HTTP 回执的连接失败。
        output = result.stdout
        if not isinstance(output, str) or len(output.encode("utf-8")) > MAX_FILE + 65536:
            raise GitHubIPv6Error("GitHub 验证输出缺失或超出有限预算。")
        body, separator, trailer = output.rpartition("\n" + MARKER)
        fields = trailer.split("\t")
        if not separator or len(fields) != 5:
            if result.returncode != 0:
                raise failure_diagnostic(stage, result.returncode)
            raise GitHubIPv6Error("GitHub TLS 验证没有完整的 HTTP 回执。")
        code, effective, remote, count, ssl = fields
        body, header_status, headers = http_parts(body)
        http_status = int(code) if re.fullmatch(r"[1-5][0-9]{2}", code) else None
        ssl_status = int(ssl) if re.fullmatch(r"[0-9]{1,5}", ssl) else None
        if result.returncode != 0 or code != "200" or ssl != "0":
            raise failure_diagnostic(stage, result.returncode, http=http_status,
                                     headers=headers, ssl=ssl_status)
        try:
            remote_ip = ipaddress.ip_address(remote)
            redirect_count = int(count)
        except ValueError as error:
            raise GitHubIPv6Error("GitHub TLS 回执中的 IPv6 或重定向计数无效。") from error
        effective_url = urlsplit(effective)
        if (header_status != 200 or remote_ip.version != 6 or effective_url.scheme != "https" or
                effective_url.username or effective_url.password or
                effective_url.port not in (None, 443) or
                effective_url.hostname not in (*DOMAINS, "raw.githubusercontent.com") or
                redirect_count < 0 or redirect_count > redirects):
            raise GitHubIPv6Error("GitHub HTTPS 未到达允许的官方主机或未返回 HTTP 200。")
        if effective_url.hostname in targets and str(remote_ip) != targets[effective_url.hostname]:
            raise GitHubIPv6Error("GitHub 验证的响应地址与计划安装地址不一致；未报告映射生效。")
        return body, {"http": 200, "host": effective_url.hostname, "ipv6": str(remote_ip),
                      "redirects": redirect_count}

    @staticmethod
    def release_metadata(metadata):
        try:
            release = json.loads(metadata)
        except ValueError as error:
            raise GitHubIPv6Error("官方 S-UI API 未返回发布 JSON，不能把限流提示当版本。") from error
        tag = release.get("tag_name") if isinstance(release, dict) else None
        if not isinstance(tag, str) or not re.fullmatch(r"v?[0-9][A-Za-z0-9._-]{0,79}", tag):
            raise GitHubIPv6Error("S-UI 发布 tag 无效。")
        expected = "https://github.com/alireza0/s-ui/releases/download/" + tag + "/SHA256SUMS"
        assets = release.get("assets")
        if (not isinstance(assets, list) or len(assets) > 128 or
                not any(isinstance(row, dict) and row.get("name") == "SHA256SUMS" and
                        row.get("browser_download_url") == expected for row in assets)):
            raise GitHubIPv6Error("官方发布未包含明确的 SHA256SUMS，未请求未知下载地址。")
        return tag, expected

    @staticmethod
    def fallback_allowed(error):
        diagnostic = getattr(error, "diagnostic", None)
        if not isinstance(diagnostic, dict) or diagnostic.get("stage") != "api":
            return False
        http, code = diagnostic.get("http_status"), diagnostic.get("curl_status")
        ssl = diagnostic.get("ssl_verify_result")
        # 连接未获得回执时 TLS 结果可能未知，但明确的非零校验结果
        # 不得触发择址；尤其不能把证书错误包装成可重试的连接故障。
        if ssl not in (None, 0):
            return False
        if http in (403, 429):
            return ssl == 0
        # 证书校验失败（60）不能变成忽略校验或换端点的理由。
        return http is None and code in (None, 6, 7, 28, 35, 52, 55, 56)

    def dns64_candidates(self):
        """仅向固定服务实时查询 API AAAA，不修改系统 DNS/hosts。

        缺少 dig 时单独 y/N 确认安装原生依赖；拒绝安装不会改任何
        GitHub 来源。安装后 setup 会重新捕获来源和 CAS，再确认映射。
        """
        installed, seen = False, set()
        pool, now = self.candidate_pool(), int(time.time())
        cached = [row for row in pool["candidates"] if row["expires_at"] > now]
        cached.sort(key=lambda row: row["address"] != pool["last_success"])
        # 有效缓存先尝试；成功后生成器即停止，不遍历或验证其他解析器。
        for row in cached:
            seen.add(row["address"])
            yield row["provider"], [row["address"]]
        # 已缓存全部四类网关，且本轮全部仍在冷却时，不再向五个 DNS64
        # 重问同一批出口；下次冷却/TTL 到期再按需查询。
        if cached and {gateway_group(row["address"]) for row in cached} >= {
                "nat64-amsterdam", "nat64-london", "nat64-nuremberg", "nat64-helsinki"}:
            return
        for provider in DNS64_SERVERS:
            command = ["dig", "-6", "@" + provider, "api.github.com", "AAAA",
                       "+time=2", "+tries=1", "+noall", "+answer"]
            self.say("正在查询固定 DNS64 服务：" + provider + "（仅 api.github.com AAAA）。")
            result = None
            # 缺失依赖最多安装一次。安装后的查询仍经过相同的异常边界，
            # 因而本 provider 超时不会绕过下一 provider 的受控验证。
            for _ in range(2):
                try:
                    result = self.run(command, check=False, quiet=True, timeout=8)
                except FileNotFoundError as error:
                    if installed or not hasattr(self.deployment, "packages"):
                        raise GitHubIPv6Error("DNS64 查询需要 Debian 原生 dnsutils（dig）；未修改 GitHub 配置。") from error
                    self.say("本项需要 dig 查询固定 DNS64 服务；当前缺少 Debian 原生 dnsutils。")
                    if not self.host.confirm_yes_no("确认安装必要依赖 dnsutils"):
                        raise GitHubIPv6Error("已取消依赖安装；未修改 GitHub 来源、回执或操作备份。") from error
                    self.deployment.packages(["dnsutils"])
                    installed = self.dependencies_changed = True
                    continue
                except subprocess.TimeoutExpired:
                    break
                break
            if result is None:
                continue
            if result.returncode != 0:
                continue
            records = dns64_answer(result.stdout)
            candidates = [address for address in self.remember_candidates(provider, records)
                          if address not in seen]
            if candidates:
                seen.update(candidates)
                yield provider, candidates

    def health(self, *, direct=True, active=None, allow_fallback=False):
        active = validate_active(active if active is not None else enabled_entries())
        if allow_fallback and not direct:
            raise GitHubIPv6Error("实际来源验证不得重新选择备用 API 地址。")
        selected_provider, primary_error = None, None
        try:
            metadata, api = self.curl(API, direct=direct, stage="api", active=active)
            tag, expected = self.release_metadata(metadata)
        except GitHubIPv6Error as error:
            if not allow_fallback or not self.fallback_allowed(error):
                raise
            primary_error = error
            self.remember_failure(active[0]["address"], error)
            self.say("GitHub API 当前入口不可用，先复用有效候选缓存，再按需查询 DNS64。")
            attempts, last_error = 0, error
            selected = None
            for provider, candidates in self.dns64_candidates():
                for address in candidates:
                    if address == active[0]["address"]:
                        # 当前安装态已在本次主请求中失败，不重复查询同一
                        # 出口，也不让它消耗有限的备用次数。
                        continue
                    if self.cooling_down(address):
                        continue
                    if attempts >= MAX_FALLBACK_ATTEMPTS:
                        break
                    attempts += 1
                    self.say("正在验证 API 备用地址 " + str(attempts) + "/" +
                             str(MAX_FALLBACK_ATTEMPTS) + "：" + address + "。")
                    candidate = copy.deepcopy(active)
                    candidate[0]["address"] = address
                    try:
                        metadata, api = self.curl(API, direct=True, stage="api", active=candidate)
                        tag, expected = self.release_metadata(metadata)
                    except GitHubIPv6Error as candidate_error:
                        last_error = candidate_error
                        self.remember_failure(address, candidate_error)
                        continue
                    selected = candidate
                    selected_provider = provider
                    break
                if selected is not None or attempts >= MAX_FALLBACK_ATTEMPTS:
                    break
            if selected is None:
                raise GitHubIPv6Error("API 主入口与 DNS64 备用入口均未通过验证（备用尝试 " +
                    str(attempts) + " 次）；" + str(last_error),
                    diagnostic=getattr(last_error, "diagnostic", None)) from primary_error
            active = selected
        if api["host"] != "api.github.com":
            raise GitHubIPv6Error("GitHub API 未返回官方 API 主机。")
        checksums, download = self.curl(expected, direct=direct, redirects=3, stage="checksum", active=active)
        if download["host"] != "release-assets.githubusercontent.com":
            raise GitHubIPv6Error("S-UI 下载未完成 github.com 到官方资产主机的验证。")
        if not re.search(r"(?m)^[0-9a-fA-F]{64}\s+\*?s-ui-linux-amd64\.tar\.gz\s*$", checksums):
            raise GitHubIPv6Error("SHA256SUMS 缺少正式 Linux amd64 包条目。")
        script, raw = self.curl(RAW, direct=direct, stage="raw", active=active)
        if raw["host"] != "raw.githubusercontent.com" or "github.com/alireza0/s-ui/releases/download" not in script:
            raise GitHubIPv6Error("官方 raw 安装脚本未通过原生 IPv6 验证。")
        if self.pool_work is not None:
            self.pool_work["last_success"] = active[0]["address"]
            self.pool_work["failures"].pop(active[0]["address"], None)
        return {"tls_verified": True, "release_tag": tag, "api": api,
                "download": download, "raw": raw, "source_resolution": not direct,
                "active": copy.deepcopy(active), "dns64_provider": selected_provider}

    def write_source(self, path, text, identity):
        """准备原子候选后再次 CAS，保留原文件权限和 owner，不改变目录权限。"""
        if read_source(path)[1] != identity:
            raise GitHubIPv6Error("GitHub 来源在写入前被修改，未覆盖。")
        descriptor, temporary = tempfile.mkstemp(prefix=".reality-github-", dir=Path(path).parent)
        temporary = Path(temporary)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, identity["mode"])
            if hasattr(os, "fchown"):
                os.fchown(descriptor, identity["uid"], identity["gid"])
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(text.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            if read_source(path)[1] != identity:
                raise GitHubIPv6Error("GitHub 来源在提交期间改变，未覆盖。")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        actual_text, actual_identity = read_source(path)
        if (actual_text != text or actual_identity["mode"] != identity["mode"] or
                actual_identity["uid"] != identity["uid"] or actual_identity["gid"] != identity["gid"]):
            raise GitHubIPv6Error("GitHub 来源在提交后改变，未把外部版本认作本轮候选。")
        return actual_text, actual_identity

    def save_receipt(self, state, status, *, expected):
        value = {"owner": OWNER, "schema": SCHEMA, "status": status,
                 "state": copy.deepcopy(state),
                 "machine": hashlib.sha256(
                     read_source(self.paths.at("/etc/machine-id"))[0].strip().encode("ascii")).hexdigest(),
                 "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        # 不能借 manager 的通用 write 覆盖确认期间出现的另一份回执。
        # 新文件和旧文件都以原子替换写入，并在替换前再次核对身份。
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        if read_source(self.receipt, optional=True, private=True)[1] != expected:
            raise GitHubIPv6Error("GitHub 私有回执在写入前改变，未覆盖。")
        descriptor, temporary = tempfile.mkstemp(prefix=".reality-github-state-", dir=self.receipt.parent)
        temporary = Path(temporary)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, 0o600)
            else:
                temporary.chmod(0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(_canonical(value))
                stream.flush()
                os.fsync(stream.fileno())
            if read_source(self.receipt, optional=True, private=True)[1] != expected:
                raise GitHubIPv6Error("GitHub 私有回执在提交期间改变，未覆盖。")
            os.replace(temporary, self.receipt)
        finally:
            temporary.unlink(missing_ok=True)
        actual_text, actual_identity = read_source(self.receipt, private=True)
        if actual_text != _canonical(value).decode("utf-8"):
            raise GitHubIPv6Error("GitHub 回执提交后改变，未把外部版本认作本轮候选。")
        return actual_identity

    def assert_batch(self, plan, written):
        """每个文件提交前复核来源集合和已写入成员，防止批次中迁移。"""
        current_sources, binding = self.bindings()
        if binding != plan.identity["binding"] or list(current_sources) != plan.before["roles"]:
            raise GitHubIPv6Error("GitHub 批次期间的实际配置来源已经迁移。")
        for role, (_, text, identity) in current_sources.items():
            if role in written:
                if (text, identity) != written[role]:
                    raise GitHubIPv6Error("已提交的 GitHub 来源被并发修改，停止后续写入。")
            elif identity != plan.sources[role][2]:
                raise GitHubIPv6Error("尚未提交的 GitHub 来源被并发修改，停止写入。")
        return current_sources

    def verify(self, plan, *, health=True):
        sources, binding = self.bindings()
        if binding != plan.identity["binding"] or list(sources) != plan.candidate["roles"]:
            raise GitHubIPv6Error("GitHub 验证期间实际配置来源已经迁移。")
        for role, (_, text, _) in sources.items():
            if projection(text) != plan.candidate["mappings"][role]:
                raise GitHubIPv6Error("GitHub 映射未从实际配置来源读回一致。")
        receipt, _ = self.current_receipt(plan.candidate["roles"])
        if receipt is None or receipt["state"] != plan.candidate["state"]:
            raise GitHubIPv6Error("GitHub 取消状态未读回一致。")
        result = self.health(direct=False, active=plan.candidate["state"]["active"]) if health and canonical_enabled(plan.candidate) else {
            "mappings_verified": True}
        # HTTPS 验证可能持续几十秒，不能把验证开始时的来源快照当作
        # 最终状态。重新读取有限映射、来源集合及取消状态再报告成功。
        final_sources, final_binding = self.bindings()
        final_receipt, _ = self.current_receipt(plan.candidate["roles"])
        if (final_binding != plan.identity["binding"] or
                list(final_sources) != plan.candidate["roles"] or
                any(projection(text) != plan.candidate["mappings"][role]
                    for role, (_, text, _) in final_sources.items()) or
                final_receipt is None or final_receipt["state"] != plan.candidate["state"]):
            raise GitHubIPv6Error("HTTPS 验证期间 GitHub 来源或取消状态改变，未报告成功。")
        return result

    def apply(self, plan, *, approved=False, operation="enable"):
        if approved is not True:
            return {"status": "cancelled", "unchanged": True}
        self.assert_current(plan)
        if plan.before == plan.candidate:
            return {"status": "unchanged", "unchanged": True}
        if canonical_enabled(plan.candidate):
            self.health(direct=True, active=plan.candidate["state"]["active"])
        self.assert_current(plan)
        history = None
        if self.store is not None:
            history = self.store.create(FEATURE, plan.before,
                summary=("有限 GitHub hosts 映射；其他主机名/DNS 保留。",), operation=operation)
        scope_context = self.store.native_operation(history) if history else nullcontext()
        written = {}
        receipt_identity = plan.identity["receipt"]
        receipt_written = False
        with scope_context as scope:
            try:
                self.assert_batch(plan, written)
                receipt_identity = self.save_receipt(plan.candidate["state"], "pending",
                                                     expected=receipt_identity)
                receipt_written = True
                # 模板先写，runtime hosts 后写。逐个 CAS；已经提交的文件
                # 不参与后续的旧身份复核，尚未提交的文件始终重新检查。
                for role in reversed(plan.candidate["roles"]):
                    self.assert_batch(plan, written)
                    path, text, identity = plan.sources[role]
                    candidate_text = patch_projection(text, plan.candidate["mappings"][role])
                    if candidate_text != text:
                        written[role] = self.write_source(path, candidate_text, identity)
                receipt_identity = self.save_receipt(plan.candidate["state"],
                    "active" if plan.candidate["state"]["enabled"] else "disabled",
                    expected=receipt_identity)
                result = self.verify(plan)
            except BaseException as error:
                # 失败只回撤本轮仍与写入候选完全一致的文件。若管理员在
                # 此期间改了任何受影响文件，不覆盖，保留未决状态和备份。
                try:
                    current_sources, binding = self.bindings()
                    if binding != plan.identity["binding"]:
                        raise GitHubIPv6Error("失败期间配置来源迁移。")
                    for role in written:
                        if current_sources[role][1:] != written[role]:
                            raise GitHubIPv6Error("失败期间管理员编辑了 GitHub 来源。")
                    for role in written:
                        path, text, identity = current_sources[role]
                        reverted = patch_projection(text, plan.before["mappings"][role])
                        self.write_source(path, reverted, identity)
                    if receipt_written:
                        receipt_identity = self.save_receipt(plan.before["state"],
                            "active" if plan.before["state"]["enabled"] else "disabled",
                            expected=receipt_identity)
                    if self.capture()[0] != plan.before:
                        raise GitHubIPv6Error("GitHub 局部回撤未读回一致。")
                except BaseException as rollback_error:
                    if history:
                        self.store.finish(scope.record, status="recovery_pending",
                            result={"verified": False, "error_type": type(error).__name__})
                    if receipt_written:
                        try:
                            self.save_receipt(plan.candidate["state"], "pending", expected=receipt_identity)
                        except GitHubIPv6Error:
                            # 管理员已编辑的回执同样不能覆盖；历史中的
                            # recovery_pending 仍保护当前 before 和原材料。
                            pass
                    raise GitHubIPv6Error("GitHub 失败回撤尚未确认；保留备份，未覆盖新来源。") from rollback_error
                if history:
                    self.store.finish(scope.record, status="failed", result={"rolled_back": True})
                raise
            if history:
                self.store.finish(scope.record, status="complete",
                    result={"mappings_verified": True, "tls_verified": bool(result.get("tls_verified"))})
        if plan.candidate["state"]["enabled"] and operation == "enable":
            try:
                # 即使首选入口可用，也保存完整的服务目录供后续择址；未
                # 查询的 API 地址不伪装成已经解析/验证的缓存。
                pool = self.candidate_pool()
                pool["last_success"] = plan.candidate["state"]["active"][0]["address"]
                self.save_candidate_pool()
            except (GitHubIPv6Error, OSError) as error:
                self.say("GitHub 映射已验证；候选缓存未保存：" + str(error))
        return {"status": "active" if plan.candidate["state"]["enabled"] else "disabled",
                "verified": True, "changes": result}

    def setup(self, args=None, *, enable):
        with self.lock():
            self.dependencies_changed = False
            # 每次菜单重新读实际候选文件，不沿用上次对象的旧缓存/身份。
            self.pool_work, self.pool_identity, self.pool_snapshot = None, None, None
            plan = self.prepare(enable=enable)
            self.say("实际 GitHub hosts 来源：" + ", ".join(plan.before["roles"]))
            if enable:
                # 即使首选入口已可用，也先只读核对目录是否缺失/旧；不得
                # 等到 hosts 修改后才发现未知目录或另一台 VPS 的缓存。
                self.candidate_pool()
                result = self.health(direct=True, active=plan.candidate["state"]["active"], allow_fallback=True)
                if self.dependencies_changed:
                    # 原生依赖安装经单独确认后，原预检来源快照不再复用；
                    # 重新读取权威来源/取消状态，最终写入仍需独立 y 和 CAS。
                    plan = self.prepare(enable=True)
                plan = self.with_active(plan, result.get("active", plan.candidate["state"]["active"]))
            if plan.before == plan.candidate:
                if enable:
                    self.health(direct=False, active=plan.candidate["state"]["active"])
                    self.assert_current(plan)
                    # HTTPS 验证会耗时；即使初始目录完整，也不能根据旧内存
                    # 快照把期间删除/替换过的实际候选文件报告为 unchanged。
                    self.assert_pool_current()
                    if self.needs_pool_catalogue():
                        pool_plan = self.prepare_pool_update(plan.candidate["state"]["active"])
                        self.say("现有 GitHub 映射有效；候选目录缺失或较旧，本次仅保存完整官方候选目录。")
                        if self.host.confirm_yes_no("确认保存 GitHub IPv6 候选目录") is not True:
                            self.say("已取消；未修改候选配置，未创建操作备份。")
                            return {"status": "cancelled", "unchanged": True}
                        return self.apply_pool(pool_plan, approved=True, hosts_plan=plan)
                    self.assert_pool_current()
                self.say("当前映射与本次目标一致；未修改配置，未创建备份。")
                return {"status": "unchanged", "unchanged": True}
            self.say("仅处理 api.github.com、github.com、release-assets.githubusercontent.com；保留 HTTPS 校验。")
            if enable and plan.candidate["state"]["active"][0]["address"] != MAPPINGS[0][1]:
                self.say("已验证 API 备用地址：" + plan.candidate["state"]["active"][0]["address"] +
                         "；其他 GitHub 入口和全局 DNS 保留。")
            if self.host.confirm_yes_no("确认" + ("解决 GitHub IPv6 连通" if enable else "取消本功能的 GitHub IPv6 映射")) is not True:
                self.say("已取消；未修改 hosts、模板或普通 DNS，未创建操作备份。")
                return {"status": "cancelled", "unchanged": True}
            return self.apply(plan, approved=True, operation="enable" if enable else "disable")


def register_handlers(registry, deployment, host, args=None):
    """同一功能区分有限 hosts 与候选目录快照，恢复不扩大固定范围。"""
    if BACKUP_MODULE is None:
        raise GitHubIPv6Error("GitHub 恢复缺少备份协议模块。")
    manager = GitHubIPv6Manager(deployment, host)
    applied = {}

    def prepare(payload):
        if isinstance(payload, dict) and payload.get("kind") == POOL_BACKUP_KIND:
            current = manager.prepare_pool_restore(payload)
            return BACKUP_MODULE.RestorePlan(current.before, current.candidate,
                ("仅恢复本机 GitHub IPv6 候选文件，保留原缓存到期时间。",
                 "hosts、模板、取消回执及普通 DNS 保持。"), current.identity)
        current = manager.prepare(restore=payload)
        if canonical_enabled(current.candidate) and current.before != current.candidate:
            manager.health(direct=True, active=current.candidate["state"]["active"])
        return BACKUP_MODULE.RestorePlan(current.before, current.candidate,
            ("仅恢复三个 GitHub 主机名映射与本功能取消状态。",
             "其他 hosts 别名、主机名、DNS、WARP 和用户数据保留。"), current.identity)

    def apply(plan):
        is_pool = isinstance(plan.candidate, dict) and plan.candidate.get("kind") == POOL_BACKUP_KIND
        current = (manager.prepare_pool_restore(plan.candidate) if is_pool else
                   manager.prepare(restore=plan.candidate))
        fresh = BACKUP_MODULE.RestorePlan(current.before, current.candidate, plan.summary, current.identity)
        if fresh.fingerprint() != plan.fingerprint():
            raise GitHubIPv6Error("GitHub 恢复前的来源或回执已改变。")
        # RestoreCoordinator 已保存恢复前快照；此 manager.store=None，
        # 不重复创建备份。目录恢复只校验本机受限文件，不发 DNS/HTTPS。
        result = (manager.apply_pool(current, approved=True, operation="restore") if is_pool else
                  manager.apply(current, approved=True, operation="restore"))
        applied.update(plan_hash=plan.fingerprint(), current=current, is_pool=is_pool,
                       pool_identity=manager.pool_identity)
        return result

    def verify(plan, result):
        if (not isinstance(result, dict) or result.get("verified") is not True or
                applied.get("plan_hash") != plan.fingerprint()):
            return False
        if applied.get("is_pool"):
            manager.verify_pool(applied["current"], expected=applied["pool_identity"])
        else:
            manager.verify(applied["current"], health=False)
        return True

    registry.register(FEATURE, BACKUP_MODULE.RestoreHandler(prepare, apply, verify, manager.lock))
