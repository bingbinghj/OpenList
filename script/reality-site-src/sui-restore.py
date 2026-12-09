#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S-UI 四项功能的有限恢复；不回放整库、旧 base 或历史用户账本。

管理器显式注入 GUARD_MODULE / YOUTUBE_MODULE / BACKUP_MODULE。历史载荷
只能描述本功能的语义；API 地址、令牌和实例状态每次从当前机器重新发现。
RestoreCoordinator 负责展示、y/n、锁内重读、修改前备份及未知结果保护。
本模块不自行询问第二次确认、不执行旧脚本，也不在恢复时触发月度清零。
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
from dataclasses import asdict
import datetime
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile


guard = GUARD_MODULE
youtube = YOUTUBE_MODULE
backup = BACKUP_MODULE
OWNER = "reality-site-setup"
SCHEMA = 1
FEATURES = ("sui-cn-route", "sui-youtube", "sui-panel", "sui-monthly")
MONTHLY_KEYS = ("client_ids", "first_reset", "anchor_day", "anchor_time", "timezone", "reenable_disabled")
SEED_ROOT = PurePosixPath("/usr/local/share/reality-site/rule-sets")
MAX_PAYLOAD = 64 * 1024


class RestoreError(backup.BackupError):
    """证据不足时停止；异常文本不含 API 响应、令牌或用户协议凭据。"""


def _keys(value, expected, label):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise RestoreError(label + "字段不兼容；不采用旧整库或未声明的配置字段。")


def _text(value, label, maximum=4096):
    if (not isinstance(value, str) or len(value.encode("utf-8")) > maximum or
            any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value)):
        raise RestoreError(label + "为空、过长或含不允许的字符。")
    return value


def instance_identity(service):
    """只固定运行实例身份；PID 会在合法重建时变化，不能作为历史身份。"""
    return {"service": str(service.unit), "binary": str(service.binary), "db_folder": str(service.db_folder)}


def _instance(value):
    _keys(value, ("service", "binary", "db_folder"), "S-UI 实例")
    for key, item in value.items():
        if not _text(item, "S-UI 实例", 4096):
            raise RestoreError("S-UI 实例身份不完整。")
    if not re.fullmatch(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]*\.service", value["service"]):
        raise RestoreError("S-UI 服务名不是单个完整 systemd 服务名。")
    return copy.deepcopy(value)


def _listen(value):
    _text(value, "面板监听", 128)
    if value:
        try:
            parsed = ipaddress.ip_address(value)
        except ValueError:
            raise RestoreError("面板监听必须是 IP 或原生空值，不能是域名。") from None
        if parsed.is_multicast or getattr(parsed, "scope_id", None):
            raise RestoreError("面板监听不能使用组播或含 zone 的地址。")
    return value


def _loopback(value):
    if not value:
        return False
    parsed = ipaddress.ip_address(value)
    mapped = getattr(parsed, "ipv4_mapped", None)
    return parsed.is_loopback or bool(mapped and mapped.is_loopback)


