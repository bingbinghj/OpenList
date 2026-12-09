#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S-UI 中国目的地路由保护：只修改原生 base config，MIT license。

本文件由 manager 注入其 Deployment / SuiBinder / SuiAPI，正式的一文件
shell 安装包也嵌入同一份源码。它不读取或修改客户端流量、到期时间、
入站监听、防火墙、SSH、FRP 或 EasyTier 配置。

Token API 只能读取 stored base config，不能导出由数据库合成的完整
sing-box 配置。下述独立 checker 因此只验证新增路由/DNS片段及规则集；
保存后另行检查 base config 回读和核心 Uptime 重置，不把 HTTP 200
或旧核心仍在运行误当作新配置已经生效。
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
from dataclasses import asdict, dataclass
import datetime
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import tarfile
import tempfile
import time
import urllib.request


OWNER = "reality-site-setup"
SCHEMA = 1
DOMAIN_TAG = "reality-site-cn-domain"
IP_TAG = "reality-site-cn-ip"
DNS_TAG = "reality-site-cn-dns"
RULE_URLS = {
    DOMAIN_TAG: "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set/geosite-cn.srs",
    IP_TAG: "https://raw.githubusercontent.com/SagerNet/sing-geoip/rule-set/geoip-cn.srs",
}
PROBE_DOMAINS = (
    "www.gstatic.com", "connectivitycheck.gstatic.com", "connectivitycheck.android.com",
    "cp.cloudflare.com", "www.google.com", "www.cloudflare.com",
)
# 仅允许操作者明确选中代理协议的入站；不把 TUN、direct 或其他业务
# 的流量自动纳入保护范围。协议名单不是对其监听参数的修改。
PROXY_TYPES = frozenset(("vless", "vmess", "trojan", "shadowsocks", "hysteria",
                         "hysteria2", "tuic", "anytls", "socks", "http", "mixed", "snell"))
NETWORK_ERRORS = (OSError, RuntimeError, ValueError, http.client.HTTPException)


