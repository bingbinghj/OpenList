#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S-UI 服务端 YouTube/Music 域名路由；独立回执，可从实时配置撤销。

GUARD_MODULE 由 manager 显式注入，单文件部署也使用相同的保存事务。
使用上游 Music、YouTube 各一套规则集，Music 优先，另保留 sniff。
旧版内联规则块只能凭原私有回执证明归属后，
在候选审核和 y/n 确认事务内迁移，不能静默移除或接管手工规则。
"""
from __future__ import annotations

from collections import Counter
import copy


guard = GUARD_MODULE
LAYOUT = "senshinya-youtube-v1"
MUSIC_TAG = "reality-site-youtube-music"
YOUTUBE_TAG = "reality-site-youtube"
UPSTREAM_BASE = "https://raw.githubusercontent.com/senshinya/singbox_ruleset/main/rule/"
RULE_URLS = {
    MUSIC_TAG: UPSTREAM_BASE + "YouTubeMusic/YouTubeMusic.srs",
    YOUTUBE_TAG: UPSTREAM_BASE + "YouTube/YouTube.srs",
}
# 内联域名仅用于识别本脚本的历史回执，绝不生成新版路由。
LEGACY_MUSIC = ("music.youtube.com",)
LEGACY_SHARED = ("youtubei.youtube.com", "youtubei.googleapis.com", "youtube.googleapis.com",
                 "yt3.ggpht.com", "yt4.ggpht.com")
LEGACY_MEDIA = ("googlevideo.com", "ytimg.com")
LEGACY_YOUTUBE = ("youtube.com", "youtu.be", "youtube-nocookie.com")
# 用于诊断现有手工路由是否可能抢先命中，不作为新版规则的匹配数据。
MEDIA_SUFFIXES = ("youtu.be", "yt.be", "ggpht.com", "ggpht.cn", "ytimg.com", "video.google.com",
                  "gvt1.com", "gvt2.com", "googlevideo.com", "withyoutube.com")
PROXY_OUTBOUND_TYPES = frozenset(("socks", "http", "shadowsocks", "vmess", "vless", "trojan",
                                 "hysteria", "hysteria2", "tuic", "wireguard", "ssh", "tor",
                                 "anytls", "shadowtls", "naive"))


def _names(value):
    return [value] if isinstance(value, str) else value if isinstance(value, list) else []


def _scope_matches(rule, inbound_tags):
    # 无作用域或反向匹配保守视为可能影响所选入站；不凭未知 logical
    # 条件宣称“肯定不匹配”后越过已有安全策略。
    scope = guard._inbound_scope(rule)
    return rule.get("invert", False) or scope is None or bool(set(scope).intersection(inbound_tags))


def _dns_only(rule):
    return set(_names(rule.get("protocol"))) == {"dns"} and not rule.get("invert", False)


def _is_route(rule):
    return rule.get("action", "route" if "outbound" in rule else "") == "route"


def _media_overlap(rule):
    """仅对明确的精确域名/后缀证明不重叠；未知 matcher 保守报告冲突。"""
    if _dns_only(rule):
        return False
    if rule.get("invert") or rule.get("type") == "logical" or any(
            key in rule for key in ("domain_keyword", "domain_regex", "rule_set", "ip_cidr", "ip_is_private")):
        return True
    domains, suffixes = _names(rule.get("domain")), _names(rule.get("domain_suffix"))
    if not domains and not suffixes:
        return True
    for name in domains:
        if not isinstance(name, str):
            return True
        name = name.lower().rstrip(".")
        if "youtube" in name or any(name == suffix or name.endswith("." + suffix) for suffix in MEDIA_SUFFIXES):
            return True
    for suffix in suffixes:
        if not isinstance(suffix, str):
            return True
        suffix = suffix.lower().strip(".")
        if "youtube" in suffix or any(suffix == other or suffix.endswith("." + other) or other.endswith("." + suffix)
                                      for other in MEDIA_SUFFIXES):
            return True
    return False


def _role(rule, role, scope):
    """固定匹配范围和入站身份，只允许出站值及 sniff 参数手工编辑。"""
    if not isinstance(rule, dict) or guard._inbound_scope(rule) != scope:
        return False
    if role == "sniff":
        return (rule.get("action") == "sniff" and {"inbound", "action"} <= set(rule) and
                set(rule) <= {"inbound", "action", "sniffer", "timeout"})
    try:
        guard.valid_tag(rule.get("outbound"))
    except ValueError:
        return False
    expected = {"inbound", "action", "outbound"}
    if role in ("music", "youtube"):
        return (set(rule) == expected | {"rule_set"} and rule.get("action") == "route" and
                guard._one_rule_set(rule, MUSIC_TAG if role == "music" else YOUTUBE_TAG))
    domain, suffix = {
        "inline-music": (LEGACY_MUSIC, ()),
        "inline-shared": (LEGACY_SHARED, LEGACY_MEDIA),
        "inline-youtube": ((), LEGACY_YOUTUBE),
        "inline-combined": (LEGACY_SHARED, LEGACY_YOUTUBE + LEGACY_MEDIA),
    }[role]
    if domain:
        expected.add("domain")
    if suffix:
        expected.add("domain_suffix")
    ordered = lambda values: sorted(values) if all(isinstance(value, str) for value in values) else None
    return (set(rule) == expected and rule.get("action") == "route" and
            ordered(_names(rule.get("domain"))) == sorted(domain) and
            ordered(_names(rule.get("domain_suffix"))) == sorted(suffix))


def _definition(tag, detour):
    return {"type": "remote", "tag": tag, "format": "binary", "url": RULE_URLS[tag],
            "update_interval": "1d", "http_client": {"detour": guard.valid_tag(detour)}}


def _definitions_index(items):
    if not isinstance(items, list):
        raise RuntimeError("YouTube 回执的规则集列表不兼容。")
    indexed = {}
    for item in items:
        try:
            tag = item["tag"]
            if tag in indexed or item != _definition(tag, item["http_client"]["detour"]):
                raise ValueError("Unexpected rule set.")
        except (KeyError, TypeError, ValueError):
            raise RuntimeError("YouTube 回执的规则集名称、下载路径或选项不兼容。") from None
        indexed[tag] = item
    return indexed


def _block_roles(managed):
    """同时识别新旧完整块，不按单个域名或 tag 猜测所有权。"""
    if (not isinstance(managed, dict) or managed.get("dns_servers") != [] or
            not isinstance(managed.get("rules"), list) or not managed["rules"] or
            not all(isinstance(rule, dict) for rule in managed["rules"])):
        raise RuntimeError("YouTube 回执缺少完整的业务及辅助规则块，未猜测删除对象。")
    count, layout = len(managed["rules"]), managed.get("layout")
    if layout == LAYOUT and count == 3 and set(_definitions_index(managed.get("rule_sets"))) == set(RULE_URLS):
        roles = ("sniff", "music", "youtube")
    elif managed.get("rule_sets") == [] and count == 4 and layout is None:
        roles = ("sniff", "inline-music", "inline-shared", "inline-youtube")
    elif managed.get("rule_sets") == [] and count == 3 and layout in (None, "music-youtube-v2"):
        roles = ("sniff", "inline-music", "inline-combined")
    else:
        raise RuntimeError("YouTube 回执的规则布局或版本异常，未猜测删除对象。")
    scope = guard._inbound_scope(managed["rules"][0])
    if scope is None or not all(_role(rule, role, scope) for rule, role in zip(managed["rules"], roles)):
        raise RuntimeError("YouTube 回执的域名范围或入站身份异常。")
    return roles, scope


def _live_definitions(route, expected):
    """管理员可引用本脚本的定义，但修改或重复同名定义后不再推断归属。"""
    index = _definitions_index(expected)
    rows = guard._array(route, "rule_set") if index else []
    for tag, saved in index.items():
        matches = [row for row in rows if tag in guard._tags(row)]
        if matches != [saved]:
            raise RuntimeError("YouTube 规则集 " + tag + " 已被修改、移除或重复，无法确认归属。")
    return copy.deepcopy(expected)


def _rule_markers(rules, roles, scope):
    """记录已经存在的同形手工规则，撤销后仍把新增/修改的部分旧块视为歧义。"""
    return Counter(guard.fingerprint(rule) for rule in rules
                   if any(_role(rule, role, scope) for role in roles[1:]))


def reactivated_receipt(config, previous):
    """新旧布局的撤销后回读；只恢复内存归属视图，原回执保留给提交前 CAS。

    只有完整块和依赖同时存在才能重新确认归属；部分恢复不能当作已停用。
    """
    if not previous or previous.get("status") != "removed":
        return previous
    former = previous.get("former_managed")
    roles, scope = _block_roles(former)
    expected = former["rules"]
    count = len(expected)
    rules = guard._array(guard._section(config, "route"), "rules")
    starts = [index for index in range(len(rules) - count + 1)
              if all(_role(rule, role, scope) for rule, role in zip(rules[index:index + count], roles))]
    if len(starts) > 1:
        raise RuntimeError("取消后发现多个恢复的旧完整块，归属歧义，未修改规则。")
    if starts:
        if rules[starts[0]:starts[0] + count] != expected:
            raise RuntimeError("取消后的历史规则已恢复但有编辑，无法证明完整归属。")
        active = copy.deepcopy(previous)
        active.update(status="active", managed=copy.deepcopy(former))
        live_block(config, active)
        return active
    remaining = former.get("remaining_markers", [])
    if not isinstance(remaining, list) or any(
            not isinstance(value, str) or not guard.re.fullmatch(r"[0-9a-f]{64}", value) for value in remaining):
        raise RuntimeError("YouTube 回执缺少可核验的撤销后规则边界。")
    if _rule_markers(rules, roles, scope) - Counter(remaining):
        raise RuntimeError("取消后发现部分恢复或编辑的历史规则，无法证明完整归属；未重复安装或误报已取消。")
    retained = previous.get("managed")
    if (not isinstance(retained, dict) or retained.get("rules") != [] or retained.get("dns_servers") != [] or
            any(item not in former["rule_sets"] for item in
                _live_definitions(guard._section(config, "route"), retained.get("rule_sets")))):
        raise RuntimeError("已取消的 YouTube 回执无法证明保留定义的归属。")
    return previous


def live_block(config, previous):
    """唯一完整新/旧块可移位；编辑模式只检查历史位置与未改变的前缀。"""
    if (not isinstance(previous, dict) or previous.get("owner") != guard.OWNER or
            previous.get("schema") != guard.SCHEMA or previous.get("feature") != "youtube"):
        raise RuntimeError("YouTube 回执归属或版本异常。")
    managed = previous.get("managed")
    roles, scope = _block_roles(managed)
    expected = managed["rules"]
    count = len(expected)
    route = guard._section(config, "route")
    rules = guard._array(route, "rules")
    starts = [index for index in range(len(rules) - count + 1)
              if all(_role(rule, role, scope) for rule, role in zip(rules[index:index + count], roles))]
    if len(starts) > 1:
        raise RuntimeError("存在多个完整 YouTube 旧块，归属歧义，未删除任何规则。")
    if not starts:
        raise RuntimeError("YouTube 规则已被插入其他规则或改变身份，无法证明完整归属。")
    start = starts[0]
    if rules[start:start + count] != expected and (
            start != managed.get("rule_start") or guard.fingerprint(rules[:start]) != managed.get("prefix_hash")):
        raise RuntimeError("YouTube 规则同时移位并编辑，无法证明归属；保留现状并停止。")
    return {"rules": rules[start:start + count], "start": start, "legacy": managed.get("layout") != LAYOUT,
            "rule_sets": _live_definitions(route, managed["rule_sets"])}


def insertion_index(config, inbound_tags, *, cn_previous=None):
    """不越过中国屏蔽和前置 reject/DNS，只在普通路由之前加入新策略。"""
    rules = guard._array(guard._section(config, "route"), "rules")
    lower = 0
    if cn_previous and cn_previous.get("status") == "active":
        current = guard.live_managed_block(config, cn_previous)
        lower = max(current["rule_indices"]) + 1
    allowed = {"reject", "sniff", "resolve", "hijack-dns", "route-options"}
    # 不能在第一条普通 route 处直接结束扫描：它可能只匹配 example.com，
    # 后面却还有 private IP reject。提前加入媒体 Direct 会绕过原本可达的
    # 拒绝。以整份实时规则中最后一条适用保护为下界，再检查此前路由。
    for index, rule in enumerate(rules):
        if not _scope_matches(rule, inbound_tags):
            continue
        if rule.get("action") in allowed or _dns_only(rule):
            lower = max(lower, index + 1)
        elif not _is_route(rule):
            raise RuntimeError(f"第 {index + 1} 条路由动作无法安全判断插入位置；未修改其优先级。")
    for index, rule in enumerate(rules[:lower]):
        if _scope_matches(rule, inbound_tags) and _is_route(rule) and _media_overlap(rule):
            raise RuntimeError(f"第 {index + 1} 条前置 route 会抢先匹配 YouTube/Music；未越过已有拒绝、DNS 或中国屏蔽规则。")
    for index in range(lower, len(rules)):
        rule = rules[index]
        if not _scope_matches(rule, inbound_tags) or _dns_only(rule):
            continue
        if _is_route(rule):
            return index
    return len(rules)


def _replace_definitions(config, owned, desired):
    """只操作已证明归属的定义；被管理员引用的定义及其下载选项保持原样。"""
    existing, requested = _definitions_index(owned), _definitions_index(desired)
    if not existing and not requested:
        return []
    route = guard._section(config, "route")
    rows = guard._array(route, "rule_set")
    others = {**config, "route": {key: value for key, value in route.items() if key != "rule_set"}}
    actual = []
    for tag in RULE_URLS:
        matches = [index for index, row in enumerate(rows) if tag in guard._tags(row)]
        old, target = existing.get(tag), requested.get(tag)
        if old is None:
            if target is None:
                continue
            if matches or guard._contains_reference(others, tag):
                raise RuntimeError("YouTube 规则集 " + tag + " 已被其他配置占用，未接管。")
            rows.append(target)
        else:
            if len(matches) != 1 or rows[matches[0]] != old:
                raise RuntimeError("YouTube 规则集 " + tag + " 归属不明确，未改动。")
            # 读整个 base（包括 DNS、嵌套规则和其他规则集），避免撤销后悬空。
            foreign_definitions = [row for index, row in enumerate(rows) if index != matches[0]]
            if guard._contains_reference(others, tag) or guard._contains_reference(foreign_definitions, tag):
                target = old
            if target is None:
                rows.pop(matches[0])
            else:
                rows[matches[0]] = target
        if target is not None:
            actual.append(target)
    if rows:
        route["rule_set"] = rows
    else:
        route.pop("rule_set", None)
    config["route"] = route
    return copy.deepcopy(actual)


def actual_outbounds(rules):
    """按角色读取新旧布局，不依赖历史共享规则的出站。"""
    return rules[1]["outbound"], rules[-1]["outbound"]


def available_outbounds(inventory):
    enabled = [row for row in inventory["outbounds"] if row.get("enable", True)]
    direct = [row for row in enabled if row["type"] == "direct" and not row.get("detour")]
    return direct, [row for row in enabled if row in direct or row["type"] in PROXY_OUTBOUND_TYPES]


def validate_download_detours(definitions, inventory):
    direct, _ = available_outbounds(inventory)
    if any(item["http_client"]["detour"] not in {row["tag"] for row in direct} for item in definitions):
        raise RuntimeError("规则集下载使用的 Direct 已删除、停用或设置 detour；请检查出站后重选整组配置。")


def _managed_plan(config, rules, definitions, start, core_version):
    guard.canonical(config)
    direct, youtube = actual_outbounds(rules)
    return {"config": config, "managed": {"layout": LAYOUT, "rules": copy.deepcopy(rules),
            "rule_sets": definitions, "dns_servers": [], "rule_start": start,
            "prefix_hash": guard.fingerprint(config["route"]["rules"][:start])},
            "parameters": {"inbound_tags": list(dict.fromkeys(_names(rules[0]["inbound"]))),
                           "direct_outbound": direct, "youtube_outbound": youtube,
                           "core_version": str(core_version).lstrip("v")}}


def build_plan(config, inbound_tags, direct_outbound, youtube_outbound, core_version,
               *, previous=None, cn_previous=None, sniff=None, definitions=None, keep_position=False):
    """在实时配置上建立两条业务路由；入站探测仍是单独的辅助动作。"""
    guard.parse_version(core_version)
    tags = list(dict.fromkeys(guard.valid_tag(tag) for tag in inbound_tags))
    direct, youtube = guard.valid_tag(direct_outbound), guard.valid_tag(youtube_outbound)
    if not tags:
        raise ValueError("必须选择已启用代理入站、Music 的现有 Direct 和 YouTube 的现有出站。")
    result = copy.deepcopy(config)
    previous = reactivated_receipt(result, previous)
    route = guard._section(result, "route")
    old_rules = guard._array(route, "rules")
    current, owned = None, []
    if previous and previous.get("status") == "active":
        current = live_block(result, previous)
        del old_rules[current["start"]:current["start"] + len(current["rules"])]
        owned = current["rule_sets"]
    elif previous and previous.get("status") == "removed":
        owned = copy.deepcopy(previous["managed"]["rule_sets"])
    route["rules"] = old_rules
    result["route"] = route
    start = insertion_index(result, tags, cn_previous=cn_previous)
    if keep_position and current:
        old_start = current["start"]
        if old_start >= start and not any(
                _scope_matches(rule, tags) and _is_route(rule) and _media_overlap(rule)
                for rule in old_rules[start:old_start]):
            start = old_start
        elif not current["legacy"]:
            raise RuntimeError("当前 YouTube 规则位置与前置保护或手工路由冲突；请重配整组确认新位置。")
    if definitions is None:
        definitions = [_definition(tag, direct) for tag in RULE_URLS]
    if set(_definitions_index(definitions)) != set(RULE_URLS):
        raise RuntimeError("YouTube 新配置必须包含上游的两个规则集。")
    # 在插入自己的引用之前判定哪些规则集还被其他配置借用。
    applied_definitions = _replace_definitions(result, owned, definitions)
    helper = {"action": "sniff", "sniffer": ["http", "tls", "quic"]} if sniff is None else copy.deepcopy(sniff)
    helper["inbound"] = tags
    if not _role(helper, "sniff", tuple(sorted(tags))):
        raise RuntimeError("YouTube 入站探测动作不兼容。")
    # 两个规则固定按 Music → YouTube。上游 YouTube 也包含 music.youtube.com，
    # 不论先进入哪个菜单，都不能让它抢先命中；不添加独立媒体规则。
    rules = [helper,
             {"inbound": tags, "rule_set": [MUSIC_TAG], "action": "route", "outbound": direct},
             {"inbound": tags, "rule_set": [YOUTUBE_TAG], "action": "route", "outbound": youtube}]
    result["route"]["rules"] = old_rules[:start] + rules + old_rules[start:]
    return _managed_plan(result, rules, applied_definitions, start, core_version)


def build_app_update_plan(config, previous, app, outbound, core_version, *, cn_previous=None):
    """保留另一应用的实时出站与入站范围；仅旧布局需要迁移规则本身。"""
    guard.parse_version(core_version)
    if app not in ("youtube", "music"):
        raise ValueError("应用只接受 youtube 或 music。")
    target = guard.valid_tag(outbound)
    previous = reactivated_receipt(config, previous)
    if not previous or previous.get("status") != "active":
        raise RuntimeError("单应用局部更新需要已有且可证明归属的规则块。")
    current = live_block(config, previous)
    rules = current["rules"]
    direct, youtube = actual_outbounds(rules)
    if current["legacy"]:
        return build_plan(config, _names(rules[0]["inbound"]), target if app == "music" else direct,
                          target if app == "youtube" else youtube, core_version, previous=previous,
                          cn_previous=cn_previous, sniff=rules[0], keep_position=True)
    result = copy.deepcopy(config)
    all_rules = result["route"]["rules"]
    start = current["start"]
    del all_rules[start:start + len(rules)]
    tags = _names(rules[0]["inbound"])
    safe_start = insertion_index(result, tags, cn_previous=cn_previous)
    if start < safe_start or any(_scope_matches(rule, tags) and _is_route(rule) and _media_overlap(rule)
                                 for rule in all_rules[safe_start:start]):
        raise RuntimeError("当前 YouTube 规则位置与前置保护或手工路由冲突；请重配整组确认新位置。")
    rules[1 if app == "music" else -1]["outbound"] = target
    all_rules[start:start] = copy.deepcopy(rules)
    return _managed_plan(result, rules, current["rule_sets"], start, core_version)


def build_removal_plan(config, previous, core_version):
    guard.parse_version(core_version)
    current = live_block(config, previous)
    roles, scope = _block_roles(previous["managed"])
    result = copy.deepcopy(config)
    route = guard._section(result, "route")
    rules = guard._array(route, "rules")
    del rules[current["start"]:current["start"] + len(current["rules"])]
    route["rules"] = rules
    result["route"] = route
    retained = _replace_definitions(result, current["rule_sets"], [])
    former = {"rules": current["rules"], "rule_sets": current["rule_sets"], "dns_servers": []}
    markers = _rule_markers(rules, roles, scope)
    if markers:
        former["remaining_markers"] = sorted(markers.elements())
    if "layout" in previous["managed"]:
        former["layout"] = previous["managed"]["layout"]
    return {"config": result, "managed": {"rules": [], "rule_sets": retained, "dns_servers": []},
            "parameters": dict(previous["parameters"], core_version=str(core_version).lstrip("v")),
            "former_managed": former,
            "operation": "remove", "final_status": "removed"}


def syntax_fragment(managed):
    """验证规则集引用和 HTTP client 的 detour，不复制任何代理凭据。"""
    rules, sets = managed["rules"], managed["rule_sets"]
    tags = list(dict.fromkeys([rule["outbound"] for rule in rules if "outbound" in rule] +
                              [item["http_client"]["detour"] for item in sets]))
    return {"log": {"level": "error"}, "outbounds": [{"type": "direct", "tag": tag} for tag in tags],
            "route": {"rules": copy.deepcopy(rules), "rule_set": copy.deepcopy(sets)}}


class YouTubeRouter(guard.RouteGuard):
    """与中国屏蔽共享锁及提交观察，使用独立回执证明媒体规则归属。"""
    feature = "youtube"

    def __init__(self, deployment, host, **kwargs):
        super().__init__(deployment, host, **kwargs)
        self.receipt_path = self.paths.at("/var/lib/reality-site/s-ui-youtube.json")

    def china_receipt(self, service):
        path = self.paths.at("/var/lib/reality-site/s-ui-route-guard.json")
        if not path.exists() and not path.is_symlink():
            return None
        receipt = guard.private_read(path)
        if receipt.get("service") != service.unit or receipt.get("db_folder") != str(service.db_folder):
            return None
        return receipt

    def selection(self, args, inventory, previous, *, app=None, config=None, current=None):
        """首次建立完整块；已有块的单应用选择保留另一应用实时范围。

        单应用局部更新不能把入站回车全选结果套给另一应用。因此已有完整
        块时直接展示、保留其实时入站；首次配置仍使用原多选并支持回车全选。
        未被选择的应用出站若已失效，明确停止，不能自动改成另一条出口。
        """
        if app not in (None, "youtube", "music"):
            raise ValueError("应用只接受 youtube 或 music。")
        selectable = [row for row in inventory["inbounds"]
                      if row["type"] in guard.PROXY_TYPES and row.get("enable", True)]
        if not selectable:
            raise RuntimeError("没有可选的已启用代理入站。")
        given = getattr(args, "sui_inbound_tags", None)
        partial = app is not None and current is not None
        if partial:
            tags = list(dict.fromkeys(_names(current["rules"][0]["inbound"])))
            self.say("仅更新" + (" YouTube" if app == "youtube" else " YouTube Music") +
                     " 出站；保留实时入站范围：" + ", ".join(guard.clean_label(tag) for tag in tags))
            if given is not None:
                requested = list(dict.fromkeys(guard.valid_tag(value.strip())
                    for value in given.split(",") if value.strip()))
                if set(requested) != set(tags):
                    raise ValueError("单应用更新保留两条规则的现有入站范围；要更换入站请重配整组。")
        elif given is not None:
            tags = [guard.valid_tag(value.strip()) for value in given.split(",") if value.strip()]
        else:
            self.say("应用 YouTube/Music 分流的已启用代理入站：")
            for index, row in enumerate(selectable, 1):
                self.say(f"  {index}: {guard.clean_label(row['tag'])} / {guard.clean_label(row['type'])}")
            default = ",".join(str(index) for index in range(1, len(selectable) + 1))
            entered = self.host.ask("选择入站序号（回车全选，多个用逗号分隔）", default) or default
            if not guard.re.fullmatch(r"\d+(?:\s*,\s*\d+)*", entered):
                raise ValueError("入站多选仅接受本轮列表的数字序号。")
            indices = list(dict.fromkeys(int(value.strip()) for value in entered.split(",")))
            if any(value < 1 or value > len(selectable) for value in indices):
                raise ValueError("入站序号超出当前可选列表。")
            tags = [selectable[value - 1]["tag"] for value in indices]
        if not tags or not set(tags) <= {row["tag"] for row in selectable}:
            raise ValueError("所选入站不在当前已启用代理列表。")
        # direct 的非空 detour 表示仍经另一出站；不能以 type 或名称冒充
        # VPS 本机直连。YouTube 可选真实 Direct 或代理，代理的澳门出口
        # 位置无法由标签证明；最终保存仍需展示实际选择并经过 y/n 确认。
        direct_rows, youtube_rows = available_outbounds(inventory)
        if not partial and not direct_rows:
            raise RuntimeError("请先在 S-UI 出站管理创建已启用且无 detour 的 Direct（本台 VPS 直连）出站。")
        parameters = previous.get("parameters", {}) if previous else {}

        def choose(rows, argument, key, title):
            self.say(title + "：")
            for index, row in enumerate(rows, 1):
                self.say(f"  {index}: {guard.clean_label(row['tag'])} / {guard.clean_label(row['type'])}")
            supplied = getattr(args, argument, None)
            preferred = parameters.get(key)
            tags = {row["tag"] for row in rows}
            # 单选只有一个实时候选时可直接作为回车默认；多个候选只复用本轮
            # 核验仍存在的当前出站，不根据“澳门”等标签猜测哪条出口更合适。
            default = preferred if preferred in tags else rows[0]["tag"] if len(rows) == 1 else ""
            if supplied is not None:
                # 命令参数始终表示稳定 tag，不把纯数字 tag 当成当前列表序号。
                # 列表序号只用于交互，避免库存顺序变动改变非交互调用的含义。
                if supplied not in tags:
                    raise ValueError("必须明确选择本轮列出的一个现有出站 tag。")
                return supplied
            default_index = next((str(index) for index, row in enumerate(rows, 1)
                                  if row["tag"] == default), "")
            hint = ("回车采用 " + guard.clean_label(default)) if default else "多个候选须明确选择"
            entered = self.host.ask("选择出站序号或 tag（单选；" + hint + "）", default_index)
            entered = (entered or default_index).strip()
            # 使用序号作为交互默认，纯数字输入也始终按序号解释。即使某个
            # 实际 tag 本身是数字，仍能按其展示序号选择，不与默认 tag 混淆。
            if guard.re.fullmatch(r"\d+", entered):
                index = int(entered)
                if not 1 <= index <= len(rows):
                    raise ValueError("出站序号超出本轮可选列表。")
                return rows[index - 1]["tag"]
            if entered not in tags:
                raise ValueError("必须明确选择本轮列出的一个现有出站序号或 tag。")
            return entered

        if partial:
            direct, youtube = actual_outbounds(current["rules"])
            if app == "youtube":
                if direct not in {row["tag"] for row in direct_rows}:
                    raise RuntimeError("另一应用 Music 的实时出站已失效或不是无 detour 的 Direct；请先修复 Music，本轮未自动更改它。")
                self.say("保留 Music 的实时出站（本台 VPS 直连）：" + guard.clean_label(direct))
                youtube = choose(youtube_rows, "sui_youtube_outbound", "youtube_outbound",
                                 "选择 YouTube 出站（Direct 为本台 VPS 直连；代理需自行确认澳门出口）")
            else:
                if youtube not in {row["tag"] for row in youtube_rows}:
                    raise RuntimeError("另一应用 YouTube 的实时出站已失效；请先修复 YouTube，本轮未自动更改它。")
                self.say("保留 YouTube 的实时出站：" + guard.clean_label(youtube))
                if not direct_rows:
                    raise RuntimeError("没有可选的无 detour Direct，请先在 S-UI 创建 Music 使用的本机直连出站。")
                direct = choose(direct_rows, "sui_music_outbound", "direct_outbound", "选择 Music 的本台 VPS Direct 直连出站（无 detour）")
        else:
            if app == "youtube" and getattr(args, "sui_music_outbound", None) is None and len(direct_rows) == 1:
                direct = direct_rows[0]["tag"]
                self.say("首次配置：Music 使用本轮唯一的 Direct：" + guard.clean_label(direct) + "（本台 VPS 直连）")
            else:
                direct = choose(direct_rows, "sui_music_outbound", "direct_outbound", "选择 Music 的本台 VPS Direct 直连出站（无 detour）")
            if app == "music":
                self.say("首次建立两条规则，还需确认 YouTube 的出站；可选本机 Direct 或现有代理。")
                # 只有实际 final 已是有效 Direct/代理出站时才能预填；仍列出并请求
                # 单选，最终 y 确认会展示两个应用的完整首次配置。
                final = guard._section(config or {}, "route").get("final")
                if final in {row["tag"] for row in youtube_rows}:
                    parameters = dict(parameters, youtube_outbound=final)
                youtube = choose(youtube_rows, "sui_youtube_outbound", "youtube_outbound",
                                 "选择 YouTube 首次默认出站（Direct 为本台 VPS 直连；代理需自行确认澳门出口）")
            else:
                youtube = choose(youtube_rows, "sui_youtube_outbound", "youtube_outbound",
                                 "选择 YouTube 出站（Direct 为本台 VPS 直连；代理需自行确认澳门出口）")
        return list(dict.fromkeys(tags)), direct, youtube

    def complete(self, receipt, observation):
        receipt = copy.deepcopy(receipt)
        receipt.update(status=receipt.get("final_status", "active"), verified_at=self.clock().isoformat(),
                       observed_core=observation["status"])
        guard.private_json(self.receipt_path, receipt)
        if receipt["status"] == "removed":
            self.say("已取消本脚本的 YouTube/Music 配置，保留中国屏蔽及其他原路由；核心重建已确认。")
        else:
            self.say("YouTube/Music 路由已读回一致并确认核心重建。匹配顺序：Music → YouTube。")
        return receipt

    def setup(self, settings, args, *, remove=False):
        try:
            return self._setup(settings, args, remove=remove)
        finally:
            self.cleanup_drafts()

    def _setup(self, settings, args, *, remove=False):
        app = getattr(args, "sui_youtube_app", None)
        if app not in (None, "youtube", "music"):
            raise ValueError("应用只接受 youtube 或 music。")
        with self.shared_lock():
            previous, service, endpoint, api = self.connect(args)
            if previous and previous["status"] not in ("active", "removed"):
                return self.resume_pending(api, previous)
            self.other_pending(service)
            snapshot, inventory, initial = guard.load_snapshot(api), guard.load_inventory(api), guard.core_status(api)
            if not initial["running"] or initial["maintenance"]:
                raise RuntimeError("核心未运行或处于维护模式，尚未修改 YouTube 配置。")
            ownership_previous = reactivated_receipt(snapshot.config, previous)
            if remove:
                if not previous:
                    self.say("没有本脚本创建的 YouTube 回执，未删除管理员规则。")
                    return None
                if ownership_previous["status"] == "removed":
                    plan = {"config": snapshot.config, "managed": previous["managed"],
                            "parameters": dict(previous["parameters"], core_version=initial["core_version"])}
                    return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory, {})
                plan = build_removal_plan(snapshot.config, ownership_previous, initial["core_version"])
            else:
                preferences = ownership_previous
                current = None
                if ownership_previous and ownership_previous["status"] == "active":
                    current = live_block(snapshot.config, ownership_previous)
                    preferences = copy.deepcopy(ownership_previous)
                    live_music, live_youtube = actual_outbounds(current["rules"])
                    preferences["parameters"].update(direct_outbound=live_music, youtube_outbound=live_youtube)
                tags, direct, youtube = self.selection(args, inventory, preferences, app=app,
                                                       config=snapshot.config, current=current)
                china = self.china_receipt(service)
                if app is not None and current is not None:
                    plan = build_app_update_plan(snapshot.config, ownership_previous, app,
                        direct if app == "music" else youtube, initial["core_version"], cn_previous=china)
                else:
                    plan = build_plan(snapshot.config, tags, direct, youtube, initial["core_version"],
                                      previous=ownership_previous, cn_previous=china,
                                      sniff=current["rules"][0] if current else None)
                validate_download_detours(plan["managed"]["rule_sets"], inventory)
                if previous and previous["status"] == "removed" and ownership_previous["status"] == "active":
                    plan["final_status"] = "active"
            if plan["config"] == snapshot.config:
                return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory, {})
            folder = self.folder()
            guard.private_json(folder / "base-before.json", snapshot.config)
            guard.private_json(folder / "receipt-before.json", previous or {})
            guard.private_json(folder / "base-candidate.json", plan["config"])
            guard.private_json(folder / "managed-block.json", plan["managed"])
            self.binder.official_backup(service, folder)
            if remove:
                self.say("即将移除可证明归属的 YouTube/Music 规则与未被其他配置引用的定义。")
            else:
                checked = folder / "youtube-syntax-fragment.json"
                guard.private_json(checked, syntax_fragment(plan["managed"]))
                with self.matching_checker(args, initial["core_version"]) as binary:
                    self.run([binary, "check", "-c", checked], quiet=True, timeout=30)
                if current and current["legacy"]:
                    self.say("本次会把原内联规则迁为 senshinya 的两条规则，并保留 sniff 辅助。")
                if app is not None and current is not None:
                    self.say("保留另一应用的实时出站与现有入站范围。")
                self.say("1. YouTube Music：" + guard.clean_label(direct))
                self.say("2. YouTube：" + guard.clean_label(youtube))
                self.say("按上游规则集的域名/IP 匹配；Direct 指本台 VPS 出口。前置拒绝、DNS 和中国屏蔽仍优先。")
                self.say("两条路由与规则集定义已通过同版本 checker；真实媒体访问需要客户端验证。")
            self.say("完整候选与原生数据库备份：" + str(folder))
            if snapshot.stamp is None:
                self.say("面板无 configStamp：会保存前复核，但无法消除外部管理员同时写入的窗口。")
            return self.submit_plan(api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,
                                    prompt="确认取消 YouTube/Music 配置" if remove else "确认保存以上 YouTube/Music 路由")