def _seed_path(value):
    _text(value, "中国规则集种子路径", 512)
    path = PurePosixPath(value)
    if (path.parent != SEED_ROOT or str(path) != value or
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.srs", path.name)):
        raise RestoreError("规则种子必须是本脚本 share 目录内的单个 SRS 文件；不采用任意备份路径。")
    return value


def _rule_options(rule):
    """只接受已定位自有规则的原生标量选项，实际版本兼容性仍由 checker 验证。"""
    if "sniffer" in rule:
        sniffers = rule["sniffer"] if isinstance(rule["sniffer"], list) else [rule["sniffer"]]
        if not sniffers or any(not isinstance(item, str) or not re.fullmatch(r"[a-z0-9_-]{1,32}", item)
                               for item in sniffers):
            raise RestoreError("sniffer 参数格式不兼容。")
    if "timeout" in rule:
        value = rule["timeout"]
        if (not isinstance(value, str) or len(value) > 128 or
                not re.fullmatch(r"0|(?:\d+(?:\.\d+)?(?:ns|us|µs|ms|s|m|h))+", value)):
            raise RestoreError("规则 timeout 不是有效的有限时长文本。")
    for key in ("disable_cache", "disable_optimistic_cache", "no_drop"):
        if key in rule and not isinstance(rule[key], bool):
            raise RestoreError("规则布尔选项类型不兼容。")
    if "rewrite_ttl" in rule and (isinstance(rule["rewrite_ttl"], bool) or
                                  not isinstance(rule["rewrite_ttl"], int) or
                                  not 0 <= rule["rewrite_ttl"] < 2 ** 32):
        raise RestoreError("rewrite_ttl 范围不兼容。")
    for key in ("strategy", "method"):
        if key in rule and (not isinstance(rule[key], str) or not re.fullmatch(r"[a-z0-9_-]{1,64}", rule[key])):
            raise RestoreError("规则策略值格式不兼容。")
    if "server" in rule:
        guard.valid_tag(rule["server"])
    if "client_subnet" in rule:
        if not isinstance(rule["client_subnet"], str):
            raise RestoreError("client_subnet 必须是 CIDR 字符串。")
        try:
            ipaddress.ip_network(rule["client_subnet"], strict=False)
        except ValueError:
            raise RestoreError("client_subnet 格式不兼容。") from None


def _route_state(feature, state):
    if not isinstance(state, dict) or not isinstance(state.get("enabled"), bool):
        raise RestoreError("路由功能必须明确说明启用或停用。")
    if not state["enabled"]:
        _keys(state, ("enabled",), "已停用路由")
        return {"enabled": False}
    if feature == "sui-youtube":
        modern = "rule_sets" in state
        _keys(state, ("enabled", "rules", "rule_sets") if modern else ("enabled", "rules"), "已启用路由")
        try:
            youtube._block_roles({"rules": state["rules"], "rule_sets": state.get("rule_sets", []),
                                  "layout": youtube.LAYOUT if modern else None, "dns_servers": []})
        except RuntimeError as error:
            raise RestoreError(str(error)) from None
        for rule in state["rules"]:
            _rule_options(rule)
        return copy.deepcopy(state)
    _keys(state, ("enabled", "rules", "seed_paths"), "已启用路由")
    rules = state["rules"]
    roles = ("probe", "sniff", "cn-domain", "resolve", "cn-ip")
    if not isinstance(rules, list) or len(rules) != len(roles) or not all(isinstance(rule, dict) for rule in rules):
        raise RestoreError("恢复载荷不是本功能的完整有限规则块。")
    scope = guard._inbound_scope(rules[0])
    if scope is None:
        raise RestoreError("恢复规则缺少明确入站范围。")
    # 允许自定义检测域名；归属仍由私有回执和实时完整块证明。
    names = rules[0].get("domain", [])
    names = [names] if isinstance(names, str) else names
    if not isinstance(names, list):
        raise RestoreError("恢复的检测域名列表不兼容。")
    markers = [guard.valid_probe_domain(name) for name in names]
    for rule, role in zip(rules, roles):
        if not guard._guard_role(rule, role, scope=scope, probe_markers=markers):
            raise RestoreError("恢复规则超出本功能声明的域名、动作或入站范围。")
        _rule_options(rule)
    result = copy.deepcopy(state)
    _keys(state["seed_paths"], guard.RULE_URLS, "中国规则集种子")
    result["seed_paths"] = {tag: _seed_path(path) for tag, path in state["seed_paths"].items()}
    return result


def _monthly_parameters(values):
    _keys(values, MONTHLY_KEYS, "月度参数")
    ids = values["client_ids"]
    if (not isinstance(ids, list) or not ids or len(ids) > 1000 or len(set(ids)) != len(ids) or
            any(isinstance(item, bool) or not isinstance(item, int) or not 1 <= item < 2 ** 32 for item in ids)):
        raise RestoreError("月度用户 ID 列表不兼容。")
    day = values["anchor_day"]
    if isinstance(day, bool) or not isinstance(day, int) or not 1 <= day <= 31:
        raise RestoreError("月度日号须为 1～31。")
    if not isinstance(values["reenable_disabled"], bool):
        raise RestoreError("月度重新启用策略必须是布尔值。")
    for key in ("first_reset", "anchor_time", "timezone"):
        if not _text(values[key], "月度日期/时区", 128):
            raise RestoreError("月度日期/时区缺失。")
    try:
        datetime.datetime.fromisoformat(values["first_reset"])
        datetime.datetime.strptime(values["anchor_time"], "%H:%M:%S")
    except ValueError:
        raise RestoreError("月度日期或时刻格式错误。") from None
    return copy.deepcopy(values)


def validate_payload(payload, feature=None):
    """严格白名单；旧 base、数据库、endpoint、token、state 等字段都不进入恢复。"""
    try:
        if len(backup.canonical(payload)) > MAX_PAYLOAD:
            raise RestoreError("S-UI 功能快照过大。")
        _keys(payload, ("owner", "schema", "feature", "instance", "state"), "功能快照")
        if (payload["owner"] != OWNER or type(payload["schema"]) is not int or payload["schema"] != SCHEMA or
                payload["feature"] not in FEATURES or (feature is not None and payload["feature"] != feature)):
            raise RestoreError("功能快照所有权、版本或功能不匹配。")
        result = copy.deepcopy(payload)
        result["instance"] = _instance(payload["instance"])
        feature, state = payload["feature"], payload["state"]
        if feature in FEATURES[:2]:
            result["state"] = _route_state(feature, state)
        elif feature == "sui-panel":
            _keys(state, ("listen", "previous_listen"), "面板监听快照")
            result["state"] = {key: _listen(value) for key, value in state.items()}
        else:
            if not isinstance(state, dict) or not isinstance(state.get("configured"), bool):
                raise RestoreError("月度快照缺少明确安装状态。")
            _keys(state, ("configured", "timer_enabled", "parameters") if state["configured"] else
                  ("configured", "timer_enabled"), "月度快照")
            if not isinstance(state["timer_enabled"], bool) or (not state["configured"] and state["timer_enabled"]):
                raise RestoreError("月度调度状态不兼容。")
            if state["configured"]:
                result["state"]["parameters"] = _monthly_parameters(state["parameters"])
        return result
    except (TypeError, ValueError, KeyError, UnicodeError) as error:
        if isinstance(error, RestoreError):
            raise
        raise RestoreError("S-UI 功能快照类型或原生字段不兼容。") from None


def _route_option_summary(before, candidate):
    """确认页显示本次恢复的具体选项差异，避免只显示一个笼统的启用标题。"""
    if not candidate["state"]["enabled"]:
        return ()
    old = before["state"].get("rules", [])
    messages = []
    for index, rule in enumerate(candidate["state"]["rules"]):
        previous = old[index] if index < len(old) else {}
        for key in sorted(set(previous).union(rule)):
            if previous.get(key) == rule.get(key):
                continue
            encode = lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True)[:800]
            messages.append("第 " + str(index + 1) + " 条 " + key + "：" +
                            encode(previous.get(key)) + " → " + encode(rule.get(key)))
    return tuple(messages)


def _receipt_identity(receipt, service, *, feature=None):
    if receipt is None:
        return
    if (not isinstance(receipt, dict) or receipt.get("owner") != OWNER or
            receipt.get("service") != service.unit or receipt.get("db_folder") != str(service.db_folder) or
            ("binary" in receipt and receipt["binary"] != str(service.binary))):
        raise RestoreError("现有功能回执不是当前 S-UI 实例，不能猜测归属。")
    if feature is not None and (type(receipt.get("schema")) is not int or receipt.get("schema") != SCHEMA or
                                receipt.get("feature", "cn-route") != feature or
                                receipt.get("status") not in ("active", "removed")):
        raise RestoreError("现有路由操作未决或回执不兼容；恢复不会重发原请求。")
    if receipt.get("restore_status") not in (None, "active", "complete"):
        raise RestoreError("现有面板恢复未决；请先只读核验原请求，不能再发一次修改。")