def canonical(value):
    """指纹覆盖完整 JSON 语义，不依赖面板序列化后的空格和字典顺序。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def clean_label(value):
    """列表中的名称不允许借控制字符清屏、伪造提示或回显终端转义序列。"""
    return "".join(c for c in str(value) if ord(c) >= 32 and ord(c) != 127)


def valid_tag(value):
    if (not isinstance(value, str) or not value or len(value.encode("utf-8")) > 256 or
            any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("入站/出站 tag 为空、过长或含控制字符。")
    return value


def valid_probe_domain(value):
    if not isinstance(value, str):
        raise ValueError("检测例外必须是精确域名。")
    try:
        value = value.strip().rstrip(".").lower().encode("idna").decode("ascii")
    except UnicodeError as error:
        raise ValueError("检测例外域名编码无效。") from error
    labels = value.split(".")
    if (len(value) > 253 or len(labels) < 2 or labels[-1].isdigit() or
            not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)):
        raise ValueError("检测例外必须是精确域名，不能填写 URL、IP、通配符或路径。")
    return value


def parse_version(value):
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(value))
    if not match:
        raise RuntimeError("无法识别实际 sing-box 稳定版本；未猜测版本或写入配置。")
    version = tuple(map(int, match.groups()))
    if version < (1, 14, 0):
        raise RuntimeError("中国路由功能使用 sing-box 1.14 原生 HTTP client/initial_path，要求核心至少 1.14.0。")
    return version


@dataclass(frozen=True)
class ConfigSnapshot:
    config: dict
    stamp: str | None = None


def load_snapshot(api):
    """apiv2/config 的 obj.config 是 base JSON；不存在的 stamp 不伪造。"""
    obj = api.request("config")
    if not isinstance(obj, dict) or not isinstance(obj.get("config"), dict):
        raise RuntimeError("S-UI config 响应结构不兼容；尚未发送配置修改。")
    config = copy.deepcopy(obj["config"])
    canonical(config)
    stamp = obj.get("configStamp")
    if stamp is not None and (not isinstance(stamp, str) or not stamp or len(stamp) > 256):
        raise RuntimeError("S-UI configStamp 不兼容；禁止略去并发保护继续保存。")
    return ConfigSnapshot(config, stamp)


def load_inventory(api):
    """使用数据库原生 tag，而不是假设名为 direct 的出站一定存在。"""
    result = {}
    for name in ("inbounds", "outbounds"):
        obj = api.request(name)
        if not isinstance(obj, dict) or not isinstance(obj.get(name), list):
            raise RuntimeError("S-UI " + name + " 响应结构不兼容。")
        rows = copy.deepcopy(obj[name])
        tags = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("type"), str):
                raise RuntimeError("S-UI 入站/出站对象不兼容。")
            tags.append(valid_tag(row.get("tag")))
            if "enable" in row and not isinstance(row["enable"], bool):
                raise RuntimeError("S-UI 入站启用状态不兼容。")
        if len(tags) != len(set(tags)):
            raise RuntimeError("S-UI 入站/出站 tag 重复；未尝试修复原有对象。")
        result[name] = rows
    return result


def core_status(api):
    obj = api.request("status?r=sys,sbd")
    if not isinstance(obj, dict) or not isinstance(obj.get("sbd"), dict):
        raise RuntimeError("S-UI 未提供可核验的核心状态。")
    sbd = obj["sbd"]
    uptime = sbd.get("stats", {}).get("Uptime") if isinstance(sbd.get("stats"), dict) else None
    if (not isinstance(sbd.get("running"), bool) or isinstance(uptime, bool) or
            not isinstance(uptime, int) or uptime < 0):
        raise RuntimeError("S-UI running/Uptime 响应不兼容。")
    maintenance = sbd.get("maintenance", False)
    if not isinstance(maintenance, bool):
        raise RuntimeError("S-UI 维护状态不兼容。")
    sysinfo = obj.get("sys")
    if not isinstance(sysinfo, dict):
        raise RuntimeError("S-UI 未返回内置核心版本，禁止凭面板版本猜测。")
    version = sysinfo.get("coreVersion")
    parse_version(version)
    return {"running": sbd["running"], "uptime": uptime,
            "maintenance": maintenance, "core_version": str(version).lstrip("v")}


def _section(config, name):
    result = config.get(name, {})
    if not isinstance(result, dict):
        raise RuntimeError("已有 " + name + " 不是 JSON 对象，拒绝覆盖。")
    return copy.deepcopy(result)


def _array(section, name):
    values = section.get(name, [])
    if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
        raise RuntimeError("已有 " + name + " 不是对象列表，拒绝覆盖。")
    return copy.deepcopy(values)


def _tags(item):
    value = item.get("tag")
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(tag, str) for tag in value):
        return value
    return []


def _remove_owned_items(items, expected, *, label):
    """只剥离回执记录且完全相同的项；不按 tag 猜测所有权后删除。"""
    result = copy.deepcopy(items)
    for item in expected:
        indices = [index for index, value in enumerate(result) if value == item]
        if len(indices) != 1:
            raise RuntimeError("此前托管的 " + label + " 已被修改或重复；保留现状并停止。")
        result.pop(indices[0])
    return result


def _contains_reference(value, tag):
    if isinstance(value, dict):
        return any(_contains_reference(item, tag) for item in value.values())
    if isinstance(value, list):
        return any(_contains_reference(item, tag) for item in value)
    return value == tag


def _inbound_scope(rule):
    value = rule.get("inbound")
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list) or not values:
        return None
    try:
        return tuple(sorted(set(valid_tag(item) for item in values)))
    except ValueError:
        return None


def _one_rule_set(rule, tag):
    value = rule.get("rule_set")
    return value == tag or value == [tag]


def _guard_role(rule, role, *, scope=None, probe_markers=()):
    """检查已明确定位的五条规则，不扫描符合薄形状的后续替代候选。

    普通 route.rules 没有所有权 tag。保留中国 rule-set tag、共同入站
    范围和检测标记限制允许的参数编辑；这些形状本身不能证明所有权。
    调用者只允许唯一完整旧块，或原开头连续五条且身份约束固定的块。
    不能过滤掉修改后的真正自有规则，再删除后面碰巧合格的外来规则。
    """
    current_scope = _inbound_scope(rule)
    if current_scope is None or (scope is not None and current_scope != scope):
        return False
    keys = set(rule)
    if role == "probe":
        if keys != {"inbound", "domain", "port", "action", "outbound"} or rule.get("action") != "route":
            return False
        names = rule["domain"]
        names = [names] if isinstance(names, str) else names
        ports = rule["port"]
        ports = [ports] if isinstance(ports, int) and not isinstance(ports, bool) else ports
        if (not isinstance(names, list) or not names or not isinstance(ports, list) or not ports or
                any(isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535 for value in ports)):
            return False
        try:
            names = [valid_probe_domain(name) for name in names]
            valid_tag(rule["outbound"])
        except ValueError:
            return False
        return bool(set(names).intersection(probe_markers) and set(ports).intersection((80, 443)))
    if role == "sniff":
        return (rule.get("action") == "sniff" and {"inbound", "action"} <= keys and
                keys <= {"inbound", "action", "sniffer", "timeout"})
    if role == "resolve":
        return (rule.get("action") == "resolve" and {"inbound", "action"} <= keys and
                keys <= {"inbound", "action", "server", "strategy", "disable_cache",
                         "disable_optimistic_cache", "rewrite_ttl", "client_subnet", "timeout"})
    tag = DOMAIN_TAG if role == "cn-domain" else IP_TAG if role == "cn-ip" else None
    return bool(tag and rule.get("action") == "reject" and _one_rule_set(rule, tag) and
                {"inbound", "rule_set", "action"} <= keys and
                keys <= {"inbound", "rule_set", "action", "method", "no_drop"})


def live_managed_block(config, previous):
    """只从明确的边界恢复自有区域，保留所有其他规则及其相对顺序。

    完整旧五规则的唯一连续块允许位于任意位置，前后可以有外来规则。
    没有完全相等的旧块时，只接受原开头连续五条的参数编辑，并固定
    历史入站范围、角色顺序、检测标记及保留 tag 的独占引用。普通规则
    没有所有权标识，不能扫描后面的薄候选来替换一个已被编辑的旧项。
    外来穿插、同时移位/编辑、额外 matcher 或身份约束变化均保留并停止。
    """
    if (not isinstance(previous, dict) or previous.get("owner") != OWNER or
            previous.get("schema") != SCHEMA or not isinstance(previous.get("managed"), dict)):
        raise RuntimeError("路由回执格式或所有权异常。")
    managed = previous["managed"]
    if any(not isinstance(managed.get(key), list) for key in ("rules", "rule_sets", "dns_servers")):
        raise RuntimeError("路由回执缺少完整托管块。")
    expected = managed["rules"]
    roles = ("probe", "sniff", "cn-domain", "resolve", "cn-ip")
    if len(expected) != 5 or not all(isinstance(rule, dict) for rule in expected):
        raise RuntimeError("回执不是本脚本的五条 guard 规则，不能据此恢复所有权。")
    old_markers = expected[0].get("domain", [])
    old_markers = [old_markers] if isinstance(old_markers, str) else old_markers
    if not isinstance(old_markers, list):
        raise RuntimeError("回执的检测域名形状异常，不能恢复规则所有权。")
    try:
        markers = set(PROBE_DOMAINS).union(valid_probe_domain(value) for value in old_markers)
    except ValueError as error:
        raise RuntimeError("回执的检测域名无效，不能恢复规则所有权。") from error
    expected_scope = _inbound_scope(expected[0])
    if (expected_scope is None or not all(isinstance(rule, dict) and
            _guard_role(rule, role, scope=expected_scope, probe_markers=markers)
            for rule, role in zip(expected, roles))):
        raise RuntimeError("回执不是本脚本的五条 guard 规则，不能据此恢复所有权。")
    # 旧回执必须记载我们原本创建的两个固定tag；首次运行遇到同名规则
    # 仍拒绝接管，不能通过碰巧相同的配置建立所有权。
    leased = managed["rule_sets"]
    if (len(leased) != 2 or not all(isinstance(item, dict) and isinstance(item.get("tag"), str) for item in leased) or
            {item["tag"] for item in leased} != set(RULE_URLS) or
            not all(isinstance(item, dict) and item.get("type") == "remote" and
                    item.get("url") == RULE_URLS.get(item.get("tag")) for item in leased)):
        raise RuntimeError("回执缺少本脚本原有的两个中国 rule-set tag，不能接管当前规则集。")
    if managed["dns_servers"] not in ([], [{"type": "local", "tag": DNS_TAG}]):
        raise RuntimeError("回执的 DNS 所有权记录不是本脚本创建的 local server，不能据此删除当前解析器。")
    route, dns = _section(config, "route"), _section(config, "dns")
    rules, sets, servers = _array(route, "rules"), _array(route, "rule_set"), _array(dns, "servers")
    set_indices = []
    for tag in RULE_URLS:
        indices = [index for index, item in enumerate(sets) if tag in _tags(item)]
        if len(indices) != 1:
            raise RuntimeError(f"保留的 rule-set tag {tag} 当前找到 {len(indices)} 项（可能已改名或重复），不能唯一确认自有区域。")
        if _tags(sets[indices[0]]) != [tag]:
            raise RuntimeError("保留的 rule-set tag " + tag + " 合并了其他 tag，不能删除其外来别名。")
        set_indices.extend(indices)
    # 扫描完整的五条旧规则只产生线性数量的起点，不扫描每个动作后配对
    # 猜测身份。只有整个内容未变的连续块才有可迁移的历史依据。
    starts = [index for index in range(max(0, len(rules) - len(expected) + 1))
              if rules[index:index + len(expected)] == expected]
    if len(starts) > 1:
        raise RuntimeError(f"完整旧 guard 连续块当前找到 {len(starts)} 处，存在归属歧义，未选择或删除任何副本。")
    if starts:
        indices = tuple(range(starts[0], starts[0] + len(expected)))
    else:
        if len(rules) < len(expected):
            raise RuntimeError("找不到完整旧 guard 连续块，当前规则不足五条，无法证明自有区域，未删除任何规则。")
        # 参数编辑只检查原开头固定的五条。若原项增加 matcher、移位或
        # 换了身份范围，不能再从后面的同 action 规则中挑一个替代项。
        for index, role in enumerate(roles):
            if not _guard_role(rules[index], role, scope=expected_scope, probe_markers=markers):
                raise RuntimeError(
                    f"找不到完整旧 guard 连续块，原开头第 {index + 1} 条 {role} 身份约束不符"
                    "（额外/未知匹配字段、入站范围不一致、角色/检测标记变化或外来规则穿插）；"
                    "存在归属歧义，未扫描后续替代候选，未删除任何规则。")
        for position, tag in ((2, DOMAIN_TAG), (4, IP_TAG)):
            references = [index for index, rule in enumerate(rules) if _contains_reference(rule, tag)]
            if references != [position]:
                raise RuntimeError(
                    f"参数编辑模式下保留的 {tag} 当前有 {len(references)} 处 guard 引用，"
                    "存在归属歧义；不能接管原开头的外来块或借用 tag 的其他规则。")
        indices = tuple(range(len(expected)))
    # DNS项仍仅凭完整相等证明所有权；不把管理员改造的解析器强制改回local。
    _remove_owned_items(servers, managed["dns_servers"], label="DNS server")
    return {"rules": [copy.deepcopy(rules[index]) for index in indices],
            "rule_indices": indices, "rule_sets": [copy.deepcopy(sets[index]) for index in set_indices],
            "rule_set_indices": set_indices, "dns_servers": copy.deepcopy(managed["dns_servers"])}


def build_removal_plan(config, previous, core_version):
    """从本轮实时配置撤销自有五规则，不回放历史完整配置。

    规则集与 DNS 只有在去掉自身定义后不再被整个 base 引用时才移除。
    保留依赖会随 removed 回执继续记载，供下一次安装证明归属；物理
    initial_path 种子和私有备份始终保留，其他 tag 可能复用同一文件。
    """
    parse_version(core_version)
    result = copy.deepcopy(config)
    current = live_managed_block(result, previous)
    route = _section(result, "route")
    indices = set(current["rule_indices"])
    route["rules"] = [rule for index, rule in enumerate(_array(route, "rules")) if index not in indices]
    result["route"] = route
    retained = {"rules": [], "rule_sets": [], "dns_servers": []}
    for section, array, label, values in (
            ("route", "rule_set", "rule-set", current["rule_sets"]),
            ("dns", "servers", "DNS server", current["dns_servers"])):
        for item in values:
            candidate = copy.deepcopy(result)
            target = _section(candidate, section)
            target[array] = _remove_owned_items(_array(target, array), [item], label=label)
            candidate[section] = target
            tags = _tags(item)
            if any(_contains_reference(candidate, tag) for tag in tags):
                retained["rule_sets" if section == "route" else "dns_servers"].append(copy.deepcopy(item))
            else:
                result = candidate
    parameters = copy.deepcopy(previous.get("parameters", {}))
    parameters["core_version"] = str(core_version).lstrip("v")
    canonical(result)
    return {"config": result, "managed": retained, "parameters": parameters,
            "former_managed": {key: copy.deepcopy(current[key]) for key in
                               ("rules", "rule_sets", "dns_servers")},
            "operation": "remove", "final_status": "removed"}


def reactivated_receipt(config, previous):
    """取消后若管理员恢复了旧完整块，按实时证据恢复归属视图。

    返回的是内存视图，原私有回执仍用于提交前 CAS；不能直接改旧回执。
    部分恢复或同时改形状无法证明完整所有权时停止，避免忽略实际块，
    然后重复添加，或把“回执 removed”误报为真实规则已取消。
    """
    if not previous or previous.get("status") != "removed":
        return previous
    former = previous.get("former_managed")
    feature = previous.get("feature", "cn-route")
    count = 5 if feature == "cn-route" else 4 if feature == "youtube" else 0
    if (not isinstance(former, dict) or not isinstance(former.get("rules"), list) or
            len(former["rules"]) != count or not count or
            not all(isinstance(rule, dict) for rule in former["rules"])):
        raise RuntimeError("已取消回执缺少完整的历史归属块，不能同步实际状态。")
    rules = _array(_section(config, "route"), "rules")
    expected = former["rules"]
    starts = [index for index in range(max(0, len(rules) - count + 1)) if rules[index:index + count] == expected]
    if len(starts) > 1:
        raise RuntimeError("取消后发现多个恢复的旧完整块，归属歧义，未修改规则。")
    if starts:
        active = copy.deepcopy(previous)
        active.update(status="active", managed=copy.deepcopy(former))
        return active
    markers = [expected[2], expected[4]] if feature == "cn-route" else expected[1:]
    identity_keys = ("inbound", "domain", "domain_suffix", "rule_set", "action")
    identity = lambda value: {key: value[key] for key in identity_keys if key in value}
    if any(identity(rule) == identity(marker) for rule in rules for marker in markers):
        raise RuntimeError("取消后发现部分恢复或编辑的历史规则，无法证明完整归属；未重复安装或误报已取消。")
    return previous


def removed_dependencies(config, previous):
    """只复用已取消回执保留的完整依赖；不按固定 tag 接管陌生对象。"""
    managed = previous.get("managed")
    if not isinstance(managed, dict) or managed.get("rules") != []:
        raise RuntimeError("已取消回执缺少明确的空规则块，未接管依赖。")
    sets, servers = managed.get("rule_sets"), managed.get("dns_servers")
    if (not isinstance(sets, list) or not isinstance(servers, list) or
            any(not isinstance(item, dict) or item.get("tag") not in RULE_URLS or
                item.get("type") != "remote" or item.get("url") != RULE_URLS[item["tag"]]
                for item in sets) or len({item["tag"] for item in sets}) != len(sets) or
            servers not in ([], [{"type": "local", "tag": DNS_TAG}])):
        raise RuntimeError("已取消回执的保留规则集或 DNS 归属不兼容，未接管。")
    route, dns = _section(config, "route"), _section(config, "dns")
    _remove_owned_items(_array(route, "rule_set"), sets, label="保留 rule-set")
    _remove_owned_items(_array(dns, "servers"), servers, label="保留 DNS server")
    return copy.deepcopy(managed)


def build_plan(config, inbound_tags, probe_outbound, core_version, *, previous=None,
               probe_domains=PROBE_DOMAINS, initial_paths=None):
    """纯函数：保留完整 base JSON、原规则及顺序，只在前面加入托管块。

    route.rules 没有 tag/comment 字段，因此不能添加假的识别字段。
    回执记录历史所有权；完整旧五规则可唯一定位迁移，原开头的连续
    五条允许固定身份约束内的参数编辑；不能证明的穿插或同时移位/编辑
    保留并停止，不扫描外来薄候选作为旧项的替代品。
    """
    parse_version(core_version)
    if not isinstance(config, dict):
        raise ValueError("base config 必须是 JSON 对象。")
    if not isinstance(inbound_tags, (list, tuple)):
        raise ValueError("所选入站必须是 tag 列表。")
    tags = list(dict.fromkeys(valid_tag(tag) for tag in inbound_tags))
    if not tags:
        raise ValueError("必须明确选择至少一个代理入站；不会默认接管所有入站。")
    outbound = valid_tag(probe_outbound)
    domains = list(dict.fromkeys(valid_probe_domain(host) for host in probe_domains))
    if not domains or not all(isinstance(host, str) and host for host in domains):
        raise ValueError("连通性检测例外域名不能为空。")
    initial_paths = dict(initial_paths or {})
    if set(initial_paths) != set(RULE_URLS) or not all(str(value).startswith("/") for value in initial_paths.values()):
        raise ValueError("必须提供两份已校验规则集的本机绝对 initial_path。")
    result = copy.deepcopy(config)
    previous = reactivated_receipt(result, previous)
    route, dns = _section(result, "route"), _section(result, "dns")
    old_rules, rule_sets, dns_servers = (_array(route, "rules"), _array(route, "rule_set"),
                                         _array(dns, "servers"))
    retained_dns = []
    if previous is not None and previous.get("status") == "removed":
        managed = removed_dependencies(result, previous)
        rule_sets = _remove_owned_items(rule_sets, managed["rule_sets"], label="保留 rule-set")
        dns_servers = _remove_owned_items(dns_servers, managed["dns_servers"], label="保留 DNS server")
        # 保留的 local DNS 可能被外来规则引用，重新安装时用完全相同的
        # 定义再次加入候选；最终配置始终有该 tag，不能留下悬空依赖。
        retained_dns = managed["dns_servers"]
    elif previous is not None:
        managed = live_managed_block(result, previous)
        indices = set(managed["rule_indices"])
        old_rules = [rule for index, rule in enumerate(old_rules) if index not in indices]
        set_indices = set(managed["rule_set_indices"])
        rule_sets = [item for index, item in enumerate(rule_sets) if index not in set_indices]
        dns_servers = _remove_owned_items(dns_servers, managed["dns_servers"], label="DNS server")
        residual = copy.deepcopy(result)
        residual["route"] = dict(route, rules=old_rules, rule_set=rule_sets)
        residual["dns"] = dict(dns, servers=dns_servers)
        # 解析器也可能被 route.default_domain_resolver、HTTP client 或
        # 其他原配置引用；检查整个剥离后的 base，不能仅看 dns.final。
        if managed["dns_servers"] and _contains_reference(residual, DNS_TAG):
            raise RuntimeError("管理员的新规则引用了托管 DNS tag；请先核对依赖，脚本未删除该解析器。")
    reserved = {DOMAIN_TAG, IP_TAG}
    if any(reserved.intersection(_tags(item)) for item in rule_sets):
        raise RuntimeError("已有同名中国规则集不属于本脚本，拒绝接管。")
    if any(DNS_TAG in _tags(item) for item in dns_servers):
        raise RuntimeError("已有同名 DNS server 不属于本脚本，拒绝接管。")
    # 域名例外在 sniff 前只匹配请求本来携带的目标域名。不会在 sniff 后
    # 再次放行伪造 Google/Cloudflare SNI 的中国 IP 请求；这仍不是身份 ACL。
    rules = [{"inbound": tags, "domain": domains, "port": [80, 443],
              "action": "route", "outbound": outbound},
             {"inbound": tags, "action": "sniff", "sniffer": ["http", "tls", "quic"]},
             {"inbound": tags, "rule_set": [DOMAIN_TAG], "action": "reject"}]
    resolve = {"inbound": tags, "action": "resolve"}
    owned_dns = retained_dns
    if retained_dns and not dns_servers:
        resolve["server"] = DNS_TAG
    elif not dns_servers:
        # 有自定义 DNS 策略而没有任何 server 时不强行绕开它。默认空 DNS
        # 才补 local server，为域名请求的后续中国 IP 规则提供解析结果。
        if dns.get("rules") or dns.get("final"):
            raise RuntimeError("已有 DNS 路由策略但没有 server；请先在 S-UI 配置解析器。")
        owned_dns = [{"type": "local", "tag": DNS_TAG}]
        resolve["server"] = DNS_TAG
    # resolve.server 留空时由原有 DNS router/final 选解析器，保留用户策略。
    rules.extend((resolve, {"inbound": tags, "rule_set": [IP_TAG], "action": "reject"}))
    owned_sets = [{"type": "remote", "tag": tag, "format": "binary", "url": url,
                   "initial_path": str(initial_paths[tag]), "http_client": {"detour": outbound},
                   "update_interval": "1d"} for tag, url in RULE_URLS.items()]
    route["rules"] = rules + old_rules
    route["rule_set"] = rule_sets + owned_sets
    # 无需改变 dns.final、strategy、rules、缓存、outbounds 或系统 DNS。
    dns["servers"] = dns_servers + owned_dns
    result["route"], result["dns"] = route, dns
    canonical(result)
    return {"config": result, "managed": {"rules": rules, "rule_sets": owned_sets,
            "dns_servers": owned_dns}, "parameters": {"inbound_tags": tags,
            "probe_outbound": outbound, "probe_domains": domains,
            "core_version": str(core_version).lstrip("v")}}


def syntax_fragment(plan):
    """只检查新增片段：dummy direct/DNS 提供引用，不冒充 DB完整配置。

    使用与线上相同的 remote HTTP client/initial_path 语法。check 不执行
    box.Start，不能验证规则集内容；调用者另用 rule-set decompile 检查。
    原有用户路由、DNS、入站/TLS 的运行兼容性由真正的 S-UI 核心决定。
    """
    managed = plan["managed"]
    servers = copy.deepcopy(managed["dns_servers"])
    if not servers:
        servers = [{"type": "local", "tag": "reality-site-check-dns"}]
    return {"log": {"level": "error"}, "dns": {"servers": servers},
            "outbounds": [{"type": "direct", "tag": plan["parameters"]["probe_outbound"]}],
            "route": {"rules": copy.deepcopy(managed["rules"]),
                      "rule_set": copy.deepcopy(managed["rule_sets"])}}


def _safe_parents(path):
    for parent in Path(path).parents:
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise RuntimeError("路由文件路径经过符号链接或非目录，拒绝操作：" + str(parent))


def _private_file(path):
    path = Path(path)
    _safe_parents(path)
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("路由私有文件不是普通文件：" + str(path))
    metadata = path.stat()
    if (metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):
        raise RuntimeError("路由私有文件需 root 所有、0600 或更严格且只有一个硬链接。")


def _sync_directory(path):
    # Linux 的目录 fsync 保证 intent/receipt 的 rename 本身持久化，防止
    # 崩溃后丢掉“可能已经发出的 POST”记录而自动重发。Windows仅用于mock测试。
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def private_json(path, value):
    path = Path(path)
    _safe_parents(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        _private_file(path)
    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8") + b"\n"
    fd, temporary = tempfile.mkstemp(prefix=".route-", dir=path.parent)
    temporary = Path(temporary)
    try:
        os.fchmod(fd, 0o600) if hasattr(os, "fchmod") else temporary.chmod(0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def private_read(path):
    _private_file(path)
    with Path(path).open("rb") as source:
        data = source.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise RuntimeError("路由私有 JSON 文件过大。")
    return json.loads(data)


class HTTPSOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise RuntimeError("规则集/checker 下载被重定向到非 HTTPS 地址。")
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def download(url, limit, *, timeout=30):
    if not url.startswith("https://"):
        raise ValueError("下载仅允许 HTTPS。")
    # 不读取 HTTP_PROXY/HTTPS_PROXY；核心配置不能依赖操作者当前代理。
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), HTTPSOnly())
    request = urllib.request.Request(url, headers={"User-Agent": "reality-site-setup-route-guard/1"})
    with opener.open(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError("规则集/checker 下载状态码异常。")
        data = response.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError("规则集/checker 下载超过允许的长度。")
    return data


def install_seed(folder, tag, data):
    """规则种子按内容 SHA256命名，已有文件只核对，不覆盖其他内容。"""
    if len(data) < 8 or data[:3] != b"SRS" or data[3] > 4:
        raise RuntimeError("下载内容不是兼容的 sing-box SRS 规则集。")
    folder = Path(folder)
    _safe_parents(folder / "placeholder")
    missing = []
    cursor = folder
    while not cursor.exists():
        missing.append(cursor)
        cursor = cursor.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o755)
        # mkdir 的 mode 受 umask 限制；只明确设置本次新建的目录，已有
        # 受限目录不被静默放宽。后续 runuser 检查真实服务读权限。
        directory.chmod(0o755)
    if folder.stat().st_uid != 0 or stat.S_IMODE(folder.stat().st_mode) & 0o022:
        raise RuntimeError("规则种子目录必须由 root 管理，且不能允许其他用户写入。")
    digest = hashlib.sha256(data).hexdigest()
    path = folder / (tag + "-" + digest + ".srs")
    if path.exists() or path.is_symlink():
        metadata = path.lstat()
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_nlink != 1 or
                stat.S_IMODE(metadata.st_mode) & 0o022 or path.read_bytes() != data):
            raise RuntimeError("已有同名种子文件的类型、权限或内容异常；未覆盖。")
    else:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o644)
        os.fchmod(fd, 0o644) if hasattr(os, "fchmod") else path.chmod(0o644)
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        _sync_directory(folder)
    return path, digest


class RouteGuard:
    """manager 调用的安装入口；所有修改在共享 S-UI 月度 flock 内完成。"""
    feature = "cn-route"
    def __init__(self, deployment, host, *, binder=None, checker=None, sleeper=None, clock=None,
                 monotonic=None, downloader=None, monthly=None, boot_id=None):
        self.deployment, self.host = deployment, host
        self.paths, self.run = deployment.paths, deployment.run
        self.binder = binder or host.SuiBinder(deployment)
        self.monthly = monthly or host.SuiMonthlyManager(deployment, binder=self.binder)
        self.checker = checker
        self.sleep = sleeper or time.sleep
        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self.monotonic = monotonic or time.monotonic
        self.boot_id = boot_id or self.kernel_boot_id
        self.download = downloader or download
        self.receipt_path = self.paths.at("/var/lib/reality-site/s-ui-route-guard.json")
        self._draft_contexts = []
        # /var/lib/reality-site 可能已被旧安装设为 0700；规则本身不是秘密，
        # 放在 share 下供非 root S-UI 服务读，同时只允许 root 写入。
        self.seed_folder = self.paths.at("/usr/local/share/reality-site/rule-sets")

    def kernel_boot_id(self):
        path = self.paths.at("/proc/sys/kernel/random/boot_id")
        try:
            value = path.read_text("ascii").strip()
        except OSError as error:
            raise RuntimeError("无法读取 Linux boot_id，不能可靠确认跨进程核心重建。") from error
        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value):
            raise RuntimeError("Linux boot_id 格式不兼容，未猜测重建状态。")
        return value

    def say(self, message):
        self.host.say(message)

    def existing(self):
        if not self.receipt_path.exists() and not self.receipt_path.is_symlink():
            return None
        receipt = private_read(self.receipt_path)
        if (not isinstance(receipt, dict) or receipt.get("owner") != OWNER or
                receipt.get("schema") != SCHEMA or receipt.get("status") not in
                ("active", "removed", "pending", "rollback-unconfirmed") or
                receipt.get("feature", "cn-route") != self.feature):
            raise RuntimeError("现有路由回执格式、状态或所有权异常，未接管。")
        return receipt

    def other_pending(self, service):
        """合作功能共享一份 base，未知提交不能被另一个菜单的保存掩盖。"""
        self.host.check_pending_sui_restores(self.paths, service)
        for name in ("s-ui-route-guard.json", "s-ui-youtube.json", "s-ui-dns-unlock.json"):
            path = self.paths.at("/var/lib/reality-site/" + name)
            if path == self.receipt_path or (not path.exists() and not path.is_symlink()):
                continue
            receipt = private_read(path)
            if (not isinstance(receipt, dict) or receipt.get("owner") != OWNER or
                    receipt.get("schema") != SCHEMA or receipt.get("status") not in
                    ("active", "removed", "pending", "rollback-unconfirmed")):
                raise RuntimeError("另一路由功能回执异常，未覆盖未知操作：" + str(path))
            if (receipt.get("service") == service.unit and receipt.get("db_folder") == str(service.db_folder) and
                    receipt["status"] in ("pending", "rollback-unconfirmed")):
                raise RuntimeError("另一路由功能仍有未决保存/恢复，请先核验原操作；未提交新配置：" + str(path))

    def connect(self, args):
        """实时发现服务、入口与令牌；回执只用于同实例归属和审计。"""
        previous = self.existing()
        service = self.binder.discover_service(getattr(args, "sui_service", None))
        if previous and (previous.get("service") != service.unit or
                         previous.get("db_folder") != str(service.db_folder)):
            raise RuntimeError("现有回执属于另一个 S-UI 服务/数据库，未接管。")
        endpoint = self.endpoint(args, service, previous)
        token = self.binder.access_token(args, service)
        api = self.binder.api_factory(endpoint, token,
            ca_file=getattr(args, "sui_ca_file", None), insecure=getattr(args, "sui_api_insecure", False))
        return previous, service, endpoint, api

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
            # 仅对原本启用的月度计划补查；不 enable/重启任意用户任务。
            # 路由菜单不显示账单提示，但仍保留释放锁后的正常补查。
            self.monthly.post_lock_check(allowed, announce=False)

    def endpoint(self, args, service, previous):
        # 当前 DB 的端口/路径/监听优先；旧路由回执仅在二进制身份也匹配时
        # 补充 Host 等缺项。旧版无 binary 的回执仍能审计原规则，不猜其入口。
        fallback = None
        if previous and self.host.SuiBinder._record_matches(previous, service):
            fallback = self.host.SuiBinder._saved_endpoint(previous.get("endpoint"))
        return self.binder.panel_endpoint(args, service, fallback=fallback)

    def selection(self, args, inventory, previous):
        selectable = [row for row in inventory["inbounds"]
                      if row["type"] in PROXY_TYPES and row.get("enable", True)]
        if not selectable:
            raise RuntimeError("没有可选的已启用代理入站。")
        self.say("需要保护的已启用代理入站（仅所选入站受中国目的地规则约束）：")
        for index, row in enumerate(selectable, 1):
            self.say(f"  {index}: {clean_label(row['tag'])} / {clean_label(row['type'])}")
        given = getattr(args, "sui_inbound_tags", None)
        old_parameters = previous.get("parameters", {}) if previous else {}
        if given is not None:
            tags = [valid_tag(tag.strip()) for tag in str(given).split(",") if tag.strip()]
        else:
            # 回车始终全选本轮显示的已启用代理入站，包括已有回执时；手工
            # 输入序号仍可选子集。停用或非代理入站不属于 selectable。
            default = ",".join(str(index) for index in range(1, len(selectable) + 1))
            selected = self.host.ask("选择入站序号（回车全选，多个用逗号分隔）", default)
            if not str(selected).strip():
                selected = default
            if not re.fullmatch(r"\d+(?:\s*,\s*\d+)*", selected):
                raise ValueError("请明确输入有效的入站序号。")
            indices = list(dict.fromkeys(int(value.strip()) for value in selected.split(",")))
            if any(index < 1 or index > len(selectable) for index in indices):
                raise ValueError("所选入站序号超出列表。")
            tags = [selectable[index - 1]["tag"] for index in indices]
        allowed = {row["tag"] for row in selectable}
        if not tags or not set(tags) <= allowed:
            raise ValueError("所选 tag 不是已启用的代理入站；没有修改任何对象。")
        # 无 detour 的 Direct 才从本台 VPS 直连；仅凭名称/类型选中一个
        # 仍经其他出站的对象，会让检测例外与规则下载走意外的中转路径。
        # 只展示本轮 API 实际返回且仍启用的对象，不创建虚构的 direct tag。
        direct = [row["tag"] for row in inventory["outbounds"] if row["type"] == "direct"
                  and not row.get("detour") and row.get("enable", True)]
        if not direct:
            raise RuntimeError("请先在 S-UI 出站管理创建已启用、无 detour 的 direct 出站；不会只在 base JSON 添加被数据库覆盖的假出站。")
        self.say("连通性检测与规则下载使用本台 VPS 的 Direct 直连（无 detour）；可选出站：")
        for index, tag in enumerate(direct, 1):
            self.say(f"  {index}: {clean_label(tag)} / direct")
        preferred = old_parameters.get("probe_outbound")
        default_out = preferred if preferred in direct else (direct[0] if len(direct) == 1 else "")
        supplied = getattr(args, "sui_probe_outbound", None)
        if supplied is not None:
            # 显式 CLI 参数保持 tag 语义，避免数字 tag 被当作显示序号。
            outbound = str(supplied).strip()
        else:
            # 显示默认序号而不是默认 tag：即使某个 tag 恰好是数字，
            # 真实回车也只能采用本轮已核验的默认对象，不会选错另一行。
            default_index = str(direct.index(default_out) + 1) if default_out else ""
            selected = self.host.ask("选择 Direct 出站序号或 tag（回车采用有效默认）", default_index)
            selected = str(selected).strip() or default_index
            if re.fullmatch(r"\d+", selected):
                index = int(selected)
                outbound = direct[index - 1] if 1 <= index <= len(direct) else ""
            else:
                outbound = selected
        if outbound not in direct:
            raise ValueError("检测例外/规则下载必须明确选择一个现有 direct 出站；请输入本轮序号或 tag。")
        extra = getattr(args, "sui_probe_domains", None)
        if extra is None:
            old_extra = [name for name in old_parameters.get("probe_domains", []) if name not in PROBE_DOMAINS]
            extra = self.host.ask("额外放行的精确检测域名（逗号分隔；回车仅保留默认）", ",".join(old_extra))
        domains = list(PROBE_DOMAINS)
        if str(extra).strip():
            domains.extend(self.host.domain(name.strip()) for name in str(extra).split(",") if name.strip())
        return list(dict.fromkeys(tags)), outbound, list(dict.fromkeys(domains))

    def folder(self):
        """候选预检使用临时草稿；取消/失败由入口finally清理，不占五份备份额度。"""
        parent = self.paths.at("/run/reality-site-drafts")
        _safe_parents(parent)
        parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        context = tempfile.TemporaryDirectory(prefix="route-", dir=parent)
        self._draft_contexts.append(context)
        path = Path(context.name)
        path.chmod(0o700)
        return path

    def cleanup_drafts(self):
        while self._draft_contexts:
            self._draft_contexts.pop().cleanup()

    def native_folder(self):
        name = self.clock().strftime("%Y%m%dT%H%M%S%fZ") + "-s-ui-route-guard"
        _safe_parents(self.paths.backups / "placeholder")
        self.paths.backups.mkdir(parents=True, mode=0o700, exist_ok=True)
        # 随机后缀避免同一秒重复操作或时钟回拨时撞上前一份私有备份。
        path = Path(tempfile.mkdtemp(prefix=name + "-", dir=self.paths.backups))
        path.chmod(0o700)
        if path.stat().st_uid != 0:
            raise RuntimeError("路由备份目录必须由 root 管理。")
        self.host.backup_module().claim_current_artifact(path)
        return path

    def promote_folder(self, draft):
        """确认和CAS后才认领新的空原生目录，再搬入本轮审核材料。"""
        folder = self.native_folder()
        for item in Path(draft).rglob("*"):
            if item.is_symlink():
                raise RuntimeError("本轮临时审核材料含符号链接，未提交。")
        shutil.copytree(draft, folder, dirs_exist_ok=True)
        return folder

    def checker_version(self, binary, expected):
        result = self.run([binary, "version"], check=False, quiet=True, timeout=10)
        match = re.search(r"sing-box version\s+(\S+)", result.stdout or "")
        return bool(result.returncode == 0 and match and match[1].lstrip("v") == expected)

    @contextmanager
    def matching_checker(self, args, version):
        """优先同版本已安装 checker，否则临时下载校验后的官方资产。

        临时二进制不会替换系统内核或 S-UI 的嵌入核心；下载失败就停止，
        不降低为“跳过检查继续保存”。GitHub release digest 通过 HTTPS
        元数据获取，要求 SHA256且核对实际大小，不执行下载得到的脚本。
        """
        specified = getattr(args, "sui_route_checker", None)
        if self.checker is not None:
            yield Path(self.checker)
            return
        candidates = [specified] if specified else [shutil.which("sing-box"), "/usr/local/bin/sing-box", "/usr/bin/sing-box"]
        for value in dict.fromkeys(item for item in candidates if item):
            binary = Path(value)
            if not binary.is_absolute() or binary.is_symlink() or not binary.is_file():
                if specified:
                    raise ValueError("--sui-route-checker 必须是现有绝对路径普通文件。")
                continue
            _safe_parents(binary)
            metadata = binary.stat()
            if metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o022:
                if specified:
                    raise ValueError("checker 必须由 root 管理，其他用户不可写。")
                continue
            if self.checker_version(binary, version):
                yield binary
                return
            if specified:
                raise RuntimeError("指定 checker 版本与 S-UI 实际内置核心不同；未降级检查。")
        machines = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
        arch = machines.get(platform.machine().lower())
        if platform.system() != "Linux" or not arch:
            raise RuntimeError("自动 checker 下载仅支持 Debian Linux amd64/arm64；请提供同版本 checker。")
        self.say("未发现同版本 checker，正在临时下载并校验官方 sing-box " + version + "（不安装或替换核心）…")
        release = json.loads(self.download("https://api.github.com/repos/SagerNet/sing-box/releases/tags/v" + version,
                                           2 * 1024 * 1024))
        name = "sing-box-" + version + "-linux-" + arch + ".tar.gz"
        assets = release.get("assets", []) if isinstance(release, dict) else []
        matching = [asset for asset in assets if isinstance(asset, dict) and asset.get("name") == name]
        if len(matching) != 1 or release.get("tag_name") != "v" + version or release.get("draft") or release.get("prerelease"):
            raise RuntimeError("没有唯一的同版本官方稳定 checker 资产。")
        asset = matching[0]
        digest = asset.get("digest", "")
        size = asset.get("size")
        url = "https://github.com/SagerNet/sing-box/releases/download/v" + version + "/" + name
        if (not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest) or
                isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= 100 * 1024 * 1024 or
                asset.get("browser_download_url") != url):
            raise RuntimeError("官方资产缺少可核验的 SHA256/长度，未执行下载内容。")
        data = self.download(url, size, timeout=60)
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest[7:]:
            raise RuntimeError("官方 checker 资产长度或 SHA256 校验失败。")
        with tempfile.TemporaryDirectory(prefix="reality-route-check-") as temporary:
            directory = Path(temporary)
            directory.chmod(0o700)
            archive = directory / "checker.tar.gz"
            archive.write_bytes(data)
            with tarfile.open(archive, "r:gz") as package:
                members = [item for item in package.getmembers() if item.isfile() and
                           item.name == name[:-7] + "/sing-box"]
                if len(members) != 1 or not 0 < members[0].size <= 200 * 1024 * 1024:
                    raise RuntimeError("官方 checker 压缩包中的二进制路径或长度异常。")
                source = package.extractfile(members[0])
                if source is None:
                    raise RuntimeError("官方 checker 压缩包缺少二进制。")
                binary = directory / "sing-box"
                with source, binary.open("wb") as output:
                    shutil.copyfileobj(source, output)
                binary.chmod(0o700)
            if not self.checker_version(binary, version):
                raise RuntimeError("校验后的 checker 自报版本仍不匹配。")
            yield binary

    def syntax_check(self, binary, plan, seeds, folder):
        for tag, seed in seeds.items():
            output = folder / (tag + ".decoded.json")
            self.run([binary, "rule-set", "decompile", "--output", output, seed], quiet=True, timeout=30)
            if not output.is_file() or output.is_symlink():
                raise RuntimeError("checker 未输出规则集解析结果。")
            output.chmod(0o600)
            decoded = json.loads(output.read_text("utf-8"))
            if not isinstance(decoded, dict) or not isinstance(decoded.get("rules"), list) or not decoded["rules"]:
                raise RuntimeError("中国规则集为空或无法解码；未保存配置。")
        fragment = folder / "route-syntax-fragment.json"
        private_json(fragment, syntax_fragment(plan))
        self.run([binary, "check", "-c", fragment], quiet=True, timeout=30)
        self.say("新增路由/DNS片段和实际 SRS 内容已通过同版本 checker；这不是数据库合成的完整核心预检。")

    def show_plan(self, plan, folder, stamp):
        params = plan["parameters"]
        self.say("\n即将写入的 S-UI 中国目的地路由计划：")
        self.say("  所选入站：" + ", ".join(map(clean_label, params["inbound_tags"])))
        self.say("  精确检测域名（仅 80/443，放在 sniff 和拒绝规则前）：" + ", ".join(params["probe_domains"]))
        self.say("  检测及规则下载出站：" + clean_label(params["probe_outbound"]))
        self.say("  顺序：显式检测域名 → sniff → 中国域名拒绝 → 原 DNS 策略解析 → 中国 IP 拒绝 → 原路由。")
        self.say("  中国 IP 规则覆盖 IPv4/IPv6；混合解析结果中有中国地址可能使整次请求被拒绝。")
        self.say("  IP+嗅探域名不重新匹配检测例外；域名规则不能作为严格身份认证。")
        self.say("  私有备份、原配置和完整候选：" + str(folder))
        if stamp is None:
            self.say("  此面板未提供 configStamp：保存前会重读比对；无法承诺消除其他管理员的同时写入窗口。")

    def baseline(self, api, *, allow_stopped=False):
        status = core_status(api)
        if status["maintenance"] or (not status["running"] and not allow_stopped):
            raise RuntimeError("S-UI 核心未运行或处于维护模式；未强制启用核心或保存配置。")
        def measured(value):
            return dict(value, when=self.clock().isoformat(), monotonic=self.monotonic(), boot_id=self.boot_id())
        if not status["running"]:
            return measured(status)
        # 秒级 Uptime 在刚启动时不足以分辨重建，先等它超过观测误差。
        for _ in range(5):
            if status["uptime"] >= 3:
                return measured(status)
            self.sleep(1)
            status = core_status(api)
            if not status["running"] or status["maintenance"]:
                raise RuntimeError("核心在保存前改变状态，未提交配置。")
        raise RuntimeError("核心 Uptime 无法形成有效基线，未提交配置。")

    def _save(self, api, config, stamp):
        form = {"object": "config", "action": "set",
                "data": json.dumps(config, ensure_ascii=False, allow_nan=False)}
        if stamp is not None:
            form["configBase"] = stamp
        # 仅调用一次，绝不使用 object=settings 的 protected config键。
        api.request("save", form)

    def observe(self, api, receipt, *, seconds=40):
        """保存回读 + 实际重建证据；超时/旧核心运行一律返回未确认。"""
        target = receipt["target_hash"]
        baseline = receipt["baseline"]
        measured_at = baseline.get("monotonic")
        if (isinstance(measured_at, bool) or not isinstance(measured_at, (int, float)) or
                not isinstance(baseline.get("boot_id"), str) or self.boot_id() != baseline["boot_id"]):
            # reboot 改变boot_id；不能拿上次启动的单调时钟数值确认本次
            # 重建，也不能以wall日期差猜测。保留pending供人工核对。
            return {"kind": "unknown", "snapshot": None, "status": None}
        deadline = self.monotonic() + seconds
        stopped = not baseline["running"]
        consecutive = 0
        last_status, last_snapshot = None, None
        while self.monotonic() <= deadline:
            try:
                snapshot = load_snapshot(api)
                last_snapshot = snapshot
                current = fingerprint(snapshot.config)
                if current != target:
                    if current != receipt["before_hash"]:
                        return {"kind": "conflict", "snapshot": snapshot, "status": last_status}
                    consecutive = 0
                else:
                    sampled_at = self.monotonic()
                    status = core_status(api)
                    last_status = status
                    if status["core_version"] != receipt["parameters"]["core_version"]:
                        return {"kind": "conflict", "snapshot": snapshot, "status": status}
                    if status["maintenance"]:
                        return {"kind": "maintenance", "snapshot": snapshot, "status": status}
                    if not status["running"]:
                        stopped = True
                        consecutive = 0
                    else:
                        elapsed = sampled_at - measured_at
                        # Linux同boot的monotonic可跨进程比较，NTP或人工
                        # 前/后调wall clock不会制造Uptime重置假阳性。
                        # 留2秒秒级采样裕量；wall UTC仅用于审计展示。
                        # sampled_at在请求状态之前取下界，不能把状态回包
                        # 的网络/调度延迟算进已报告的旧Uptime后制造重启。
                        reset = elapsed >= 0 and status["uptime"] + 2 < baseline["uptime"] + elapsed
                        if stopped or reset:
                            consecutive += 1
                            if consecutive >= 2:
                                return {"kind": "confirmed", "snapshot": snapshot, "status": status}
                        else:
                            consecutive = 0
            except NETWORK_ERRORS:
                consecutive = 0
                # 不能用早先一次 stopped 的旧样本，在最后几次API失败后
                # 猜测‘核心仍停止’并触发回滚。
                last_status = None
            if self.monotonic() >= deadline:
                break
            self.sleep(1)
        if (last_snapshot and fingerprint(last_snapshot.config) == target and last_status and
                not last_status["running"] and not last_status["maintenance"]):
            return {"kind": "stopped", "snapshot": last_snapshot, "status": last_status}
        return {"kind": "unknown", "snapshot": last_snapshot, "status": last_status}

    def complete(self, receipt, observation):
        receipt = copy.deepcopy(receipt)
        receipt.update(status=receipt.get("final_status", "active"), verified_at=self.clock().isoformat(),
                       observed_core=observation["status"])
        private_json(self.receipt_path, receipt)
        if receipt["status"] == "removed":
            self.say("已取消本脚本的中国目的地屏蔽；配置读回一致，并观察到核心重新启动。")
            self.say("仍被外来配置引用的依赖、规则种子和私有审计备份已保留。")
        else:
            self.say("S-UI base 配置已读回一致，并观察到核心重新启动；中国规则仅作用于所选代理入站。")
            self.say("请用客户端分别验证一个中国域名、中国 IPv4/IPv6 与检测域名；真实访问结果尚未自动测验。")
        return receipt

    def refresh_active(self, previous, plan, endpoint, service, api, snapshot, inventory, hashes):
        """完全no-op也同步同实例元数据；历史备份与未决审计字段保留。

        不发save、不强制核心重建。先再读实际配置、对象清单与运行状态，
        然后核对私有回执仍是本次读取的active版本，避免覆盖另一个intent。
        """
        if not previous or previous.get("status") not in ("active", "removed"):
            raise RuntimeError("无变更元数据同步仅适用于同实例的 active 回执，不能改写未决 intent。")
        latest, current_inventory, current_core = load_snapshot(api), load_inventory(api), core_status(api)
        if (latest.config != snapshot.config or latest.stamp != snapshot.stamp or
                current_inventory != inventory or not current_core["running"] or current_core["maintenance"] or
                current_core["core_version"] != plan["parameters"]["core_version"]):
            raise RuntimeError("无变更复核时 S-UI 配置、对象或核心状态已改变，未同步旧元数据。")
        receipt = self.existing()
        if (receipt != previous or receipt.get("status") != previous["status"] or receipt.get("service") != service.unit or
                receipt.get("db_folder") != str(service.db_folder)):
            raise RuntimeError("路由回执已改变或属于另一实例，未覆盖新回执或未决 intent。")
        updated = copy.deepcopy(receipt)
        parameters = copy.deepcopy(updated.get("parameters", {}))
        managed = copy.deepcopy(updated.get("managed", {}))
        if not isinstance(parameters, dict) or not isinstance(managed, dict):
            raise RuntimeError("active 回执的参数或托管元数据格式异常。")
        parameters.update(copy.deepcopy(plan["parameters"]))
        managed.update(copy.deepcopy(plan["managed"]))
        updated.update(endpoint=asdict(endpoint), binary=str(service.binary), parameters=parameters,
                       managed=managed, seed_sha256=copy.deepcopy(hashes), target_hash=fingerprint(latest.config),
                       observed_core=current_core, verified_at=self.clock().isoformat())
        if "final_status" in plan:
            updated.update(status=plan["final_status"], final_status=plan["final_status"],
                           operation=plan.get("operation", "install"))
        private_json(self.receipt_path, updated)
        self.say("现有配置与计划完全相同，已同步当前入口、核心版本和核验元数据；无需保存或重建核心。")
        return updated

    def backup_config(self, receipt, name):
        folder = Path(receipt["backup"])
        _safe_parents(folder)
        try:
            folder.resolve().relative_to(self.paths.backups.resolve())
        except ValueError as error:
            raise RuntimeError("路由备份路径超出本脚本目录。") from error
        value = private_read(folder / name)
        if not isinstance(value, dict):
            raise RuntimeError("路由备份 JSON 不是对象。")
        return value

    def rollback(self, api, receipt):
        """只恢复本次 base config，并发修改后禁止回滚；不替换整个数据库。"""
        current = load_snapshot(api)
        if fingerprint(current.config) != receipt["target_hash"]:
            raise RuntimeError("配置已被并发修改，未执行回滚；保留私有备份及未决回执。")
        before = self.backup_config(receipt, "base-before.json")
        if fingerprint(before) != receipt["before_hash"]:
            raise RuntimeError("原配置备份指纹不一致，未执行回滚。")
        receipt = copy.deepcopy(receipt)
        baseline = self.baseline(api, allow_stopped=True)
        current = load_snapshot(api)
        if fingerprint(current.config) != receipt["target_hash"]:
            raise RuntimeError("配置在回滚基线采样期间被修改，未执行恢复请求。")
        receipt["status"] = "rollback-unconfirmed"
        receipt["rollback_baseline"] = baseline
        receipt["rollback_attempted_at"] = self.clock().isoformat()
        private_json(self.receipt_path, receipt)
        try:
            self._save(api, before, current.stamp)
        except NETWORK_ERRORS:
            pass  # 可能已提交，必须读回，不能再发第二次恢复请求。
        original_target = receipt["target_hash"]
        reverse = copy.deepcopy(receipt)
        reverse["target_hash"], reverse["before_hash"] = receipt["before_hash"], original_target
        # 采真实恢复前状态；候选核心可能已被watchdog拉起，不能强制写
        # false/0 后把仅DB恢复但旧核心一直运行误判成恢复已生效。
        reverse["baseline"] = baseline
        observed = self.observe(api, reverse, seconds=30)
        if observed["kind"] != "confirmed":
            raise RuntimeError("局部恢复结果未确认；保留备份和 rollback-unconfirmed 回执，未重发恢复请求。")
        previous = self.backup_config(receipt, "receipt-before.json")
        if previous:
            private_json(self.receipt_path, previous)
        else:
            # 无旧托管配置时恢复为空 active 回执不可用，移走至私有备份
            # 留审计记录；不会删除面板数据或任何原生功能。
            destination = Path(receipt["backup"]) / "rolled-back-receipt.json"
            os.replace(self.receipt_path, destination)
            _sync_directory(destination.parent)
            _sync_directory(self.receipt_path.parent)
        raise RuntimeError("新核心未成功运行，已恢复本次修改前的 base 配置并观察到核心启动；原数据库和用户数据保留。")

    def resume_pending(self, api, receipt):
        """重跑先处理原 intent；不能把结果未知当作从未保存后重复写入。"""
        if receipt["status"] == "rollback-unconfirmed":
            raise RuntimeError("上次局部恢复结果未确认；请先核对私有备份和核心日志，脚本未重发任何写入。")
        self.say("发现上次未决配置请求，先只读核验原操作，不提交新配置…")
        candidate = self.backup_config(receipt, "base-candidate.json")
        if fingerprint(candidate) != receipt.get("target_hash"):
            raise RuntimeError("未决候选文件指纹异常。")
        observed = self.observe(api, receipt, seconds=15)
        if observed["kind"] == "confirmed":
            return self.complete(receipt, observed)
        if observed["kind"] == "stopped":
            self.rollback(api, receipt)
        raise RuntimeError("上次保存/重建仍未确认或配置已改变；未重发。请核对核心日志与私有候选：" + receipt["backup"])

    def submit_plan(self, api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,
                    *, hashes=None, prompt="确认保存以上路由配置"):
        """共用单次保存事务：候选先临时审核，确认默认 n，intent 早于 POST。

        安装、撤销与 YouTube 配置共用同一套 CAS、库存及回执复核和
        核心重建观察；请求结果未知只读重查，不把未知当作失败后重发。
        """
        if not self.host.confirm_yes_no(prompt):
            self.say("已取消；尚未保存 S-UI 配置，未创建操作备份，临时审核草稿随本项清理。")
            return None
        baseline = self.baseline(api)
        if baseline["core_version"] != initial["core_version"]:
            raise RuntimeError("核心版本在候选校验后改变，未保存旧版本计划。")
        latest = load_snapshot(api)
        if latest.config != snapshot.config or latest.stamp != snapshot.stamp or load_inventory(api) != inventory:
            raise RuntimeError("S-UI 配置或入站/出站已被并发修改，未提交旧计划。")
        self.other_pending(service)
        receipt = {"owner": OWNER, "schema": SCHEMA, "status": "pending", "feature": self.feature,
                   "operation": plan.get("operation", "install"), "final_status": plan.get("final_status", "active"),
                   "service": service.unit, "binary": str(service.binary), "db_folder": str(service.db_folder),
                   "endpoint": asdict(endpoint), "backup": str(folder),
                   "before_hash": fingerprint(snapshot.config), "target_hash": fingerprint(plan["config"]),
                   "baseline": baseline, "parameters": plan["parameters"], "managed": plan["managed"],
                   "seed_sha256": hashes or {}, "created_at": self.clock().isoformat()}
        if "former_managed" in plan:
            receipt["former_managed"] = copy.deepcopy(plan["former_managed"])
        if self.existing() != previous:
            raise RuntimeError("路由回执已被并发修改，未覆盖新回执或未决 intent，也未提交旧计划。")
        if not getattr(self.host, "SKIP_OPERATION_HISTORY", False):
            self.host.begin_sui_operation(self.paths, self.feature, service,
                                          config=snapshot.config, receipt=previous)
        folder = self.promote_folder(folder)
        receipt["backup"] = str(folder)
        private_json(self.receipt_path, receipt)
        self.say("正在原生保存 base config，并等待核心重新启动的可观察证据…")
        response_unknown = False
        try:
            self._save(api, plan["config"], latest.stamp)
        except NETWORK_ERRORS:
            response_unknown = True
            self.say("保存响应未确认；正在只读核验，未重发请求。")
        observed = self.observe(api, receipt)
        if observed["kind"] == "confirmed":
            result = self.complete(receipt, observed)
            if response_unknown:
                self.say("虽然保存响应未收到，配置回读和核心重建证据已确认。")
            return result
        if observed["kind"] == "stopped":
            self.rollback(api, receipt)
        raise RuntimeError("配置保存或核心重建未能确认；保留 pending 回执，不重发、不重启整个面板。核对：" + str(folder))

    def remove(self, settings, args):
        try:
            return self._remove(settings, args)
        finally:
            self.cleanup_drafts()

    def _remove(self, settings, args):
        """撤销仅本功能的当前托管块；后续手工配置和 YouTube 块均保留。"""
        with self.shared_lock():
            previous, service, endpoint, api = self.connect(args)
            if previous and previous["status"] not in ("active", "removed"):
                return self.resume_pending(api, previous)
            self.other_pending(service)
            snapshot, inventory, initial = load_snapshot(api), load_inventory(api), core_status(api)
            if not initial["running"] or initial["maintenance"]:
                raise RuntimeError("核心未运行或处于维护模式，尚未撤销任何规则。")
            if not previous:
                self.say("未找到本脚本的回国屏蔽回执；未删除可能由管理员创建的规则。")
                return None
            ownership_previous = reactivated_receipt(snapshot.config, previous)
            if ownership_previous["status"] == "removed":
                managed = removed_dependencies(snapshot.config, previous)
                plan = {"config": snapshot.config, "managed": managed,
                        "parameters": dict(previous["parameters"], core_version=initial["core_version"])}
                return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory,
                                           previous.get("seed_sha256", {}))
            plan = build_removal_plan(snapshot.config, ownership_previous, initial["core_version"])
            folder = self.folder()
            private_json(folder / "base-before.json", snapshot.config)
            private_json(folder / "receipt-before.json", previous)
            private_json(folder / "base-candidate.json", plan["config"])
            private_json(folder / "managed-block.json", plan["managed"])
            self.binder.official_backup(service, folder)
            self.say("即将取消当前可证明归属的五条中国目的地屏蔽规则，保留全部外来规则及其顺序。")
            if plan["managed"]["rule_sets"] or plan["managed"]["dns_servers"]:
                self.say("仍被其他配置引用的自有规则集或 local DNS 将保留。")
            self.say("完整候选与原生数据库备份：" + str(folder))
            return self.submit_plan(api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,
                                    hashes=previous.get("seed_sha256", {}), prompt="确认取消本脚本的回国流量屏蔽")

    def setup(self, settings, args):
        try:
            return self._setup(settings, args)
        finally:
            self.cleanup_drafts()

    def _setup(self, settings, args):
        """完成计划、规则数据校验及私有备份后，交互确认是最后一步。"""
        with self.shared_lock():
            previous, service, endpoint, api = self.connect(args)
            if previous and previous["status"] not in ("active", "removed"):
                return self.resume_pending(api, previous)
            self.other_pending(service)
            snapshot, inventory = load_snapshot(api), load_inventory(api)
            initial = core_status(api)
            if not initial["running"] or initial["maintenance"]:
                raise RuntimeError("核心未运行或处于维护模式；尚未写入配置。")
            ownership_previous = reactivated_receipt(snapshot.config, previous)
            preferences = ownership_previous
            if ownership_previous and ownership_previous["status"] == "active":
                # 交互默认值来自当前可证明的块；回执只提供历史所有权，
                # 不让旧出站tag或旧检测域名覆盖管理员已经修改的实际值。
                current = live_managed_block(snapshot.config, ownership_previous)
                probe = current["rules"][0]
                preferences = copy.deepcopy(ownership_previous)
                values = copy.deepcopy(preferences.get("parameters", {}))
                if not isinstance(values, dict):
                    raise RuntimeError("active 回执参数格式异常，未生成更新候选。")
                values.update(probe_outbound=probe["outbound"], probe_domains=probe["domain"])
                if isinstance(values["probe_domains"], str):
                    values["probe_domains"] = [values["probe_domains"]]
                preferences["parameters"] = values
            tags, outbound, domains = self.selection(args, inventory, preferences)
            folder = self.folder()
            private_json(folder / "base-before.json", snapshot.config)
            private_json(folder / "receipt-before.json", previous or {})
            self.say("正在备份 S-UI 原生数据库并下载中国域名/IP规则集…")
            self.binder.official_backup(service, folder)
            seeds, hashes, initial_paths = {}, {}, {}
            for tag, url in RULE_URLS.items():
                data = self.download(url, 4 * 1024 * 1024)
                seed, digest = install_seed(self.seed_folder, tag, data)
                if service.user not in ("root", "0"):
                    readable = self.run(["runuser", "-u", service.user, "--", "test", "-r", seed],
                                        check=False, quiet=True, timeout=10)
                    if readable.returncode:
                        raise RuntimeError("S-UI 服务用户不能读取规则种子；未放宽私有配置权限或保存配置。")
                seeds[tag], hashes[tag] = seed, digest
                # 隔离测试 root 路径不能写入生产配置；生产 root=/ 时一致。
                relative = seed.relative_to(self.paths.root)
                initial_paths[tag] = "/" + relative.as_posix()
            plan = build_plan(snapshot.config, tags, outbound, initial["core_version"], previous=ownership_previous,
                              probe_domains=domains, initial_paths=initial_paths)
            if previous and previous["status"] == "removed" and ownership_previous["status"] == "active":
                plan["final_status"] = "active"
            private_json(folder / "base-candidate.json", plan["config"])
            private_json(folder / "managed-block.json", plan["managed"])
            # 隔离测试中仅片段的 initial_path 指向测试根，实际候选仍是Linux绝对路径。
            checked_plan = copy.deepcopy(plan)
            for item in checked_plan["managed"]["rule_sets"]:
                item["initial_path"] = str(seeds[item["tag"]])
            with self.matching_checker(args, initial["core_version"]) as binary:
                self.syntax_check(binary, checked_plan, seeds, folder)
            self.show_plan(plan, folder, snapshot.stamp)
            if plan["config"] == snapshot.config:
                return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory, hashes)
            return self.submit_plan(api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,
                                    hashes=hashes)
