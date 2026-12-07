#!/usr/bin/env bash
# 精简 OpenList / acme.sh / Nginx / S-UI HTTPS 与自然月账单 / Debian 官方内核维护；MIT 许可证。
# Python 引擎维护在 manager.py 中，generate.py 将其完整嵌入此启动模板。
[ -n "${BASH_VERSION:-}" ] || exec /bin/bash "$0" "$@"
set -Eeuo pipefail
if [[ "${1:-}" == --version ]]; then
    printf '%s\n' '1.3.0'
    exit 0
fi
if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
    if ! command -v python3 >/dev/null; then
        printf '%s\n' '支持 systemd Debian/Ubuntu；以 root 执行。动作：site/acme/nginx/all/status/sui-cert/sui-panel-off/sui-panel-on；自然月：sui-monthly-menu/setup/status/stop/acknowledge（各项使用 sui-monthly- 前缀）；Debian 内核：kernel-check/kernel-upgrade/kernel-cleanup。'
        exit 0
    fi
else
    [[ "$(uname -s)" == Linux && "$EUID" == 0 ]] || { echo '请在 Linux 服务器上以 root 执行。' >&2; exit 1; }
    [[ -f /proc/1/comm && "$(cat /proc/1/comm)" == systemd ]] || { echo '需要 systemd。' >&2; exit 1; }
    command -v apt-get >/dev/null || { echo '当前脚本支持 Debian/Ubuntu。' >&2; exit 1; }
    case "${1:-}" in
        kernel-check|kernel-upgrade|kernel-cleanup)
            # 内核检查不偷偷安装网站依赖；Debian 的 Python 3 必须已存在。
            command -v python3 >/dev/null || { echo '内核维护需要已安装的 Debian python3，请先核查原生依赖。' >&2; exit 1; }
            ;;
        *)
            if ! command -v python3 >/dev/null || ! command -v curl >/dev/null || ! command -v openssl >/dev/null || ! command -v ss >/dev/null || [[ ! -s /etc/ssl/certs/ca-certificates.crt ]]; then
                export DEBIAN_FRONTEND=noninteractive
                apt-get update
                apt-get install -y --no-install-recommends python3 curl openssl ca-certificates iproute2
            fi
            ;;
    esac
    case "${1:-}" in
        sui-monthly-menu|sui-monthly-setup|sui-monthly-status|sui-monthly-stop|sui-monthly-acknowledge)
            # zoneinfo 使用 Debian/Ubuntu 原生 tzdata，不能靠执行主机默认时区猜账单日。
            if [[ ! -f /usr/share/zoneinfo/UTC ]]; then
                apt-get update
                apt-get install -y --no-install-recommends tzdata
            fi
            ;;
    esac
