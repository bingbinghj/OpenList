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


class ScheduleDrift(MonthlyError):
    """实际用户到期时间已偏离当前账单锚点，需要菜单核对后迁移计划。"""


def normalize_api_rows(result, key, *, requested_id=None, single_fields=frozenset()):
    """规范成功响应里的集合，绝不用旧缓存或虚构字段补齐用户。

    原生 LoadPartialData 的 obj 是 {clients:[...]} / {inbounds:[...]}；
    Go 查询空结果时的 nil slice 会变成 {clients:null}，它应当是空列表。
    已知兼容外壳也可直接给 obj 数组或完整单对象，但不猜测 data/items 等
    未知嵌套结构。尤其 success=true 却没有 obj，不能被误认成空集合。

    按 ID 查询最多返回一个相同 ID 的对象；读取全部用户的摘要列表只用于
    交互选择。完整用户校验仍由 clients() / _get_client() 执行，摘要绝不能
    因为通过集合规范化而进入回写路径。
    """
    wrapped = isinstance(result, dict) and key in result
    rows = result[key] if wrapped else result
    if wrapped and rows is None:
        return []
    if isinstance(rows, dict):
        # 只有可识别的完整单对象才转换成列表，不能把未知响应 map 当用户。
        if not single_fields or not single_fields <= rows.keys():
            raise APIError(f"S-UI {key} 单对象字段不完整；未使用旧缓存。")
        rows = [rows]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise APIError(f"S-UI {key} 响应格式不兼容；需要数组或完整单对象。")
    seen = set()
    for row in rows:
        identifier = row.get("id")
        if (isinstance(identifier, bool) or not isinstance(identifier, int) or
                not 1 <= identifier <= (1 << 32) - 1):
            raise APIError(f"S-UI {key} 响应包含无效 ID；未使用旧缓存。")
        if identifier in seen:
            raise APIError(f"S-UI {key} 响应包含重复 ID；未使用旧缓存。")
        seen.add(identifier)
    if requested_id is not None and (len(rows) > 1 or any(row["id"] != requested_id for row in rows)):
        raise APIError(f"S-UI {key} 按 ID 响应不唯一或 ID 不一致；未使用旧缓存。")
    return copy.deepcopy(rows)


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


def prepare_selected(config, api, now=None, *, allow_elapsed=False):
    """只关闭所选用户的原生开关；不提前清零、延期或修改额度。

    官方 v1.6.10 的保存逻辑：up/down 同时为零表示清零，任一个非零则从
    数据库保留当前计数。使用 up=1/down=0 哨兵，避免“读取时为零、提交前
    已产生新流量”的竞争条件。此约定只在已核对的完整 API 模型上使用。

    初次安装仍要求首次边界在未来。只有安装器已持锁、核实本实例原计划及
    完成/未决账本，并完成用户审核后，才可显式传入 allow_elapsed=True，
    保留既有计划的历史首次边界。本函数即使允许历史边界也只关闭原生开关；
    它不运行月度重置、不追溯清零、不推进到期时间，也不初始化或更改账本。
    """
    config = validate_config(config)
    schedule = schedule_from_config(config)
    current = now or datetime.now(UTC)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise MonthlyError("now 必须带时区。")
    if not isinstance(allow_elapsed, bool):
        raise MonthlyError("allow_elapsed 必须是显式布尔值。")
    if not allow_elapsed and schedule.first.astimezone(UTC) <= current.astimezone(UTC):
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


def _journal_entry_check(entry, *, retired=False):
    """逐字段核验现有 intent，允许保留旧完成记录与附加审计字段。

    日历迁移后不能用新锚点改写旧 period/due_epoch/target_expiry：它们是
    真实原请求的证据，必须保留；这里仅核实它们自身的格式与时间一致性。
    归档用户只允许已经完成的请求，未决请求绝不以“移除用户”方式掩盖。
    """
    allowed = ("complete",) if retired else ("complete", "pending", "uncertain", "committed_unconfirmed")
    if (not isinstance(entry, dict) or entry.get("status") not in allowed or
            not isinstance(entry.get("before"), dict) or
            not isinstance(entry.get("static_hash"), str) or
            not re.fullmatch(r"[a-f0-9]{64}", entry["static_hash"])):
        raise MonthlyError("月度账本格式损坏；禁止清空账本后自动重试清零。")
    due_epoch = _integer(entry.get("due_epoch"), "账本 due_epoch")
    target_expiry = _integer(entry.get("target_expiry"), "账本 target_expiry")
    if not isinstance(entry.get("period"), str) or not isinstance(entry.get("expected_enable"), bool):
        raise MonthlyError("月度账本字段不兼容。")
    try:
        period = datetime.fromisoformat(entry["period"])
        if period.tzinfo is None or int(period.timestamp()) != due_epoch or target_expiry <= due_epoch:
            raise ValueError("inconsistent journal time")
    except (ValueError, TypeError, OSError, OverflowError):
        raise MonthlyError("月度账本时间字段不一致；不能改写旧请求或重新清零。") from None
    for field in ("expiry", "up", "down", "totalUp", "totalDown"):
        _integer(entry["before"].get(field), "账本 " + field)
    if not isinstance(entry["before"].get("enable"), bool):
        raise MonthlyError("月度账本 enable 字段不兼容。")
    for field in ("acknowledged", "observed", "manually_confirmed"):
        if field in entry and not isinstance(entry[field], bool):
            raise MonthlyError("月度账本确认字段不兼容。")


