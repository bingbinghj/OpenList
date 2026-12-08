#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S-UI 服务端 YouTube/Music 域名路由；独立回执，可从实时配置撤销。

GUARD_MODULE 由 manager 显式注入，单文件部署也使用相同的保存事务。
服务端只知道目标域名/IP，不能可靠识别同设备上的 App。默认优先
Music：共享 API、图片与 googlevideo.com 媒体直连 VPS；部分普通
YouTube 视频因此也直连。此限制在最终保存前明确展示。
"""
from __future__ import annotations

import copy
from pathlib import Path


guard = GUARD_MODULE
MUSIC_DOMAINS = ("music.youtube.com",)
SHARED_DOMAINS = ("youtubei.youtube.com", "youtubei.googleapis.com", "youtube.googleapis.com",
                  "yt3.ggpht.com", "yt4.ggpht.com")
SHARED_SUFFIXES = ("googlevideo.com", "ytimg.com")
YOUTUBE_SUFFIXES = ("youtube.com", "youtu.be", "youtube-nocookie.com")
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
            key in rule for key in ("domain_keyword", "domain_regex", "rule_set")):
        return True
    domains, suffixes = _names(rule.get("domain")), _names(rule.get("domain_suffix"))
    if not domains and not suffixes:
        return True
    exact = set(MUSIC_DOMAINS + SHARED_DOMAINS)
    media_suffixes = SHARED_SUFFIXES + YOUTUBE_SUFFIXES
    for name in domains:
        if not isinstance(name, str):
            return True
        name = name.lower().rstrip(".")
        if name in exact or any(name == suffix or name.endswith("." + suffix) for suffix in media_suffixes):
            return True
    for suffix in suffixes:
        if not isinstance(suffix, str):
            return True
        suffix = suffix.lower().strip(".")
        if any(name == suffix or name.endswith("." + suffix) for name in exact):
            return True
        if any(suffix == other or suffix.endswith("." + other) or other.endswith("." + suffix)
               for other in media_suffixes):
            return True
    return False


def _role(rule, role, scope):
    """固定域名范围和入站身份，只允许出站值及 sniff 参数的手工编辑。"""
    if not isinstance(rule, dict) or guard._inbound_scope(rule) != scope:
        return False
    if role == "sniff":
        return (rule.get("action") == "sniff" and {"inbound", "action"} <= set(rule) and
                set(rule) <= {"inbound", "action", "sniffer", "timeout"})
    expected = {"inbound", "action", "outbound"}
    domain = MUSIC_DOMAINS if role == "music" else SHARED_DOMAINS if role == "shared" else ()
    suffix = SHARED_SUFFIXES if role == "shared" else YOUTUBE_SUFFIXES if role == "youtube" else ()
    if domain:
        expected.add("domain")
    if suffix:
        expected.add("domain_suffix")
    try:
        guard.valid_tag(rule.get("outbound"))
    except ValueError:
        return False
    return (set(rule) == expected and rule.get("action") == "route" and
            set(_names(rule.get("domain"))) == set(domain) and
            set(_names(rule.get("domain_suffix"))) == set(suffix))


def live_block(config, previous):
    """唯一完整旧块可移位；编辑模式只检查历史位置与未改变的前缀。"""
    if (not isinstance(previous, dict) or previous.get("owner") != guard.OWNER or
            previous.get("schema") != guard.SCHEMA or previous.get("feature") != "youtube"):
        raise RuntimeError("YouTube 回执归属或版本异常。")
    managed = previous.get("managed")
    if (not isinstance(managed, dict) or managed.get("rule_sets") != [] or managed.get("dns_servers") != [] or
            not isinstance(managed.get("rules"), list) or len(managed["rules"]) != 4):
        raise RuntimeError("YouTube 回执缺少完整四规则块，未猜测删除对象。")
    expected = managed["rules"]
    scope = guard._inbound_scope(expected[0])
    roles = ("sniff", "music", "shared", "youtube")
    if scope is None or not all(_role(rule, role, scope) for rule, role in zip(expected, roles)):
        raise RuntimeError("YouTube 回执的域名范围或入站身份异常。")
    rules = guard._array(guard._section(config, "route"), "rules")
    starts = [index for index in range(max(0, len(rules) - len(expected) + 1))
              if rules[index:index + len(expected)] == expected]
    if len(starts) > 1:
        raise RuntimeError("存在多个完整 YouTube 旧块，归属歧义，未删除任何规则。")
    if starts:
        start = starts[0]
    else:
        start = managed.get("rule_start")
        if (isinstance(start, bool) or not isinstance(start, int) or start < 0 or start + 4 > len(rules) or
                guard.fingerprint(rules[:start]) != managed.get("prefix_hash") or
                not all(_role(rule, role, scope) for rule, role in zip(rules[start:start + 4], roles))):
            raise RuntimeError("YouTube 旧块已混插、移位并编辑或改变身份，无法证明归属；保留现状并停止。")
    return {"rules": copy.deepcopy(rules[start:start + 4]), "start": start}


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


def build_plan(config, inbound_tags, direct_outbound, youtube_outbound, core_version,
               *, previous=None, cn_previous=None):
    """纯函数；Music 与共享域名 Direct，普通 YouTube 域名走显式选中出站。"""
    guard.parse_version(core_version)
    tags = list(dict.fromkeys(guard.valid_tag(tag) for tag in inbound_tags))
    direct, youtube = guard.valid_tag(direct_outbound), guard.valid_tag(youtube_outbound)
    if not tags or direct == youtube:
        raise ValueError("必须选择代理入站以及两个不同的现有 Direct/澳门出站。")
    result = copy.deepcopy(config)
    previous = guard.reactivated_receipt(result, previous)
    route = guard._section(result, "route")
    old_rules = guard._array(route, "rules")
    if previous and previous.get("status") == "active":
        current = live_block(result, previous)
        del old_rules[current["start"]:current["start"] + 4]
        route["rules"] = old_rules
        result["route"] = route
    start = insertion_index(result, tags, cn_previous=cn_previous)
    rules = [{"inbound": tags, "action": "sniff", "sniffer": ["http", "tls", "quic"]},
             {"inbound": tags, "domain": list(MUSIC_DOMAINS), "action": "route", "outbound": direct},
             {"inbound": tags, "domain": list(SHARED_DOMAINS), "domain_suffix": list(SHARED_SUFFIXES),
              "action": "route", "outbound": direct},
             {"inbound": tags, "domain_suffix": list(YOUTUBE_SUFFIXES), "action": "route", "outbound": youtube}]
    route["rules"] = old_rules[:start] + rules + old_rules[start:]
    result["route"] = route
    guard.canonical(result)
    return {"config": result, "managed": {"rules": rules, "rule_sets": [], "dns_servers": [],
            "rule_start": start, "prefix_hash": guard.fingerprint(old_rules[:start])},
            "parameters": {"inbound_tags": tags, "direct_outbound": direct, "youtube_outbound": youtube,
                           "shared_policy": "direct", "core_version": str(core_version).lstrip("v")}}


def build_removal_plan(config, previous, core_version):
    guard.parse_version(core_version)
    current = live_block(config, previous)
    result = copy.deepcopy(config)
    route = guard._section(result, "route")
    rules = guard._array(route, "rules")
    del rules[current["start"]:current["start"] + 4]
    route["rules"] = rules
    result["route"] = route
    return {"config": result, "managed": {"rules": [], "rule_sets": [], "dns_servers": []},
            "parameters": dict(previous["parameters"], core_version=str(core_version).lstrip("v")),
            "former_managed": {"rules": current["rules"], "rule_sets": [], "dns_servers": []},
            "operation": "remove", "final_status": "removed"}


class YouTubeRouter(guard.RouteGuard):
    """与中国屏蔽共享锁/提交观察，用独立回执证明这四条规则的归属。"""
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

    def selection(self, args, inventory, previous):
        selectable = [row for row in inventory["inbounds"]
                      if row["type"] in guard.PROXY_TYPES and row.get("enable", True)]
        if not selectable:
            raise RuntimeError("没有可选的已启用代理入站。")
        self.say("应用 YouTube/Music 分流的已启用代理入站：")
        for index, row in enumerate(selectable, 1):
            self.say(f"  {index}: {guard.clean_label(row['tag'])} / {guard.clean_label(row['type'])}")
        given = getattr(args, "sui_inbound_tags", None)
        if given is not None:
            tags = [guard.valid_tag(value.strip()) for value in given.split(",") if value.strip()]
        else:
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
        # VPS 本机直连。澳门出口的位置无法由标签证明，必须显式选择。
        direct_rows = [row for row in inventory["outbounds"] if row["type"] == "direct" and not row.get("detour")]
        proxy_rows = [row for row in inventory["outbounds"] if row["type"] in PROXY_OUTBOUND_TYPES]
        if not direct_rows or not proxy_rows:
            raise RuntimeError("请先在 S-UI 出站管理创建无 detour 的 direct 与澳门代理出站。")
        parameters = previous.get("parameters", {}) if previous else {}

        def choose(rows, argument, key, title):
            self.say(title + "：")
            for row in rows:
                self.say("  " + guard.clean_label(row["tag"]) + " / " + guard.clean_label(row["type"]))
            supplied = getattr(args, argument, None)
            preferred = parameters.get(key)
            default = preferred if preferred in {row["tag"] for row in rows} else ""
            # 单选始终只选一个 tag；空值只可复用实时核验仍存在的旧值。
            value = supplied if supplied is not None else self.host.ask("选择一个现有出站 tag", default)
            if value not in {row["tag"] for row in rows}:
                raise ValueError("必须明确选择本轮列出的一个现有出站 tag。")
            return value

        direct = choose(direct_rows, "sui_music_outbound", "direct_outbound", "Music 使用的 VPS Direct 出站")
        youtube = choose(proxy_rows, "sui_youtube_outbound", "youtube_outbound", "YouTube 使用的澳门代理出站（请确认实际出口）")
        return list(dict.fromkeys(tags)), direct, youtube

    def complete(self, receipt, observation):
        receipt = copy.deepcopy(receipt)
        receipt.update(status=receipt.get("final_status", "active"), verified_at=self.clock().isoformat(),
                       observed_core=observation["status"])
        guard.private_json(self.receipt_path, receipt)
        if receipt["status"] == "removed":
            self.say("已取消本脚本的 YouTube/Music 配置，保留中国屏蔽及其他原路由；核心重建已确认。")
        else:
            self.say("YouTube/Music 路由已读回一致并确认核心重建。Music 和共享媒体优先 VPS Direct。")
            self.say("部分 YouTube 视频也会 Direct；域名规则不能准确区分同设备的两个 App。")
        return receipt

    def setup(self, settings, args, *, remove=False):
        with self.shared_lock():
            previous, service, endpoint, api = self.connect(args)
            if previous and previous["status"] not in ("active", "removed"):
                return self.resume_pending(api, previous)
            self.other_pending(service)
            snapshot, inventory, initial = guard.load_snapshot(api), guard.load_inventory(api), guard.core_status(api)
            if not initial["running"] or initial["maintenance"]:
                raise RuntimeError("核心未运行或处于维护模式，尚未修改 YouTube 配置。")
            ownership_previous = guard.reactivated_receipt(snapshot.config, previous)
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
                if ownership_previous and ownership_previous["status"] == "active":
                    current = live_block(snapshot.config, ownership_previous)
                    preferences = copy.deepcopy(ownership_previous)
                    preferences["parameters"].update(direct_outbound=current["rules"][1]["outbound"],
                                                      youtube_outbound=current["rules"][3]["outbound"])
                tags, direct, youtube = self.selection(args, inventory, preferences)
                plan = build_plan(snapshot.config, tags, direct, youtube, initial["core_version"],
                                  previous=ownership_previous, cn_previous=self.china_receipt(service))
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
                self.say("即将只移除当前可证明归属的四条 YouTube/Music 规则，保留全部其他配置。")
            else:
                fragment = {"log": {"level": "error"},
                            "outbounds": [{"type": "direct", "tag": tag} for tag in (direct, youtube)],
                            "route": {"rules": plan["managed"]["rules"]}}
                checked = folder / "youtube-syntax-fragment.json"
                guard.private_json(checked, fragment)
                with self.matching_checker(args, initial["core_version"]) as binary:
                    self.run([binary, "check", "-c", checked], quiet=True, timeout=30)
                self.say("Music 与共享 API/图片/googlevideo.com 媒体：" + guard.clean_label(direct))
                self.say("其余 youtube.com / youtu.be / youtube-nocookie.com：" + guard.clean_label(youtube))
                self.say("共享域名优先 Music 直连；部分 YouTube 视频也会直连，不能保证按 App 完全区分。")
                self.say("Direct 指本台 VPS 出口，已有前置拒绝/DNS/中国屏蔽规则继续生效。")
                self.say("四规则片段已通过同版本 checker；真实媒体访问需要客户端验证。")
            self.say("完整候选与原生数据库备份：" + str(folder))
            if snapshot.stamp is None:
                self.say("面板无 configStamp：会保存前复核，但无法消除外部管理员同时写入的窗口。")
            return self.submit_plan(api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,
                                    prompt="确认取消 YouTube/Music 配置" if remove else "确认保存以上 YouTube/Music 路由")