fi
# 仅使用本次 mktemp 创建的确切文件；退出时删除该临时引擎，不清理系统日志。
reality_site_engine=$(mktemp /tmp/reality-site-engine.XXXXXX.py)
trap 'rm -f -- "$reality_site_engine"' EXIT
cat > "$reality_site_engine" <<'REALITY_SITE_PYTHON_EOF'
#!/usr/bin/env python3
"""OpenList Lite / acme.sh / Nginx / installed S-UI TLS helper. MIT license."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import copy
from dataclasses import asdict, dataclass, field
import datetime
from functools import cmp_to_key
import glob
import getpass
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
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import types
import urllib.request
import urllib.parse
import warnings

try:
    import fcntl
except ImportError:  # Windows 只运行本地纯函数/mock 测试，正式管理仍要求 Linux。
    fcntl = None

VERSION = "1.3.0"
# 维护源码保持可直接解析；生成器把独立月度助手完整注入这个字符串常量。
# 正式单文件 .sh 不需要从网络下载第二个 Python 文件。
MONTHLY_RESET_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""S-UI 自然月账单重置助手（仅使用 Python 标准库）。\n\n本文件独立于安装器：安装器负责交互、systemd 和用户授权，本文件负责日期、\n官方 API 和持久化账本。它不调用 resetTraffic（该接口会重置全部用户），也\n不改订阅名称、额度、UUID、密码或面板的 subShowInfo 设置。\n\n官方 API 没有幂等键或比较后写入接口。因此不能保证网络故障下的 exactly-once。\n本助手在每次清零请求前先持久化 intent；出现超时、断线或崩溃时只回读核实，\n没有足够证据时停止该用户的自动写入，避免为了重试而再次清掉新周期流量。\n\n完整读取后保存也没有服务端 CAS：请勿与本任务同时手工编辑同一用户。助手\n保留读取时的无关字段，不能保证覆盖期间另一管理员刚提交的变更不会被覆盖。\n"""\n\nfrom __future__ import annotations\n\nimport argparse\nimport base64\nimport calendar\nimport copy\nimport hashlib\nimport http.client\nimport ipaddress\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport ssl\nimport stat\nimport subprocess\nimport sys\nimport tempfile\nimport time\nfrom dataclasses import dataclass\nfrom datetime import datetime, timezone\nfrom urllib.parse import urlencode, urlsplit\nfrom zoneinfo import ZoneInfo, ZoneInfoNotFoundError\n\ntry:\n    import fcntl\nexcept ImportError:  # Windows 只用于运行纯函数单元测试；正式执行仅支持 Linux。\n    fcntl = None\n\n\nVERSION = "1.0.0"\nSCHEMA = 1\nDEFAULT_CONFIG = "/etc/reality-site/s-ui-monthly.json"\nDEFAULT_TOKEN = "/etc/reality-site/s-ui-monthly.token"\nDEFAULT_STATE = "/var/lib/reality-site/s-ui-monthly-state.json"\nDEFAULT_LOCK = "/run/lock/reality-site-s-ui-monthly.lock"\nUTC = timezone.utc\nMAX_RESPONSE = 8 * 1024 * 1024\nMAX_COUNTER = (1 << 63) - 1\n\n# 按 id 查询才包含这些完整字段；无 id 的列表虽然也可能返回同名零值，\n# 但 config/links/inbounds 会缺失，绝不能把列表回写为完整用户。\nCLIENT_FIELDS = frozenset((\n    "id", "enable", "name", "config", "inbounds", "links", "volume", "expiry",\n    "up", "down", "desc", "group", "remark", "createdAt", "onlineAt",\n    "delayStart", "autoReset", "resetDays", "nextReset", "totalUp", "totalDown",\n))\nMANAGED_FIELDS = frozenset((\n    "enable", "expiry", "up", "down", "totalUp", "totalDown", "onlineAt",\n    "autoReset", "delayStart",\n))\nJSON_FIELDS = ("config", "inbounds", "links")\nLINK_TYPES = frozenset(("socks", "http", "mixed", "shadowsocks", "naive", "hysteria",\n                        "hysteria2", "anytls", "tuic", "vless", "trojan", "vmess"))\n\n\nclass MonthlyError(RuntimeError):\n    """可安全显示的错误；不包含 API 正文、Token 或完整用户配置。"""\n\n\nclass APIError(MonthlyError):\n    pass\n\n\ndef _integer(value, name, low=0, high=MAX_COUNTER):\n    # bool 是 int 的子类，必须显式排除，防止把 true 当作用户 ID 或时间戳。\n    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:\n        raise MonthlyError(f"{name} 必须是 {low}～{high} 之间的整数。")\n    return value\n\n\ndef _clock(value):\n    if not isinstance(value, str) or not re.fullmatch(r"\\d{2}:\\d{2}(?::\\d{2})?", value):\n        raise MonthlyError("账单时刻必须填写 HH:MM 或 HH:MM:SS。")\n    try:\n        return datetime.strptime(value, "%H:%M:%S" if len(value) == 8 else "%H:%M").time()\n    except ValueError:\n        raise MonthlyError("账单时刻超出有效范围。") from None\n\n\ndef _month(year, month, offset):\n    number = year * 12 + month - 1 + offset\n    shifted_year, shifted_month = divmod(number, 12)\n    if not 1 <= shifted_year <= 9999:\n        raise MonthlyError("账单日期超出 datetime 支持的年份范围。")\n    return shifted_year, shifted_month + 1\n\n\n@dataclass(frozen=True)\nclass Schedule:\n    """保留原始日号，而不是从上次的月底日期继续加 30 天或一个月。"""\n\n    first: datetime\n    day: int\n    clock: object\n    zone: ZoneInfo\n\n    def at(self, year, month):\n        day = min(self.day, calendar.monthrange(year, month)[1])\n        wall = datetime(year, month, day, self.clock.hour, self.clock.minute, self.clock.second)\n        local = wall.replace(tzinfo=self.zone, fold=0)\n        # ZoneInfo 不会主动报错：例如夏令时跳时中的 02:30 会被直接附上旧偏移。\n        # 用 UTC 往返检查拒绝不存在的本地时刻；重复时刻固定选 fold=0（首次）。\n        returned = local.astimezone(UTC).astimezone(self.zone)\n        if returned.replace(tzinfo=None) != wall:\n            raise MonthlyError("账单时刻落在夏令时不存在的时间中，请改用其他时刻或 UTC。")\n        return local\n\n    def next_after(self, boundary):\n        return self.at(*_month(boundary.year, boundary.month, 1))\n\n    def due(self, now):\n        if not isinstance(now, datetime) or now.tzinfo is None:\n            raise MonthlyError("now 必须是带时区的 datetime。")\n        instant = now.astimezone(UTC)\n        if instant < self.first.astimezone(UTC):\n            return None\n        local = instant.astimezone(self.zone)\n        candidate = self.at(local.year, local.month)\n        if candidate.astimezone(UTC) > instant:\n            candidate = self.at(*_month(local.year, local.month, -1))\n        # 停机跨过数个月时只处理最近边界一次，不连续清零每个错过的月份。\n        return candidate if candidate.astimezone(UTC) >= self.first.astimezone(UTC) else None\n\n\ndef schedule_from_config(config):\n    try:\n        zone = ZoneInfo(config["timezone"])\n    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError):\n        raise MonthlyError("请填写有效的 IANA 时区，例如 Asia/Shanghai；系统需安装 tzdata。") from None\n    day = _integer(config.get("anchor_day"), "anchor_day", 1, 31)\n    clock = _clock(config.get("anchor_time"))\n    text = config.get("first_reset")\n    if not isinstance(text, str) or not re.fullmatch(\n            r"\\d{4}-\\d{2}-\\d{2}[T ]\\d{2}:\\d{2}(?::\\d{2})?(?:Z|[+-]\\d{2}:\\d{2})?", text):\n        raise MonthlyError("首次重置日期必须填写 YYYY-MM-DDTHH:MM:SS（可带时区偏移）。")\n    try:\n        entered = datetime.fromisoformat(text)\n    except ValueError:\n        raise MonthlyError("首次重置日期无效。") from None\n    local = entered.replace(tzinfo=zone) if entered.tzinfo is None else entered.astimezone(zone)\n    schedule = Schedule(local, day, clock, zone)\n    expected = schedule.at(local.year, local.month)\n    if (local.replace(tzinfo=None) != expected.replace(tzinfo=None) or\n            local.astimezone(UTC) != expected.astimezone(UTC)):\n        raise MonthlyError("首次重置日期必须与原始账单日号、时刻和时区一致；短月采用月底。")\n    schedule = Schedule(expected, day, clock, zone)\n    # 在交互阶段就发现近期夏令时缺口，不等定时器到期后才报错。\n    for offset in range(1, 25):\n        schedule.at(*_month(local.year, local.month, offset))\n    return schedule\n\n\ndef _absolute(value, name):\n    if (not isinstance(value, str) or not value.startswith("/") or "\\x00" in value or\n            any(piece in (".", "..") for piece in value.split("/"))):\n        raise MonthlyError(f"{name} 必须是没有 . 或 .. 的 Linux 绝对路径。")\n    return value\n\n\ndef validate_endpoint(endpoint):\n    if not isinstance(endpoint, dict) or not {"scheme", "host", "port", "path", "connect"} <= endpoint.keys():\n        raise MonthlyError("endpoint 需要 scheme、host、port、path、connect 五个字段。")\n    result = copy.deepcopy(endpoint)\n    if result["scheme"] not in ("http", "https"):\n        raise MonthlyError("API 地址只支持 http 和 https。")\n    host = result["host"]\n    if (not isinstance(host, str) or not host or len(host) > 253 or\n            any(ord(c) < 33 or ord(c) > 126 for c in host) or any(c in host for c in "/\\\\?#@")):\n        raise MonthlyError("API Host 必须是有效域名或没有方括号的 IP。")\n    try:\n        result["host"] = str(ipaddress.ip_address(host))\n    except ValueError:\n        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", host):\n            raise MonthlyError("API Host 格式无效。") from None\n        if any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-")\n               for label in host.split(".")):\n            raise MonthlyError("API Host 的域名标签无效。")\n        result["host"] = host.lower()\n    result["port"] = _integer(result["port"], "API 端口", 1, 65535)\n    path = result["path"]\n    if (not isinstance(path, str) or not path.startswith("/") or not path.endswith("/") or\n            any(ord(c) < 33 or ord(c) > 126 for c in path) or any(c in path for c in "\\\\?#")):\n        raise MonthlyError("API 面板路径需要保留两端斜杠，且不能包含空格、查询或片段。")\n    try:\n        connect = ipaddress.ip_address(result["connect"])\n    except (ValueError, TypeError):\n        raise MonthlyError("API 实际连接地址必须是本机 IP，不能用 DNS 主机名。") from None\n    if connect.is_unspecified or connect.is_multicast or "%" in str(connect):\n        raise MonthlyError("API 实际连接地址不能是通配、组播或带 scope 的地址。")\n    result["connect"] = str(connect)\n    if result.get("ca_file"):\n        result["ca_file"] = _absolute(result["ca_file"], "CA 文件")\n    if result.get("insecure"):\n        raise MonthlyError("无人值守月度任务不支持关闭 HTTPS 证书验证。")\n    return result\n\n\ndef validate_config(config):\n    """返回新字典，不修改调用者的输入；配置只记录令牌文件路径。"""\n    if not isinstance(config, dict):\n        raise MonthlyError("月度配置必须是 JSON 对象。")\n    result = copy.deepcopy(config)\n    if any(key in result for key in ("token", "api_token", "password")):\n        raise MonthlyError("不要把 API 令牌写入 JSON；请使用独立的 root 0600 令牌文件。")\n    if result.get("schema", SCHEMA) != SCHEMA:\n        raise MonthlyError("月度配置版本不兼容。")\n    result["schema"] = SCHEMA\n    result["endpoint"] = validate_endpoint(result.get("endpoint"))\n    service = result.get("service", "s-ui.service")\n    if not isinstance(service, str) or not re.fullmatch(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]*\\.service", service):\n        raise MonthlyError("service 需要填写单个完整 systemd 服务名。")\n    result["service"] = service\n    ids = result.get("client_ids")\n    if not isinstance(ids, list) or not ids or len(ids) > 1000:\n        raise MonthlyError("client_ids 需要包含 1～1000 个明确选中的用户 ID。")\n    checked = [_integer(value, "用户 ID", 1, (1 << 32) - 1) for value in ids]\n    if len(set(checked)) != len(checked):\n        raise MonthlyError("client_ids 不能重复。")\n    result["client_ids"] = sorted(checked)\n    if not isinstance(result.get("reenable_disabled", False), bool):\n        raise MonthlyError("reenable_disabled 必须是 true 或 false。")\n    result["reenable_disabled"] = result.get("reenable_disabled", False)\n    for name, fallback in (("token_file", DEFAULT_TOKEN), ("state_file", DEFAULT_STATE),\n                           ("lock_file", DEFAULT_LOCK)):\n        result[name] = _absolute(result.get(name, fallback), name)\n    if len({result[name] for name in ("token_file", "state_file", "lock_file")}) != 3:\n        raise MonthlyError("令牌、状态和锁文件必须分别使用不同路径。")\n    schedule = schedule_from_config(result)\n    result["anchor_time"] = schedule.clock.strftime("%H:%M:%S")\n    result["first_reset"] = schedule.first.replace(tzinfo=None).isoformat(timespec="seconds")\n    return result\n\n\ndef _canonical(value):\n    # RawMessage 在不同版本可能是 JSON 值或 JSON 字符串；比较语义，忽略排版。\n    if isinstance(value, str):\n        try:\n            return json.loads(value)\n        except ValueError:\n            return value\n    return value\n\n\ndef _fingerprint(value):\n    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)\n    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()\n\n\ndef _plan_hash(config):\n    # 状态不能无提示地移交给另一个服务/面板，或沿用在不同账单周期上。\n    keys = ("service", "endpoint", "first_reset", "anchor_day", "anchor_time", "timezone",\n            "client_ids", "reenable_disabled")\n    return _fingerprint({key: config[key] for key in keys})\n\n\ndef validate_client(client, expected_id):\n    if not isinstance(client, dict) or not CLIENT_FIELDS <= client.keys():\n        raise MonthlyError("按 ID 读取的完整用户字段不齐全；已停止回写。")\n    if _integer(client["id"], "响应用户 ID", 1, (1 << 32) - 1) != expected_id:\n        raise MonthlyError("API 返回的用户 ID 与请求不一致。")\n    for key in ("enable", "autoReset", "delayStart"):\n        if not isinstance(client[key], bool):\n            raise MonthlyError(f"用户 {expected_id} 的 {key} 字段类型不兼容。")\n    for key in ("up", "down", "totalUp", "totalDown", "volume", "expiry", "createdAt",\n                "onlineAt", "resetDays", "nextReset"):\n        _integer(client[key], f"用户 {expected_id} 的 {key}")\n    for key in ("name", "desc", "group", "remark"):\n        if not isinstance(client[key], str) or (key == "name" and not client[key].strip()):\n            raise MonthlyError(f"用户 {expected_id} 的 {key} 字段类型不兼容。")\n    if not isinstance(_canonical(client["config"]), dict):\n        raise MonthlyError("完整用户缺少协议 config；禁止用精简列表回写。")\n    if not all(isinstance(_canonical(client[key]), list) for key in ("inbounds", "links")):\n        raise MonthlyError("完整用户缺少 inbounds/links；已停止回写。")\n    if any(client["total" + key.capitalize()] + client[key] > MAX_COUNTER for key in ("up", "down")):\n        raise MonthlyError("用户累计计数即将超出服务端整数范围，请先人工核查。")\n    return copy.deepcopy(client)\n\n\ndef _get_client(api, client_id):\n    clients = api.clients(client_id)\n    if not isinstance(clients, list) or len(clients) != 1:\n        raise MonthlyError(f"无法唯一读取用户 {client_id}；用户可能已删除。")\n    return validate_client(clients[0], client_id)\n\n\ndef _static_hash(client):\n    kept = {key: (_canonical(value) if key in JSON_FIELDS else value)\n            for key, value in client.items() if key not in MANAGED_FIELDS}\n    return _fingerprint(kept)\n\n\ndef _check_global(api):\n    settings = api.settings()\n    if not isinstance(settings, dict) or not isinstance(settings.get("globalReset"), str):\n        raise MonthlyError("settings 未提供可核实的 globalReset 字段，当前版本不兼容。")\n    value = settings["globalReset"].strip()\n    if value not in ("", "off"):\n        # 不在此处关闭全局任务：那会影响未选中的用户，须交由交互安装器确认。\n        raise MonthlyError("S-UI 已配置重置全部流量的 globalReset；请先明确处理全局任务与本计划的冲突。")\n\n\ndef _host_key(value):\n    if not isinstance(value, str) or not value:\n        raise MonthlyError("节点链接缺少可核实的服务器 Host。")\n    value = value.strip().strip("[]")\n    try:\n        return str(ipaddress.ip_address(value))\n    except ValueError:\n        return value.lower().rstrip(".")\n\n\ndef _link_host(uri):\n    """只解析现有 URI 的服务器，不输出 UUID/密码；不自行重新生成节点。"""\n    if not isinstance(uri, str):\n        raise MonthlyError("现有 local 链接的 URI 字段不兼容。")\n    try:\n        parsed = urlsplit(uri)\n        if parsed.scheme == "vmess":\n            encoded = uri.split("://", 1)[1].split("#", 1)[0].split("?", 1)[0]\n            decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_").decode("utf-8")\n            return _host_key(json.loads(decoded)["add"])\n        if parsed.scheme == "ss" and "@" not in parsed.netloc:\n            # SIP002 通常将 userinfo 编码；旧格式可能把 userinfo@host:port 全部编码。\n            encoded = uri.split("://", 1)[1].split("#", 1)[0].split("?", 1)[0].rstrip("/")\n            decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_").decode("utf-8")\n            parsed = urlsplit("ss://" + decoded)\n        return _host_key(parsed.hostname)\n    except (ValueError, KeyError, TypeError, UnicodeError):\n        raise MonthlyError("不能解析现有 local 链接的服务器；为避免重建错误，已停止月度写入。") from None\n\n\ndef _check_link_rebuild(config, api, before):\n    """任何写入都可能让官方 editbulk 重建 local links，必须在 POST 前核实 Host。\n\n    空 Addrs 时官方 LinkGenerator 使用 HTTP 请求 Host。API 可以连接 loopback，\n    但 Host 必须与该入站现有 local URI 的服务器一致；有显式 Addrs 时使用\n    入站自己的 server，不依赖面板 Host。无法核实的情形直接停止，不在写后\n    才发现节点已变成 127.0.0.1。即使不选择重新启用，原生到期/流量 Job 也\n    可能在 GET→POST 间修改 DB.enable，因此所有提交都执行这个保守前检。\n    """\n    ids = _canonical(before["inbounds"])\n    ids = [_integer(value, "入站 ID", 1, (1 << 32) - 1) for value in ids]\n    if not ids:\n        return  # 没有入站并集时，官方 editbulk 不调用链接重建函数。\n    if not callable(getattr(api, "inbounds", None)):\n        raise MonthlyError("月度写入需要按 ID 核实完整入站 Addrs；API 适配器缺少 inbounds(id)。")\n    links = _canonical(before["links"])\n    for inbound_id in ids:\n        found = api.inbounds(inbound_id)\n        if (not isinstance(found, list) or len(found) != 1 or not isinstance(found[0], dict) or\n                found[0].get("id") != inbound_id or "addrs" not in found[0]):\n            raise MonthlyError("无法唯一读取完整入站及 Addrs，已停止月度写入。")\n        inbound = found[0]\n        if inbound.get("type") not in LINK_TYPES:\n            continue\n        addrs = _canonical(inbound["addrs"])\n        if addrs is None:\n            addrs = []  # 官方 json.Unmarshal(null) 得到空切片，随后回退到请求 Host。\n        if not isinstance(addrs, list):\n            raise MonthlyError("入站 Addrs 格式不兼容，已停止月度写入。")\n        tagged = [item for item in links if isinstance(item, dict) and item.get("type") == "local" and\n                  item.get("remark") == inbound.get("tag")]\n        if not tagged:\n            raise MonthlyError("入站没有可核实的现有 local 链接，已停止月度写入。")\n        current_hosts = {_link_host(item.get("uri")) for item in tagged}\n        if addrs:\n            if any(not isinstance(item, dict) or not isinstance(item.get("server"), str) or not item["server"]\n                   for item in addrs):\n                raise MonthlyError("入站显式 Addrs 缺少服务器，已停止月度写入。")\n            if current_hosts != {_host_key(item["server"]) for item in addrs}:\n                raise MonthlyError("入站显式 Addrs 与现有 local 节点服务器不同；已在清零前停止，请先核实入站与订阅。")\n            continue\n        if current_hosts != {_host_key(config["endpoint"]["host"])}:\n            raise MonthlyError("空 Addrs 入站的现有节点服务器与 API Host 不同；请保留原公网 Host 或设置显式 Addrs，再启用月度恢复。")\n\n\ndef preflight_selected(config, api):\n    """只读核实所选用户、全局冲突及任何提交所需的 Host/Addrs。\n\n    不要求首次边界仍在未来，适用于重复配置和已核实的同服务 endpoint 重绑定。\n    返回完整对象仅供安装器内存使用，不能把这些含 UUID/密码的对象写入日志。\n    """\n    checked = validate_config(config)\n    _check_global(api)\n    selected = [_get_client(api, client_id) for client_id in checked["client_ids"]]\n    for before in selected:\n        _check_link_rebuild(checked, api, before)\n    return selected\n\n\ndef prepare_selected(config, api, now=None):\n    """只关闭所选用户的原生开关；不提前清零、延期或修改额度。\n\n    官方 v1.6.10 的保存逻辑：up/down 同时为零表示清零，任一个非零则从\n    数据库保留当前计数。使用 up=1/down=0 哨兵，避免“读取时为零、提交前\n    已产生新流量”的竞争条件。此约定只在已核对的完整 API 模型上使用。\n    """\n    config = validate_config(config)\n    schedule = schedule_from_config(config)\n    current = now or datetime.now(UTC)\n    if not isinstance(current, datetime) or current.tzinfo is None:\n        raise MonthlyError("now 必须带时区。")\n    if schedule.first.astimezone(UTC) <= current.astimezone(UTC):\n        raise MonthlyError("交互配置的首次重置时间需要晚于当前时间；不能在安装时追溯清零。")\n    # 先核实全部所选 ID，避免后面的用户不存在时已经改变前面的开关。\n    selected = preflight_selected(config, api)\n    result = {"selected": [], "changed": [], "first_reset": schedule.first.isoformat(),\n              "next_expiry": schedule.next_after(schedule.first).isoformat()}\n    for before in selected:\n        client_id = before["id"]\n        if before["autoReset"] or before["delayStart"]:\n            desired = copy.deepcopy(before)\n            desired.update(autoReset=False, delayStart=False, up=1, down=0)\n            api.save_client(desired)\n            after = _get_client(api, client_id)\n            if (after["autoReset"] or after["delayStart"] or after["expiry"] != before["expiry"] or\n                    after["enable"] != before["enable"] or _static_hash(after) != _static_hash(before) or\n                    after["totalUp"] != before["totalUp"] or after["totalDown"] != before["totalDown"] or\n                    after["up"] < before["up"] or after["down"] < before["down"]):\n                raise MonthlyError(f"用户 {client_id} 的原生开关修改未通过完整复核；请人工核查。")\n            result["changed"].append(client_id)\n        else:\n            after = before\n        result["selected"].append({"id": client_id, "name": after["name"],\n                                   "current_expiry": after["expiry"], "volume": after["volume"],\n                                   "enable": after["enable"], "autoReset": after["autoReset"],\n                                   "delayStart": after["delayStart"]})\n    return result\n\n\ndef initial_state(config):\n    config = validate_config(config)\n    return {"schema": SCHEMA, "owner": "reality-site-monthly", "plan_hash": _plan_hash(config),\n            "clients": {}}\n\n\ndef rebind_endpoint(config, state, new_endpoint):\n    """传输变化时保留完成/未决账本，仅重绑定 endpoint 与计划指纹。\n\n    安装器必须先核实新旧地址属于同一个已运行的 systemd 服务及数据库，并持有\n    与 helper 相同的月度锁，再同步原子保存配置和状态。本函数不联网、不改\n    用户、不清空账本；若两文件之间断电，指纹不匹配会阻止任务写 API。\n    """\n    checked = validate_config(config)\n    _state_check(checked, state)\n    updated = copy.deepcopy(checked)\n    updated["endpoint"] = validate_endpoint(new_endpoint)\n    updated = validate_config(updated)\n    state["plan_hash"] = _plan_hash(updated)\n    return updated\n\n\ndef _state_check(config, state):\n    if not isinstance(state, dict):\n        raise MonthlyError("月度状态必须是 JSON 对象。")\n    if not state:\n        state.update(initial_state(config))\n    if (state.get("schema") != SCHEMA or state.get("owner") != "reality-site-monthly" or\n            state.get("plan_hash") != _plan_hash(config) or not isinstance(state.get("clients"), dict)):\n        raise MonthlyError("状态属于其他服务或账单计划；请在交互安装器中核实后重新建立计划。")\n    for key, entry in state["clients"].items():\n        if (key not in {str(value) for value in config["client_ids"]} or not isinstance(entry, dict) or\n                entry.get("status") not in ("complete", "pending", "uncertain", "committed_unconfirmed") or\n                not isinstance(entry.get("before"), dict) or\n                not isinstance(entry.get("static_hash"), str) or\n                not re.fullmatch(r"[a-f0-9]{64}", entry["static_hash"])):\n            raise MonthlyError("月度账本格式损坏；禁止清空账本后自动重试清零。")\n        _integer(entry.get("due_epoch"), "账本 due_epoch")\n        _integer(entry.get("target_expiry"), "账本 target_expiry")\n        if not isinstance(entry.get("period"), str) or not isinstance(entry.get("expected_enable"), bool):\n            raise MonthlyError("月度账本字段不兼容。")\n        for field in ("expiry", "up", "down", "totalUp", "totalDown"):\n            _integer(entry["before"].get(field), "账本 " + field)\n        if not isinstance(entry["before"].get("enable"), bool):\n            raise MonthlyError("月度账本 enable 字段不兼容。")\n\n\ndef _persist(state, callback):\n    if callback is not None:\n        # 回调必须同步原子写入并 fsync。失败直接上抛，禁止继续发送写 API。\n        callback(copy.deepcopy(state))\n\n\ndef _intent(before, due, target, config):\n    return {"status": "pending", "period": due.isoformat(), "due_epoch": int(due.timestamp()),\n            "target_expiry": int(target.timestamp()), "expected_enable":\n                True if config["reenable_disabled"] else before["enable"],\n            "static_hash": _static_hash(before),\n            "before": {key: before[key] for key in\n                       ("expiry", "up", "down", "totalUp", "totalDown", "enable")}}\n\n\ndef _observed_commit(client, intent, acknowledged=False):\n    before = intent["before"]\n    if (client["expiry"] != intent["target_expiry"] or client["autoReset"] or client["delayStart"] or\n            client["enable"] != intent["expected_enable"] or _static_hash(client) != intent["static_hash"]):\n        return False\n    # 实时统计会在重置后很快再产生非零 up/down，不能要求回读永远等于 0。\n    # 累计计数至少包含重置前已观测的流量，才有清零曾执行的证据。\n    if any(client["total" + key.capitalize()] < before["total" + key.capitalize()] + before[key]\n           for key in ("up", "down")):\n        return False\n    observable = (before["expiry"] != intent["target_expiry"] or\n                  before["enable"] != intent["expected_enable"] or before["up"] > 0 or before["down"] > 0)\n    # 请求已获确认且原本没有流量、回读也没有流量：期望结果已满足。\n    # 无响应且所有字段原本就匹配时无法判定，必须保守停下，不能盲目重发。\n    return observable or (acknowledged and client["up"] == 0 and client["down"] == 0)\n\n\ndef run_due(config, api, state, now=None, persist=None):\n    """执行最近到期的月度边界，只操作指定用户。\n\n    state 原地更新；返回值包括同一 state。纯函数测试可不提供 persist；\n    正式调用必须提供持久化回调，或直接使用本文件的 CLI（已带锁和 fsync）。\n    API 应实现 settings()、clients(id)、save_client(完整对象) 三个方法。\n    """\n    config = validate_config(config)\n    _state_check(config, state)\n    schedule = schedule_from_config(config)\n    due = schedule.due(now or datetime.now(UTC))\n    result = {"due": due.isoformat() if due else None, "changed": [], "verified": [],\n              "skipped": [], "errors": [], "state": state}\n    if due is None:\n        return result\n    _check_global(api)\n    target = schedule.next_after(due)\n    entries = state["clients"]\n    for client_id in config["client_ids"]:\n        key = str(client_id)\n        previous = entries.get(key)\n        if previous and previous.get("status") in ("pending", "uncertain", "committed_unconfirmed"):\n            try:\n                current = _get_client(api, client_id)\n                observed = _observed_commit(current, previous, previous.get("acknowledged", False))\n            except (MonthlyError, OSError, ValueError, TypeError, KeyError):\n                observed = False\n            if observed and previous.get("acknowledged") is True:\n                # 已持久化 API 成功确认，先前只是回读失败；现在复核通过即可完成。\n                previous.update(status="complete", observed=True)\n                result["verified"].append(client_id)\n                _persist(state, persist)\n                if previous["due_epoch"] >= int(due.timestamp()):\n                    result["skipped"].append(client_id)\n                    continue\n                # 上次已确认的请求属于更早月份；继续处理当前最近周期一次。\n            elif observed:\n                # 崩溃可能发生在收到成功响应、尚未记账时。只能证明数据库已写入，\n                # 无法证明核心已应用，因此仍留待管理员核查，不自动再清零。\n                previous.update(status="committed_unconfirmed", observed=True)\n                result["verified"].append(client_id)\n                _persist(state, persist)\n                result["errors"].append({"id": client_id, "code": "manual_review",\n                                         "message": "先前清零请求仅确认数据库提交；已阻止重复清零，请核查核心。"})\n                continue\n            else:\n                previous.update(status="uncertain", observed=False)\n                _persist(state, persist)\n                result["errors"].append({"id": client_id, "code": "manual_review",\n                                         "message": "先前清零请求结果未完全确认；仅回读，已阻止重复清零，请核查数据库与核心。"})\n                continue\n        if previous and previous.get("status") == "complete":\n            if previous.get("due_epoch", -1) >= int(due.timestamp()):\n                result["skipped"].append(client_id)\n                continue\n        elif previous:\n            result["errors"].append({"id": client_id, "code": "invalid_journal",\n                                     "message": "用户账本状态无效；已停止自动写入。"})\n            continue\n        try:\n            before = _get_client(api, client_id)\n            if before["autoReset"] or before["delayStart"]:\n                raise MonthlyError("原生 autoReset/delayStart 已重新开启，请先处理冲突。")\n            if before["expiry"] > int(target.timestamp()):\n                raise MonthlyError("已有到期时间晚于目标下月边界；已阻止缩短到期时间及清零，请核实计划。")\n            _check_link_rebuild(config, api, before)\n        except (MonthlyError, OSError, ValueError, TypeError) as error:\n            result["errors"].append({"id": client_id, "code": "preflight",\n                                     "message": str(error) if isinstance(error, MonthlyError) else "读取完整用户失败；尚未发送清零请求。"})\n            continue\n        intent = _intent(before, due, target, config)\n        entries[key] = intent\n        _persist(state, persist)  # 必须位于 POST 前；崩溃恢复才知道有一个未决请求。\n        desired = copy.deepcopy(before)\n        desired.update(up=0, down=0, expiry=int(target.timestamp()), autoReset=False,\n                       delayStart=False, enable=intent["expected_enable"])\n        acknowledged = False\n        try:\n            api.save_client(desired)\n            acknowledged = True\n        except Exception:\n            # 失败响应也可能发生在数据库提交之后。不要把它当作可安全重试的证据。\n            pass\n        intent["acknowledged"] = acknowledged\n        try:\n            after = _get_client(api, client_id)\n            observed = _observed_commit(after, intent, acknowledged)\n        except (MonthlyError, OSError, ValueError, TypeError):\n            observed = False\n        if observed and acknowledged:\n            intent.update(status="complete", observed=True)\n            result["changed"].append(client_id)\n            result["verified"].append(client_id)\n        else:\n            intent.update(status="committed_unconfirmed" if observed else "uncertain", observed=observed)\n            result["errors"].append({"id": client_id, "code": "manual_review",\n                                     "message": "清零请求结果未完全确认；已记账并停止该用户的重复写入，请核查数据库与核心。"})\n            if observed:\n                result["verified"].append(client_id)\n        _persist(state, persist)\n    return result\n\n\ndef acknowledge_client(config, state, api, client_id):\n    """管理员已核查核心后，解除一个已观察到提交的未决账本；本函数不清零。"""\n    config = validate_config(config)\n    _state_check(config, state)\n    if client_id not in config["client_ids"]:\n        raise MonthlyError("该用户未在当前月度计划中。")\n    entry = state["clients"].get(str(client_id))\n    if not entry or entry.get("status") not in ("pending", "uncertain", "committed_unconfirmed"):\n        raise MonthlyError("该用户没有待确认的请求。")\n    if not _observed_commit(_get_client(api, client_id), entry, acknowledged=True):\n        raise MonthlyError("未观察到原请求完整提交；不能把它标记为完成。请先人工处理，不要直接再次清零。")\n    entry.update(status="complete", observed=True, acknowledged=True, manually_confirmed=True)\n    return state\n\n\ndef _local_connect(address):\n    ip = ipaddress.ip_address(address)\n    if ip.is_loopback:\n        return\n    try:\n        command = subprocess.run(["ip", "-j", "address", "show"], check=True, capture_output=True,\n                                 text=True, timeout=5)\n        local = {str(ipaddress.ip_address(item["local"])) for link in json.loads(command.stdout)\n                 for item in link.get("addr_info", []) if "local" in item}\n    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):\n        raise MonthlyError("无法核实 API 实际连接 IP 是否属于本机；需要 iproute2。") from None\n    if str(ip) not in local:\n        raise MonthlyError("月度 API 只能连接 loopback 或已核实属于本机的地址，不能发送令牌到远端。")\n\n\nclass API:\n    """连接本机 IP，同时保留原 Host、TLS SNI 和完整面板路径。"""\n\n    def __init__(self, endpoint, token, *, ca_file=None):\n        self.endpoint = validate_endpoint(endpoint)\n        _local_connect(self.endpoint["connect"])\n        if not isinstance(token, str) or not token or len(token) > 4096 or any(not 33 <= ord(c) <= 126 for c in token):\n            raise MonthlyError("API 令牌为空或包含不允许的字符。")\n        self._token = token\n        self._ca_file = ca_file or endpoint.get("ca_file")\n\n    def request(self, name, form=None):\n        endpoint = self.endpoint\n        host = "[" + endpoint["host"] + "]" if ":" in endpoint["host"] else endpoint["host"]\n        connection = http.client.HTTPConnection(endpoint["connect"], endpoint["port"], timeout=15)\n        try:\n            connection.connect()\n            if endpoint["scheme"] == "https":\n                context = ssl.create_default_context(cafile=self._ca_file)\n                connection.sock = context.wrap_socket(connection.sock, server_hostname=endpoint["host"])\n            headers = {"Host": host + ":" + str(endpoint["port"]), "Token": self._token}\n            body = None\n            if form is not None:\n                body = urlencode(form).encode("utf-8")\n                headers["Content-Type"] = "application/x-www-form-urlencoded"\n            connection.request("POST" if form is not None else "GET",\n                               endpoint["path"] + "apiv2/" + name, body, headers)\n            response = connection.getresponse()\n            raw = response.read(MAX_RESPONSE + 1)\n            if response.status != 200 or len(raw) > MAX_RESPONSE:\n                raise APIError("S-UI API 状态码或响应长度异常；请核实地址、路径与令牌。")\n            payload = json.loads(raw)\n            if not isinstance(payload, dict) or payload.get("success") is not True:\n                raise APIError("S-UI API 未确认成功；未输出正文或令牌。")\n            return payload.get("obj")\n        except (OSError, ValueError, http.client.HTTPException):\n            raise APIError("S-UI API 请求、TLS 校验或 JSON 解析失败；未输出正文或令牌。") from None\n        finally:\n            connection.close()\n\n    def settings(self):\n        settings = self.request("settings")\n        if not isinstance(settings, dict) or not all(isinstance(k, str) and isinstance(v, str)\n                                                   for k, v in settings.items()):\n            raise APIError("S-UI settings 响应格式不兼容。")\n        return settings\n\n    def clients(self, client_id=None):\n        name = "clients"\n        if client_id is not None:\n            name += "?id=" + str(_integer(client_id, "用户 ID", 1, (1 << 32) - 1))\n        result = self.request(name)\n        if not isinstance(result, dict) or not isinstance(result.get("clients"), list):\n            raise APIError("S-UI clients 响应格式不兼容。")\n        return result["clients"]\n\n    def inbounds(self, inbound_id):\n        name = "inbounds?id=" + str(_integer(inbound_id, "入站 ID", 1, (1 << 32) - 1))\n        result = self.request(name)\n        if not isinstance(result, dict) or not isinstance(result.get("inbounds"), list):\n            raise APIError("S-UI inbounds 响应格式不兼容。")\n        return result["inbounds"]\n\n    def save_client(self, client):\n        # edit 无条件重建 local links，空 Addrs 会使用请求 Host 改写 server。\n        # 单元素 editbulk 在 enable/inbounds 不变时从数据库保留 Config/Links；\n        # 原生 Job 可能并发改变 enable，所以任何提交都须执行 _check_link_rebuild 前检。\n        self.request("save", {"object": "clients", "action": "editbulk",\n                              "data": json.dumps([client], ensure_ascii=False, allow_nan=False)})\n\n\ndef require_linux_root():\n    if sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0 or fcntl is None:\n        raise MonthlyError("正式运行需要 Linux root；Windows 仅用于运行纯函数测试。")\n\n\ndef _check_ancestors(path):\n    for parent in reversed(path.parents):\n        if parent.is_symlink():\n            raise MonthlyError("私有文件路径不能经过符号链接。")\n        if not parent.is_dir():\n            raise MonthlyError("私有文件的父目录不存在；请先用安装器创建目录。")\n\n\ndef _check_private_fd(fd):\n    metadata = os.fstat(fd)\n    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or\n            stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):\n        raise MonthlyError("私有文件需要是 root 所有、0600 或更严格的单链接普通文件。")\n\n\ndef read_private(path, limit=MAX_RESPONSE):\n    require_linux_root()\n    path = Path(path)\n    _check_ancestors(path)\n    try:\n        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n    except OSError:\n        raise MonthlyError("无法安全读取私有文件；请核实路径、所有者和权限。") from None\n    try:\n        _check_private_fd(fd)\n        with os.fdopen(fd, "rb", closefd=False) as handle:\n            result = handle.read(limit + 1)\n        if len(result) > limit:\n            raise MonthlyError("私有文件超过允许长度。")\n        return result.decode("utf-8")\n    except UnicodeError:\n        raise MonthlyError("私有文件必须使用 UTF-8 编码。") from None\n    finally:\n        os.close(fd)\n\n\ndef write_private_json(path, value):\n    """原子替换、fsync 文件与目录；权限不依赖调用者当前 umask。"""\n    require_linux_root()\n    path = Path(path)\n    _check_ancestors(path)\n    parent = path.parent.stat()\n    if parent.st_uid != 0 or stat.S_IMODE(parent.st_mode) & 0o022:\n        raise MonthlyError("状态目录需要 root 所有，且不能允许其他用户写入。")\n    if path.is_symlink():\n        raise MonthlyError("禁止替换符号链接状态文件。")\n    if path.exists():\n        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n        try:\n            _check_private_fd(fd)\n        finally:\n            os.close(fd)\n    data = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\\n").encode("utf-8")\n    fd, temporary = tempfile.mkstemp(prefix=".s-ui-monthly-", dir=path.parent)\n    try:\n        os.fchmod(fd, 0o600)\n        with os.fdopen(fd, "wb") as handle:\n            handle.write(data)\n            handle.flush()\n            os.fsync(handle.fileno())\n        os.replace(temporary, path)\n        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)\n        try:\n            os.fsync(directory)\n        finally:\n            os.close(directory)\n    finally:\n        if os.path.exists(temporary):\n            os.unlink(temporary)\n\n\ndef _load_state(config):\n    path = Path(config["state_file"])\n    if not path.exists() and not path.is_symlink():\n        # 安装器会显式建立新计划账本。已运行计划若丢失账本，自动重建会让同一\n        # 周期再清零，因此 CLI 只能失败；纯函数 initial_state 仅用于明确新建。\n        raise MonthlyError("月度账本缺失；已停止全部 API 操作，请核查备份，不能自动重建后重试清零。")\n    try:\n        state = json.loads(read_private(path, 1024 * 1024))\n    except ValueError:\n        raise MonthlyError("月度状态 JSON 损坏；禁止清空账本后自动重试清零。") from None\n    if not isinstance(state, dict) or not state:\n        # _state_check 为纯函数测试允许 {} 明确新建，但正式 CLI 不得用这个捷径：\n        # 被误截断成 {} 的旧账本与明确新计划无法区分，必须保守停止。\n        raise MonthlyError("月度账本为空或不完整；已停止全部 API 操作，不能自动重建后重试清零。")\n    _state_check(config, state)\n    return state\n\n\ndef _acquire_lock(fd, seconds):\n    """默认非阻塞；定时器可明确选择最多 60 秒的有界等待，不轮询 API。"""\n    seconds = _integer(seconds, "--wait-lock", 0, 60)\n    deadline = time.monotonic() + seconds\n    while True:\n        try:\n            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n            return True\n        except BlockingIOError:\n            if seconds == 0:\n                return False\n            remaining = deadline - time.monotonic()\n            if remaining <= 0:\n                raise MonthlyError("等待月度锁超时；本次未发送任何 API 请求，请在安装器释放锁后重新补查。")\n            time.sleep(min(0.1, remaining))\n            if time.monotonic() >= deadline:\n                raise MonthlyError("等待月度锁超时；本次未发送任何 API 请求，请在安装器释放锁后重新补查。")\n\n\ndef main(argv=None):\n    parser = argparse.ArgumentParser(description="S-UI 自然月账单重置；仅操作配置中的用户。")\n    parser.add_argument("--config", default=DEFAULT_CONFIG)\n    parser.add_argument("--status", action="store_true", help="只显示日期与安全摘要，不调用 API")\n    parser.add_argument("--wait-lock", type=int, default=0,\n                        help="定时器专用锁等待秒数，0 默认非阻塞，范围 0～60；不轮询 API")\n    parser.add_argument("--acknowledge-client", type=int, help="人工核查后确认一个已观察到提交的用户")\n    parser.add_argument("--confirm-core-applied", action="store_true", help="确认已人工检查数据库及核心")\n    args = parser.parse_args(argv)\n    lock = None\n    try:\n        _integer(args.wait_lock, "--wait-lock", 0, 60)\n        require_linux_root()\n        config = validate_config(json.loads(read_private(args.config, 1024 * 1024)))\n        original_lock_file = config["lock_file"]\n        lock_path = Path(config["lock_file"])\n        _check_ancestors(lock_path)\n        lock = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)\n        _check_private_fd(lock)\n        if not _acquire_lock(lock, args.wait_lock):\n            print("已有月度任务运行，本次未发送任何请求。")\n            return 0\n        # 等待期间安装器可能已原子替换 endpoint、Token 路径和计划。拿到锁后\n        # 重新读取全部配置，避免请求旧面板；锁路径变化则不能继续沿用旧锁。\n        config = validate_config(json.loads(read_private(args.config, 1024 * 1024)))\n        if config["lock_file"] != original_lock_file:\n            raise MonthlyError("等待期间月度锁路径已改变；未发送 API 请求，请使用新配置重新运行。")\n        state = _load_state(config)\n        schedule = schedule_from_config(config)\n        due = schedule.due(datetime.now(UTC))\n        if args.status:\n            print(json.dumps({"service": config["service"], "first_reset": schedule.first.isoformat(),\n                              "anchor_day": schedule.day, "timezone": config["timezone"],\n                              "due": due.isoformat() if due else None,\n                              "clients": {key: {field: entry.get(field) for field in\n                                               ("status", "period", "target_expiry", "observed")}\n                                          for key, entry in state["clients"].items()}},\n                             ensure_ascii=False, indent=2))\n            return 0\n        if args.acknowledge_client is not None and not args.confirm_core_applied:\n            raise MonthlyError("确认未决请求需要同时指定 --confirm-core-applied，表示已人工核查核心。")\n        if args.confirm_core_applied and args.acknowledge_client is None:\n            raise MonthlyError("--confirm-core-applied 需要同时指定 --acknowledge-client ID。")\n        token = read_private(config["token_file"], 8192).strip()\n        api = API(config["endpoint"], token)\n        if args.acknowledge_client is not None:\n            acknowledge_client(config, state, api, args.acknowledge_client)\n            write_private_json(config["state_file"], state)\n            print(f"已记录用户 {args.acknowledge_client} 的人工核查结果；没有再次清零。")\n            return 0\n        result = run_due(config, api, state, persist=lambda value: write_private_json(config["state_file"], value))\n        print(json.dumps({key: result[key] for key in ("due", "changed", "verified", "skipped", "errors")},\n                         ensure_ascii=False))\n        return 1 if result["errors"] else 0\n    except (MonthlyError, OSError, ValueError) as error:\n        # 标准库/网络原始异常可能含路径、请求正文；仅 MonthlyError 可直接显示。\n        message = str(error) if isinstance(error, MonthlyError) else "配置或私有文件操作失败；未输出令牌或 API 正文。"\n        print("错误：" + message, file=sys.stderr)\n        return 1\n    finally:\n        if lock is not None:\n            os.close(lock)\n\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'
MARKER = "# Managed by reality-site-setup"
INCLUDE_HTTP = "# reality-site-setup HTTP include"
INCLUDE_STREAM = "# reality-site-setup stream include"
OPENLIST_INSTALLER = "https://raw.githubusercontent.com/bingbinghj/OpenList/main/script/v4.sh"
ACME_SOURCE = "https://codeload.github.com/acmesh-official/acme.sh/tar.gz/master"