def _state_id_key(key):
    if (not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]*", key) or
            int(key) > (1 << 32) - 1):
        raise MonthlyError("月度归档或水位的用户 ID 不兼容。")


def _state_check(config, state):
    if not isinstance(state, dict):
        raise MonthlyError("月度状态必须是 JSON 对象。")
    if not state:
        state.update(initial_state(config))
    if (state.get("schema") != SCHEMA or state.get("owner") != "reality-site-monthly" or
            state.get("plan_hash") != _plan_hash(config) or not isinstance(state.get("clients"), dict)):
        raise MonthlyError("状态属于其他服务或账单计划；请在交互安装器中核实后重新建立计划。")
    active_ids = {str(value) for value in config["client_ids"]}
    for key, entry in state["clients"].items():
        if key not in active_ids:
            raise MonthlyError("月度账本格式损坏；禁止清空账本后自动重试清零。")
        _journal_entry_check(entry)
    # 新字段均为 schema=1 的可选扩展：旧账本缺少它们仍正常读取，不能为了
    # 升级助手而清空已有完成记录。未知的其他顶层字段也保留给审计使用。
    retired = state.get("retired_clients", {})
    floors = state.get("completion_floor", {})
    if not isinstance(retired, dict) or not isinstance(floors, dict):
        raise MonthlyError("月度归档或完成水位格式损坏；禁止重新初始化账本。")
    for key, entry in retired.items():
        _state_id_key(key)
        if key in active_ids:
            raise MonthlyError("同一用户同时在活动计划和归档中；不能自动选择旧记录。")
        _journal_entry_check(entry, retired=True)
    known_entries = set(state["clients"]) | set(retired)
    for key, month in floors.items():
        _state_id_key(key)
        if (key not in known_entries or not isinstance(month, str) or
                not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", month) or month[:4] == "0000"):
            raise MonthlyError("月度完成水位不兼容；不能丢弃水位后重复清零。")


def _month_watermark(moment):
    return f"{moment.year:04d}-{moment.month:02d}"


def reconcile_plan(old_config, state, candidate):
    """同实例的显式计划迁移：保留原请求，更新绑定，不重置账本。

    调用者必须持有共享锁，并已从运行实例核实 service、数据库、endpoint。
    本函数只操作内存；安装器再原子保存候选配置与这个完整 state。保存中
    断电造成两文件指纹不一致时，运行助手会拒绝 API 写入而不是丢弃账本。

    已完成用户离开选择范围时归档；重新加入相同 ID 时恢复原记录。同一
    自然月换成更晚日号也不能再清零，故另外保留 YYYY-MM 完成水位。原
    complete intent 的 period、due_epoch、target_expiry 和 before 均不改写。
    """
    checked_old = validate_config(old_config)
    checked_new = validate_config(candidate)
    if not isinstance(state, dict) or not state:
        raise MonthlyError("计划迁移缺少已绑定的完整账本；不能以空账本代替原历史。")
    _state_check(checked_old, state)
    if checked_old["service"] != checked_new["service"]:
        raise MonthlyError("新计划不是同一 S-UI 服务；不能迁移原用户账本。")
    protected = ("first_reset", "anchor_day", "anchor_time", "timezone", "client_ids", "reenable_disabled")
    plan_changed = any(checked_old[key] != checked_new[key] for key in protected)
    if not plan_changed:
        # 连接/令牌更新不改变原请求语义，继续使用原重绑定路径；包括未决
        # 请求的 acknowledged/observed 等所有字段都保持原样。
        rebind_endpoint(checked_old, state, checked_new["endpoint"])
        return checked_new
    if any(entry["status"] != "complete" for entry in state["clients"].values()):
        raise MonthlyError("存在未决月度请求；只能更新同实例连接，确认原请求后才能迁移日历或用户。")
    updated = copy.deepcopy(state)
    entries = updated["clients"]
    retired = updated.setdefault("retired_clients", {})
    floors = updated.setdefault("completion_floor", {})
    old_ids = {str(value) for value in checked_old["client_ids"]}
    new_ids = {str(value) for value in checked_new["client_ids"]}
    for key in old_ids - new_ids:
        if key in entries:
            retired[key] = entries.pop(key)
    for key in new_ids - old_ids:
        if key in retired:
            entries[key] = retired.pop(key)
    schedule = schedule_from_config(checked_new)
    for key, entry in {**retired, **entries}.items():
        # 原完成月与新时区换算出的完成月取更晚值：跨时区迁移也不能因
        # 时间落到前月而降低已处理水位。这个保守水位不改原完成记录。
        try:
            original = datetime.fromisoformat(entry["period"])
            current_zone = datetime.fromtimestamp(entry["due_epoch"], schedule.zone)
        except (ValueError, TypeError, OSError, OverflowError):
            raise MonthlyError("完成记录不能换算成新日历；尚未迁移账本。") from None
        floors[key] = max(floors.get(key, ""), _month_watermark(original), _month_watermark(current_zone))
    updated["plan_hash"] = _plan_hash(checked_new)
    _state_check(checked_new, updated)
    state.update(updated)  # 全部验证后才原地提交，保留未识别的审计/扩展字段。
    return checked_new


def _check_expiry_schedule(client, schedule):
    """以当前 API 到期值核对原始自然月锚点；不据此自动改 VPS 账单日。"""
    expiry = client["expiry"]
    if expiry == 0:
        raise ScheduleDrift("用户实际到期时间为不限期；请在月度菜单核对并同步计划，旧定时任务未写入。")
    try:
        local = datetime.fromtimestamp(expiry, schedule.zone)
        expected = schedule.at(local.year, local.month)
    except (ValueError, TypeError, OSError, OverflowError):
        raise ScheduleDrift("用户实际到期时间不能匹配当前日历；旧定时任务未写入。") from None
    if int(expected.timestamp()) != expiry:
        raise ScheduleDrift("用户实际到期日号、时刻或时区已偏离原月度计划；请在菜单同步，旧定时任务未写入。")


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
        floor = state.get("completion_floor", {}).get(key)
        if floor and _month_watermark(due) <= floor:
            # 旧账单日20已完成，迁移到同月25后due_epoch会变大；不能因此
            # 重复清掉同一自然月的新流量。水位独立保存，原complete证据不改。
            result["skipped"].append(client_id)
            continue
        try:
            before = _get_client(api, client_id)
            _check_expiry_schedule(before, schedule)
            if before["autoReset"] or before["delayStart"]:
                raise MonthlyError("原生 autoReset/delayStart 已重新开启，请先处理冲突。")
            if before["expiry"] > int(target.timestamp()):
                raise MonthlyError("已有到期时间晚于目标下月边界；已阻止缩短到期时间及清零，请核实计划。")
            _check_link_rebuild(config, api, before)
            # 入站/链接核查需要额外请求，管理员可能在此期间刚改到期、额度、
            # 凭据或原生开关。写意图前再读完整最新对象，并重新检查；实际
            # 新字段作为本次before保留，不从此前读取或旧账本补回旧值。
            before = _get_client(api, client_id)
            _check_expiry_schedule(before, schedule)
            if before["autoReset"] or before["delayStart"]:
                raise MonthlyError("原生 autoReset/delayStart 已重新开启，请先处理冲突。")
            if before["expiry"] > int(target.timestamp()):
                raise MonthlyError("已有到期时间晚于目标下月边界；已阻止缩短到期时间及清零，请核实计划。")
            _check_link_rebuild(config, api, before)
        except (MonthlyError, OSError, ValueError, TypeError) as error:
            result["errors"].append({"id": client_id, "code": "schedule_drift" if isinstance(error, ScheduleDrift) else "preflight",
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
            client_id = _integer(client_id, "用户 ID", 1, (1 << 32) - 1)
            name += "?id=" + str(client_id)
        rows = normalize_api_rows(self.request(name), "clients", requested_id=client_id,
                                  single_fields=CLIENT_FIELDS)
        # 每次调用都重新 GET 当前对象；按 ID 读取的对象需完整校验后才能交给
        # 月度计划/菜单。空结果留给调用方提示删除，不回退到已保存的旧用户。
        return [validate_client(row, client_id) for row in rows] if client_id is not None else rows

    def inbounds(self, inbound_id):
        inbound_id = _integer(inbound_id, "入站 ID", 1, (1 << 32) - 1)
        name = "inbounds?id=" + str(inbound_id)
        return normalize_api_rows(self.request(name), "inbounds", requested_id=inbound_id,
                                  single_fields=frozenset(("id", "type", "tag", "addrs")))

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
