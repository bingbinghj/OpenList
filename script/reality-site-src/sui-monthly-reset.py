#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S-UI 自然月账单重置助手（仅使用 Python 标准库）。

本文件独立于安装器：安装器负责交互、systemd 和用户授权，本文件负责日期、
官方 API 和持久化账本。它不调用 resetTraffic（该接口会重置全部用户），也
不改订阅名称、额度、UUID、密码或面板的 subShowInfo 设置。

官方 API 没有幂等键或比较后写入接口。因此不能保证网络故障下的 exactly-once。
本助手在每次清零请求前先持久化 intent；出现超时、断线或崩溃时只回读核实，
没有足够证据时停止该用户的自动写入，避免为了重试而再次清掉新周期流量。

完整读取后保存也没有服务端 CAS：请勿与本任务同时手工编辑同一用户。助手
保留读取时的无关字段，不能保证覆盖期间另一管理员刚提交的变更不会被覆盖。
"""

from __future__ import annotations

import argparse
import base64
import calendar
import copy
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    import fcntl
except ImportError:  # Windows 只用于运行纯函数单元测试；正式执行仅支持 Linux。
    fcntl = None


VERSION = "1.0.0"
SCHEMA = 1
DEFAULT_CONFIG = "/etc/reality-site/s-ui-monthly.json"
DEFAULT_TOKEN = "/etc/reality-site/s-ui-monthly.token"
DEFAULT_STATE = "/var/lib/reality-site/s-ui-monthly-state.json"
DEFAULT_LOCK = "/run/lock/reality-site-s-ui-monthly.lock"
UTC = timezone.utc
MAX_RESPONSE = 8 * 1024 * 1024
MAX_COUNTER = (1 << 63) - 1

# 按 id 查询才包含这些完整字段；无 id 的列表虽然也可能返回同名零值，
# 但 config/links/inbounds 会缺失，绝不能把列表回写为完整用户。
CLIENT_FIELDS = frozenset((
    "id", "enable", "name", "config", "inbounds", "links", "volume", "expiry",
    "up", "down", "desc", "group", "remark", "createdAt", "onlineAt",
    "delayStart", "autoReset", "resetDays", "nextReset", "totalUp", "totalDown",
))
MANAGED_FIELDS = frozenset((
    "enable", "expiry", "up", "down", "totalUp", "totalDown", "onlineAt",
    "autoReset", "delayStart",
))
JSON_FIELDS = ("config", "inbounds", "links")
LINK_TYPES = frozenset(("socks", "http", "mixed", "shadowsocks", "naive", "hysteria",
                        "hysteria2", "anytls", "tuic", "vless", "trojan", "vmess"))


class MonthlyError(RuntimeError):
    """可安全显示的错误；不包含 API 正文、Token 或完整用户配置。"""


class APIError(MonthlyError):
    pass


def _integer(value, name, low=0, high=MAX_COUNTER):
    # bool 是 int 的子类，必须显式排除，防止把 true 当作用户 ID 或时间戳。
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise MonthlyError(f"{name} 必须是 {low}～{high} 之间的整数。")
    return value


def _clock(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", value):
        raise MonthlyError("账单时刻必须填写 HH:MM 或 HH:MM:SS。")
    try:
        return datetime.strptime(value, "%H:%M:%S" if len(value) == 8 else "%H:%M").time()
    except ValueError:
        raise MonthlyError("账单时刻超出有效范围。") from None


def _month(year, month, offset):
    number = year * 12 + month - 1 + offset
    shifted_year, shifted_month = divmod(number, 12)
    if not 1 <= shifted_year <= 9999:
        raise MonthlyError("账单日期超出 datetime 支持的年份范围。")
    return shifted_year, shifted_month + 1


@dataclass(frozen=True)
class Schedule:
    """保留原始日号，而不是从上次的月底日期继续加 30 天或一个月。"""

    first: datetime
    day: int
    clock: object
    zone: ZoneInfo

    def at(self, year, month):
        day = min(self.day, calendar.monthrange(year, month)[1])
        wall = datetime(year, month, day, self.clock.hour, self.clock.minute, self.clock.second)
        local = wall.replace(tzinfo=self.zone, fold=0)
        # ZoneInfo 不会主动报错：例如夏令时跳时中的 02:30 会被直接附上旧偏移。
        # 用 UTC 往返检查拒绝不存在的本地时刻；重复时刻固定选 fold=0（首次）。
        returned = local.astimezone(UTC).astimezone(self.zone)
        if returned.replace(tzinfo=None) != wall:
            raise MonthlyError("账单时刻落在夏令时不存在的时间中，请改用其他时刻或 UTC。")
        return local

    def next_after(self, boundary):
        return self.at(*_month(boundary.year, boundary.month, 1))

    def due(self, now):
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise MonthlyError("now 必须是带时区的 datetime。")
        instant = now.astimezone(UTC)
        if instant < self.first.astimezone(UTC):
            return None
        local = instant.astimezone(self.zone)
        candidate = self.at(local.year, local.month)
        if candidate.astimezone(UTC) > instant:
            candidate = self.at(*_month(local.year, local.month, -1))
        # 停机跨过数个月时只处理最近边界一次，不连续清零每个错过的月份。
        return candidate if candidate.astimezone(UTC) >= self.first.astimezone(UTC) else None


def schedule_from_config(config):
    try:
        zone = ZoneInfo(config["timezone"])
    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError):
        raise MonthlyError("请填写有效的 IANA 时区，例如 Asia/Shanghai；系统需安装 tzdata。") from None
    day = _integer(config.get("anchor_day"), "anchor_day", 1, 31)
    clock = _clock(config.get("anchor_time"))
    text = config.get("first_reset")
    if not isinstance(text, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?", text):
        raise MonthlyError("首次重置日期必须填写 YYYY-MM-DDTHH:MM:SS（可带时区偏移）。")
    try:
        entered = datetime.fromisoformat(text)
    except ValueError:
        raise MonthlyError("首次重置日期无效。") from None
    local = entered.replace(tzinfo=zone) if entered.tzinfo is None else entered.astimezone(zone)
    schedule = Schedule(local, day, clock, zone)
    expected = schedule.at(local.year, local.month)
    if (local.replace(tzinfo=None) != expected.replace(tzinfo=None) or
            local.astimezone(UTC) != expected.astimezone(UTC)):
        raise MonthlyError("首次重置日期必须与原始账单日号、时刻和时区一致；短月采用月底。")
    schedule = Schedule(expected, day, clock, zone)
    # 在交互阶段就发现近期夏令时缺口，不等定时器到期后才报错。
    for offset in range(1, 25):
        schedule.at(*_month(local.year, local.month, offset))
    return schedule


def _absolute(value, name):
    if (not isinstance(value, str) or not value.startswith("/") or "\x00" in value or
            any(piece in (".", "..") for piece in value.split("/"))):
        raise MonthlyError(f"{name} 必须是没有 . 或 .. 的 Linux 绝对路径。")
    return value


def validate_endpoint(endpoint):
    if not isinstance(endpoint, dict) or not {"scheme", "host", "port", "path", "connect"} <= endpoint.keys():
        raise MonthlyError("endpoint 需要 scheme、host、port、path、connect 五个字段。")
    result = copy.deepcopy(endpoint)
    if result["scheme"] not in ("http", "https"):
        raise MonthlyError("API 地址只支持 http 和 https。")
    host = result["host"]
    if (not isinstance(host, str) or not host or len(host) > 253 or
            any(ord(c) < 33 or ord(c) > 126 for c in host) or any(c in host for c in "/\\?#@")):
        raise MonthlyError("API Host 必须是有效域名或没有方括号的 IP。")
    try:
        result["host"] = str(ipaddress.ip_address(host))
    except ValueError:
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", host):
            raise MonthlyError("API Host 格式无效。") from None
        if any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
               for label in host.split(".")):
            raise MonthlyError("API Host 的域名标签无效。")
        result["host"] = host.lower()
    result["port"] = _integer(result["port"], "API 端口", 1, 65535)
    path = result["path"]
    if (not isinstance(path, str) or not path.startswith("/") or not path.endswith("/") or
            any(ord(c) < 33 or ord(c) > 126 for c in path) or any(c in path for c in "\\?#")):
        raise MonthlyError("API 面板路径需要保留两端斜杠，且不能包含空格、查询或片段。")
    try:
        connect = ipaddress.ip_address(result["connect"])
    except (ValueError, TypeError):
        raise MonthlyError("API 实际连接地址必须是本机 IP，不能用 DNS 主机名。") from None
    if connect.is_unspecified or connect.is_multicast or "%" in str(connect):
        raise MonthlyError("API 实际连接地址不能是通配、组播或带 scope 的地址。")
    result["connect"] = str(connect)
    if result.get("ca_file"):
        result["ca_file"] = _absolute(result["ca_file"], "CA 文件")
    if result.get("insecure"):
        raise MonthlyError("无人值守月度任务不支持关闭 HTTPS 证书验证。")
    return result


def validate_config(config):
    """返回新字典，不修改调用者的输入；配置只记录令牌文件路径。"""
    if not isinstance(config, dict):
        raise MonthlyError("月度配置必须是 JSON 对象。")
    result = copy.deepcopy(config)
    if any(key in result for key in ("token", "api_token", "password")):
        raise MonthlyError("不要把 API 令牌写入 JSON；请使用独立的 root 0600 令牌文件。")
    if result.get("schema", SCHEMA) != SCHEMA:
        raise MonthlyError("月度配置版本不兼容。")
    result["schema"] = SCHEMA
    result["endpoint"] = validate_endpoint(result.get("endpoint"))
    service = result.get("service", "s-ui.service")
    if not isinstance(service, str) or not re.fullmatch(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]*\.service", service):
        raise MonthlyError("service 需要填写单个完整 systemd 服务名。")
    result["service"] = service
    ids = result.get("client_ids")
    if not isinstance(ids, list) or not ids or len(ids) > 1000:
        raise MonthlyError("client_ids 需要包含 1～1000 个明确选中的用户 ID。")
    checked = [_integer(value, "用户 ID", 1, (1 << 32) - 1) for value in ids]
    if len(set(checked)) != len(checked):
        raise MonthlyError("client_ids 不能重复。")
    result["client_ids"] = sorted(checked)
    if not isinstance(result.get("reenable_disabled", False), bool):
        raise MonthlyError("reenable_disabled 必须是 true 或 false。")
    result["reenable_disabled"] = result.get("reenable_disabled", False)
    for name, fallback in (("token_file", DEFAULT_TOKEN), ("state_file", DEFAULT_STATE),
                           ("lock_file", DEFAULT_LOCK)):
        result[name] = _absolute(result.get(name, fallback), name)
    if len({result[name] for name in ("token_file", "state_file", "lock_file")}) != 3:
        raise MonthlyError("令牌、状态和锁文件必须分别使用不同路径。")
    schedule = schedule_from_config(result)
    result["anchor_time"] = schedule.clock.strftime("%H:%M:%S")
    result["first_reset"] = schedule.first.replace(tzinfo=None).isoformat(timespec="seconds")
    return result


def _canonical(value):
    # RawMessage 在不同版本可能是 JSON 值或 JSON 字符串；比较语义，忽略排版。
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _fingerprint(value):
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _plan_hash(config):
    # 状态不能无提示地移交给另一个服务/面板，或沿用在不同账单周期上。
    keys = ("service", "endpoint", "first_reset", "anchor_day", "anchor_time", "timezone",
            "client_ids", "reenable_disabled")
    return _fingerprint({key: config[key] for key in keys})


def validate_client(client, expected_id):
    if not isinstance(client, dict) or not CLIENT_FIELDS <= client.keys():
        raise MonthlyError("按 ID 读取的完整用户字段不齐全；已停止回写。")
    if _integer(client["id"], "响应用户 ID", 1, (1 << 32) - 1) != expected_id:
        raise MonthlyError("API 返回的用户 ID 与请求不一致。")
    for key in ("enable", "autoReset", "delayStart"):
        if not isinstance(client[key], bool):
            raise MonthlyError(f"用户 {expected_id} 的 {key} 字段类型不兼容。")
    for key in ("up", "down", "totalUp", "totalDown", "volume", "expiry", "createdAt",
                "onlineAt", "resetDays", "nextReset"):
        _integer(client[key], f"用户 {expected_id} 的 {key}")
    for key in ("name", "desc", "group", "remark"):
        if not isinstance(client[key], str) or (key == "name" and not client[key].strip()):
            raise MonthlyError(f"用户 {expected_id} 的 {key} 字段类型不兼容。")
    if not isinstance(_canonical(client["config"]), dict):
        raise MonthlyError("完整用户缺少协议 config；禁止用精简列表回写。")
    if not all(isinstance(_canonical(client[key]), list) for key in ("inbounds", "links")):
        raise MonthlyError("完整用户缺少 inbounds/links；已停止回写。")
    if any(client["total" + key.capitalize()] + client[key] > MAX_COUNTER for key in ("up", "down")):
        raise MonthlyError("用户累计计数即将超出服务端整数范围，请先人工核查。")
    return copy.deepcopy(client)


def _get_client(api, client_id):
    clients = api.clients(client_id)
    if not isinstance(clients, list) or len(clients) != 1:
        raise MonthlyError(f"无法唯一读取用户 {client_id}；用户可能已删除。")
    return validate_client(clients[0], client_id)


def _static_hash(client):
    kept = {key: (_canonical(value) if key in JSON_FIELDS else value)
            for key, value in client.items() if key not in MANAGED_FIELDS}
    return _fingerprint(kept)


def _check_global(api):
    settings = api.settings()
    if not isinstance(settings, dict) or not isinstance(settings.get("globalReset"), str):
        raise MonthlyError("settings 未提供可核实的 globalReset 字段，当前版本不兼容。")
    value = settings["globalReset"].strip()
    if value not in ("", "off"):
        # 不在此处关闭全局任务：那会影响未选中的用户，须交由交互安装器确认。
        raise MonthlyError("S-UI 已配置重置全部流量的 globalReset；请先明确处理全局任务与本计划的冲突。")


def _host_key(value):
    if not isinstance(value, str) or not value:
        raise MonthlyError("节点链接缺少可核实的服务器 Host。")
    value = value.strip().strip("[]")
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return value.lower().rstrip(".")


def _link_host(uri):
    """只解析现有 URI 的服务器，不输出 UUID/密码；不自行重新生成节点。"""
    if not isinstance(uri, str):
        raise MonthlyError("现有 local 链接的 URI 字段不兼容。")
    try:
        parsed = urlsplit(uri)
        if parsed.scheme == "vmess":
            encoded = uri.split("://", 1)[1].split("#", 1)[0].split("?", 1)[0]
            decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_").decode("utf-8")
            return _host_key(json.loads(decoded)["add"])
        if parsed.scheme == "ss" and "@" not in parsed.netloc:
            # SIP002 通常将 userinfo 编码；旧格式可能把 userinfo@host:port 全部编码。
            encoded = uri.split("://", 1)[1].split("#", 1)[0].split("?", 1)[0].rstrip("/")
            decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_").decode("utf-8")
            parsed = urlsplit("ss://" + decoded)
        return _host_key(parsed.hostname)
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise MonthlyError("不能解析现有 local 链接的服务器；为避免重建错误，已停止月度写入。") from None


def _check_link_rebuild(config, api, before):
    """任何写入都可能让官方 editbulk 重建 local links，必须在 POST 前核实 Host。

    空 Addrs 时官方 LinkGenerator 使用 HTTP 请求 Host。API 可以连接 loopback，
    但 Host 必须与该入站现有 local URI 的服务器一致；有显式 Addrs 时使用
    入站自己的 server，不依赖面板 Host。无法核实的情形直接停止，不在写后
    才发现节点已变成 127.0.0.1。即使不选择重新启用，原生到期/流量 Job 也
    可能在 GET→POST 间修改 DB.enable，因此所有提交都执行这个保守前检。
    """
    ids = _canonical(before["inbounds"])
    ids = [_integer(value, "入站 ID", 1, (1 << 32) - 1) for value in ids]
    if not ids:
        return  # 没有入站并集时，官方 editbulk 不调用链接重建函数。
    if not callable(getattr(api, "inbounds", None)):
        raise MonthlyError("月度写入需要按 ID 核实完整入站 Addrs；API 适配器缺少 inbounds(id)。")
    links = _canonical(before["links"])
    for inbound_id in ids:
        found = api.inbounds(inbound_id)
        if (not isinstance(found, list) or len(found) != 1 or not isinstance(found[0], dict) or
                found[0].get("id") != inbound_id or "addrs" not in found[0]):
            raise MonthlyError("无法唯一读取完整入站及 Addrs，已停止月度写入。")
        inbound = found[0]
        if inbound.get("type") not in LINK_TYPES:
            continue
        addrs = _canonical(inbound["addrs"])
        if addrs is None:
            addrs = []  # 官方 json.Unmarshal(null) 得到空切片，随后回退到请求 Host。
        if not isinstance(addrs, list):
            raise MonthlyError("入站 Addrs 格式不兼容，已停止月度写入。")
        tagged = [item for item in links if isinstance(item, dict) and item.get("type") == "local" and
                  item.get("remark") == inbound.get("tag")]
        if not tagged:
            raise MonthlyError("入站没有可核实的现有 local 链接，已停止月度写入。")
        current_hosts = {_link_host(item.get("uri")) for item in tagged}
        if addrs:
            if any(not isinstance(item, dict) or not isinstance(item.get("server"), str) or not item["server"]
                   for item in addrs):
                raise MonthlyError("入站显式 Addrs 缺少服务器，已停止月度写入。")
            if current_hosts != {_host_key(item["server"]) for item in addrs}:
                raise MonthlyError("入站显式 Addrs 与现有 local 节点服务器不同；已在清零前停止，请先核实入站与订阅。")
            continue
        if current_hosts != {_host_key(config["endpoint"]["host"])}:
            raise MonthlyError("空 Addrs 入站的现有节点服务器与 API Host 不同；请保留原公网 Host 或设置显式 Addrs，再启用月度恢复。")


def preflight_selected(config, api):
    """只读核实所选用户、全局冲突及任何提交所需的 Host/Addrs。

    不要求首次边界仍在未来，适用于重复配置和已核实的同服务 endpoint 重绑定。
    返回完整对象仅供安装器内存使用，不能把这些含 UUID/密码的对象写入日志。
    """
    checked = validate_config(config)
    _check_global(api)
    selected = [_get_client(api, client_id) for client_id in checked["client_ids"]]
    for before in selected:
        _check_link_rebuild(checked, api, before)
    return selected


def prepare_selected(config, api, now=None):
    """只关闭所选用户的原生开关；不提前清零、延期或修改额度。

    官方 v1.6.10 的保存逻辑：up/down 同时为零表示清零，任一个非零则从
    数据库保留当前计数。使用 up=1/down=0 哨兵，避免“读取时为零、提交前
    已产生新流量”的竞争条件。此约定只在已核对的完整 API 模型上使用。
    """
    config = validate_config(config)
    schedule = schedule_from_config(config)
    current = now or datetime.now(UTC)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise MonthlyError("now 必须带时区。")
    if schedule.first.astimezone(UTC) <= current.astimezone(UTC):
        raise MonthlyError("交互配置的首次重置时间需要晚于当前时间；不能在安装时追溯清零。")
    # 先核实全部所选 ID，避免后面的用户不存在时已经改变前面的开关。
    selected = preflight_selected(config, api)
    result = {"selected": [], "changed": [], "first_reset": schedule.first.isoformat(),
              "next_expiry": schedule.next_after(schedule.first).isoformat()}
    for before in selected:
        client_id = before["id"]
        if before["autoReset"] or before["delayStart"]:
            desired = copy.deepcopy(before)
            desired.update(autoReset=False, delayStart=False, up=1, down=0)
            api.save_client(desired)
            after = _get_client(api, client_id)
            if (after["autoReset"] or after["delayStart"] or after["expiry"] != before["expiry"] or
                    after["enable"] != before["enable"] or _static_hash(after) != _static_hash(before) or
                    after["totalUp"] != before["totalUp"] or after["totalDown"] != before["totalDown"] or
                    after["up"] < before["up"] or after["down"] < before["down"]):
                raise MonthlyError(f"用户 {client_id} 的原生开关修改未通过完整复核；请人工核查。")
            result["changed"].append(client_id)
        else:
            after = before
        result["selected"].append({"id": client_id, "name": after["name"],
                                   "current_expiry": after["expiry"], "volume": after["volume"],
                                   "enable": after["enable"], "autoReset": after["autoReset"],
                                   "delayStart": after["delayStart"]})
    return result


def initial_state(config):
    config = validate_config(config)
    return {"schema": SCHEMA, "owner": "reality-site-monthly", "plan_hash": _plan_hash(config),
            "clients": {}}


def rebind_endpoint(config, state, new_endpoint):
    """传输变化时保留完成/未决账本，仅重绑定 endpoint 与计划指纹。

    安装器必须先核实新旧地址属于同一个已运行的 systemd 服务及数据库，并持有
    与 helper 相同的月度锁，再同步原子保存配置和状态。本函数不联网、不改
    用户、不清空账本；若两文件之间断电，指纹不匹配会阻止任务写 API。
    """
    checked = validate_config(config)
    _state_check(checked, state)
    updated = copy.deepcopy(checked)
    updated["endpoint"] = validate_endpoint(new_endpoint)
    updated = validate_config(updated)
    state["plan_hash"] = _plan_hash(updated)
    return updated


def _state_check(config, state):
    if not isinstance(state, dict):
        raise MonthlyError("月度状态必须是 JSON 对象。")
    if not state:
        state.update(initial_state(config))
    if (state.get("schema") != SCHEMA or state.get("owner") != "reality-site-monthly" or
            state.get("plan_hash") != _plan_hash(config) or not isinstance(state.get("clients"), dict)):
        raise MonthlyError("状态属于其他服务或账单计划；请在交互安装器中核实后重新建立计划。")
    for key, entry in state["clients"].items():
        if (key not in {str(value) for value in config["client_ids"]} or not isinstance(entry, dict) or
                entry.get("status") not in ("complete", "pending", "uncertain", "committed_unconfirmed") or
                not isinstance(entry.get("before"), dict) or
                not isinstance(entry.get("static_hash"), str) or
                not re.fullmatch(r"[a-f0-9]{64}", entry["static_hash"])):
            raise MonthlyError("月度账本格式损坏；禁止清空账本后自动重试清零。")
        _integer(entry.get("due_epoch"), "账本 due_epoch")
        _integer(entry.get("target_expiry"), "账本 target_expiry")
        if not isinstance(entry.get("period"), str) or not isinstance(entry.get("expected_enable"), bool):
            raise MonthlyError("月度账本字段不兼容。")
        for field in ("expiry", "up", "down", "totalUp", "totalDown"):
            _integer(entry["before"].get(field), "账本 " + field)
        if not isinstance(entry["before"].get("enable"), bool):
            raise MonthlyError("月度账本 enable 字段不兼容。")


def _persist(state, callback):
    if callback is not None:
        # 回调必须同步原子写入并 fsync。失败直接上抛，禁止继续发送写 API。
        callback(copy.deepcopy(state))


def _intent(before, due, target, config):
    return {"status": "pending", "period": due.isoformat(), "due_epoch": int(due.timestamp()),
            "target_expiry": int(target.timestamp()), "expected_enable":
                True if config["reenable_disabled"] else before["enable"],
            "static_hash": _static_hash(before),
            "before": {key: before[key] for key in
                       ("expiry", "up", "down", "totalUp", "totalDown", "enable")}}


def _observed_commit(client, intent, acknowledged=False):
    before = intent["before"]
    if (client["expiry"] != intent["target_expiry"] or client["autoReset"] or client["delayStart"] or
            client["enable"] != intent["expected_enable"] or _static_hash(client) != intent["static_hash"]):
        return False
    # 实时统计会在重置后很快再产生非零 up/down，不能要求回读永远等于 0。
    # 累计计数至少包含重置前已观测的流量，才有清零曾执行的证据。
    if any(client["total" + key.capitalize()] < before["total" + key.capitalize()] + before[key]
           for key in ("up", "down")):
        return False
    observable = (before["expiry"] != intent["target_expiry"] or
                  before["enable"] != intent["expected_enable"] or before["up"] > 0 or before["down"] > 0)
    # 请求已获确认且原本没有流量、回读也没有流量：期望结果已满足。
    # 无响应且所有字段原本就匹配时无法判定，必须保守停下，不能盲目重发。
    return observable or (acknowledged and client["up"] == 0 and client["down"] == 0)


def run_due(config, api, state, now=None, persist=None):
    """执行最近到期的月度边界，只操作指定用户。

    state 原地更新；返回值包括同一 state。纯函数测试可不提供 persist；
    正式调用必须提供持久化回调，或直接使用本文件的 CLI（已带锁和 fsync）。
    API 应实现 settings()、clients(id)、save_client(完整对象) 三个方法。
    """
    config = validate_config(config)
    _state_check(config, state)
    schedule = schedule_from_config(config)
    due = schedule.due(now or datetime.now(UTC))
    result = {"due": due.isoformat() if due else None, "changed": [], "verified": [],
              "skipped": [], "errors": [], "state": state}
    if due is None:
        return result
    _check_global(api)
    target = schedule.next_after(due)
    entries = state["clients"]
    for client_id in config["client_ids"]:
        key = str(client_id)
        previous = entries.get(key)
        if previous and previous.get("status") in ("pending", "uncertain", "committed_unconfirmed"):
            try:
                current = _get_client(api, client_id)
                observed = _observed_commit(current, previous, previous.get("acknowledged", False))
            except (MonthlyError, OSError, ValueError, TypeError, KeyError):
                observed = False
            if observed and previous.get("acknowledged") is True:
                # 已持久化 API 成功确认，先前只是回读失败；现在复核通过即可完成。
                previous.update(status="complete", observed=True)
                result["verified"].append(client_id)
                _persist(state, persist)
                if previous["due_epoch"] >= int(due.timestamp()):
                    result["skipped"].append(client_id)
                    continue
                # 上次已确认的请求属于更早月份；继续处理当前最近周期一次。
            elif observed:
                # 崩溃可能发生在收到成功响应、尚未记账时。只能证明数据库已写入，
                # 无法证明核心已应用，因此仍留待管理员核查，不自动再清零。
                previous.update(status="committed_unconfirmed", observed=True)
                result["verified"].append(client_id)
                _persist(state, persist)
                result["errors"].append({"id": client_id, "code": "manual_review",
                                         "message": "先前清零请求仅确认数据库提交；已阻止重复清零，请核查核心。"})
                continue
            else:
                previous.update(status="uncertain", observed=False)
                _persist(state, persist)
                result["errors"].append({"id": client_id, "code": "manual_review",
                                         "message": "先前清零请求结果未完全确认；仅回读，已阻止重复清零，请核查数据库与核心。"})
                continue
        if previous and previous.get("status") == "complete":
            if previous.get("due_epoch", -1) >= int(due.timestamp()):
                result["skipped"].append(client_id)
                continue
        elif previous:
            result["errors"].append({"id": client_id, "code": "invalid_journal",
                                     "message": "用户账本状态无效；已停止自动写入。"})
            continue
        try:
            before = _get_client(api, client_id)
            if before["autoReset"] or before["delayStart"]:
                raise MonthlyError("原生 autoReset/delayStart 已重新开启，请先处理冲突。")
            if before["expiry"] > int(target.timestamp()):
                raise MonthlyError("已有到期时间晚于目标下月边界；已阻止缩短到期时间及清零，请核实计划。")
            _check_link_rebuild(config, api, before)
        except (MonthlyError, OSError, ValueError, TypeError) as error:
            result["errors"].append({"id": client_id, "code": "preflight",
                                     "message": str(error) if isinstance(error, MonthlyError) else "读取完整用户失败；尚未发送清零请求。"})
            continue
        intent = _intent(before, due, target, config)
        entries[key] = intent
        _persist(state, persist)  # 必须位于 POST 前；崩溃恢复才知道有一个未决请求。
        desired = copy.deepcopy(before)
        desired.update(up=0, down=0, expiry=int(target.timestamp()), autoReset=False,
                       delayStart=False, enable=intent["expected_enable"])
        acknowledged = False
        try:
            api.save_client(desired)
            acknowledged = True
        except Exception:
            # 失败响应也可能发生在数据库提交之后。不要把它当作可安全重试的证据。
            pass
        intent["acknowledged"] = acknowledged
        try:
            after = _get_client(api, client_id)
            observed = _observed_commit(after, intent, acknowledged)
        except (MonthlyError, OSError, ValueError, TypeError):
            observed = False
        if observed and acknowledged:
            intent.update(status="complete", observed=True)
            result["changed"].append(client_id)
            result["verified"].append(client_id)
        else:
            intent.update(status="committed_unconfirmed" if observed else "uncertain", observed=observed)
            result["errors"].append({"id": client_id, "code": "manual_review",
                                     "message": "清零请求结果未完全确认；已记账并停止该用户的重复写入，请核查数据库与核心。"})
            if observed:
                result["verified"].append(client_id)
        _persist(state, persist)
    return result


def acknowledge_client(config, state, api, client_id):
    """管理员已核查核心后，解除一个已观察到提交的未决账本；本函数不清零。"""
    config = validate_config(config)
    _state_check(config, state)
    if client_id not in config["client_ids"]:
        raise MonthlyError("该用户未在当前月度计划中。")
    entry = state["clients"].get(str(client_id))
    if not entry or entry.get("status") not in ("pending", "uncertain", "committed_unconfirmed"):
        raise MonthlyError("该用户没有待确认的请求。")
    if not _observed_commit(_get_client(api, client_id), entry, acknowledged=True):
        raise MonthlyError("未观察到原请求完整提交；不能把它标记为完成。请先人工处理，不要直接再次清零。")
    entry.update(status="complete", observed=True, acknowledged=True, manually_confirmed=True)
    return state


def _local_connect(address):
    ip = ipaddress.ip_address(address)
    if ip.is_loopback:
        return
    try:
        command = subprocess.run(["ip", "-j", "address", "show"], check=True, capture_output=True,
                                 text=True, timeout=5)
        local = {str(ipaddress.ip_address(item["local"])) for link in json.loads(command.stdout)
                 for item in link.get("addr_info", []) if "local" in item}
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        raise MonthlyError("无法核实 API 实际连接 IP 是否属于本机；需要 iproute2。") from None
    if str(ip) not in local:
        raise MonthlyError("月度 API 只能连接 loopback 或已核实属于本机的地址，不能发送令牌到远端。")


class API:
    """连接本机 IP，同时保留原 Host、TLS SNI 和完整面板路径。"""

    def __init__(self, endpoint, token, *, ca_file=None):
        self.endpoint = validate_endpoint(endpoint)
        _local_connect(self.endpoint["connect"])
        if not isinstance(token, str) or not token or len(token) > 4096 or any(not 33 <= ord(c) <= 126 for c in token):
            raise MonthlyError("API 令牌为空或包含不允许的字符。")
        self._token = token
        self._ca_file = ca_file or endpoint.get("ca_file")

    def request(self, name, form=None):
        endpoint = self.endpoint
        host = "[" + endpoint["host"] + "]" if ":" in endpoint["host"] else endpoint["host"]
        connection = http.client.HTTPConnection(endpoint["connect"], endpoint["port"], timeout=15)
        try:
            connection.connect()
            if endpoint["scheme"] == "https":
                context = ssl.create_default_context(cafile=self._ca_file)
                connection.sock = context.wrap_socket(connection.sock, server_hostname=endpoint["host"])
            headers = {"Host": host + ":" + str(endpoint["port"]), "Token": self._token}
            body = None
            if form is not None:
                body = urlencode(form).encode("utf-8")
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            connection.request("POST" if form is not None else "GET",
                               endpoint["path"] + "apiv2/" + name, body, headers)
            response = connection.getresponse()
            raw = response.read(MAX_RESPONSE + 1)
            if response.status != 200 or len(raw) > MAX_RESPONSE:
                raise APIError("S-UI API 状态码或响应长度异常；请核实地址、路径与令牌。")
            payload = json.loads(raw)
            if not isinstance(payload, dict) or payload.get("success") is not True:
                raise APIError("S-UI API 未确认成功；未输出正文或令牌。")
            return payload.get("obj")
        except (OSError, ValueError, http.client.HTTPException):
            raise APIError("S-UI API 请求、TLS 校验或 JSON 解析失败；未输出正文或令牌。") from None
        finally:
            connection.close()

    def settings(self):
        settings = self.request("settings")
        if not isinstance(settings, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                   for k, v in settings.items()):
            raise APIError("S-UI settings 响应格式不兼容。")
        return settings

    def clients(self, client_id=None):
        name = "clients"
        if client_id is not None:
            name += "?id=" + str(_integer(client_id, "用户 ID", 1, (1 << 32) - 1))
        result = self.request(name)
        if not isinstance(result, dict) or not isinstance(result.get("clients"), list):
            raise APIError("S-UI clients 响应格式不兼容。")
        return result["clients"]

    def inbounds(self, inbound_id):
        name = "inbounds?id=" + str(_integer(inbound_id, "入站 ID", 1, (1 << 32) - 1))
        result = self.request(name)
        if not isinstance(result, dict) or not isinstance(result.get("inbounds"), list):
            raise APIError("S-UI inbounds 响应格式不兼容。")
        return result["inbounds"]

    def save_client(self, client):
        # edit 无条件重建 local links，空 Addrs 会使用请求 Host 改写 server。
        # 单元素 editbulk 在 enable/inbounds 不变时从数据库保留 Config/Links；
        # 原生 Job 可能并发改变 enable，所以任何提交都须执行 _check_link_rebuild 前检。
        self.request("save", {"object": "clients", "action": "editbulk",
                              "data": json.dumps([client], ensure_ascii=False, allow_nan=False)})


def require_linux_root():
    if sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0 or fcntl is None:
        raise MonthlyError("正式运行需要 Linux root；Windows 仅用于运行纯函数测试。")


def _check_ancestors(path):
    for parent in reversed(path.parents):
        if parent.is_symlink():
            raise MonthlyError("私有文件路径不能经过符号链接。")
        if not parent.is_dir():
            raise MonthlyError("私有文件的父目录不存在；请先用安装器创建目录。")


def _check_private_fd(fd):
    metadata = os.fstat(fd)
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or
            stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):
        raise MonthlyError("私有文件需要是 root 所有、0600 或更严格的单链接普通文件。")


def read_private(path, limit=MAX_RESPONSE):
    require_linux_root()
    path = Path(path)
    _check_ancestors(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise MonthlyError("无法安全读取私有文件；请核实路径、所有者和权限。") from None
    try:
        _check_private_fd(fd)
        with os.fdopen(fd, "rb", closefd=False) as handle:
            result = handle.read(limit + 1)
        if len(result) > limit:
            raise MonthlyError("私有文件超过允许长度。")
        return result.decode("utf-8")
    except UnicodeError:
        raise MonthlyError("私有文件必须使用 UTF-8 编码。") from None
    finally:
        os.close(fd)


def write_private_json(path, value):
    """原子替换、fsync 文件与目录；权限不依赖调用者当前 umask。"""
    require_linux_root()
    path = Path(path)
    _check_ancestors(path)
    parent = path.parent.stat()
    if parent.st_uid != 0 or stat.S_IMODE(parent.st_mode) & 0o022:
        raise MonthlyError("状态目录需要 root 所有，且不能允许其他用户写入。")
    if path.is_symlink():
        raise MonthlyError("禁止替换符号链接状态文件。")
    if path.exists():
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            _check_private_fd(fd)
        finally:
            os.close(fd)
    data = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=".s-ui-monthly-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _load_state(config):
    path = Path(config["state_file"])
    if not path.exists() and not path.is_symlink():
        # 安装器会显式建立新计划账本。已运行计划若丢失账本，自动重建会让同一
        # 周期再清零，因此 CLI 只能失败；纯函数 initial_state 仅用于明确新建。
        raise MonthlyError("月度账本缺失；已停止全部 API 操作，请核查备份，不能自动重建后重试清零。")
    try:
        state = json.loads(read_private(path, 1024 * 1024))
    except ValueError:
        raise MonthlyError("月度状态 JSON 损坏；禁止清空账本后自动重试清零。") from None
    if not isinstance(state, dict) or not state:
        # _state_check 为纯函数测试允许 {} 明确新建，但正式 CLI 不得用这个捷径：
        # 被误截断成 {} 的旧账本与明确新计划无法区分，必须保守停止。
        raise MonthlyError("月度账本为空或不完整；已停止全部 API 操作，不能自动重建后重试清零。")
    _state_check(config, state)
    return state


def _acquire_lock(fd, seconds):
    """默认非阻塞；定时器可明确选择最多 60 秒的有界等待，不轮询 API。"""
    seconds = _integer(seconds, "--wait-lock", 0, 60)
    deadline = time.monotonic() + seconds
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if seconds == 0:
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MonthlyError("等待月度锁超时；本次未发送任何 API 请求，请在安装器释放锁后重新补查。")
            time.sleep(min(0.1, remaining))
            if time.monotonic() >= deadline:
                raise MonthlyError("等待月度锁超时；本次未发送任何 API 请求，请在安装器释放锁后重新补查。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="S-UI 自然月账单重置；仅操作配置中的用户。")
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--status", action="store_true", help="只显示日期与安全摘要，不调用 API")
    parser.add_argument("--wait-lock", type=int, default=0,
                        help="定时器专用锁等待秒数，0 默认非阻塞，范围 0～60；不轮询 API")
    parser.add_argument("--acknowledge-client", type=int, help="人工核查后确认一个已观察到提交的用户")
    parser.add_argument("--confirm-core-applied", action="store_true", help="确认已人工检查数据库及核心")
    args = parser.parse_args(argv)
    lock = None
    try:
        _integer(args.wait_lock, "--wait-lock", 0, 60)
        require_linux_root()
        config = validate_config(json.loads(read_private(args.config, 1024 * 1024)))
        original_lock_file = config["lock_file"]
        lock_path = Path(config["lock_file"])
        _check_ancestors(lock_path)
        lock = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        _check_private_fd(lock)
        if not _acquire_lock(lock, args.wait_lock):
            print("已有月度任务运行，本次未发送任何请求。")
            return 0
        # 等待期间安装器可能已原子替换 endpoint、Token 路径和计划。拿到锁后
        # 重新读取全部配置，避免请求旧面板；锁路径变化则不能继续沿用旧锁。
        config = validate_config(json.loads(read_private(args.config, 1024 * 1024)))
        if config["lock_file"] != original_lock_file:
            raise MonthlyError("等待期间月度锁路径已改变；未发送 API 请求，请使用新配置重新运行。")
        state = _load_state(config)
        schedule = schedule_from_config(config)
        due = schedule.due(datetime.now(UTC))
        if args.status:
            print(json.dumps({"service": config["service"], "first_reset": schedule.first.isoformat(),
                              "anchor_day": schedule.day, "timezone": config["timezone"],
                              "due": due.isoformat() if due else None,
                              "clients": {key: {field: entry.get(field) for field in
                                               ("status", "period", "target_expiry", "observed")}
                                          for key, entry in state["clients"].items()}},
                             ensure_ascii=False, indent=2))
            return 0
        if args.acknowledge_client is not None and not args.confirm_core_applied:
            raise MonthlyError("确认未决请求需要同时指定 --confirm-core-applied，表示已人工核查核心。")
        if args.confirm_core_applied and args.acknowledge_client is None:
            raise MonthlyError("--confirm-core-applied 需要同时指定 --acknowledge-client ID。")
        token = read_private(config["token_file"], 8192).strip()
        api = API(config["endpoint"], token)
        if args.acknowledge_client is not None:
            acknowledge_client(config, state, api, args.acknowledge_client)
            write_private_json(config["state_file"], state)
            print(f"已记录用户 {args.acknowledge_client} 的人工核查结果；没有再次清零。")
            return 0
        result = run_due(config, api, state, persist=lambda value: write_private_json(config["state_file"], value))
        print(json.dumps({key: result[key] for key in ("due", "changed", "verified", "skipped", "errors")},
                         ensure_ascii=False))
        return 1 if result["errors"] else 0
    except (MonthlyError, OSError, ValueError) as error:
        # 标准库/网络原始异常可能含路径、请求正文；仅 MonthlyError 可直接显示。
        message = str(error) if isinstance(error, MonthlyError) else "配置或私有文件操作失败；未输出令牌或 API 正文。"
        print("错误：" + message, file=sys.stderr)
        return 1
    finally:
        if lock is not None:
            os.close(lock)


if __name__ == "__main__":
    raise SystemExit(main())