def say(message):
    print(message, flush=True)


def run(args, *, check=True, quiet=False, timeout=180, cwd=None, env_overrides=None, live=False):
    command = [str(arg) for arg in args]
    env = dict(os.environ, LC_ALL="C", DEBIAN_FRONTEND="noninteractive")
    if env_overrides:
        env.update(env_overrides)
    result = subprocess.run(command, capture_output=not live, text=True, errors="replace",
                            timeout=timeout, cwd=cwd, env=env)
    if check and result.returncode:
        raise RuntimeError("执行失败：" + shlex.join(command) + "\n" +
                           (result.stderr or "").strip() + "\n" + (result.stdout or "").strip())
    if not quiet and (result.stdout or "").strip():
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
        self.sui_binding = self.at("/var/lib/reality-site/s-ui-tls.json")
        self.sui_panel = self.at("/var/lib/reality-site/s-ui-panel.json")
        self.sui_monthly_config = self.at("/etc/reality-site/s-ui-monthly.json")
        self.sui_monthly_token = self.at("/etc/reality-site/s-ui-monthly.token")
        self.sui_monthly_state = self.at("/var/lib/reality-site/s-ui-monthly-state.json")
        self.sui_monthly_receipt = self.at("/var/lib/reality-site/s-ui-monthly-setup.json")
        self.sui_monthly_lock = self.at("/run/lock/reality-site-s-ui-monthly.lock")
        self.sui_monthly_helper = self.at("/usr/local/lib/reality-site/sui-monthly-reset.py")
        self.sui_monthly_service = self.at("/etc/systemd/system/reality-site-s-ui-monthly.service")
        self.sui_monthly_timer = self.at("/etc/systemd/system/reality-site-s-ui-monthly.timer")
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
        if args.action not in ("site", "status", "sui-panel-off", "sui-panel-on",
                "sui-monthly-menu", "sui-monthly-setup", "sui-monthly-status",
                "sui-monthly-stop", "sui-monthly-acknowledge") and not settings.domain:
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


SUI_TLS_KEYS = ("webCertFile", "webKeyFile", "subCertFile", "subKeyFile")


def sui_unit(value):
    """只接受单个 systemd 服务名，避免把选项或 shell 文本误当服务名。"""
    if not re.fullmatch(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]*", value or ""):
        raise ValueError("S-UI 服务名格式错误，请填写例如 s-ui.service。")
    return value if value.endswith(".service") else value + ".service"


def sui_path(value):
    """与官方 GetWebPath/GetSubPath 一样补齐两端斜杠，保留路径本身。"""
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        raise ValueError("S-UI 路径格式错误。")
    value = value or "/"
    return ("" if value.startswith("/") else "/") + value + ("" if value.endswith("/") else "/")


@dataclass(frozen=True)
class SuiEndpoint:
    scheme: str
    host: str
    port: int
    path: str
    connect: str = "127.0.0.1"

    @property
    def authority(self):
        host = "[" + self.host + "]" if ":" in self.host else self.host
        return host + ":" + str(self.port)

    @property
    def url(self):
        return self.scheme + "://" + self.authority + self.path


def sui_url(value, connect="127.0.0.1"):
    """URL 只决定 Host/SNI、端口和路径；传输始终连接核验过的本机 IP。"""
    parsed = urllib.parse.urlsplit(value)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or
            parsed.username is not None or parsed.password is not None or
            parsed.query or parsed.fragment or any(ord(c) < 33 for c in value)):
        raise ValueError("请填写 S-UI 原有完整面板地址，如 http://127.0.0.1:2095/8888/。")
    host = parsed.hostname
    try:
        ipaddress.ip_address(host)
    except ValueError:
        host = domain(host)
    number = port(parsed.port or (443 if parsed.scheme == "https" else 80))
    return SuiEndpoint(parsed.scheme, host, number, sui_path(parsed.path),
                       str(ipaddress.ip_address(connect)))


def sui_token(args):
    """交互/环境令牌不额外写入状态、回执或钩子；完整 DB 可能含原有认证资料。"""
    token_file = getattr(args, "sui_token_file", None)
    if token_file:
        path = Path(token_file)
        if path.is_symlink() or not path.is_file():
            raise ValueError("S-UI 令牌文件必须是普通文件，不能是符号链接。")
        metadata = path.stat()
        if metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o077:
            raise ValueError("S-UI 令牌文件需属于 root 且权限为 0600 或更严格。")
        token = path.read_text("utf-8").strip()
    else:
        token = os.environ.get("SUI_API_TOKEN", "").strip()
        if not token:
            try:
                with warnings.catch_warnings():
                    # 无 /dev/tty 时禁止 getpass 降级成可能回显的普通输入。
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    token = getpass.getpass("请输入 S-UI 完整 API 令牌（输入不显示）：").strip()
            except (EOFError, OSError, getpass.GetPassWarning) as error:
                raise ValueError("非交互运行请设置 SUI_API_TOKEN 或 --sui-token-file。") from error
    if not token or len(token) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValueError("S-UI API 令牌为空或含有不允许的字符。")
    return token


class SuiAPI:
    """官方 apiv2 的最小客户端；不跟随重定向，不使用代理环境变量。"""
    def __init__(self, endpoint, token, *, ca_file=None, insecure=False):
        self.endpoint = endpoint
        self.token = token
        self.ca_file = ca_file
        self.insecure = insecure

    def request(self, name, form=None):
        endpoint = self.endpoint
        connection = http.client.HTTPConnection(endpoint.connect, endpoint.port, timeout=5)
        try:
            connection.connect()
            if endpoint.scheme == "https":
                # insecure 仅由用户明确选择，用于替换本机旧自签名/过期证书；
                # 新证书上线及续期验收始终使用严格校验。
                context = (ssl._create_unverified_context() if self.insecure else
                           ssl.create_default_context(cafile=self.ca_file))
                connection.sock = context.wrap_socket(connection.sock, server_hostname=endpoint.host)
            headers = {"Host": endpoint.authority, "Token": self.token}
            body = None
            if form is not None:
                body = urllib.parse.urlencode(form).encode("utf-8")
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            connection.request("POST" if form is not None else "GET",
                               endpoint.path + "apiv2/" + name, body, headers)
            response = connection.getresponse()
            raw = response.read(8 * 1024 * 1024 + 1)
            if response.status != 200 or len(raw) > 8 * 1024 * 1024:
                raise RuntimeError("S-UI API 的状态码或响应长度异常；请核对令牌、Host 和完整路径。")
            obj = json.loads(raw)
            # 官方失败响应也可能是 HTTP 200，不能只看 curl/HTTP 的退出状态。
            if not isinstance(obj, dict) or obj.get("success") is not True:
                raise RuntimeError("S-UI API 未确认操作成功；未输出响应正文或令牌。")
            return obj.get("obj")
        finally:
            connection.close()

    def settings(self):
        obj = self.request("settings")
        required = (*SUI_TLS_KEYS, "webPort", "webPath", "webListen", "webDomain",
                    "subPort", "subPath", "subListen", "subDomain")
        if (not isinstance(obj, dict) or not all(key in obj for key in required) or
                not all(isinstance(key, str) and isinstance(value, str) for key, value in obj.items())):
            raise RuntimeError("S-UI settings 响应结构不兼容，已停止配置。")
        return obj

    def save_tls(self, values):
        if set(values) != set(SUI_TLS_KEYS) or not all(isinstance(v, str) for v in values.values()):
            raise ValueError("S-UI 证书更新只能包含四个证书/密钥键。")
        # 官方 Save 在事务内处理部分 settings；绝不回传整张设置表。
        self.request("save", {"object": "settings", "action": "set",
                             "data": json.dumps(values, ensure_ascii=False)})

    def restart(self):
        # 官方 restartApp 延迟约 3 秒发送 SIGHUP；restartSb 不会重建 Web/Sub。
        self.request("restartApp", {})

    def save_panel_listen(self, value):
        """公网面板开关只提交 webListen，不带订阅或核心设置。"""
        if not isinstance(value, str):
            raise ValueError("S-UI 原监听必须是字符串。")
        if value:
            ipaddress.ip_address(value)
        self.request("save", {"object": "settings", "action": "set",
                             "data": json.dumps({"webListen": value})})