def capture_payload(feature, *, service, config=None, receipt=None, panel_settings=None,
                    monthly_config=None, timer_enabled=None, **unused):
    """普通菜单修改前调用；只捕获当前已证明归属的有限设置，不创建目录。

    receipt 只是所有权凭据，路由内容来自最新 config；月度参数来自当前完整
    计划，是否有完整当前账本由调用者在 shared lock 内先验证。这里不接受
    历史用户对象、不复制令牌或整库；返回值可直接交给 BackupStore.create。
    """
    if unused:
        raise RestoreError("功能快照收到未声明参数。")
    result = {"owner": OWNER, "schema": SCHEMA, "feature": feature,
              "instance": instance_identity(service), "state": {}}
    if feature in FEATURES[:2]:
        _receipt_identity(receipt, service, feature="cn-route" if feature == "sui-cn-route" else "youtube")
        if not isinstance(config, dict):
            raise RestoreError("必须提供本轮实时读取的 base config。")
        reactivate = guard.reactivated_receipt if feature == "sui-cn-route" else youtube.reactivated_receipt
        current = reactivate(config, receipt)
        if current is None or current.get("status") == "removed":
            if current is not None and feature == "sui-cn-route":
                guard.removed_dependencies(config, current)
            result["state"] = {"enabled": False}
        else:
            block = guard.live_managed_block(config, current) if feature == "sui-cn-route" else youtube.live_block(config, current)
            result["state"] = {"enabled": True, "rules": copy.deepcopy(block["rules"])}
            if feature == "sui-cn-route":
                result["state"]["seed_paths"] = {item["tag"]: item.get("initial_path") for item in block["rule_sets"]}
            elif not block["legacy"]:
                result["state"]["rule_sets"] = copy.deepcopy(block["rule_sets"])
    elif feature == "sui-panel":
        _receipt_identity(receipt, service)
        if not isinstance(panel_settings, dict) or "webListen" not in panel_settings:
            raise RestoreError("没有读取当前 webListen，不能从旧面板回执猜测。")
        listen = _listen(panel_settings["webListen"])
        previous = receipt.get("previous_listen", listen) if receipt and _loopback(listen) else listen
        result["state"] = {"listen": listen, "previous_listen": _listen(previous)}
    elif feature == "sui-monthly":
        if not isinstance(timer_enabled, bool):
            raise RestoreError("必须读取当前 timer 启用状态。")
        if monthly_config is None:
            result["state"] = {"configured": False, "timer_enabled": timer_enabled}
        else:
            if monthly_config.get("owner") != OWNER or monthly_config.get("service") != service.unit:
                raise RestoreError("月度计划不是当前本脚本实例。")
            result["state"] = {"configured": True, "timer_enabled": timer_enabled,
                               "parameters": {key: copy.deepcopy(monthly_config.get(key)) for key in MONTHLY_KEYS}}
    return validate_payload(result, feature)


class ConfirmedHost:
    """局部代理：Coordinator 已确认的路由提交不再询问或重复创建普通备份。"""
    SKIP_OPERATION_HISTORY = True

    def __init__(self, host):
        self.host = host

    def __getattr__(self, name):
        return getattr(self.host, name)

    @staticmethod
    def confirm_yes_no(prompt, **kwargs):
        return True

    @staticmethod
    def backup_module():
        # 原生路由子材料必须使用 Coordinator 注入的同一 ContextVar，
        # 不能因为测试/单文件加载的模块名不同而漏掉本次材料的归属。
        return backup