@dataclass(frozen=True)
class SuiService:
    unit: str
    binary: Path
    db_folder: Path
    database: Path
    pid: int
    user: str = "root"


class SuiBinder:
    """只对已运行的 S-UI 绑定现有证书；不安装面板，不修改数据库结构。"""
    def __init__(self, deployment, *, api_factory=SuiAPI, sleeper=time.sleep):
        self.deployment = deployment
        self.paths = deployment.paths
        self.run = deployment.run
        self.api_factory = api_factory
        self.sleep = sleeper

    def service_record(self, unit, *, automatic=False):
        unit = sui_unit(unit)
        result = self.run(["systemctl", "show", unit, "--property=LoadState",
                           "--property=ActiveState", "--property=MainPID", "--property=User",
                           "--property=RootDirectory", "--property=RootImage"], check=False, quiet=True)
        values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if values.get("LoadState") != "loaded" or values.get("ActiveState") != "active":
            raise RuntimeError("S-UI 服务未安装或未运行：" + unit)
        if values.get("RootDirectory") or values.get("RootImage"):
            raise RuntimeError("S-UI 使用隔离根目录，需先使证书路径在服务内可读；脚本未修改其隔离配置。")
        pid = int(values.get("MainPID", "0"))
        if pid <= 0:
            raise RuntimeError("S-UI 服务没有可核验的主进程。")
        proc = self.paths.at("/proc/" + str(pid))
        binary = (proc / "exe").resolve(strict=True)
        if not binary.is_file() or (automatic and binary.name != "sui"):
            raise RuntimeError("服务主进程不是可识别的 S-UI 二进制。")
        version = self.run([binary, "-v"], check=False, quiet=True, timeout=10)
        match = re.search(r"S-UI\s+Panel\s+v?(\d+\.\d+\.\d+)", version.stdout)
        if not match or tuple(map(int, match[1].split("."))) < (1, 6, 10):
            raise RuntimeError("此动作要求已安装的官方 S-UI v1.6.10 或更新兼容版本。")
        # 从真实进程读取 DB 环境与 argv[0]，不能把 /usr/local/s-ui 当成必然路径。
        env = {}
        for item in (proc / "environ").read_bytes().split(b"\0"):
            if b"=" in item:
                key, value = item.split(b"=", 1)
                env[os.fsdecode(key)] = os.fsdecode(value)
        cwd = (proc / "cwd").resolve(strict=True)
        invoked = Path(os.fsdecode((proc / "cmdline").read_bytes().split(b"\0")[0]))
        if not invoked.is_absolute():
            invoked = cwd / invoked
        folder = Path(env.get("SUI_DB_FOLDER") or str(invoked.parent / "db"))
        if not folder.is_absolute():
            folder = cwd / folder
        folder = folder.resolve()
        database = folder / "s-ui.db"
        if database.is_symlink() or not database.is_file():
            raise RuntimeError("未找到该 S-UI 进程实际使用的原生数据库；未创建或修改数据库。")
        with database.open("rb") as source:
            header = source.read(16)
        if header != b"SQLite format 3\0":
            raise RuntimeError("未找到该 S-UI 进程实际使用的原生数据库；未创建或修改数据库。")
        return SuiService(unit, binary, folder, database, pid, values.get("User") or "root")

    def discover_service(self, requested=None):
        if requested:
            return self.service_record(requested)
        result = self.run(["systemctl", "list-units", "--type=service", "--state=running",
                           "--no-legend", "--plain"], quiet=True)
        units = {line.split()[0] for line in result.stdout.splitlines() if line.split()}
        services = []
        for unit in sorted(units):
            try:
                services.append(self.service_record(unit, automatic=True))
            except (RuntimeError, OSError, ValueError):
                continue
        if len(services) != 1:
            raise RuntimeError("未找到唯一的兼容 S-UI 服务；请用 --sui-service 指定已运行的服务名。")
        return services[0]

    def local_addresses(self):
        result = self.run(["ip", "-j", "address", "show"], quiet=True)
        addresses = {"127.0.0.1", "::1"}
        for interface in json.loads(result.stdout):
            for info in interface.get("addr_info", []):
                if info.get("local"):
                    addresses.add(str(ipaddress.ip_address(info["local"])))
        return addresses

    def endpoints(self, values, settings, preferred):
        addresses = self.local_addresses()
        if preferred not in addresses:
            raise ValueError("--sui-connect 必须是本机已配置的 IP，不能连接远程面板。")
        endpoints = []
        for prefix in ("web", "sub"):
            host = domain(values[prefix + "Domain"] or settings.domain)
            listen = values[prefix + "Listen"].strip("[]")
            if listen in ("", "0.0.0.0"):
                connect = preferred if ":" not in preferred or listen == "" else "127.0.0.1"
            elif listen == "::":
                connect = preferred if ":" in preferred else "::1"
            else:
                connect = str(ipaddress.ip_address(listen))
            if connect not in addresses:
                raise ValueError("S-UI 监听地址不在本机接口中，已停止配置。")
            endpoints.append(SuiEndpoint("https", host, port(values[prefix + "Port"]),
                                         sui_path(values[prefix + "Path"]), connect))
        return endpoints

    def listeners(self, service, endpoints):
        result = self.run(["ss", "-H", "-lntp"], quiet=True)
        for endpoint in endpoints:
            found = False
            for line in result.stdout.splitlines():
                fields = line.split()
                if (len(fields) >= 4 and fields[3].endswith(":" + str(endpoint.port)) and
                        re.search(r"\bpid=" + str(service.pid) + r"(?:,|\))", line)):
                    found = True
            if not found:
                raise RuntimeError("面板/订阅 TCP " + str(endpoint.port) +
                                   " 未由所选 S-UI 进程监听，已停止配置。")

    def validate(self, settings, endpoints, service=None):
        self.deployment.validate_certificate(settings)
        ca = self.paths.at("/etc/ssl/certs/ca-certificates.crt")
        if not ca.is_file():
            raise RuntimeError("缺少系统 CA 证书，不能严格验收 S-UI HTTPS。")
        for host in sorted({endpoint.host for endpoint in endpoints}):
            # 现有 webDomain/subDomain 也必须被证书覆盖；不偷偷修改它们。
            self.run(["openssl", "verify", "-purpose", "sslserver", "-verify_hostname", host,
                      "-CAfile", ca, "-untrusted", self.paths.cert, self.paths.cert], quiet=True)
        if service and service.user not in ("root", "0"):
            for path in (self.paths.cert, self.paths.key):
                result = self.run(["runuser", "-u", service.user, "--", "test", "-r", path],
                                  check=False, quiet=True)
                if result.returncode:
                    raise RuntimeError("S-UI 服务用户不能读取证书/密钥；请先配置必要读取权限，脚本未放宽私钥权限。")

    def fingerprint(self):
        match = re.search(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
                          self.paths.cert.read_text("ascii"), re.S)
        if not match:
            raise RuntimeError("证书文件缺少叶证书 PEM。")
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(match[0])).hexdigest()

    def probe(self, endpoints):
        expected = self.fingerprint()
        context = ssl.create_default_context(cafile=self.paths.at("/etc/ssl/certs/ca-certificates.crt"))
        for endpoint in endpoints:
            # 一次新 TLS 握手既触发 S-UI 原生 mtime 热加载，也验证真正发出的证书。
            with socket.create_connection((endpoint.connect, endpoint.port), timeout=5) as sock:
                with context.wrap_socket(sock, server_hostname=endpoint.host) as tls:
                    if hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest() != expected:
                        raise RuntimeError("S-UI 实际提供的证书与安装证书不一致。")

    @staticmethod
    def verify_values(actual, expected, *, all_settings=True, keys=None):
        keys = keys if keys is not None else (expected if all_settings else SUI_TLS_KEYS)
        if any(actual.get(key) != expected[key] for key in keys):
            raise RuntimeError("S-UI 设置读回不一致，已触发恢复；端口、路径和其他设置不得被改写。")

    def wait_api(self, api, expected, endpoints=None, *, all_settings=True, keys=None, listener_check=None):
        error = None
        for attempt in range(24):
            try:
                self.verify_values(api.settings(), expected, all_settings=all_settings, keys=keys)
                if endpoints is not None:
                    self.probe(endpoints)
                if listener_check is not None:
                    listener_check()
                return
            except (OSError, RuntimeError, ValueError, http.client.HTTPException) as caught:
                error = caught
                if attempt < 23:
                    self.sleep(1)
        raise RuntimeError("S-UI 重建后未通过本机读回/HTTPS 验收。") from error

    def official_backup(self, service, folder):
        destination = folder / "s-ui-before.db"
        self.run([service.binary, "backup", "-output", destination], quiet=True, timeout=60,
                 cwd=service.binary.parent, env_overrides={"SUI_DB_FOLDER": str(service.db_folder),
                                                         "SUI_API_TOKEN": ""})
        if not destination.is_file():
            raise RuntimeError("S-UI 官方备份未生成有效数据库；尚未绑定证书。")
        with destination.open("rb") as source:
            if source.read(16) != b"SQLite format 3\0":
                raise RuntimeError("S-UI 官方备份未生成有效数据库；尚未绑定证书。")
        destination.chmod(0o600)
        # 只做 SQLite 原生只读完整性检查，不依赖表结构或直接修改任何设置。
        with closing(sqlite3.connect(destination.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise RuntimeError("S-UI 官方备份完整性检查失败；尚未绑定证书。")
        return destination

    def restore_database(self, service, backup, folder, metadata):
        """API 已不可用时才恢复官方备份；停服务后保存故障文件，不编辑 schema。"""
        self.run(["systemctl", "stop", service.unit], quiet=True, timeout=60)
        if self.run(["systemctl", "is-active", "--quiet", service.unit],
                    check=False, quiet=True).returncode == 0:
            raise RuntimeError("S-UI 未停止，拒绝替换正在使用的数据库。")
        failed = folder / "failed-database"
        failed.mkdir(mode=0o700, exist_ok=True)
        failed.chmod(0o700)
        for path in (service.database, Path(str(service.database) + "-wal"),
                     Path(str(service.database) + "-shm")):
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise RuntimeError("数据库恢复路径类型异常，未覆盖：" + str(path))
            if path.is_file():
                shutil.copy2(path, failed / path.name)
                (failed / path.name).chmod(0o600)
        # 第一份备份是操作前状态；第二份必须纳入操作期间已提交到 WAL 的变更。
        # SQLite 原生 backup() 提供一致页快照，无需认识账号、流量或设置表结构。
        after = failed / "s-ui-after.db"
        write(after, b"", 0o600)
        deadline = time.monotonic() + 60
        def progress(status, remaining, total):
            if time.monotonic() > deadline:
                raise RuntimeError("故障状态的一致快照超时，拒绝覆盖原数据库。")
        with closing(sqlite3.connect(service.database.resolve().as_uri() + "?mode=ro",
                                     uri=True, timeout=5)) as source:
            with closing(sqlite3.connect(after)) as target:
                source.backup(target, pages=256, progress=progress, sleep=0.05)
                if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise RuntimeError("故障状态的一致快照未通过校验，拒绝覆盖原数据库。")
        after.chmod(0o600)
        say("本机 API 不可用，将恢复操作前数据库；操作期间已提交状态的一致快照：" + str(after))
        for path in (Path(str(service.database) + "-wal"), Path(str(service.database) + "-shm")):
            if path.is_file():
                # 旧 WAL/SHM 不能应用到恢复后的数据库；仅移动这两个确切文件。
                shutil.move(str(path), str(failed / (path.name + ".saved")))
        # 以 1 MiB 分块原样复制备份，避免在 512 MiB VPS 中把整个 DB 读入内存。
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=service.database.parent, delete=False) as output:
                temporary = Path(output.name)
                with backup.open("rb") as source:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
                output.flush()
                os.fsync(output.fileno())
            temporary.chmod(metadata.st_mode & 0o777)
            os.replace(temporary, service.database)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        if hasattr(os, "chown"):
            os.chown(service.database, metadata.st_uid, metadata.st_gid)
        self.run(["systemctl", "start", service.unit], quiet=True, timeout=60)

    def verify_panel_listener(self, service, number, listen):
        """核对应用后的 socket；数据库读回成功不代表延迟 SIGHUP 已完成。"""
        current = self.discover_service(service.unit)
        if current.binary != service.binary or current.db_folder != service.db_folder:
            raise RuntimeError("S-UI 服务身份在操作期间变化，已停止验收。")
        result = self.run(["ss", "-H", "-lntp"], quiet=True)
        observed = []
        for line in result.stdout.splitlines():
            fields = line.split()
            if (len(fields) >= 4 and fields[3].endswith(":" + str(number)) and
                    re.search(r"\bpid=" + str(current.pid) + r"(?:,|\))", line)):
                observed.append(fields[3].rsplit(":", 1)[0].strip("[]"))
        # Go 的 tcp 通配绑定可能由 ss 显示为 *、:: 或 0.0.0.0；具体 IP 仍严格核对。
        permitted = {"0.0.0.0", "::", "*"} if listen in ("", "0.0.0.0", "::") else {
            str(ipaddress.ip_address(listen))}
        normalized = [address if address == "*" else str(ipaddress.ip_address(address))
                      for address in observed]
        if not normalized or any(address not in permitted for address in normalized):
            raise RuntimeError("S-UI Web 端口尚未按目标地址监听，等待官方重建完成。")

    def recovery_endpoint(self, values, fallback):
        """回滚单键后跟随当前端口/路径，保留其他管理员同期提交的设置。"""
        listen = values["webListen"]
        if listen in ("", "0.0.0.0"):
            connect = fallback.connect if ":" not in fallback.connect else "127.0.0.1"
        elif listen == "::":
            connect = fallback.connect if ":" in fallback.connect else "::1"
        else:
            connect = str(ipaddress.ip_address(listen))
        if connect not in self.local_addresses():
            raise RuntimeError("恢复入口不在本机接口中，已保留故障状态。")
        scheme = "https" if values["webCertFile"] and values["webKeyFile"] else "http"
        return SuiEndpoint(scheme, values["webDomain"] or fallback.host, port(values["webPort"]),
                           sui_path(values["webPath"]), connect)

    def panel(self, settings, args, *, enabled):
        # 与无人值守月度任务共用同一把锁，切换监听时不能同时清零/延期用户。
        with SuiMonthlyManager(self.deployment).guard_existing():
            return self._panel(settings, args, enabled=enabled)

    def _panel(self, settings, args, *, enabled):
        """仅修改 Web 的监听地址；订阅监听、账号与核心设置保持原值。"""
        saved = read_json(self.paths.sui_panel, {})
        if saved and saved.get("owner") != "reality-site-setup":
            raise RuntimeError("已有面板开关状态不属于本脚本，拒绝覆盖。")
        if enabled and not saved:
            raise RuntimeError("没有本脚本保存的原 Web 监听，无法猜测恢复地址；请先执行关闭公网面板。")
        service = self.discover_service(getattr(args, "sui_service", None) or saved.get("service"))
        if saved and (saved.get("service") != service.unit or
                      saved.get("db_folder") != str(service.db_folder)):
            raise RuntimeError("面板开关记录与当前 S-UI 实例不一致，未修改监听。")
        old_endpoint = SuiEndpoint(**saved["endpoint"]) if saved else None
        preferred = str(ipaddress.ip_address(getattr(args, "sui_connect", None) or
                                            (old_endpoint.connect if old_endpoint else "127.0.0.1")))
        address = (getattr(args, "sui_url", None) or (old_endpoint.url if old_endpoint else None) or
                   ask("现有 S-UI 完整面板地址（包含端口和路径）"))
        initial = sui_url(address, preferred)
        addresses = self.local_addresses()
        if initial.connect not in addresses:
            raise ValueError("面板开关 API 必须连接本机地址。")
        token = sui_token(args)
        client_options = {"ca_file": getattr(args, "sui_ca_file", None),
                          "insecure": getattr(args, "sui_api_insecure", False)}
        old_api = self.api_factory(initial, token, **client_options)
        before = old_api.settings()
        number = port(before["webPort"])
        if initial.port != number or initial.path != sui_path(before["webPath"]):
            raise RuntimeError("提供的地址不是 S-UI 原生面板端口/路径。")
        self.listeners(service, [initial])
        # 重复关闭时必须保留第一次保存的值，否则恢复操作会误还原成 127.0.0.1。
        previous = (saved["previous_listen"] if saved and saved.get("closed") else before["webListen"])
        desired = saved["previous_listen"] if enabled else "127.0.0.1"
        if desired:
            ipaddress.ip_address(desired)
        if desired in ("", "0.0.0.0"):
            connect = preferred if ":" not in preferred else "127.0.0.1"
        elif desired == "::":
            connect = preferred if ":" in preferred else "::1"
        else:
            connect = str(ipaddress.ip_address(desired))
        if connect not in addresses:
            raise RuntimeError("保存的恢复监听不在本机接口中，未修改 Web 配置。")
        endpoint = SuiEndpoint(initial.scheme, before["webDomain"] or initial.host, number,
                               sui_path(before["webPath"]), connect)
        new_api = self.api_factory(endpoint, token, **client_options)
        expected = dict(before, webListen=desired)
        snapshot = Snapshot(self.paths, "s-ui-panel-on" if enabled else "s-ui-panel-off")
        for path in (self.paths.state, self.paths.manager, self.paths.wrapper, self.paths.sui_panel,
                     self.paths.sui_monthly_config, self.paths.sui_monthly_state,
                     self.paths.sui_monthly_receipt):
            snapshot.capture(path)
        save_json(snapshot.folder / "s-ui-settings-before.json", before)
        metadata = service.database.stat()
        backup = self.official_backup(service, snapshot.folder)
        changed = False
        try:
            self.verify_values(old_api.settings(), before)
            if before["webListen"] != desired:
                changed = True
                old_api.save_panel_listen(desired)
                self.verify_values(old_api.settings(), expected)
                say("正在应用 S-UI Web 监听；官方重建会短暂重启 Web、订阅和核心。")
                old_api.restart()
            self.wait_api(new_api, expected, listener_check=lambda:
                          self.verify_panel_listener(service, number, desired))
            self.deployment.persist(settings, "s-ui-panel")
            save_json(self.paths.sui_panel, {
                "owner": "reality-site-setup", "version": VERSION, "service": service.unit,
                "binary": str(service.binary), "db_folder": str(service.db_folder),
                "previous_listen": previous, "closed": not enabled, "endpoint": asdict(endpoint),
                "backup": str(snapshot.folder),
                "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat()})
            SuiMonthlyManager(self.deployment).sync_endpoint(service, endpoint, token=token)
        except Exception as error:
            snapshot.restore()
            if changed:
                restored = False
                for api in (old_api, new_api):
                    try:
                        api.settings()
                        api.save_panel_listen(before["webListen"])
                        current = api.settings()
                        # 只要求本动作负责的 webListen 恢复，不覆盖无关并发更新。
                        self.verify_values(current, before, keys=("webListen",))
                        restored_endpoint = self.recovery_endpoint(current, initial)
                        restored_api = self.api_factory(restored_endpoint, token, **client_options)
                        api.restart()
                        self.wait_api(restored_api, before, keys=("webListen",), listener_check=lambda:
                                      self.verify_panel_listener(service, restored_endpoint.port,
                                                                 before["webListen"]))
                        restored = True
                        SuiMonthlyManager(self.deployment).sync_after_recovery(
                            service, restored_endpoint, token=token)
                        break
                    except Exception:
                        continue
                if not restored:
                    try:
                        self.restore_database(service, backup, snapshot.folder, metadata)
                        self.wait_api(old_api, before, keys=("webListen",), listener_check=lambda:
                                      self.verify_panel_listener(service, number, before["webListen"]))
                    except Exception as recovery:
                        raise RuntimeError("面板监听切换失败且恢复未完成；官方备份：" + str(backup)) from recovery
                say("面板监听切换失败，原设置已恢复；备份：" + str(snapshot.folder))
            raise error
        if enabled:
            say("已恢复原 S-UI Web 监听：" + (desired or "空值（所有本机地址）"))
        else:
            say("已关闭 S-UI Web 的直接公网监听，仅监听 127.0.0.1；本机 Token API 保留。")
            say("原有面板专用反代或端口映射仍按原配置工作；本操作未改动它们。")
        say("面板端口、路径、证书、账号、订阅监听和核心配置保持原值；备份：" + str(snapshot.folder))

    def bind(self, settings, args):
        # 已配置月度计划时，证书切换和计划入口更新必须在同一把锁内完成。
        with SuiMonthlyManager(self.deployment).guard_existing():
            return self._bind(settings, args)

    def _bind(self, settings, args):
        state = read_json(self.paths.state, {})
        if (state.get("owner") != "reality-site-setup" or
                "certificate" not in state.get("stages", []) or not self.paths.acme.is_file()):
            raise RuntimeError("请先通过本脚本申请并安装证书，再为已安装 S-UI 绑定。")
        old_binding = read_json(self.paths.sui_binding, {})
        if old_binding and old_binding.get("owner") != "reality-site-setup":
            raise RuntimeError("已有 S-UI 绑定状态不属于本脚本，拒绝覆盖。")
        service = self.discover_service(getattr(args, "sui_service", None))
        preferred = str(ipaddress.ip_address(getattr(args, "sui_connect", None) or "127.0.0.1"))
        address = getattr(args, "sui_url", None) or ask("现有 S-UI 完整面板地址（包含端口和路径）")
        initial = sui_url(address, preferred)
        if initial.connect not in self.local_addresses():
            raise ValueError("S-UI API 连接地址必须属于本机。")
        token = sui_token(args)
        old_api = self.api_factory(initial, token, ca_file=getattr(args, "sui_ca_file", None),
                                   insecure=getattr(args, "sui_api_insecure", False))
        before = old_api.settings()
        if initial.port != port(before["webPort"]) or initial.path != sui_path(before["webPath"]):
            raise RuntimeError("提供的地址不是 S-UI 原生面板端口/路径；请填写直连地址。")
        endpoints = self.endpoints(before, settings, preferred)
        self.listeners(service, endpoints)
        self.validate(settings, endpoints, service)
        replacement = {key: str(self.paths.key if key.endswith("KeyFile") else self.paths.cert)
                       for key in SUI_TLS_KEYS}
        expected = dict(before, **replacement)
        previous_tls = {key: before[key] for key in SUI_TLS_KEYS}
        new_api = self.api_factory(endpoints[0], token,
                                   ca_file=str(self.paths.at("/etc/ssl/certs/ca-certificates.crt")))
        snapshot = Snapshot(self.paths, "s-ui-cert")
        for path in (self.paths.state, self.paths.manager, self.paths.wrapper,
                     self.paths.reload, self.paths.sui_binding, self.paths.sui_panel,
                     self.paths.sui_monthly_config, self.paths.sui_monthly_state,
                     self.paths.sui_monthly_receipt):
            snapshot.capture(path)
        save_json(snapshot.folder / "s-ui-settings-before.json", before)
        save_json(snapshot.folder / "s-ui-tls-before.json", previous_tls)
        metadata = service.database.stat()
        backup = self.official_backup(service, snapshot.folder)
        changed = False
        try:
            # 最后再读一次，发现其他管理员并发改设置时不继续写入。
            self.verify_values(old_api.settings(), before)
            changed = True  # 也涵盖服务器已提交、但客户端没收到成功响应的情况。
            old_api.save_tls(replacement)
            self.verify_values(old_api.settings(), expected)
            if previous_tls != replacement:
                say("正在重建 S-UI 面板和订阅 HTTPS；官方 SIGHUP 同时重建核心，连接可能短暂中断。")
                old_api.restart()
            self.wait_api(new_api, expected, endpoints)
            self.deployment.persist(settings, "s-ui-certificate")
            save_json(self.paths.sui_binding, {
                "owner": "reality-site-setup", "version": VERSION, "domain": settings.domain,
                "service": service.unit, "binary": str(service.binary), "db_folder": str(service.db_folder),
                "certificate": str(self.paths.cert), "key": str(self.paths.key),
                "web": asdict(endpoints[0]), "sub": asdict(endpoints[1]),
                "previous_tls": previous_tls, "backup": str(snapshot.folder),
                "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat()})
            # 先关闭 HTTP 面板后再绑定 HTTPS 时，恢复菜单的本机入口也要同步协议。
            # 仅更新同一实例的 endpoint，原监听与 closed 状态原样保留。
            panel = read_json(self.paths.sui_panel, {})
            if (panel.get("owner") == "reality-site-setup" and panel.get("service") == service.unit and
                    panel.get("db_folder") == str(service.db_folder)):
                panel["endpoint"] = asdict(endpoints[0])
                panel["version"] = VERSION
                panel["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                save_json(self.paths.sui_panel, panel)
            # 本动作已用系统 CA 验收新证书，月度计划不再继承旧自签名 CA。
            SuiMonthlyManager(self.deployment).sync_endpoint(service, endpoints[0], token=token,
                                                             replace_ca=True)
        except Exception as error:
            snapshot.restore()
            if changed:
                restored = False
                for api in (old_api, new_api):
                    try:
                        api.settings()
                        api.save_tls(previous_tls)
                        current = api.settings()
                        self.verify_values(current, before, keys=SUI_TLS_KEYS)
                        # 证书四键恢复后也跟随当前原生入口，避免另一管理员改了端口/
                        # 路径时误认 API 不可用，继而整库还原覆盖无关的已提交更新。
                        restored_endpoint = self.recovery_endpoint(current, initial)
                        restored_api = self.api_factory(restored_endpoint, token,
                            ca_file=getattr(args, "sui_ca_file", None),
                            insecure=getattr(args, "sui_api_insecure", False))
                        api.restart()
                        self.wait_api(restored_api, before, keys=SUI_TLS_KEYS, listener_check=lambda:
                                      self.verify_panel_listener(service, restored_endpoint.port,
                                                                 current["webListen"]))
                        restored = True
                        SuiMonthlyManager(self.deployment).sync_after_recovery(
                            service, restored_endpoint, token=token)
                        break
                    except Exception:
                        continue
                if not restored:
                    try:
                        self.restore_database(service, backup, snapshot.folder, metadata)
                        self.wait_api(old_api, before, keys=SUI_TLS_KEYS, listener_check=lambda:
                                      self.verify_panel_listener(service, initial.port,
                                                                 before["webListen"]))
                    except Exception as recovery:
                        raise RuntimeError("S-UI 绑定失败且自动恢复未完成；官方备份位于 " +
                                           str(backup) + "，故障材料保存在同目录。") from recovery
                say("S-UI 绑定失败，原证书设置已恢复；备份：" + str(snapshot.folder))
            raise error
        say("面板 HTTPS：" + endpoints[0].url)
        say("订阅 HTTPS 基础路径：" + endpoints[1].url)
        say("已保留原面板/订阅端口、路径、账号和其他设置；备份：" + str(snapshot.folder))
        for key in ("webURI", "subURI"):
            if before.get(key, "").startswith("http://"):
                say("原 " + key + " 固定的 HTTP 地址已保留，请在面板中按实际 HTTPS 地址维护。")
        say("续期仍由 acme.sh 原有 cron 处理；S-UI 同路径证书通过握手热加载，不定时重启核心。")


def monthly_source():
    """正式包使用嵌入源码；工作目录和安装后的维护引擎可读取同目录助手。"""
    source = MONTHLY_RESET_SOURCE or Path(__file__).with_name("sui-monthly-reset.py").read_text("utf-8")
    if not source.strip():
        raise RuntimeError("自然月助手源码为空，未安装任务。")
    return source


def monthly_module():
    """独立执行助手定义，不运行其 CLI；按源码哈希缓存，支持维护源码更新。"""
    source = monthly_source()
    name = "_reality_site_monthly_" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__file__ = str(Path(__file__).with_name("sui-monthly-reset.py"))
        # dataclass 需要能在 sys.modules 找到定义模块，故必须先登记再执行定义。
        sys.modules[name] = module
        try:
            exec(compile(source, module.__file__, "exec"), module.__dict__)
        except Exception:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def monthly_ids(value):
    """用户 ID 必须明确列出；不把所有用户、通配符或重复项当作选择。"""
    if not isinstance(value, str) or not re.fullmatch(r"\s*\d+(?:\s*,\s*\d+)*\s*", value):
        raise ValueError("请填写明确的用户 ID，多个 ID 用逗号分隔，例如 1,3。")
    values = [int(part.strip()) for part in value.split(",")]
    if not values or len(values) > 1000 or len(set(values)) != len(values) or any(
            not 1 <= value <= (1 << 32) - 1 for value in values):
        raise ValueError("用户 ID 无效、重复或数量过多。")
    return sorted(values)


def monthly_calendars(config, module=None):
    """自然月日历，29/30 的二月和 31 的短月都按月底补齐，不使用固定 30 天。"""
    module = module or monthly_module()
    schedule = module.schedule_from_config(config)
    zone = config["timezone"]
    if not re.fullmatch(r"[A-Za-z0-9_+./-]+", zone):
        raise ValueError("时区不能包含 systemd 指令字符。")
    clock = schedule.clock.strftime("%H:%M:%S")
    if schedule.day == 31:
        # systemd 的 ~01 是从月末倒数第一天；正确语法是 *-*~01。
        return [f"*-*~01 {clock} {zone}"]
    result = [f"*-*-{schedule.day:02d} {clock} {zone}"]
    if schedule.day in (29, 30):
        # 闰年 29 日和二月末可能同刻，systemd 按事件触发一次，助手账本仍防重复。
        result.append(f"*-02~01 {clock} {zone}")
    return result


class SuiMonthlyManager:
    """安装/管理自然月助手；只在所选用户的账单边界清流量并延期。"""
    SERVICE = "reality-site-s-ui-monthly.service"
    TIMER = "reality-site-s-ui-monthly.timer"

    def __init__(self, deployment, *, binder=None, module=None, clock=None):
        self.deployment = deployment
        self.paths = deployment.paths
        self.run = deployment.run
        self.binder = binder or SuiBinder(deployment)
        self._module = module
        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))

    @property
    def module(self):
        if self._module is None:
            self._module = monthly_module()
        return self._module

    @staticmethod
    def private(path):
        """所有月度私有文件必须是 root 的单链接普通文件，不能通过软链接读写。"""
        path = Path(path)
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("月度私有文件不是普通文件：" + str(path))
        for parent in path.parents:
            if parent.is_symlink():
                raise RuntimeError("月度私有文件路径经过符号链接：" + str(path))
        metadata = path.stat()
        if (metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o077 or
                metadata.st_nlink != 1):
            raise RuntimeError("月度私有文件需 root 所有、0600 或更严格且只有一个硬链接。")

    def existing(self):
        path = self.paths.sui_monthly_config
        if not path.exists() and not path.is_symlink():
            return None
        self.private(path)
        config = read_json(path)
        if config.get("owner") != "reality-site-setup":
            raise RuntimeError("已有月度配置不属于本脚本，拒绝接管。")
        return self.module.validate_config(config)

    def existing_state(self, config):
        # 已安装计划必须有原账本；不能因文件丢失而猜成“从未重置”。
        self.private(self.paths.sui_monthly_state)
        state = read_json(self.paths.sui_monthly_state)
        # pure helper 允许调用者以 {} 显式初始化测试状态；已安装文件绝不能
        # 使用这个便利分支，否则空文件会抹去过去的完成/未决请求而再次清零。
        if not isinstance(state, dict) or not state:
            raise RuntimeError("已有月度账本为空或损坏；禁止初始化新账本后重复清零。")
        # 公共重绑定接口先核实原 plan_hash，不会修改原字典中的用户账本。
        self.module.rebind_endpoint(config, state, config["endpoint"])
        return state

    def timer_enabled(self):
        return self.run(["systemctl", "is-enabled", "--quiet", self.TIMER],
                        check=False, quiet=True).returncode == 0

    def post_lock_check(self, allowed):
        """释放锁后安排一次补查，避免 Persistent/OnBoot 事件在持锁时被消费。

        start --no-block 不停止、重启正在写 API 的 oneshot。助手拿锁后重读
        配置，并依据日期和完整账本决定跳过/回读/重置；不能把补查理解成
        立即清零。既有停用计划及恢复同步失败的计划均不能被此兜底恢复。
        """
        if not allowed or getattr(self.deployment, "sui_monthly_sync_failed", False):
            return
        try:
            if not self.timer_enabled():
                return
            config = self.existing()
            if config is None:
                return
            self.existing_state(config)
            self.private(self.paths.sui_monthly_receipt)
            receipt = read_json(self.paths.sui_monthly_receipt)
            if (receipt.get("owner") != "reality-site-setup" or
                    receipt.get("service") != config["service"] or
                    receipt.get("endpoint") != config["endpoint"] or
                    not receipt.get("binary") or not receipt.get("db_folder")):
                raise RuntimeError("月度安装记录与配置不一致。")
            # 停用操作可能发生在验收期间，再检查一次，绝不 enable 原已停用 timer。
            if not self.timer_enabled():
                return
            self.run(["systemctl", "start", "--no-block", self.SERVICE], quiet=True)
            say("已安排一次锁外账本补查：首日前跳过，逾期仅检查最近账期，未决请求不重新清零。")
        except Exception:
            # 这是附属调度；失败不能回滚已成功的证书/监听或覆盖管理员并发更新。
            say("锁外月度补查未能安排；请保留原账本，使用菜单 12 核对 timer 与连接。")

    @contextmanager
    def lock(self):
        """与独立助手使用同一 flock；不等待正在执行的月度请求或盲目停止它。"""
        if fcntl is None:
            raise RuntimeError("月度任务锁只支持 Linux，未执行任何用户更新。")
        path = self.paths.sui_monthly_lock
        path.parent.mkdir(parents=True, exist_ok=True)
        for parent in path.parents:
            if parent.is_symlink():
                raise RuntimeError("月度锁路径经过符号链接，拒绝操作。")
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        except OSError as error:
            raise RuntimeError("不能安全创建或读取月度任务锁。") from error
        try:
            metadata = os.fstat(fd)
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or
                    stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):
                raise RuntimeError("月度锁文件权限或类型异常。")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("已有月度任务运行；请等待本次请求完成后再操作。") from error
            yield
        finally:
            os.close(fd)

    @contextmanager
    def guard_existing(self):
        # 未安装月度计划时，原有证书/面板功能完全按原流程执行。
        if not self.paths.sui_monthly_config.exists() and not self.paths.sui_monthly_config.is_symlink():
            yield
            return
        allowed = False
        try:
            with self.lock():
                config = self.existing()
                self.existing_state(config)
                self.deployment.sui_monthly_sync_failed = False
                allowed = self.timer_enabled()
                yield
        finally:
            # 包括管理员取消/操作回滚：持锁期间错过的到期事件仍需补查。
            self.post_lock_check(allowed)

    def check_instance(self, config, service):
        self.private(self.paths.sui_monthly_receipt)
        receipt = read_json(self.paths.sui_monthly_receipt)
        if (receipt.get("owner") != "reality-site-setup" or config["service"] != service.unit or
                receipt.get("service") != service.unit or receipt.get("binary") != str(service.binary) or
                receipt.get("db_folder") != str(service.db_folder)):
            raise RuntimeError("月度计划与当前 S-UI 实例不一致，未重绑定或清空账本。")
        return receipt

    def sync_endpoint(self, service, endpoint, *, token, ca_file=None, replace_ca=False, verify=True):
        """调用者已持有月度锁：更新本机入口与 plan_hash，保留完成/未决记录。"""
        config = self.existing()
        if config is None:
            return
        receipt = self.check_instance(config, service)
        state = self.existing_state(config)
        target = asdict(endpoint)
        # 监听切换 URL 可以是 loopback，但不能把原计划的公网 HTTP Host 改成它。
        try:
            if not ipaddress.ip_address(endpoint.host).is_global:
                target["host"] = config["endpoint"]["host"]
        except ValueError:
            pass
        if ca_file:
            target["ca_file"] = str(ca_file)
        elif not replace_ca and config["endpoint"].get("ca_file"):
            target["ca_file"] = config["endpoint"]["ca_file"]
        new_config = self.module.rebind_endpoint(config, state, target)
        # TLS 的 SNI/HTTP Host 可能参与原生节点链接重建；在写计划前检查。
        if verify:
            api = self.module.API(new_config["endpoint"], token)
            self.module.preflight_selected(new_config, api)
        self.module.write_private_json(self.paths.sui_monthly_config, new_config)
        self.module.write_private_json(self.paths.sui_monthly_state, state)
        receipt["endpoint"] = new_config["endpoint"]
        receipt["updated_at"] = self.clock().isoformat()
        self.module.write_private_json(self.paths.sui_monthly_receipt, receipt)
        say("已同步月度任务的本机 API 入口，首次账单日和已有完成/未决账本保持原样。")

    def sync_after_recovery(self, service, endpoint, *, token):
        """S-UI 已完成 API 局部恢复；附属计划失败不能触发整库恢复覆盖并发设置。"""
        if not self.paths.sui_monthly_config.exists():
            return
        try:
            # 恢复入口已经通过 API/socket 验收；月度写前仍有自身的 links/Host 检查。
            self.sync_endpoint(service, endpoint, token=token, verify=False)
        except Exception:
            self.deployment.sui_monthly_sync_failed = True
            try:
                stopped = self.run(["systemctl", "disable", "--now", self.TIMER],
                                   check=False, quiet=True).returncode == 0
            except Exception:
                stopped = False
            # systemctl 自身不可执行也只是附属失败，绝不能向上抛出触发整库恢复。
            say("S-UI 原生设置已恢复，但月度入口文件同步未完成；" +
                ("已停用后续月度 timer。" if stopped else "未能停用月度 timer，请人工核查。") +
                "请通过菜单 12 核对连接计划与原账本，不能删除账本后重试清零。")

    def units(self, config):
        calendars = monthly_calendars(config, self.module)
        service = f"""# {MARKER}
[Unit]
Description=S-UI natural monthly billing reset
Wants=network-online.target
After=network-online.target {config["service"]}
ConditionPathExists={self.paths.sui_monthly_config}
ConditionPathExists={self.paths.sui_monthly_token}

[Service]
Type=oneshot
User=root
UMask=0077
ExecStart=/usr/bin/python3 {self.paths.sui_monthly_helper} --config {self.paths.sui_monthly_config} --wait-lock 30
TimeoutStartSec=10min
Nice=10
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=read-only
ProtectSystem=strict
ReadWritePaths={self.paths.sui_monthly_state.parent} {self.paths.sui_monthly_lock.parent}
"""
        timer = f"""# {MARKER}
[Unit]
Description=S-UI calendar billing timer

[Timer]
Unit={self.SERVICE}
""" + "".join("OnCalendar=" + value + "\n" for value in calendars) + """# 仅每月账单边界及开机补查，不每分钟启动 Python。
OnBootSec=2min
Persistent=true
AccuracySec=1s
RandomizedDelaySec=0

[Install]
WantedBy=timers.target
"""
        return service, timer

    @staticmethod
    def public_host(endpoint):
        try:
            value = ipaddress.ip_address(endpoint.host)
        except ValueError:
            return  # sui_url 已检查域名语法；传输仍连接单独的本机 connect IP。
        if not value.is_global:
            raise ValueError("月度 API 的 Host 请填写真实公网域名/IP，不能默认使用 127.0.0.1。"
                             "实际连接地址仍可用 --sui-connect 127.0.0.1。")

    def endpoint(self, args, service, config=None):
        saved = read_json(self.paths.sui_binding, {})
        fallback = None
        if (saved.get("owner") == "reality-site-setup" and saved.get("service") == service.unit and
                saved.get("db_folder") == str(service.db_folder)):
            fallback = SuiEndpoint(**saved["web"])
        if config is not None:
            values = {key: config["endpoint"][key] for key in SuiEndpoint.__dataclass_fields__}
            fallback = SuiEndpoint(**values)
        address = (getattr(args, "sui_url", None) or (fallback.url if fallback else None) or
                   ask("S-UI 完整公网面板 URL（保留真实 Host、端口和路径）"))
        connect = getattr(args, "sui_connect", None) or (fallback.connect if fallback else "127.0.0.1")
        endpoint = sui_url(address, connect)
        self.public_host(endpoint)
        if endpoint.connect not in self.binder.local_addresses():
            raise ValueError("月度 API 实际连接 IP 必须属于本机。")
        self.binder.listeners(service, [endpoint])
        return endpoint

    def selected(self, api, ids):
        result = []
        for client_id in ids:
            rows = api.clients(client_id)
            if not isinstance(rows, list) or len(rows) != 1:
                raise RuntimeError("不能唯一读取所选用户 ID；没有发送修改请求。")
            result.append(self.module.validate_client(rows[0], client_id))
        return result

    def show_plan(self, config, selected):
        schedule = self.module.schedule_from_config(config)
        say("\n所选 S-UI 用户与当前已付有效期：")
        for client in selected:
            value = client["expiry"]
            expiry = (datetime.datetime.fromtimestamp(value, schedule.zone).isoformat()
                      if value else "未设置（0）")
            name = "".join(char for char in client["name"] if ord(char) >= 32 and ord(char) != 127)
            say(f"  ID {client['id']} / {name} / 当前到期 {expiry} / 启用 {client['enable']}")
        say("首次账单/清零边界：" + schedule.first.isoformat())
        say("配置安装本身不清零、不延期；已有逾期计划将在锁外补查最近账期。首次执行后延至：" +
            schedule.next_after(schedule.first).isoformat())
        say(f"原始账单日号 {schedule.day}，时区 {config['timezone']}；短月取月底，之后恢复原日号。")
        say("到期重置后重新启用所选停用用户：" +
            ("是（包括手动停用账号，仅选择自己的用户）" if config["reenable_disabled"] else "否（保留禁用）"))
        say("完整令牌将仅写入独立 root/0600 文件：" + str(self.paths.sui_monthly_token))

    def fresh_config(self, args, api, service, endpoint, *, ca_file=None):
        # 展示列表只用于选 ID；实际修改前必须按 ID 再读完整用户对象。
        rows = api.clients()
        if not isinstance(rows, list):
            raise RuntimeError("S-UI 用户列表不兼容。")
        say("可选用户（仅 ID 与名称）：")
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("id"), int) and isinstance(row.get("name"), str):
                name = "".join(char for char in row["name"] if ord(char) >= 32 and ord(char) != 127)
                say(f"  {row['id']}: {name}")
        ids = monthly_ids(getattr(args, "sui_client_ids", None) or ask("选择用户 ID，多个用逗号分隔"))
        selected = self.selected(api, ids)
        zone = getattr(args, "sui_timezone", None) or ask("IANA 账单时区", "Asia/Shanghai")
        try:
            tz = self.module.ZoneInfo(zone)
        except (ValueError, self.module.ZoneInfoNotFoundError) as error:
            raise ValueError("账单时区不存在，请核实系统 tzdata。") from error
        default = ""
        if selected and selected[0]["expiry"] and all(
                item["expiry"] == selected[0]["expiry"] for item in selected):
            default = datetime.datetime.fromtimestamp(selected[0]["expiry"], tz).replace(
                tzinfo=None).isoformat(timespec="seconds")
        first = getattr(args, "sui_first_reset", None) or ask(
            "首次账单/重置时间 YYYY-MM-DDTHH:MM:SS（本期已付截至日）", default)
        try:
            entered = datetime.datetime.fromisoformat(first)
            local = entered.replace(tzinfo=tz) if entered.tzinfo is None else entered.astimezone(tz)
        except ValueError as error:
            raise ValueError("首次账单时间格式错误。") from error
        day = getattr(args, "sui_anchor_day", None) or int(ask("原始账单日号（1–31）", str(local.day)))
        choice = getattr(args, "sui_reenable", None)
        if choice is None:
            say("重新启用策略：yes 推荐用于所选自用用户，会连同手动停用账号一起重新启用；no 保留禁用。")
            choice = ask("账单重置后重新启用所选停用用户 yes/no", "yes").lower()
        if choice not in ("yes", "no"):
            raise ValueError("重新启用策略只接受 yes 或 no。")
        target = asdict(endpoint)
        # REPLACE 也保留当前已核验的旧自签名 CA；不能只在本次 API 读操作使用
        # 它，却把无人值守任务的 CA 丢掉而令下一个账期突然证书校验失败。
        if getattr(args, "sui_ca_file", None):
            target["ca_file"] = str(Path(args.sui_ca_file).resolve())
        elif ca_file:
            target["ca_file"] = str(ca_file)  # 已有计划通过 validate_config 核验的绝对路径。
        config = self.module.validate_config({
            "owner": "reality-site-setup", "schema": 1, "service": service.unit,
            "endpoint": target, "token_file": "/etc/reality-site/s-ui-monthly.token",
            "state_file": "/var/lib/reality-site/s-ui-monthly-state.json",
            "lock_file": "/run/lock/reality-site-s-ui-monthly.lock", "client_ids": ids,
            "first_reset": first, "anchor_day": day, "anchor_time": local.strftime("%H:%M:%S"),
            "timezone": zone, "reenable_disabled": choice == "yes"})
        self.show_plan(config, selected)
        due = int(self.module.schedule_from_config(config).first.timestamp())
        if any(client["expiry"] != due for client in selected):
            raise RuntimeError("所选用户当前 expiry 与首次账单边界不一致；请先在 S-UI 填写本期已付截至日。"
                               "未清零或修改任何有效期，也不会缩短已有更长有效期。")
        if self.module.schedule_from_config(config).first <= self.clock():
            raise RuntimeError("首次账单边界必须尚未来到；不能在配置时追溯清流量。")
        self.module.preflight_selected(config, api)
        return config, selected

    def rollback_flags(self, api, before, config):
        """配置安装失败只恢复原生开关，以当前完整模型保留并发流量/有效期。"""
        failed = []
        for original in before:
            try:
                current = self.selected(api, [original["id"]])[0]
                if (current["autoReset"], current["delayStart"]) == (
                        original["autoReset"], original["delayStart"]):
                    continue
                target = copy.deepcopy(current)
                target.update(autoReset=original["autoReset"], delayStart=original["delayStart"], up=1, down=0)
                # 原生到期任务可能在 GET/POST 之间改变 enable；恢复开关也不能绕过
                # 同一套 Host/Addrs 写前核查，以免 editbulk 临时重建错误节点链接。
                self.module.preflight_selected(config, api)
                api.save_client(target)
                checked = self.selected(api, [original["id"]])[0]
                if (checked["autoReset"], checked["delayStart"]) != (
                        original["autoReset"], original["delayStart"]):
                    raise RuntimeError("开关未恢复")
            except Exception:
                failed.append(original["id"])
        return failed

    def durable_token(self, token):
        """令牌只保存在独立普通文件；原子替换后同步目录，不写 JSON 或 unit。"""
        path = self.paths.sui_monthly_token
        write(path, token + "\n", 0o600)
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def setup(self, settings, args):
        self._setup_catchup = False
        try:
            return self._setup(settings, args)
        finally:
            self.post_lock_check(self._setup_catchup)

    def _setup(self, settings, args):
        if getattr(args, "sui_api_insecure", False):
            raise ValueError("无人值守月度任务必须验证 HTTPS，不能使用 --sui-api-insecure。")
        if not self.paths.at("/usr/share/zoneinfo/UTC").is_file():
            self.deployment.packages(["tzdata"])
        with self.lock():
            old_config = self.existing()
            old_state = self.existing_state(old_config) if old_config else None
            self.deployment.sui_monthly_sync_failed = False
            self._setup_catchup = bool(old_config and self.timer_enabled())
            # 不接管残留的未知令牌/账本，也不把软链接或公开私有文件替换成新文件。
            for path in (self.paths.sui_monthly_token, self.paths.sui_monthly_state,
                         self.paths.sui_monthly_receipt):
                if path.exists() or path.is_symlink():
                    self.private(path)
                    if old_config is None:
                        raise RuntimeError("月度私有文件存在但没有本脚本的完整计划，请先人工核对；未覆盖文件。")
            service = self.binder.discover_service(getattr(args, "sui_service", None) or
                                                   (old_config["service"] if old_config else None))
            if old_config:
                self.check_instance(old_config, service)
            endpoint = self.endpoint(args, service, old_config)
            token = sui_token(args)
            ca_file = (getattr(args, "sui_ca_file", None) or
                       (old_config["endpoint"].get("ca_file") if old_config else None))
            api = self.module.API(asdict(endpoint), token, ca_file=ca_file)
            current_settings = api.settings()
            if endpoint.port != port(current_settings["webPort"]) or endpoint.path != sui_path(
                    current_settings["webPath"]):
                raise RuntimeError("月度地址不是 S-UI 原生面板端口/路径，未安装计划。")
            replace = bool(getattr(args, "sui_new_plan", False))
            if old_state and replace and any(entry.get("status") != "complete"
                                            for entry in old_state["clients"].values()):
                raise RuntimeError("原月度账本仍有未决/未知请求；请先核查并通过菜单 12 确认，"
                                   "不能建立新计划抹去这些记录。")
            if old_config and not replace:
                say("已有月度计划：默认更新连接/令牌，保留原始账单日、用户 ID 和完成/未决账本。")
                if any(getattr(args, key, None) is not None for key in
                       ("sui_client_ids", "sui_first_reset", "sui_timezone", "sui_anchor_day", "sui_reenable")):
                    raise ValueError("修改月度日期/用户必须明确使用 --sui-new-plan 并审阅新计划；未清空账本。")
                target = asdict(endpoint)
                if ca_file:
                    target["ca_file"] = str(Path(ca_file).resolve())
                config = self.module.rebind_endpoint(old_config, old_state, target)
                selected = self.module.preflight_selected(config, api)
                if any(client["autoReset"] or client["delayStart"] for client in selected):
                    raise RuntimeError("已有计划的原生自动重置/延迟启动被开启；请先在面板处理冲突。")
                self.show_plan(config, selected)
                state = old_state
            else:
                config, selected = self.fresh_config(args, api, service, endpoint, ca_file=ca_file)
                state = self.module.initial_state(config)
            was_enabled = self.timer_enabled()
            should_enable = old_config is None or was_enabled
            say("安装后 timer 状态：" + ("启用。" if should_enable else "保留停用，不自动恢复。"))
            if old_config and replace:
                say("这是明确替换月度计划；旧配置和完整完成/未决账本会保存到本次 root 私有备份。")
                if ask("确认新计划后输入 REPLACE，其他输入取消") != "REPLACE":
                    say("已取消，原计划保持原样。")
                    return
            elif ask("确认以上所选用户和账单计划后输入 INSTALL，其他输入取消") != "INSTALL":
                say("已取消，没有发送用户修改请求。")
                return
            for path in (self.paths.sui_monthly_helper, self.paths.sui_monthly_service,
                         self.paths.sui_monthly_timer):
                guarded(path)
            # 确认期间若操作者停用了旧 timer，也保留最新停用状态。
            was_enabled = self.timer_enabled()
            should_enable = old_config is None or was_enabled
            snapshot = Snapshot(self.paths, "s-ui-monthly-setup")
            for path in (self.paths.state, self.paths.manager, self.paths.wrapper,
                         self.paths.sui_monthly_config, self.paths.sui_monthly_token,
                         self.paths.sui_monthly_state, self.paths.sui_monthly_receipt,
                         self.paths.sui_monthly_helper, self.paths.sui_monthly_service,
                         self.paths.sui_monthly_timer):
                snapshot.capture(path)
            save_json(snapshot.folder / "selected-users-before.json", selected)
            flags_may_have_changed = False
            try:
                service_text, timer_text = self.units(config)
                # 安装前让本机 systemd 真正解析 calendar；解析失败不会改用户。
                for calendar in monthly_calendars(config, self.module):
                    self.run(["systemd-analyze", "calendar", calendar], quiet=True, timeout=10)
                for parent in (self.paths.sui_monthly_config.parent, self.paths.sui_monthly_state.parent):
                    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    parent.chmod(0o700)
                write(self.paths.sui_monthly_helper, MARKER + "\n" + monthly_source(), 0o755)
                write(self.paths.sui_monthly_service, service_text)
                write(self.paths.sui_monthly_timer, timer_text)
                self.run(["systemd-analyze", "verify", self.paths.sui_monthly_service,
                          self.paths.sui_monthly_timer], quiet=True, timeout=20)
                if not old_config or replace:
                    flags_may_have_changed = True  # 包括服务端提交后成功响应丢失的情形。
                    self.module.prepare_selected(config, api, now=self.clock())
                self.durable_token(token)
                self.module.write_private_json(self.paths.sui_monthly_config, config)
                self.module.write_private_json(self.paths.sui_monthly_state, state)
                self.module.write_private_json(self.paths.sui_monthly_receipt, {
                    "owner": "reality-site-setup", "version": VERSION, "service": service.unit,
                    "binary": str(service.binary), "db_folder": str(service.db_folder),
                    "endpoint": config["endpoint"], "backup": str(snapshot.folder),
                    "updated_at": self.clock().isoformat()})
                self.deployment.persist(settings, "s-ui-monthly")
                self.run(["systemctl", "daemon-reload"], quiet=True)
                # 初次 INSTALL 启用；更新连接/Token 或 REPLACE 均保留原停用状态。
                # 锁释放后才安排一次受账本守卫保护的补查，不能在本锁内清零。
                self.run(["systemctl", "enable" if should_enable else "disable", "--now", self.TIMER],
                         quiet=True)
                active = self.run(["systemctl", "is-active", "--quiet", self.TIMER],
                                  check=False, quiet=True).returncode == 0
                if self.timer_enabled() != should_enable or active != should_enable:
                    raise RuntimeError("月度 timer 状态没有按计划保存。")
                self._setup_catchup = should_enable
            except Exception:
                failed = self.rollback_flags(api, selected, config) if flags_may_have_changed else []
                snapshot.restore()
                self.run(["systemctl", "daemon-reload"], check=False, quiet=True)
                self.run(["systemctl", "enable" if was_enabled else "disable", "--now", self.TIMER],
                         check=False, quiet=True)
                if failed:
                    say("以下用户的原生开关尚需在面板人工核查：" + ",".join(map(str, failed)))
                say("安装未完成；原配置/账本与所选用户备份：" + str(snapshot.folder))
                raise
            say("自然月计划已保存；配置安装未清零或延期，timer " +
                ("已启用。" if should_enable else "保持停用。"))
            say("查看：reality-site sui-monthly-status；停用后续任务：reality-site sui-monthly-stop")
            say("配置：" + str(self.paths.sui_monthly_config) + "；私有账本：" + str(self.paths.sui_monthly_state))

    def status(self):
        if self.existing() is None:
            say("尚未安装本脚本的月度计划。")
            return
        self.run(["python3", self.paths.sui_monthly_helper, "--config",
                  self.paths.sui_monthly_config, "--status"])
        self.run(["systemctl", "list-timers", self.TIMER, "--no-pager"], check=False)

    def stop(self):
        if self.existing() is None:
            raise RuntimeError("没有本脚本保存的月度配置，未改动任何定时任务。")
        guarded(self.paths.sui_monthly_timer)
        self.run(["systemctl", "disable", "--now", self.TIMER], quiet=True)
        say("已停用后续月度调度，配置/令牌/完成与未决账本保留，S-UI 服务继续运行。")
        if self.run(["systemctl", "is-active", "--quiet", self.SERVICE],
                    check=False, quiet=True).returncode == 0:
            say("已有一次月度请求正在执行，将继续完成；未强行终止或重发该请求。")

    def acknowledge(self, args):
        config = self.existing()
        if config is None:
            raise RuntimeError("尚未安装月度计划。")
        client_id = getattr(args, "sui_ack_client", None) or int(ask("待人工确认的用户 ID"))
        if client_id not in config["client_ids"]:
            raise ValueError("该用户不在此月度计划中。")
        if not getattr(args, "sui_confirm_core_applied", False):
            say("请先在面板与实际节点核实这次请求已清零、延期并应用到核心；本动作只记录确认，不再次清零。")
            if ask("已完成上述人工核查后输入 CONFIRM，其他输入取消") != "CONFIRM":
                say("已取消，未改账本。")
                return
        self.run(["python3", self.paths.sui_monthly_helper, "--config", self.paths.sui_monthly_config,
                  "--acknowledge-client", client_id, "--confirm-core-applied"])


@dataclass(frozen=True)
class DebianPackage:
    """dpkg 的完整安装记录；不把 rc（只剩配置）当作可启动内核。"""
    name: str
    version: str
    architecture: str
    status: str


def parse_dpkg_packages(text):
    """固定使用制表符和机器字段，避免解析 dpkg -l 的截断名称或本地化描述。"""
    packages = {}
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) != 4:
            raise ValueError("无法解析 dpkg 安装清单，已停止内核操作。")
        name, version, architecture, status = fields
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", name):
            raise ValueError("dpkg 返回了非法软件包名称。")
        if status in ("ii ", "hi "):
            if not re.fullmatch(r"[0-9][A-Za-z0-9.+:~\-]*", version):
                raise ValueError("dpkg 返回了非法软件包版本。")
            key = (name, architecture)
            if key in packages:
                raise ValueError("dpkg 返回了重复的软件包记录。")
            packages[key] = DebianPackage(name, version, architecture, status)
        elif status[:2] not in ("rc", "un", "pn"):
            # 半安装、待配置和其他不完整状态不能作为安全删除的前提。
            raise RuntimeError("软件包处于不完整状态：" + name + " " + status)
    return packages


def parse_apt_policy(text):
    """提取候选版本及每个版本的索引来源；/var/lib/dpkg/status 不算下载源。"""
    installed = candidate = None
    versions = {}
    current = None
    for line in text.splitlines():
        clean = line.strip()
        if clean.startswith("Installed:"):
            installed = clean.split(":", 1)[1].strip()
        elif clean.startswith("Candidate:"):
            candidate = clean.split(":", 1)[1].strip()
        else:
            match = re.fullmatch(r"(?:\*\*\*\s+)?(\S+)\s+(-?\d+)", clean)
            if match:
                current = match.group(1)
                versions.setdefault(current, [])
            elif current and re.match(r"^-?\d+\s+\S+", clean):
                source = clean.split(None, 1)[1]
                if source != "/var/lib/dpkg/status":
                    versions[current].append(source)
    if candidate in (None, "(none)"):
        raise RuntimeError("官方仓库没有可用候选版本。")
    return {"installed": None if installed in (None, "(none)") else installed,
            "candidate": candidate, "sources": versions}


def validate_official_candidate(policy, version, codename, architecture):
    """源列表已隔离，仍逐个检查计划安装版本，防止来源解析错误或发行版混入。"""
    sources = policy["sources"].get(version, [])
    if not sources:
        raise RuntimeError("无法证明计划版本来自当前 Debian 官方索引：" + version)
    allowed = {
        ("https://deb.debian.org/debian", codename + "/main"),
        ("https://deb.debian.org/debian", codename + "-updates/main"),
        ("https://security.debian.org/debian-security", codename + "-security/main"),
    }
    for source in sources:
        fields = source.split()
        if (len(fields) != 4 or fields[3] != "Packages" or
                (fields[0].rstrip("/"), fields[1]) not in allowed or
                fields[2] != architecture):
            raise RuntimeError("计划版本含非当前发行版的官方源：" + source)


def parse_apt_simulation(text):
    """只解析 apt 模拟产生的具体 dpkg 操作；汇总中的 autoremove 提示不执行。"""
    installs, removals, configurations = {}, {}, {}
    package_name = r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?"
    for line in text.splitlines():
        if re.match(r"^(Inst|Conf|Remv|Purg)\b", line):
            match = re.match(r"^(Inst|Conf|Remv|Purg)\s+(" + package_name + r")(?:\s|$)", line)
            if not match:
                raise ValueError("无法解析 apt 模拟操作：" + line)
            action, name = match.groups()
            if action in ("Remv", "Purg"):
                old = re.search(r"\[([^\]\s]+)\]", line)
                if name in removals:
                    raise ValueError("apt 模拟清单含重复删除。")
                removals[name] = old.group(1) if old else None
            else:
                new = re.search(r"\((\S+)", line)
                if not new:
                    raise ValueError("apt 模拟清单缺少计划版本。")
                target = installs if action == "Inst" else configurations
                if name in target:
                    raise ValueError("apt 模拟清单含重复安装/配置。")
                target[name] = new.group(1)
    return {"installs": installs, "removals": removals, "configurations": configurations}


def validate_apt_transaction(text, expected):
    """执行前的 APT Version 3 守卫；apt 持有事务锁后才会调用此检查。

    模拟会关闭锁，因此不能仅凭较早的模拟结果就无条件 apt purge -y。
    守卫检查 apt 实际交给 dpkg 的整个操作清单：名字、架构、旧版本、
    新版本都必须与操作者已审阅的计划一致。它只添加安全检查，不清除
    系统原有 APT 钩子，也不替代 Debian 的 initramfs/引导器原生钩子。
    """
    lines = text.splitlines()
    if not lines or lines[0] != "VERSION 3":
        raise RuntimeError("APT 未提供 Version 3 事务信息，拒绝执行。")
    try:
        separator = lines.index("", 1)
    except ValueError as error:
        raise RuntimeError("APT 事务信息缺少配置结束标记。") from error
    seen_install, seen_remove = set(), set()
    for line in lines[separator + 1:]:
        if not line:
            continue
        fields = line.split()
        if len(fields) != 9:
            raise RuntimeError("APT 事务信息字段数量异常。")
        name, old, old_arch, old_multi, direction, new, new_arch, new_multi, action = fields
        if direction not in ("<", ">", "="):
            raise RuntimeError("APT 事务包含异常版本方向：" + name)
        if action == "**REMOVE**":
            record = expected["removals"].get(name)
            if (record is None or [old, old_arch] != record or new != "-" or new_arch != "-" or
                    direction != ">"):
                raise RuntimeError("APT 事务包含计划外删除或版本改变：" + name)
            if name in seen_remove:
                raise RuntimeError("APT 事务包含重复删除：" + name)
            seen_remove.add(name)
        elif action == "**CONFIGURE**":
            record = expected["installs"].get(name)
            if direction == ">" or record is None or [new, new_arch] != record["new"]:
                raise RuntimeError("APT 事务包含计划外配置：" + name)
        else:
            record = expected["installs"].get(name)
            if (direction == ">" or not action.endswith(".deb") or record is None or
                    [old, old_arch] != record["old"] or [new, new_arch] != record["new"]):
                raise RuntimeError("APT 事务包含计划外安装或版本改变：" + name)
            if name in seen_install:
                raise RuntimeError("APT 事务包含重复安装：" + name)
            seen_install.add(name)
    if seen_install != set(expected["installs"]) or seen_remove != set(expected["removals"]):
        raise RuntimeError("APT 实际事务与已确认的完整计划不一致。")


def kernel_release(package):
    """版本化 image 才是清理对象；linux-image-amd64 等元包永远不匹配。"""
    match = re.fullmatch(r"linux-image-(\d[A-Za-z0-9.+~\-]*?)(?:-unsigned)?", package)
    return match.group(1) if match else None


def kernel_flavor(release, architecture):
    # 按最长后缀匹配，支持 Debian 12 的 6.1.0-XX 命名和 Debian 13 的新 ABI 命名。
    flavors = {
        "amd64": ("cloud-amd64", "rt-amd64", "amd64"),
        "arm64": ("cloud-arm64", "rt-arm64", "arm64"),
        "i386": ("686-pae", "686"),
        "armhf": ("armmp-lpae", "armmp"),
        "ppc64el": ("powerpc64le",),
        "s390x": ("s390x",),
        "riscv64": ("riscv64",),
    }
    for flavor in flavors.get(architecture, ()):
        if release.endswith("-" + flavor):
            return flavor
    raise RuntimeError("无法自动识别当前 Debian 内核风格，请用 --kernel-package 指定官方 image 元包。")


def kernel_meta_dependencies(text):
    """读取元包的直接版本化内核依赖；复杂替代依赖交给操作者明确核查。

    元包候选未变化也可能有同 ABI 的 image/headers 补丁，必须独立检查
    这些包的官方候选。通用依赖仍交给 apt 求解，不主动更新无关包。
    """
    fields, active = {}, None
    for line in text.splitlines():
        if line[:1].isspace() and active:
            fields[active] += " " + line.strip()
        elif ":" in line:
            active, value = line.split(":", 1)
            fields[active] = value.strip()
        else:
            active = None
    output = set()
    for field in ("Depends", "Pre-Depends"):
        for group in fields.get(field, "").split(","):
            if re.search(r"\blinux-(?:image|headers)-\d", group):
                if "|" in group:
                    raise RuntimeError("内核元包含替代内核依赖，停止自动选择。")
                match = re.match(r"\s*(linux-(?:image|headers)-\d[A-Za-z0-9.+~\-]*)"
                                 r"(?:\s*\([^()]+\))?\s*$", group)
                if not match:
                    raise RuntimeError("无法唯一解析内核元包的版本化依赖。")
                output.add(match.group(1))
    if not output:
        raise RuntimeError("官方候选不是可识别的内核元包，未找到版本化内核依赖。")
    return sorted(output)


class KernelManager:
    """独立内核维护动作，不加载 BBR、不写 sysctl、不改变 Swap，不自动重启。"""
    DPKG_FORMAT = "${Package}\t${Version}\t${Architecture}\t${db:Status-Abbrev}\n"
    SAFETY_OPTIONS = [
        "-o", "APT::Get::AutomaticRemove=false",
        "-o", "APT::Get::AllowUnauthenticated=false",
        "-o", "Acquire::AllowInsecureRepositories=false",
        "-o", "Acquire::AllowDowngradeToInsecureRepositories=false",
        "-o", "APT::Get::allow-Downgrades=false",
        "-o", "APT::Get::allow-Change-Held-Packages=false",
        "-o", "APT::Get::allow-Remove-Essential=false",
    ]

    def __init__(self, paths=None, runner=run, confirmer=ask):
        self.paths = paths or Paths()
        self.run = runner
        self.confirm = confirmer

    def environment(self):
        values = {}
        for line in self.paths.at("/etc/os-release").read_text("utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                key, value = line.split("=", 1)
                # 使用 shlex 解引号，不执行 os-release 中的 shell 表达式。
                parsed = shlex.split(value)
                values[key] = parsed[0] if len(parsed) == 1 else ""
        codename = values.get("VERSION_CODENAME", "")
        if values.get("ID") != "debian" or not re.fullmatch(r"[a-z]+", codename):
            raise RuntimeError("内核维护仅支持带 VERSION_CODENAME 的 Debian 官方发行版。")
        container = self.run(["systemd-detect-virt", "--container"], check=False, quiet=True)
        if container.returncode == 0 and container.stdout.strip() not in ("", "none"):
            raise RuntimeError("容器共享宿主内核，已停止内核维护。")
        architecture = self.run(["dpkg", "--print-architecture"], quiet=True).stdout.strip()
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", architecture):
            raise RuntimeError("无法识别 dpkg 系统架构。")
        current = self.run(["uname", "-r"], quiet=True).stdout.strip()
        if not re.fullmatch(r"\d[A-Za-z0-9.+~\-]*", current):
            raise RuntimeError("无法识别当前运行内核。")
        audit = self.run(["dpkg", "--audit"], quiet=True)
        if audit.stdout.strip() or audit.stderr.strip():
            raise RuntimeError("dpkg 状态不完整，请先检查原生包管理状态：\n" + audit.stdout + audit.stderr)
        packages = parse_dpkg_packages(self.run(["dpkg-query", "-W", "-f=" + self.DPKG_FORMAT],
                                               quiet=True).stdout)
        held = set(self.run(["apt-mark", "showhold"], quiet=True).stdout.split())
        automatic = set(self.run(["apt-mark", "showauto"], quiet=True).stdout.split())
        return {"codename": codename, "architecture": architecture,
                "current": current, "packages": packages, "held": held, "automatic": automatic}

    def compare(self, left, right):
        """让 dpkg 处理 epoch、~、ABI 等 Debian 版本语义，不能用字符串排序。"""
        if left == right:
            return 0
        result = self.run(["dpkg", "--compare-versions", left, "lt", right], check=False, quiet=True)
        if result.returncode not in (0, 1):
            raise RuntimeError("dpkg 无法比较内核版本。")
        return -1 if result.returncode == 0 else 1

    def image_evidence(self, release, current):
        """验证本地启动材料与可见引导条目；真实启动成功仍需操作者重启验证。"""
        boot = self.paths.at("/boot")
        images = [boot / ("vmlinuz-" + release), boot / ("vmlinux-" + release)]
        image_ok = any(p.is_file() and p.stat().st_size > 0 for p in images)
        initrd = boot / ("initrd.img-" + release)
        modules = self.paths.at("/lib/modules") / release
        modules_ok = modules.is_dir() and any((modules / name).is_file()
                                              for name in ("modules.dep", "modules.dep.bin"))
        if not (image_ok and initrd.is_file() and initrd.stat().st_size > 0 and modules_ok):
            return False, "内核镜像、initramfs 或 modules 索引不完整"
        if release == current:
            return True, "正在运行且本地启动材料完整"
        grub = boot / "grub/grub.cfg"
        entries = ([grub] if grub.is_file() else []) + list((boot / "loader/entries").glob("*.conf"))
        pattern = r"(?:vmlinuz-|vmlinux-)" + re.escape(release) + r"(?![A-Za-z0-9.+~\-])"
        if any(re.search(pattern, entry.read_text("utf-8", errors="replace")) for entry in entries):
            return True, "启动材料完整且有可见 GRUB/BLS 条目"
        return False, "未找到可验证的 GRUB/BLS 启动条目"

    @contextmanager
    def official_apt(self, environment):
        """只在临时目录下载官方索引和包，不改写系统的源、pin、缓存或索引。

        显式使用 Debian archive keyring 校验官方发行版/updates/security。
        不加入 backports、testing、第三方内核；每次查询都刷新独立索引。
        元包与其必要依赖仍安装进真实 dpkg 数据库，保留正常 apt/dpkg 日志。
        """
        keyring = self.paths.at("/usr/share/keyrings/debian-archive-keyring.gpg")
        if not keyring.is_file():
            raise RuntimeError("缺少 Debian 官方 archive keyring，请先用系统包管理器核查。")
        with tempfile.TemporaryDirectory(prefix="reality-site-kernel-apt-") as folder:
            root = Path(folder)
            root.chmod(0o755)  # 让 apt 的 _apt 下载用户可穿过目录，仍由 root 控制写入。
            lists, cache = root / "lists", root / "cache"
            for path in (lists, cache):
                path.mkdir(mode=0o755)
            source, preferences = root / "sources.list", root / "preferences"
            codename, architecture = environment["codename"], environment["architecture"]
            write(preferences, "")
            qualifier = "[arch=" + architecture + " signed-by=" + str(keyring) + "]"
            write(source, "\n".join([
                f"deb {qualifier} https://deb.debian.org/debian {codename} main",
                f"deb {qualifier} https://deb.debian.org/debian {codename}-updates main",
                f"deb {qualifier} https://security.debian.org/debian-security {codename}-security main",
            ]) + "\n")
            options = [*self.SAFETY_OPTIONS,
                "-o", "Dir::Etc::sourcelist=" + str(source),
                "-o", "Dir::Etc::sourceparts=-",
                "-o", "Dir::Etc::preferences=" + str(preferences),
                "-o", "Dir::Etc::preferencesparts=-",
                "-o", "Dir::State::lists=" + str(lists),
                "-o", "Dir::Cache=" + str(cache),
                "-o", "APT::Default-Release=",
                "-o", "Acquire::Languages=none",
                "-o", "Acquire::Check-Valid-Until=true",
                "-o", "APT::Update::Error-Mode=any"]
            self.run(["apt-get", *options, "update"], quiet=True, timeout=600)
            yield options

    def metapackages(self, environment, requested=None):
        native = environment["architecture"]
        flavor = kernel_flavor(environment["current"], native) if not requested else None
        image = requested or "linux-image-" + flavor
        if not re.fullmatch(r"linux-image-[a-z][a-z0-9-]*", image):
            raise ValueError("--kernel-package 必须是官方 image 元包，例如 linux-image-amd64。")
        names = [image]
        headers = image.replace("linux-image-", "linux-headers-", 1)
        packages = environment["packages"]
        # 原来有 headers 元包，或存在 DKMS 时一并维护对应 headers，避免丢掉构建入口。
        if (headers, native) in packages or ("dkms", "all") in packages or ("dkms", native) in packages:
            names.append(headers)
        if any(name in environment["held"] or name + ":" + native in environment["held"] for name in names):
            raise RuntimeError("内核元包已被 apt-mark hold；保留该策略，停止升级。")
        return names

    def policy(self, options, name):
        result = self.run(["apt-cache", *options, "policy", name], quiet=True)
        return parse_apt_policy(result.stdout)

    def package_architecture(self, options, name, version):
        text = self.run(["apt-cache", *options, "show", name + "=" + version], quiet=True).stdout
        architectures = set(re.findall(r"^Architecture:\s*(\S+)$", text, re.M))
        if len(architectures) != 1:
            raise RuntimeError("无法唯一确定计划安装包的架构：" + name)
        return architectures.pop()

    def upgrade_plan(self, environment, options, requested=None):
        pins, candidates = [], {}
        metas = self.metapackages(environment, requested)
        for name in metas:
            policy = self.policy(options, name)
            version = policy["candidate"]
            validate_official_candidate(policy, version, environment["codename"], environment["architecture"])
            candidates[name] = policy
            comparison = self.compare(policy["installed"], version) if policy["installed"] else -1
            if comparison < 0:
                pins.append(name + "=" + version)
            if comparison <= 0:
                metadata = self.run(["apt-cache", *options, "show", name + "=" + version], quiet=True).stdout
                for dependency in kernel_meta_dependencies(metadata):
                    child = self.policy(options, dependency)
                    candidates[dependency] = child
                    candidate = child["candidate"]
                    validate_official_candidate(child, candidate, environment["codename"], environment["architecture"])
                    if child["installed"] is None or self.compare(child["installed"], candidate) < 0:
                        if dependency in environment["held"] or \
                                dependency + ":" + environment["architecture"] in environment["held"]:
                            raise RuntimeError("版本化内核包已被 hold，停止升级：" + dependency)
                        pin = dependency + "=" + candidate
                        if pin not in pins:
                            pins.append(pin)
        # 这里没有根据 uname 主版本或 BBR 是否启用提前返回：官方候选检查永远独立。
        if not pins:
            return {"pins": [], "candidates": candidates, "installs": {},
                    "removals": {}, "configurations": {}, "restore_auto": [],
                    "transaction": {"installs": {}, "removals": {}}}
        simulation = self.run(["apt-get", *options, "--simulate", "--no-remove",
                               "--no-install-recommends", "install", *pins], quiet=True)
        plan = parse_apt_simulation(simulation.stdout)
        if plan["removals"]:
            raise RuntimeError("内核升级模拟要求删除软件包，已停止。")
        transaction = {"installs": {}, "removals": {}}
        for name, version in plan["installs"].items():
            bare = name.split(":", 1)[0]
            policy = self.policy(options, name)
            validate_official_candidate(policy, version, environment["codename"], environment["architecture"])
            architecture = self.package_architecture(options, name, version)
            if architecture not in ("all", environment["architecture"]):
                raise RuntimeError("升级模拟包含非本机架构软件包：" + name)
            old = environment["packages"].get((bare, architecture))
            if old and self.compare(old.version, version) > 0:
                raise RuntimeError("升级模拟包含降级软件包：" + name)
            if bare in transaction["installs"]:
                raise RuntimeError("升级模拟包含同名不同架构，停止自动维护。")
            transaction["installs"][bare] = {"old": [old.version, old.architecture] if old else ["-", "-"],
                                               "new": [version, architecture]}
        if (not plan["installs"] or
                any(pin.split("=", 1)[0] not in transaction["installs"] for pin in pins) or
                any(name not in plan["installs"] for name in plan["configurations"])):
            raise RuntimeError("升级模拟缺少计划内核包操作或包含无关的待配置包。")
        # apt install 明确列出的包会变为 manual。恢复原来为 auto 的包，以及
        # 新增的版本化依赖；新元包保持 manual，原有 manual 内核也保持 manual。
        explicit = {pin.split("=", 1)[0] for pin in pins}
        restore_auto = [name for name in explicit if name in environment["automatic"] or
                        name + ":" + environment["architecture"] in environment["automatic"] or
                        (name not in metas and not any(record.name == name
                         for record in environment["packages"].values()))]
        return dict(plan, pins=pins, candidates=candidates, transaction=transaction,
                    restore_auto=sorted(restore_auto))

    @contextmanager
    def transaction_guard(self, expected):
        """临时守卫由 root 写入；最终 apt 事务匹配失败时在调用 dpkg 之前退出。"""
        with tempfile.TemporaryDirectory(prefix="reality-site-kernel-guard-") as folder:
            root = Path(folder)
            manifest, guard, source = root / "plan.json", root / "guard.py", root / "manager.py"
            save_json(manifest, expected)
            write(source, Path(__file__).read_text("utf-8"), 0o600)
            write(guard, """#!/usr/bin/env python3
import json, sys
from manager import validate_apt_transaction
try:
    with open(sys.argv[1], encoding="utf-8") as file:
        validate_apt_transaction(sys.stdin.read(), json.load(file))
except Exception as error:
    print("内核事务守卫拒绝执行：" + str(error), file=sys.stderr)
    sys.exit(1)
""", 0o755)
            command = shlex.join([str(guard), str(manifest)])
            # apt 2.6 根据命令的第一个空格前缀查询 Tools::Options。
            # 使用本次专属 guard 路径，避免改变系统其他 Python 钩子的协议。
            option_key = command.split(" ", 1)[0]
            config = root / "guard.conf"
            write(config, "DPkg {\n  Pre-Install-Pkgs { " + nginx_quote(command) + "; };\n" +
                  "  Tools { Options { " + nginx_quote(option_key) +
                  ' { Version "3"; InfoFD "0"; }; }; };\n};\n', 0o600)
            yield ["-c", str(config)]

    def print_environment(self, environment):
        say("Debian " + environment["codename"] + " / " + environment["architecture"] +
            "；当前运行内核：" + environment["current"])
        for key in ("net.ipv4.tcp_congestion_control", "net.core.default_qdisc"):
            result = self.run(["sysctl", "-n", key], check=False, quiet=True)
            say(key + " = " + (result.stdout.strip() if result.returncode == 0 else "读取失败"))

    def upgrade(self, *, apply=False, requested=None, check_only=False):
        environment = self.environment()
        self.print_environment(environment)
        say("正在查询当前发行版的 Debian 官方内核候选……")
        with self.official_apt(environment) as options:
            plan = self.upgrade_plan(environment, options, requested)
            for name, policy in plan["candidates"].items():
                say(name + "：已安装 " + str(policy["installed"] or "无") + "；官方候选 " + policy["candidate"])
            if not plan["pins"]:
                say("当前发行版的官方元包没有更高候选版本，保留现状。")
                return False
            say("计划安装/升级的全部软件包（含元包必要依赖）：")
            for name, record in sorted(plan["transaction"]["installs"].items()):
                say("  " + name + ": " + record["old"][0] + " → " + record["new"][0] +
                    " [" + record["new"][1] + "]")
            if check_only or not apply:
                say("已完成查询与模拟。实际安装请运行 kernel-upgrade --apply。")
                return False
            if self.confirm("确认以上完整计划后输入 UPGRADE，其他输入取消") != "UPGRADE":
                say("已取消内核升级。")
                return False
            # 确认后再次获取 dpkg 状态；若别的包管理进程改变了状态，重新审阅而非追赶执行。
            if self.environment() != environment:
                raise RuntimeError("确认期间系统包状态已改变，请重新运行并审阅升级计划。")
            with self.transaction_guard(plan["transaction"]) as guard:
                self.run(["apt-get", *guard, *options, "--no-remove", "--no-install-recommends",
                          "-y", "install", *plan["pins"]], timeout=None, live=True,
                         env_overrides={"NEEDRESTART_MODE": "l"})
            if plan["restore_auto"]:
                self.run(["apt-mark", "auto", *plan["restore_auto"]], quiet=True)
        after = self.environment()
        for name, record in plan["transaction"]["installs"].items():
            installed = after["packages"].get((name, record["new"][1]))
            if installed is None or installed.version != record["new"][0]:
                raise RuntimeError("内核事务后包版本核验失败：" + name)
            release = kernel_release(name)
            if release:
                ready, reason = self.image_evidence(release, after["current"])
                if not ready:
                    raise RuntimeError("内核包已安装，但启动核验未通过：" + release + "；" + reason +
                                       "。保留现有内核，请先检查引导器。")
        say("官方内核包安装及本地启动材料核验完成；当前仍运行 " + after["current"] + "。")
        say("请在合适的维护时间手动重启，再核验 uname -r 和业务。")
        return True

    def cleanup_plan(self, environment):
        packages, native, current = environment["packages"], environment["architecture"], environment["current"]
        images = [record for record in packages.values() if kernel_release(record.name)
                  and record.architecture == native]
        releases = {kernel_release(record.name) for record in images}
        if current not in releases:
            raise RuntimeError("当前运行内核没有匹配的已安装 Debian image 包，停止自动清理。")
        evidence = {release: self.image_evidence(release, current) for release in releases}
        protected = {current: {"当前运行内核"}}
        ready_by_flavor = {}
        for release in releases:
            if not evidence[release][0]:
                protected.setdefault(release, set()).add(evidence[release][1] + "，保守保留")
                continue
            try:
                flavor = kernel_flavor(release, native)
            except RuntimeError:
                protected.setdefault(release, set()).add("内核风格无法识别，保守保留")
                continue
            ready_by_flavor.setdefault(flavor, []).append(release)
        # 每个已经安装的风格都保留最新和至少一个旧回退；当前运行版本另外保护。
        # 只有一个可验证版本的风格不能自动清理，避免人为制造“没有回退”的状态。
        for flavor, candidates in ready_by_flavor.items():
            ordered = sorted(candidates, key=cmp_to_key(self.compare), reverse=True)
            for index, release in enumerate(ordered[:2]):
                protected.setdefault(release, set()).add("最新可验证启动内核" if index == 0 else "旧回退内核")
            if len(ordered) < 2:
                for release in releases:
                    if release.endswith("-" + flavor):
                        protected.setdefault(release, set()).add("该风格缺少可验证旧回退，暂停清理")
        for record in images:
            release = kernel_release(record.name)
            associated = (record.name, "linux-headers-" + release)
            if any(name in environment["held"] or name + ":" + native in environment["held"]
                   for name in associated):
                protected.setdefault(release, set()).add("对应 image/headers 已被 hold")
        removals = {}
        for record in packages.values():
            release = kernel_release(record.name)
            if release is None and record.name.startswith("linux-headers-"):
                release = record.name[len("linux-headers-"):]
            if record.architecture == native and release in releases and release not in protected:
                removals[record.name] = [record.version, record.architecture]
        return {"protected": protected, "removals": removals}

    def cleanup(self, *, apply=False):
        environment = self.environment()
        self.print_environment(environment)
        plan = self.cleanup_plan(environment)
        say("保留的内核及原因（所有内核元包、共享 headers/kbuild 同样保留）：")
        for release, reasons in sorted(plan["protected"].items()):
            say("  " + release + "：" + "；".join(sorted(reasons)))
        names = sorted(plan["removals"])
        if not names:
            say("没有满足保护条件的旧内核软件包可删除。")
            return False
        simulation = self.run(["apt-get", *self.SAFETY_OPTIONS, "--simulate", "purge", *names], quiet=True)
        actual = parse_apt_simulation(simulation.stdout)
        if (actual["installs"] or actual["configurations"] or
                set(actual["removals"]) != set(names) or
                any(actual["removals"][name] != plan["removals"][name][0] for name in names)):
            raise RuntimeError("apt purge 模拟包含计划外删除/安装/配置或版本变化，已停止。")
        say("apt 模拟将精确 purge 以下旧内核软件包：")
        for name in names:
            say("  " + name + " " + plan["removals"][name][0] + " [" + plan["removals"][name][1] + "]")
        if not apply:
            say("这是预演。实际删除请运行 kernel-cleanup --apply，并审阅后确认。")
            return False
        if self.confirm("确认以上完整包列表后输入 PURGE，其他输入取消") != "PURGE":
            say("已取消旧内核清理。")
            return False
        refreshed = self.environment()
        if refreshed != environment or self.cleanup_plan(refreshed) != plan:
            raise RuntimeError("确认期间系统包或启动材料已改变，请重新运行并审阅清理计划。")
        with self.transaction_guard({"installs": {}, "removals": plan["removals"]}) as guard:
            self.run(["apt-get", *guard, *self.SAFETY_OPTIONS, "-y", "purge", *names], timeout=None, live=True,
                     env_overrides={"NEEDRESTART_MODE": "l"})
        after = self.environment()
        if any((name, native) in after["packages"] for name, (_, native) in plan["removals"].items()):
            raise RuntimeError("清理后仍存在计划删除的软件包，请核查 apt/dpkg 输出。")
        for release in plan["protected"]:
            if not any(kernel_release(record.name) == release for record in after["packages"].values()):
                raise RuntimeError("清理后保护内核的软件包核验失败：" + release)
        say("已完成精确旧内核清理；当前、最新、旧回退和元包保留。")
        return True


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
    result = argparse.ArgumentParser(description="精简 OpenList + acme.sh + Nginx + 已安装 S-UI HTTPS 配置")
    result.add_argument("action", nargs="?", default="menu", choices=[
        "menu", "site", "acme", "nginx", "all", "status", "kernel-check", "kernel-upgrade", "kernel-cleanup",
        "sui-cert", "sui-panel-off", "sui-panel-on", "sui-monthly-menu", "sui-monthly-setup",
        "sui-monthly-status", "sui-monthly-stop", "sui-monthly-acknowledge"])
    result.add_argument("--domain", help="网站域名与 REALITY SNI")
    result.add_argument("--email", help="ACME 账户邮箱")
    result.add_argument("--site-port", type=port, help="OpenList 回环端口，默认 5244")
    result.add_argument("--reality-port", type=port, help="REALITY 回环端口，默认 1443")
    result.add_argument("--tls-port", type=port, help="Nginx 本机 TLS 端口，默认 8443")
    result.add_argument("--legacy-port", type=port, help="原有 Nginx HTTPS 复用后端，默认 9443")
    result.add_argument("--sni-backend", action="append", help="其他 TLS 服务映射，例如 app.example.com=127.0.0.1:9444，可重复")
    result.add_argument("--remove-sni-backend", action="append", help="移除一条手工 SNI 映射，填写域名，可重复")
    result.add_argument("--apply", action="store_true", help="实际执行内核升级/清理；先显示完整计划并要求确认")
    result.add_argument("--kernel-package", help="官方 image 元包，例如 linux-image-amd64；仅用于内核检查/升级")
    result.add_argument("--sui-service", type=sui_unit, help="已运行 S-UI 的 systemd 服务名；多实例或重命名时明确指定")
    result.add_argument("--sui-url", help="现有 S-UI 原生面板完整地址，保留原协议、端口和路径")
    result.add_argument("--sui-connect", help="实际连接的本机 IP，默认 127.0.0.1；只接受本机接口地址")
    result.add_argument("--sui-token-file", help="root 所有且权限 0600 的完整 API 令牌文件；也可用 SUI_API_TOKEN")
    result.add_argument("--sui-ca-file", help="仅用于验证现有 S-UI API HTTPS 的 CA 文件；新证书始终验证系统 CA")
    result.add_argument("--sui-api-insecure", action="store_true", help="明确允许本机旧 API 自签名/过期证书；不用于新 HTTPS 验收")
    result.add_argument("--sui-client-ids", help="月度计划所选用户 ID，例如 1,3；必须明确选择")
    result.add_argument("--sui-first-reset", help="本期已付截至日/首次重置时间，例如 2026-12-20T00:00:00")
    result.add_argument("--sui-timezone", help="自然月账单的 IANA 时区，交互默认 Asia/Shanghai")
    result.add_argument("--sui-anchor-day", type=int, help="原始账单日号 1–31，短月取月底但保持原号")
    result.add_argument("--sui-reenable", choices=["yes", "no"], help="到期后是否重新启用所选停用用户；yes 包括手动停用")
    result.add_argument("--sui-new-plan", action="store_true", help="明确建立替换月度计划，备份旧账本并要求 REPLACE 确认")
    result.add_argument("--sui-ack-client", type=int, help="人工核查后确认一个已观察到提交的月度未决用户 ID")
    result.add_argument("--sui-confirm-core-applied", action="store_true", help="明确表示已人工核实本次月度请求及核心状态")
    result.add_argument("--version", action="version", version=VERSION)
    return result


def main():
    args = parser().parse_args()
    require_system()
    interactive = args.action == "menu"
    if interactive:
        say("\n精简 OpenList / ACME / Nginx / Debian 内核维护\n1. 一键安装伪装站\n2. 安装 acme.sh、申请并安装证书\n3. 一键配置 Nginx\n4. 按顺序全部执行\n5. 查看状态\n6. 检查 Debian 官方内核候选\n7. 升级 Debian 官方内核（预演后确认）\n8. 清理旧内核（预演后确认）\n9. 为已安装 S-UI 面板、订阅绑定证书和密钥\n10. 关闭公网面板（仅监听本机）\n11. 恢复公网面板（还原原监听）\n12. S-UI 自然月账单、流量重置与到期延期\n0. 退出\n")
        selected = ask("请选择", "4")
        if selected == "0":
            return 0
        choices = {"1": "site", "2": "acme", "3": "nginx", "4": "all", "5": "status",
                   "6": "kernel-check", "7": "kernel-upgrade", "8": "kernel-cleanup", "9": "sui-cert",
                   "10": "sui-panel-off", "11": "sui-panel-on", "12": "sui-monthly-menu"}
        if selected not in choices:
            raise ValueError("无效菜单选项。")
        args.action = choices[selected]
        if args.action in ("kernel-upgrade", "kernel-cleanup"):
            args.apply = True
    if args.action == "sui-monthly-menu":
        say("\nS-UI 自然月计划\n1. 配置/更新计划（首次不清零，已有计划补查账本）\n2. 查看日期、账本与 timer\n3. 停用后续自动任务（保留账本）\n4. 人工确认已提交的未决请求（不再次清零）\n0. 返回/退出\n")
        selected = ask("请选择", "1")
        if selected == "0":
            return 0
        choices = {"1": "sui-monthly-setup", "2": "sui-monthly-status",
                   "3": "sui-monthly-stop", "4": "sui-monthly-acknowledge"}
        if selected not in choices:
            raise ValueError("无效月度菜单选项。")
        args.action = choices[selected]
    sui_actions = ("sui-cert", "sui-panel-off", "sui-panel-on", "sui-monthly-setup",
                   "sui-monthly-status", "sui-monthly-stop", "sui-monthly-acknowledge")
    sui_keys = ("sui_service", "sui_url", "sui_connect", "sui_token_file", "sui_ca_file", "sui_api_insecure",
                "sui_client_ids", "sui_first_reset", "sui_timezone", "sui_anchor_day", "sui_reenable",
                "sui_new_plan", "sui_ack_client", "sui_confirm_core_applied")
    if args.action not in sui_actions and any(getattr(args, key) for key in sui_keys):
        raise ValueError("--sui-* 参数只用于独立 S-UI 证书、面板开关或自然月动作。")
    if args.action != "sui-monthly-setup" and any(getattr(args, key) is not None for key in
            ("sui_client_ids", "sui_first_reset", "sui_timezone", "sui_anchor_day", "sui_reenable")):
        raise ValueError("月度用户/日期参数只用于 sui-monthly-setup。")
    if args.action != "sui-monthly-setup" and args.sui_new_plan:
        raise ValueError("--sui-new-plan 只用于 sui-monthly-setup。")
    if args.action != "sui-monthly-acknowledge" and (args.sui_ack_client is not None or args.sui_confirm_core_applied):
        raise ValueError("月度人工确认参数只用于 sui-monthly-acknowledge。")
    if args.action in ("kernel-check", "kernel-upgrade", "kernel-cleanup"):
        if args.action == "kernel-check" and args.apply:
            raise ValueError("kernel-check 只查询与模拟，不接受 --apply。")
        if args.action == "kernel-cleanup" and args.kernel_package:
            raise ValueError("--kernel-package 只用于内核检查/升级。")
        manager = KernelManager()
        if args.action == "kernel-cleanup":
            manager.cleanup(apply=args.apply)
        else:
            manager.upgrade(apply=args.apply, requested=args.kernel_package, check_only=args.action == "kernel-check")
        return 0
    if args.apply or args.kernel_package:
        raise ValueError("--apply / --kernel-package 只用于独立内核维护动作。")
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
    elif args.action == "sui-cert":
        SuiBinder(deployment).bind(settings, args)
    elif args.action in ("sui-panel-off", "sui-panel-on"):
        SuiBinder(deployment).panel(settings, args, enabled=args.action == "sui-panel-on")
    elif args.action == "sui-monthly-setup":
        SuiMonthlyManager(deployment).setup(settings, args)
    elif args.action == "sui-monthly-status":
        SuiMonthlyManager(deployment).status()
    elif args.action == "sui-monthly-stop":
        SuiMonthlyManager(deployment).stop()
    elif args.action == "sui-monthly-acknowledge":
        SuiMonthlyManager(deployment).acknowledge(args)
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