class SuiRestorer:
    def __init__(self, deployment, host, args, *, binder=None, monthly=None, route_factory=None):
        self.deployment, self.host, self.args = deployment, host, args
        self.paths = deployment.paths
        self.binder = binder or host.SuiBinder(deployment)
        self.monthly = monthly or host.SuiMonthlyManager(deployment, binder=self.binder)
        self.route_factory = route_factory
        self.monthly_intent = self.paths.at("/var/lib/reality-site/s-ui-monthly-restore.json")

    @contextmanager
    def lock(self):
        # 直接使用共用 flock，不套 guard_existing/shared_lock 的锁外补查。
        # 恢复不能因释放锁而自行运行到期清零；原 timer 的日历调度仍存在。
        with self.monthly.lock():
            yield

    def _same_instance(self, payload, service):
        if payload["instance"] != instance_identity(service):
            raise RestoreError("所选备份不是当前服务、二进制和数据库目录；未恢复另一实例。")

    def _private_optional(self, path):
        if not path.exists() and not path.is_symlink():
            return None
        value = guard.private_read(path)
        if not isinstance(value, dict):
            raise RestoreError("现有 S-UI 私有回执不是对象。")
        return value

    def _pending_guard(self, service):
        panel = self._private_optional(self.paths.sui_panel)
        if panel is not None:
            _receipt_identity(panel, service)
        intent = self._private_optional(self.monthly_intent)
        if intent is not None:
            if (intent.get("owner") != OWNER or intent.get("instance") != instance_identity(service) or
                    intent.get("status") != "complete"):
                raise RestoreError("已有月度恢复未决或属于其他实例；保留当前账本，未执行新恢复。")
        for name in ("s-ui-route-guard.json", "s-ui-youtube.json"):
            value = self._private_optional(self.paths.at("/var/lib/reality-site/" + name))
            if value is not None:
                _receipt_identity(value, service, feature="cn-route" if "route-guard" in name else "youtube")

    def _router(self, feature):
        if self.route_factory is not None:
            router = self.route_factory(feature, ConfirmedHost(self.host))
        else:
            cls = guard.RouteGuard if feature == "sui-cn-route" else youtube.YouTubeRouter
            router = cls(self.deployment, ConfirmedHost(self.host), binder=self.binder, monthly=self.monthly)
        # 上游停止核心分支会尝试自动反向保存。本恢复操作只有一次提交：
        # core stopped 也留下 pending，不能绕过 Coordinator 再写完整 base。
        router.rollback = lambda *args, **kwargs: self._no_automatic_rollback()
        return router

    @staticmethod
    def _no_automatic_rollback():
        raise RestoreError("恢复后的核心未运行；保留当前快照及 pending 回执，未自动回放整个 base 或重发。")

    def _seeds(self, paths):
        files, hashes = {}, {}
        for tag, value in paths.items():
            file = self.paths.at(_seed_path(value))
            guard._safe_parents(file)
            if file.is_symlink() or not file.is_file():
                raise RestoreError("恢复所需的规则种子缺失；请先通过中国规则菜单校验规则集。")
            metadata = file.stat()
            if (metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o022 or metadata.st_nlink != 1 or
                    not 0 < metadata.st_size <= 4 * 1024 * 1024):
                raise RestoreError("当前规则种子不是 root 管理的有限普通文件。")
            files[tag], hashes[tag] = file, hashlib.sha256(file.read_bytes()).hexdigest()
        return files, hashes

    @staticmethod
    def _inventory_rules(feature, state, inventory):
        if not state["enabled"]:
            return
        selected = set(guard._inbound_scope(state["rules"][0]))
        allowed = {row["tag"] for row in inventory["inbounds"]
                   if row["type"] in guard.PROXY_TYPES and row.get("enable", True)}
        if not selected <= allowed:
            raise RestoreError("备份中的入站已删除或停用；未恢复失效范围。")
        if feature == "sui-youtube":
            music, video = youtube.actual_outbounds(state["rules"])
            direct_rows, video_rows = youtube.available_outbounds(inventory)
            if music not in {row["tag"] for row in direct_rows} or video not in {row["tag"] for row in video_rows}:
                raise RestoreError("备份引用的出站已删除、停用或类型不兼容；Music 需要无 detour 的 Direct，YouTube 可用 Direct 或代理。")
            return
        outbounds = {row["tag"]: row for row in inventory["outbounds"]}
        for rule in state["rules"]:
            if "outbound" in rule and rule["outbound"] not in outbounds:
                raise RestoreError("备份引用的出站已不存在；请先选择当前有效出站。")

    def _route_plan(self, source):
        feature = source["feature"]
        router = self._router(feature)
        previous, service, endpoint, api = router.connect(self.args)
        self._same_instance(source, service)
        self._pending_guard(service)
        router.other_pending(service)
        snapshot, inventory, core = guard.load_snapshot(api), guard.load_inventory(api), guard.core_status(api)
        if not core["running"] or core["maintenance"]:
            raise RestoreError("当前核心未运行或处于维护模式，未提交恢复。")
        before = capture_payload(feature, service=service, config=snapshot.config, receipt=previous)
        state = source["state"]
        self._inventory_rules(feature, state, inventory)
        reactivate = guard.reactivated_receipt if feature == "sui-cn-route" else youtube.reactivated_receipt
        ownership = reactivate(snapshot.config, previous)
        seeds, hashes = self._seeds(state["seed_paths"]) if feature == "sui-cn-route" and state["enabled"] else ({}, {})
        if not state["enabled"]:
            if ownership is not None and ownership.get("status") == "active":
                builder = guard.build_removal_plan if feature == "sui-cn-route" else youtube.build_removal_plan
                native = builder(snapshot.config, ownership, core["core_version"])
            else:
                native = {"config": copy.deepcopy(snapshot.config), "managed": copy.deepcopy(previous["managed"]) if previous else
                          {"rules": [], "rule_sets": [], "dns_servers": []}, "parameters": {}, "final_status": "removed"}
        else:
            rules = copy.deepcopy(state["rules"])
            tags = list(guard._inbound_scope(rules[0]))
            if feature == "sui-cn-route":
                base, lease = snapshot.config, ownership
                if lease is not None and lease.get("status") == "active":
                    # 先按实时引用剥离，再用 retained 依赖重建；外来规则借用
                    # 中国 tag/local DNS 时定义在最终候选中仍保留，不留悬空引用。
                    removed = guard.build_removal_plan(base, lease, core["core_version"])
                    base = removed["config"]
                    lease = dict(copy.deepcopy(lease), status="removed", managed=removed["managed"],
                                 former_managed=removed["former_managed"])
                domains = rules[0]["domain"] if isinstance(rules[0]["domain"], list) else [rules[0]["domain"]]
                native = guard.build_plan(base, tags, rules[0]["outbound"], core["core_version"], previous=lease,
                                          probe_domains=domains, initial_paths=state["seed_paths"])
                resolver = rules[3].get("server")
                if resolver == guard.DNS_TAG or resolver is None:
                    # 自有 local tag 是环境依赖，不让旧 DNS 选择替换管理员的
                    # 新 DNS router/final。源未指定外来解析器时跟随实时计划。
                    rules[3].pop("server", None)
                    if "server" in native["managed"]["rules"][3]:
                        rules[3]["server"] = native["managed"]["rules"][3]["server"]
                elif resolver not in {row.get("tag") for row in native["config"].get("dns", {}).get("servers", [])}:
                    raise RestoreError("备份引用的外来 DNS server 当前已不存在；未恢复悬空引用。")
                native["config"]["route"]["rules"][:5] = rules
                native["managed"]["rules"] = rules
            else:
                music, video = youtube.actual_outbounds(rules)
                native = youtube.build_plan(snapshot.config, youtube._names(rules[0]["inbound"]), music, video,
                                            core["core_version"], previous=ownership, cn_previous=router.china_receipt(service),
                                            sniff=rules[0], definitions=state.get("rule_sets"))
                youtube.validate_download_detours(native["managed"]["rule_sets"], inventory)
            native["final_status"] = "active"
        candidate_receipt = dict(previous or {}, owner=OWNER, schema=SCHEMA,
                                 feature="cn-route" if feature == "sui-cn-route" else "youtube",
                                 service=service.unit, binary=str(service.binary), db_folder=str(service.db_folder),
                                 status=native["final_status"], managed=native["managed"], parameters=native["parameters"])
        if "former_managed" in native:
            candidate_receipt["former_managed"] = native["former_managed"]
        candidate = capture_payload(feature, service=service, config=native["config"], receipt=candidate_receipt
                                    if previous is not None or state["enabled"] else None)
        identity = {"instance": instance_identity(service), "endpoint": asdict(endpoint), "stamp": snapshot.stamp,
                    "base_hash": guard.fingerprint(snapshot.config), "target_hash": guard.fingerprint(native["config"]),
                    "inventory_hash": guard.fingerprint(inventory), "receipt_hash": guard.fingerprint(previous),
                    "core_version": core["core_version"], "seed_sha256": hashes}
        action = "启用" if state["enabled"] else "取消"
        summary = [action + ("中国目的地屏蔽" if feature == "sui-cn-route" else "YouTube/Music 分流")]
        if state["enabled"]:
            summary.append("入站：" + ", ".join(guard.clean_label(tag) for tag in guard._inbound_scope(state["rules"][0])))
            if feature == "sui-cn-route":
                summary.append("检测出站：" + guard.clean_label(state["rules"][0]["outbound"]))
                summary.append("检测精确域名：" + ", ".join(state["rules"][0]["domain"] if isinstance(state["rules"][0]["domain"], list)
                                                     else [state["rules"][0]["domain"]]))
            else:
                music, video = youtube.actual_outbounds(candidate["state"]["rules"])
                summary.append("Music → YouTube，使用 senshinya 两套规则；出站：" +
                               guard.clean_label(music) + " / " + guard.clean_label(video))
        summary.append("按当前配置只重建本功能；其他规则、DNS 策略、出站和用户数据保留。")
        summary.extend(_route_option_summary(before, candidate))
        return backup.RestorePlan(before, candidate, tuple(summary), identity), (
            router, service, endpoint, api, snapshot, inventory, core, previous, native, seeds, hashes)

    def prepare_route(self, payload, feature):
        return self._route_plan(validate_payload(payload, feature))[0]

    def apply_route(self, plan):
        fresh, context = self._route_plan(validate_payload(plan.candidate))
        if fresh.fingerprint() != plan.fingerprint():
            raise RestoreError("写入前的实际配置或规则集再次变化，未提交旧恢复候选。")
        router = context[0]
        try:
            return self._apply_route_once(plan, context)
        finally:
            # 新管理器把 checker 候选放在 /run 草稿中，submit_plan 只有
            # 真正确认/CAS 后才提升为受保护的原生审计材料。任何异常也清草稿。
            cleanup = getattr(router, "cleanup_drafts", None)
            if cleanup is not None:
                cleanup()

    def _apply_route_once(self, plan, context):
        router, service, endpoint, api, snapshot, inventory, core, previous, native, seeds, hashes = context
        folder = router.folder()
        for name, value in (("base-before.json", snapshot.config), ("receipt-before.json", previous or {}),
                            ("base-candidate.json", native["config"]), ("managed-block.json", native["managed"])):
            guard.private_json(folder / name, value)
        if plan.candidate["state"]["enabled"]:
            with router.matching_checker(self.args, core["core_version"]) as binary:
                if plan.candidate["feature"] == "sui-cn-route":
                    checked = copy.deepcopy(native)
                    for item in checked["managed"]["rule_sets"]:
                        item["initial_path"] = str(seeds[item["tag"]])
                    # 允许源明确引用仍存在的外来解析器；片段用无凭据的
                    # dummy local 只验证 tag 引用，不复制原 HTTPS DNS 凭据。
                    resolver = checked["managed"]["rules"][3].get("server")
                    if resolver and resolver not in {item["tag"] for item in checked["managed"]["dns_servers"]}:
                        checked["managed"]["dns_servers"].append({"type": "local", "tag": resolver})
                    router.syntax_check(binary, checked, seeds, folder)
                else:
                    check_file = folder / "youtube-syntax-fragment.json"
                    guard.private_json(check_file, youtube.syntax_fragment(native["managed"]))
                    self.deployment.run([binary, "check", "-c", check_file], quiet=True, timeout=30)
            if plan.candidate["feature"] == "sui-cn-route" and self._seeds(plan.candidate["state"]["seed_paths"])[1] != hashes:
                raise RestoreError("checker 核验期间规则种子改变；未保存配置。")
        result = router.submit_plan(api, snapshot, inventory, core, native, previous, folder, service, endpoint,
                                    hashes=hashes, prompt="已确认的单次功能恢复")
        if not isinstance(result, dict) or result.get("status") != native["final_status"]:
            raise RestoreError("路由恢复尚未获得配置回读与核心重建证据。")
        return {"feature": plan.candidate["feature"], "verified": True, "target_hash": plan.identity["target_hash"]}

    def verify_route(self, plan, result):
        if not isinstance(result, dict) or result.get("verified") is not True:
            return False
        router = self._router(plan.candidate["feature"])
        receipt, service, _, api = router.connect(self.args)
        self._same_instance(plan.candidate, service)
        snapshot, core = guard.load_snapshot(api), guard.core_status(api)
        return (guard.fingerprint(snapshot.config) == plan.identity["target_hash"] and core["running"] and
                not core["maintenance"] and core["core_version"] == plan.identity["core_version"] and
                capture_payload(plan.candidate["feature"], service=service, config=snapshot.config, receipt=receipt) == plan.candidate)

    def _panel_plan(self, source):
        service = self.binder.discover_service(getattr(self.args, "sui_service", None))
        self._same_instance(source, service)
        self._pending_guard(service)
        previous = self._private_optional(self.paths.sui_panel)
        endpoint = self.binder.panel_endpoint(self.args, service)
        token = self.binder.access_token(self.args, service)
        options = {"ca_file": getattr(self.args, "sui_ca_file", None), "insecure": getattr(self.args, "sui_api_insecure", False)}
        api = self.binder.api_factory(endpoint, token, **options)
        settings = api.settings()
        if (endpoint.port != self.host.port(settings["webPort"]) or
                endpoint.path != self.host.sui_path(settings["webPath"])):
            raise RestoreError("当前地址不是该实例的原生面板端口/路径。")
        state = source["state"]
        desired = state["listen"]
        if desired not in ("", "0.0.0.0", "::") and str(ipaddress.ip_address(desired)) not in self.binder.local_addresses():
            raise RestoreError("备份中的具体面板监听 IP 当前不属于本机，未恢复失效地址。")
        before = capture_payload("sui-panel", service=service, panel_settings=settings, receipt=previous)
        # 公网监听本身即新的恢复基线；来源只有在关闭监听时才携带历史
        # previous_listen，不覆盖当前端口、路径、证书、订阅或账号设置。
        candidate = copy.deepcopy(source)
        if not _loopback(desired):
            candidate["state"]["previous_listen"] = desired
        monthly = self.monthly.existing()
        month_identity = None
        if monthly is not None:
            receipt = self.monthly.check_instance(monthly, service)
            ledger = self.monthly.existing_state(monthly)
            month_identity = {"config": guard.fingerprint(monthly), "ledger": guard.fingerprint(ledger),
                              "receipt": guard.fingerprint(receipt), "timer_enabled": self.monthly.timer_enabled()}
        identity = {"instance": instance_identity(service), "endpoint": asdict(endpoint),
                    "settings_hash": guard.fingerprint(settings), "receipt_hash": guard.fingerprint(previous),
                    "monthly": month_identity}
        label = lambda value: value or "空值（所有本机地址）"
        summary = ("面板监听：" + label(settings["webListen"]) + " → " + label(desired),
                   "后续启用时的监听基线：" + label(before["state"]["previous_listen"]) + " → " +
                   label(candidate["state"]["previous_listen"]),
                   "仅提交 webListen；原端口、路径、证书、账号、订阅和代理配置保留。",
                   "官方重建会短暂重建 Web、订阅和核心；未知响应只读核验，不重发。")
        return backup.RestorePlan(before, candidate, summary, identity), (service, endpoint, token, options, api, settings, previous)

    def prepare_panel(self, payload):
        return self._panel_plan(validate_payload(payload, "sui-panel"))[0]

    def apply_panel(self, plan):
        fresh, context = self._panel_plan(validate_payload(plan.candidate, "sui-panel"))
        if fresh.fingerprint() != plan.fingerprint():
            raise RestoreError("写入前的面板设置或月度账本改变，未提交旧恢复候选。")
        service, initial, token, options, api, settings, previous = context
        desired = plan.candidate["state"]["listen"]
        record = dict(previous or {}, owner=OWNER, service=service.unit, binary=str(service.binary),
                      db_folder=str(service.db_folder), previous_listen=plan.candidate["state"]["previous_listen"],
                      closed=_loopback(desired), endpoint=asdict(initial), restore_status="pending",
                      restore_before_listen=settings["webListen"], restore_target_listen=desired)
        # 私有 intent 先于唯一 save。响应丢失不能当作没有提交，核对时也
        # 不调用旧面板流程的整库恢复、反向 save 或第二次 restart。
        guard.private_json(self.paths.sui_panel, record)
        if settings["webListen"] != desired:
            try:
                api.save_panel_listen(desired)
            except guard.NETWORK_ERRORS:
                pass
            readback = api.settings()
            if readback.get("webListen") != desired:
                raise RestoreError("面板保存结果未知或被并发修改；保留 pending，未重发。")
            try:
                api.restart()
            except guard.NETWORK_ERRORS:
                pass
        # 监听生效前优先沿已核对的旧 socket 读取当前其他设置；SIGHUP
        # 已发生时再用目标设置推导端点，不根据旧备份回放端口或路径。
        current = dict(settings, webListen=desired)
        observed = None
        try:
            observed = api.settings()
        except guard.NETWORK_ERRORS:
            pass
        if observed is not None:
            if not isinstance(observed, dict) or observed.get("webListen") != desired:
                raise RestoreError("面板监听在重建时改变；保留 pending，未覆盖并发设置。")
            current = observed
        endpoint = self.binder.recovery_endpoint(current, initial)
        new_api = self.binder.api_factory(endpoint, token, **options)
        self.binder.wait_api(new_api, {"webListen": desired}, keys=("webListen",), listener_check=lambda:
                             self.binder.verify_panel_listener(service, endpoint.port, desired))
        actual = new_api.settings()
        endpoint = self.binder.recovery_endpoint(actual, endpoint)
        self.monthly.sync_endpoint(service, endpoint, token=token, announce=False)
        record.update(restore_status="active", endpoint=asdict(endpoint),
                      updated_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
        guard.private_json(self.paths.sui_panel, record)
        return {"feature": "sui-panel", "verified": True, "listen": desired}

    def verify_panel(self, plan, result):
        if not isinstance(result, dict) or result.get("verified") is not True:
            return False
        service = self.binder.discover_service(getattr(self.args, "sui_service", None))
        self._same_instance(plan.candidate, service)
        endpoint = self.binder.panel_endpoint(self.args, service)
        token = self.binder.access_token(self.args, service)
        api = self.binder.api_factory(endpoint, token, ca_file=getattr(self.args, "sui_ca_file", None),
                                      insecure=getattr(self.args, "sui_api_insecure", False))
        actual = api.settings()
        self.binder.verify_panel_listener(service, self.host.port(actual["webPort"]), plan.candidate["state"]["listen"])
        return capture_payload("sui-panel", service=service, panel_settings=actual,
                               receipt=self._private_optional(self.paths.sui_panel)) == plan.candidate

    def _timer_text(self, config):
        """只替换实际受管 timer 的 OnCalendar，保留其他手工 systemd 参数。"""
        path = self.paths.sui_monthly_timer
        self.host.guarded(path)
        if not path.is_file():
            raise RestoreError("当前月度 timer 文件缺失；不从历史备份重装整个服务。")
        loaded = self.deployment.run(["systemctl", "show", self.monthly.TIMER,
                                     "--property=FragmentPath", "--property=DropInPaths", "--property=NeedDaemonReload"],
                                    quiet=True)
        values = dict(line.split("=", 1) for line in loaded.stdout.splitlines() if "=" in line)
        if (values.get("FragmentPath") != str(path) or values.get("DropInPaths") or
                values.get("NeedDaemonReload") != "no"):
            raise RestoreError("实际加载的 timer 来源、drop-in 或待重载状态不兼容；未覆盖其他 systemd 配置。")
        guard._safe_parents(path)
        metadata = path.stat()
        if metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o022 or metadata.st_nlink != 1:
            raise RestoreError("当前 timer 不是 root 管理的普通文件。")
        text = path.read_text("utf-8")
        section, calendars, timer_count = "", [], 0
        for line in text.splitlines():
            value = line.strip()
            if value.startswith("[") and value.endswith("]"):
                section = value
                timer_count += value == "[Timer]"
            elif section == "[Timer]" and value.startswith("OnCalendar="):
                calendars.append(value.partition("=")[2])
        if timer_count != 1 or calendars != self.host.monthly_calendars(config, self.monthly.module):
            raise RestoreError("实际 timer 日历与当前计划不一致；保留手工设置，请先在月度菜单核对。")
        return text

    @staticmethod
    def _replace_calendars(text, calendars):
        section, written, result = "", False, []
        for line in text.splitlines(keepends=True):
            value = line.strip()
            if value.startswith("[") and value.endswith("]"):
                section = value
            if section == "[Timer]" and value.startswith("OnCalendar="):
                if not written:
                    result.extend("OnCalendar=" + item + "\n" for item in calendars)
                    written = True
            else:
                result.append(line)
        if not written:
            raise RestoreError("当前 timer 没有受管日历，未覆盖。")
        return "".join(result)

    def _activation_guard(self, config, state, enabled):
        """Persistent/OnBoot 启动可立即补查；恢复不能借此补做未审核清零。

        检查当前以及两分钟内将到的最新边界：所有所选用户必须已有完整
        完成记录或覆盖该自然月的完成水位。未决意图不借 floor 放行。
        恢复前和真正 enable 前都执行，边界变化时停止，而不伪造水位。
        """
        if not enabled:
            return None
        module = self.monthly.module
        schedule = module.schedule_from_config(config)
        now = self.monthly.clock()
        if not isinstance(now, datetime.datetime) or now.tzinfo is None:
            raise RestoreError("无法核验当前实际账期，未在恢复中启用 timer。")
        due = schedule.due(now + datetime.timedelta(minutes=2))
        if due is None:
            return {"due_epoch": None}
        boundary = int(due.timestamp())
        month = f"{due.year:04d}-{due.month:02d}"
        for client_id in config["client_ids"]:
            key = str(client_id)
            entry = state["clients"].get(key)
            if entry and entry.get("status") != "complete":
                raise RestoreError("最新账期存在未决请求；恢复不启用可能补查的 timer，请先在月度菜单核验。")
            done = bool(entry and entry.get("due_epoch", -1) >= boundary)
            floor = state.get("completion_floor", {}).get(key)
            if not done and not (floor and floor >= month):
                raise RestoreError("最新或即将到来的账期尚未完成；恢复不启用 Persistent timer 补清流量，请先在月度菜单核验。")
        return {"due_epoch": boundary}

    def _monthly_plan(self, source):
        old = self.monthly.existing()
        service = self.binder.discover_service(getattr(self.args, "sui_service", None) or (old["service"] if old else None))
        self._same_instance(source, service)
        self._pending_guard(service)
        enabled = self.monthly.timer_enabled()
        active = self.deployment.run(["systemctl", "is-active", "--quiet", self.monthly.TIMER],
                                    check=False, quiet=True).returncode == 0
        if active != enabled:
            raise RestoreError("当前 timer 启用与运行状态不一致；请先通过月度菜单核对，未恢复旧计划。")
        before = capture_payload("sui-monthly", service=service, monthly_config=old, timer_enabled=enabled)
        if old is None:
            if source["state"]["configured"]:
                raise RestoreError("当前完整计划/账本已丢失；禁止恢复旧账本或初始化新账本后重置。")
            return backup.RestorePlan(before, before, ("尚无月度计划；无需修改。",),
                                      {"instance": instance_identity(service)}), None
        receipt = self.monthly.check_instance(old, service)
        original_state = self.monthly.existing_state(old)
        endpoint = self.monthly.endpoint(self.args, service, old)
        # 恢复只使用当前独立令牌文件；不把旧载荷或本次临时输入变成新的
        # 无人值守凭据，也不写令牌、旧 endpoint 或用户对象回 S-UI。
        token = self.host.read_sui_token_file(self.paths.at(old["token_file"]))
        target_endpoint = asdict(endpoint)
        if old["endpoint"].get("ca_file"):
            target_endpoint["ca_file"] = old["endpoint"]["ca_file"]
        module = self.monthly.module
        api = module.API(target_endpoint, token)
        candidate_config = copy.deepcopy(old)
        desired_enabled = source["state"]["timer_enabled"]
        if source["state"]["configured"]:
            candidate_config.update(copy.deepcopy(source["state"]["parameters"]))
        else:
            # 恢复“尚未安装”的源只停止现有调度；计划、令牌、完整账本
            # 和完成水位保留，不能删除文件后使下一次安装重复清零。
            desired_enabled = False
        candidate_config["endpoint"] = target_endpoint
        state = copy.deepcopy(original_state)
        candidate_config = module.reconcile_plan(old, state, candidate_config)
        selected = module.preflight_selected(candidate_config, api)
        if not self.monthly.calendar_matches(candidate_config, selected):
            raise RestoreError("当前用户 expiry 与恢复日历不一致；先在月度菜单核对，恢复不写旧到期时间。")
        if desired_enabled and any(client["autoReset"] or client["delayStart"] for client in selected):
            raise RestoreError("当前用户开启了原生自动重置/延迟开始；请先通过月度菜单核对，恢复不修改用户开关。")
        activation = self._activation_guard(candidate_config, state, desired_enabled)
        text = self._timer_text(old)
        target_text = self._replace_calendars(text, self.host.monthly_calendars(candidate_config, module))
        candidate = capture_payload("sui-monthly", service=service, monthly_config=candidate_config,
                                    timer_enabled=desired_enabled)
        identity = {"instance": instance_identity(service), "config_hash": guard.fingerprint(old),
                    "ledger_hash": guard.fingerprint(original_state), "receipt_hash": guard.fingerprint(receipt),
                    "target_config_hash": guard.fingerprint(candidate_config), "target_ledger_hash": guard.fingerprint(state),
                    "timer_hash": hashlib.sha256(text.encode()).hexdigest(), "target_timer_hash": hashlib.sha256(target_text.encode()).hexdigest(),
                    "token_hash": hashlib.sha256(token.encode()).hexdigest(),
                    "activation_guard": activation,
                    "clients": [{"id": client["id"], "expiry": client["expiry"], "autoReset": client["autoReset"],
                                 "delayStart": client["delayStart"]} for client in selected]}
        params = candidate["state"]["parameters"]
        summary = ("月度用户 ID：" + ",".join(map(str, params["client_ids"])),
                   "账单锚点：每月 " + str(params["anchor_day"]) + " 日 " + params["anchor_time"] + " / " + params["timezone"],
                   "首次账单日：" + params["first_reset"] + "；timer：" + ("启用" if desired_enabled else "停用"),
                   "账单重置后的停用用户处理：" + ("重新启用" if params["reenable_disabled"] else "保留禁用"),
                   "沿用当前完整账本与完成水位；不回写流量、expiry、旧用户数据。",
                   "启用会触发原生检查；当前及临界账期须已完成，否则恢复拒绝启用，交由月度菜单核验。")
        return backup.RestorePlan(before, candidate, summary, identity), (
            service, old, original_state, receipt, candidate_config, state, target_text, desired_enabled)

    def prepare_monthly(self, payload):
        return self._monthly_plan(validate_payload(payload, "sui-monthly"))[0]

    def apply_monthly(self, plan):
        fresh, context = self._monthly_plan(validate_payload(plan.candidate, "sui-monthly"))
        if fresh.fingerprint() != plan.fingerprint():
            raise RestoreError("写入前当前计划、完整账本或实际用户日期改变，未恢复旧候选。")
        if context is None:
            return {"feature": "sui-monthly", "verified": True, "timer_enabled": False}
        service, old, old_state, receipt, config, state, timer_text, enabled = context
        # 校验目标 calendar 后再写正式文件，不调用 prepare_selected/run_due。
        for calendar in self.host.monthly_calendars(config, self.monthly.module):
            self.deployment.run(["systemd-analyze", "calendar", calendar], quiet=True, timeout=10)
        guard._safe_parents(self.paths.backups / "placeholder")
        self.paths.backups.mkdir(parents=True, exist_ok=True, mode=0o700)
        folder = Path(tempfile.mkdtemp(prefix="s-ui-monthly-restore-", dir=self.paths.backups))
        folder.chmod(0o700)
        # 只认领本次刚创建的空目录；原生当前账本审计材料与本次恢复
        # 共用一个五份额度，未知结果及仍被当前回执引用的材料继续保护。
        backup.claim_current_artifact(folder)
        for name, value in (("current-plan.json", old), ("current-ledger.json", old_state),
                            ("candidate-plan.json", config), ("candidate-ledger.json", state)):
            guard.private_json(folder / name, value)
        intent = {"owner": OWNER, "schema": SCHEMA, "instance": instance_identity(service), "status": "pending",
                  "backup": str(folder), "before_hash": plan.identity["config_hash"],
                  "target_hash": plan.identity["target_config_hash"], "ledger_hash": plan.identity["target_ledger_hash"]}
        guard.private_json(self.monthly_intent, intent)
        # 两个独立文件不能共同 rename。任意中断造成 plan_hash 不一致时，
        # 原助手会拒绝写 API；本次当前账本另存私有证据，不能猜空账本继续。
        module = self.monthly.module
        module.write_private_json(self.paths.sui_monthly_config, config)
        module.write_private_json(self.paths.sui_monthly_state, state)
        receipt = copy.deepcopy(receipt)
        receipt.update(endpoint=config["endpoint"], backup=str(folder),
                       updated_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
        module.write_private_json(self.paths.sui_monthly_receipt, receipt)
        self.host.write(self.paths.sui_monthly_timer, timer_text)
        self.deployment.run(["systemd-analyze", "verify", self.paths.sui_monthly_service, self.paths.sui_monthly_timer],
                            quiet=True, timeout=20)
        self.deployment.run(["systemctl", "daemon-reload"], quiet=True)
        if self._activation_guard(config, state, enabled) != plan.identity["activation_guard"]:
            raise RestoreError("恢复期间实际账期跨过启用守卫，保留当前材料及 pending，未启用 timer 补清流量。")
        self.deployment.run(["systemctl", "enable" if enabled else "disable", "--now", self.monthly.TIMER], quiet=True)
        active = self.deployment.run(["systemctl", "is-active", "--quiet", self.monthly.TIMER], check=False, quiet=True).returncode == 0
        if (self.monthly.existing() != config or self.monthly.existing_state(config) != state or
                self.monthly.timer_enabled() != enabled or active != enabled):
            raise RestoreError("月度文件或调度状态未核验一致；保留当前账本证据和 pending，不重复执行。")
        intent["status"] = "complete"
        guard.private_json(self.monthly_intent, intent)
        return {"feature": "sui-monthly", "verified": True, "timer_enabled": enabled,
                "ledger_hash": plan.identity["target_ledger_hash"]}

    def verify_monthly(self, plan, result):
        if not isinstance(result, dict) or result.get("verified") is not True:
            return False
        config = self.monthly.existing()
        if config is None:
            return not plan.candidate["state"]["configured"] and not self.monthly.timer_enabled()
        service = self.binder.discover_service(config["service"])
        self._same_instance(plan.candidate, service)
        self.monthly.check_instance(config, service)
        ledger = self.monthly.existing_state(config)
        return (capture_payload("sui-monthly", service=service, monthly_config=config,
                                timer_enabled=self.monthly.timer_enabled()) == plan.candidate and
                guard.fingerprint(config) == plan.identity["target_config_hash"] and
                guard.fingerprint(ledger) == plan.identity["target_ledger_hash"])


def register_handlers(registry, deployment, host, args):
    """显式注册固定功能；处理器由运行时选择，备份不能指定可执行代码。"""
    restorer = SuiRestorer(deployment, host, args)
    for feature in FEATURES[:2]:
        registry.register(feature, backup.RestoreHandler(
            prepare=lambda payload, feature=feature: restorer.prepare_route(payload, feature),
            apply=restorer.apply_route, verify=restorer.verify_route, lock=restorer.lock))
    registry.register("sui-panel", backup.RestoreHandler(restorer.prepare_panel, restorer.apply_panel,
                                                        restorer.verify_panel, restorer.lock))
    registry.register("sui-monthly", backup.RestoreHandler(restorer.prepare_monthly, restorer.apply_monthly,
                                                          restorer.verify_monthly, restorer.lock))
    return restorer
