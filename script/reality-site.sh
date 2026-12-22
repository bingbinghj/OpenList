#!/usr/bin/env bash
# 精简 OpenList / acme.sh / Nginx / S-UI 路由及账单 / DNS、GitHub IPv6 与附加地址 / 内核、调优及功能恢复；MIT 许可证。
# Python 引擎维护在 manager.py 中，generate.py 将其完整嵌入此启动模板。
[ -n "${BASH_VERSION:-}" ] || exec /bin/bash "$0" "$@"
set -Eeuo pipefail
if [[ "${1:-}" == --version ]]; then
    printf '%s\n' '1.9.9'
    exit 0
fi
if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
    if ! command -v python3 >/dev/null; then
        printf '%s\n' '支持 systemd Debian/Ubuntu；以 root 执行。无参数进入 24 项持续菜单，输入 0 退出。动作：site/acme/nginx/status/ports/sui-route/sui-route-remove/sui-youtube/sui-youtube-remove/sui-panel-off/sui-panel-on；DNS：dns-unlock/dns-normal；GitHub IPv6：github-ipv6-enable/github-ipv6-disable；附加 IPv6：ipv6-allocate（检测实际网卡与 /64，确认服务商权限）；功能恢复：backup-restore；系统设置：hostname（可用 --hostname）/timezone-shanghai；自然月：sui-monthly-menu/setup/status/stop/acknowledge（各项使用 sui-monthly- 前缀）；Debian 内核：kernel-check/kernel-upgrade/kernel-cleanup；双栈测绘与调优：network-tune（需 Win11 配套程序）。确认仅 y/n，回车 n；多选列表回车全选当前列表。'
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
        hostname|timezone-shanghai|network-tune)
            # 独立基础设置和测绘入口只先准备 Python；测速依赖由网络助手核查，
            # 不因为网络调优安装与该动作无关的网站/证书依赖。
            if ! command -v python3 >/dev/null; then
                export DEBIAN_FRONTEND=noninteractive
                apt-get update
                apt-get install -y --no-install-recommends python3
            fi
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
import base64
from contextlib import closing, contextmanager
import copy
import contextvars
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
import signal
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

VERSION = "1.9.9"
# 维护源码保持可直接解析；生成器把独立助手完整注入各自的字符串常量。
# 正式单文件 .sh 不需要从网络下载第二个 Python 文件。
MONTHLY_RESET_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""S-UI 自然月账单重置助手（仅使用 Python 标准库）。\n\n本文件独立于安装器：安装器负责交互、systemd 和用户授权，本文件负责日期、\n官方 API 和持久化账本。它不调用 resetTraffic（该接口会重置全部用户），也\n不改订阅名称、额度、UUID、密码或面板的 subShowInfo 设置。\n\n官方 API 没有幂等键或比较后写入接口。因此不能保证网络故障下的 exactly-once。\n本助手在每次清零请求前先持久化 intent；出现超时、断线或崩溃时只回读核实，\n没有足够证据时停止该用户的自动写入，避免为了重试而再次清掉新周期流量。\n\n完整读取后保存也没有服务端 CAS：请勿与本任务同时手工编辑同一用户。助手\n保留读取时的无关字段，不能保证覆盖期间另一管理员刚提交的变更不会被覆盖。\n"""\n\nfrom __future__ import annotations\n\nimport argparse\nimport base64\nimport calendar\nimport copy\nimport hashlib\nimport http.client\nimport ipaddress\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport ssl\nimport stat\nimport subprocess\nimport sys\nimport tempfile\nimport time\nfrom dataclasses import dataclass\nfrom datetime import datetime, timezone\nfrom urllib.parse import urlencode, urlsplit\nfrom zoneinfo import ZoneInfo, ZoneInfoNotFoundError\n\ntry:\n    import fcntl\nexcept ImportError:  # Windows 只用于运行纯函数单元测试；正式执行仅支持 Linux。\n    fcntl = None\n\n\nVERSION = "1.0.0"\nSCHEMA = 1\nDEFAULT_CONFIG = "/etc/reality-site/s-ui-monthly.json"\nDEFAULT_TOKEN = "/etc/reality-site/s-ui-monthly.token"\nDEFAULT_STATE = "/var/lib/reality-site/s-ui-monthly-state.json"\nDEFAULT_LOCK = "/run/lock/reality-site-s-ui-monthly.lock"\nUTC = timezone.utc\nMAX_RESPONSE = 8 * 1024 * 1024\nMAX_COUNTER = (1 << 63) - 1\n\n# 按 id 查询才包含这些完整字段；无 id 的列表虽然也可能返回同名零值，\n# 但 config/links/inbounds 会缺失，绝不能把列表回写为完整用户。\nCLIENT_FIELDS = frozenset((\n    "id", "enable", "name", "config", "inbounds", "links", "volume", "expiry",\n    "up", "down", "desc", "group", "remark", "createdAt", "onlineAt",\n    "delayStart", "autoReset", "resetDays", "nextReset", "totalUp", "totalDown",\n))\nMANAGED_FIELDS = frozenset((\n    "enable", "expiry", "up", "down", "totalUp", "totalDown", "onlineAt",\n    "autoReset", "delayStart",\n))\nJSON_FIELDS = ("config", "inbounds", "links")\nLINK_TYPES = frozenset(("socks", "http", "mixed", "shadowsocks", "naive", "hysteria",\n                        "hysteria2", "anytls", "tuic", "vless", "trojan", "vmess"))\n\n\nclass MonthlyError(RuntimeError):\n    """可安全显示的错误；不包含 API 正文、Token 或完整用户配置。"""\n\n\nclass APIError(MonthlyError):\n    pass\n\n\nclass ScheduleDrift(MonthlyError):\n    """实际用户到期时间已偏离当前账单锚点，需要菜单核对后迁移计划。"""\n\n\ndef normalize_api_rows(result, key, *, requested_id=None, single_fields=frozenset()):\n    """规范成功响应里的集合，绝不用旧缓存或虚构字段补齐用户。\n\n    原生 LoadPartialData 的 obj 是 {clients:[...]} / {inbounds:[...]}；\n    Go 查询空结果时的 nil slice 会变成 {clients:null}，它应当是空列表。\n    已知兼容外壳也可直接给 obj 数组或完整单对象，但不猜测 data/items 等\n    未知嵌套结构。尤其 success=true 却没有 obj，不能被误认成空集合。\n\n    按 ID 查询最多返回一个相同 ID 的对象；读取全部用户的摘要列表只用于\n    交互选择。完整用户校验仍由 clients() / _get_client() 执行，摘要绝不能\n    因为通过集合规范化而进入回写路径。\n    """\n    wrapped = isinstance(result, dict) and key in result\n    rows = result[key] if wrapped else result\n    if wrapped and rows is None:\n        return []\n    if isinstance(rows, dict):\n        # 只有可识别的完整单对象才转换成列表，不能把未知响应 map 当用户。\n        if not single_fields or not single_fields <= rows.keys():\n            raise APIError(f"S-UI {key} 单对象字段不完整；未使用旧缓存。")\n        rows = [rows]\n    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):\n        raise APIError(f"S-UI {key} 响应格式不兼容；需要数组或完整单对象。")\n    seen = set()\n    for row in rows:\n        identifier = row.get("id")\n        if (isinstance(identifier, bool) or not isinstance(identifier, int) or\n                not 1 <= identifier <= (1 << 32) - 1):\n            raise APIError(f"S-UI {key} 响应包含无效 ID；未使用旧缓存。")\n        if identifier in seen:\n            raise APIError(f"S-UI {key} 响应包含重复 ID；未使用旧缓存。")\n        seen.add(identifier)\n    if requested_id is not None and (len(rows) > 1 or any(row["id"] != requested_id for row in rows)):\n        raise APIError(f"S-UI {key} 按 ID 响应不唯一或 ID 不一致；未使用旧缓存。")\n    return copy.deepcopy(rows)\n\n\ndef _integer(value, name, low=0, high=MAX_COUNTER):\n    # bool 是 int 的子类，必须显式排除，防止把 true 当作用户 ID 或时间戳。\n    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:\n        raise MonthlyError(f"{name} 必须是 {low}～{high} 之间的整数。")\n    return value\n\n\ndef _clock(value):\n    if not isinstance(value, str) or not re.fullmatch(r"\\d{2}:\\d{2}(?::\\d{2})?", value):\n        raise MonthlyError("账单时刻必须填写 HH:MM 或 HH:MM:SS。")\n    try:\n        return datetime.strptime(value, "%H:%M:%S" if len(value) == 8 else "%H:%M").time()\n    except ValueError:\n        raise MonthlyError("账单时刻超出有效范围。") from None\n\n\ndef _month(year, month, offset):\n    number = year * 12 + month - 1 + offset\n    shifted_year, shifted_month = divmod(number, 12)\n    if not 1 <= shifted_year <= 9999:\n        raise MonthlyError("账单日期超出 datetime 支持的年份范围。")\n    return shifted_year, shifted_month + 1\n\n\n@dataclass(frozen=True)\nclass Schedule:\n    """保留原始日号，而不是从上次的月底日期继续加 30 天或一个月。"""\n\n    first: datetime\n    day: int\n    clock: object\n    zone: ZoneInfo\n\n    def at(self, year, month):\n        day = min(self.day, calendar.monthrange(year, month)[1])\n        wall = datetime(year, month, day, self.clock.hour, self.clock.minute, self.clock.second)\n        local = wall.replace(tzinfo=self.zone, fold=0)\n        # ZoneInfo 不会主动报错：例如夏令时跳时中的 02:30 会被直接附上旧偏移。\n        # 用 UTC 往返检查拒绝不存在的本地时刻；重复时刻固定选 fold=0（首次）。\n        returned = local.astimezone(UTC).astimezone(self.zone)\n        if returned.replace(tzinfo=None) != wall:\n            raise MonthlyError("账单时刻落在夏令时不存在的时间中，请改用其他时刻或 UTC。")\n        return local\n\n    def next_after(self, boundary):\n        return self.at(*_month(boundary.year, boundary.month, 1))\n\n    def due(self, now):\n        if not isinstance(now, datetime) or now.tzinfo is None:\n            raise MonthlyError("now 必须是带时区的 datetime。")\n        instant = now.astimezone(UTC)\n        if instant < self.first.astimezone(UTC):\n            return None\n        local = instant.astimezone(self.zone)\n        candidate = self.at(local.year, local.month)\n        if candidate.astimezone(UTC) > instant:\n            candidate = self.at(*_month(local.year, local.month, -1))\n        # 停机跨过数个月时只处理最近边界一次，不连续清零每个错过的月份。\n        return candidate if candidate.astimezone(UTC) >= self.first.astimezone(UTC) else None\n\n\ndef schedule_from_config(config):\n    try:\n        zone = ZoneInfo(config["timezone"])\n    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError):\n        raise MonthlyError("请填写有效的 IANA 时区，例如 Asia/Shanghai；系统需安装 tzdata。") from None\n    day = _integer(config.get("anchor_day"), "anchor_day", 1, 31)\n    clock = _clock(config.get("anchor_time"))\n    text = config.get("first_reset")\n    if not isinstance(text, str) or not re.fullmatch(\n            r"\\d{4}-\\d{2}-\\d{2}[T ]\\d{2}:\\d{2}(?::\\d{2})?(?:Z|[+-]\\d{2}:\\d{2})?", text):\n        raise MonthlyError("首次重置日期必须填写 YYYY-MM-DDTHH:MM:SS（可带时区偏移）。")\n    try:\n        entered = datetime.fromisoformat(text)\n    except ValueError:\n        raise MonthlyError("首次重置日期无效。") from None\n    local = entered.replace(tzinfo=zone) if entered.tzinfo is None else entered.astimezone(zone)\n    schedule = Schedule(local, day, clock, zone)\n    expected = schedule.at(local.year, local.month)\n    if (local.replace(tzinfo=None) != expected.replace(tzinfo=None) or\n            local.astimezone(UTC) != expected.astimezone(UTC)):\n        raise MonthlyError("首次重置日期必须与原始账单日号、时刻和时区一致；短月采用月底。")\n    schedule = Schedule(expected, day, clock, zone)\n    # 在交互阶段就发现近期夏令时缺口，不等定时器到期后才报错。\n    for offset in range(1, 25):\n        schedule.at(*_month(local.year, local.month, offset))\n    return schedule\n\n\ndef _absolute(value, name):\n    if (not isinstance(value, str) or not value.startswith("/") or "\\x00" in value or\n            any(piece in (".", "..") for piece in value.split("/"))):\n        raise MonthlyError(f"{name} 必须是没有 . 或 .. 的 Linux 绝对路径。")\n    return value\n\n\ndef validate_endpoint(endpoint):\n    if not isinstance(endpoint, dict) or not {"scheme", "host", "port", "path", "connect"} <= endpoint.keys():\n        raise MonthlyError("endpoint 需要 scheme、host、port、path、connect 五个字段。")\n    result = copy.deepcopy(endpoint)\n    if result["scheme"] not in ("http", "https"):\n        raise MonthlyError("API 地址只支持 http 和 https。")\n    host = result["host"]\n    if (not isinstance(host, str) or not host or len(host) > 253 or\n            any(ord(c) < 33 or ord(c) > 126 for c in host) or any(c in host for c in "/\\\\?#@")):\n        raise MonthlyError("API Host 必须是有效域名或没有方括号的 IP。")\n    try:\n        result["host"] = str(ipaddress.ip_address(host))\n    except ValueError:\n        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", host):\n            raise MonthlyError("API Host 格式无效。") from None\n        if any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-")\n               for label in host.split(".")):\n            raise MonthlyError("API Host 的域名标签无效。")\n        result["host"] = host.lower()\n    result["port"] = _integer(result["port"], "API 端口", 1, 65535)\n    path = result["path"]\n    if (not isinstance(path, str) or not path.startswith("/") or not path.endswith("/") or\n            any(ord(c) < 33 or ord(c) > 126 for c in path) or any(c in path for c in "\\\\?#")):\n        raise MonthlyError("API 面板路径需要保留两端斜杠，且不能包含空格、查询或片段。")\n    try:\n        connect = ipaddress.ip_address(result["connect"])\n    except (ValueError, TypeError):\n        raise MonthlyError("API 实际连接地址必须是本机 IP，不能用 DNS 主机名。") from None\n    if connect.is_unspecified or connect.is_multicast or "%" in str(connect):\n        raise MonthlyError("API 实际连接地址不能是通配、组播或带 scope 的地址。")\n    result["connect"] = str(connect)\n    if result.get("ca_file"):\n        result["ca_file"] = _absolute(result["ca_file"], "CA 文件")\n    if result.get("insecure"):\n        raise MonthlyError("无人值守月度任务不支持关闭 HTTPS 证书验证。")\n    return result\n\n\ndef validate_config(config):\n    """返回新字典，不修改调用者的输入；配置只记录令牌文件路径。"""\n    if not isinstance(config, dict):\n        raise MonthlyError("月度配置必须是 JSON 对象。")\n    result = copy.deepcopy(config)\n    if any(key in result for key in ("token", "api_token", "password")):\n        raise MonthlyError("不要把 API 令牌写入 JSON；请使用独立的 root 0600 令牌文件。")\n    if result.get("schema", SCHEMA) != SCHEMA:\n        raise MonthlyError("月度配置版本不兼容。")\n    result["schema"] = SCHEMA\n    result["endpoint"] = validate_endpoint(result.get("endpoint"))\n    service = result.get("service", "s-ui.service")\n    if not isinstance(service, str) or not re.fullmatch(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]*\\.service", service):\n        raise MonthlyError("service 需要填写单个完整 systemd 服务名。")\n    result["service"] = service\n    ids = result.get("client_ids")\n    if not isinstance(ids, list) or not ids or len(ids) > 1000:\n        raise MonthlyError("client_ids 需要包含 1～1000 个明确选中的用户 ID。")\n    checked = [_integer(value, "用户 ID", 1, (1 << 32) - 1) for value in ids]\n    if len(set(checked)) != len(checked):\n        raise MonthlyError("client_ids 不能重复。")\n    result["client_ids"] = sorted(checked)\n    if not isinstance(result.get("reenable_disabled", False), bool):\n        raise MonthlyError("reenable_disabled 必须是 true 或 false。")\n    result["reenable_disabled"] = result.get("reenable_disabled", False)\n    for name, fallback in (("token_file", DEFAULT_TOKEN), ("state_file", DEFAULT_STATE),\n                           ("lock_file", DEFAULT_LOCK)):\n        result[name] = _absolute(result.get(name, fallback), name)\n    if len({result[name] for name in ("token_file", "state_file", "lock_file")}) != 3:\n        raise MonthlyError("令牌、状态和锁文件必须分别使用不同路径。")\n    schedule = schedule_from_config(result)\n    result["anchor_time"] = schedule.clock.strftime("%H:%M:%S")\n    result["first_reset"] = schedule.first.replace(tzinfo=None).isoformat(timespec="seconds")\n    return result\n\n\ndef _canonical(value):\n    # RawMessage 在不同版本可能是 JSON 值或 JSON 字符串；比较语义，忽略排版。\n    if isinstance(value, str):\n        try:\n            return json.loads(value)\n        except ValueError:\n            return value\n    return value\n\n\ndef _fingerprint(value):\n    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)\n    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()\n\n\ndef _plan_hash(config):\n    # 状态不能无提示地移交给另一个服务/面板，或沿用在不同账单周期上。\n    keys = ("service", "endpoint", "first_reset", "anchor_day", "anchor_time", "timezone",\n            "client_ids", "reenable_disabled")\n    return _fingerprint({key: config[key] for key in keys})\n\n\ndef validate_client(client, expected_id):\n    if not isinstance(client, dict) or not CLIENT_FIELDS <= client.keys():\n        raise MonthlyError("按 ID 读取的完整用户字段不齐全；已停止回写。")\n    if _integer(client["id"], "响应用户 ID", 1, (1 << 32) - 1) != expected_id:\n        raise MonthlyError("API 返回的用户 ID 与请求不一致。")\n    for key in ("enable", "autoReset", "delayStart"):\n        if not isinstance(client[key], bool):\n            raise MonthlyError(f"用户 {expected_id} 的 {key} 字段类型不兼容。")\n    for key in ("up", "down", "totalUp", "totalDown", "volume", "expiry", "createdAt",\n                "onlineAt", "resetDays", "nextReset"):\n        _integer(client[key], f"用户 {expected_id} 的 {key}")\n    for key in ("name", "desc", "group", "remark"):\n        if not isinstance(client[key], str) or (key == "name" and not client[key].strip()):\n            raise MonthlyError(f"用户 {expected_id} 的 {key} 字段类型不兼容。")\n    if not isinstance(_canonical(client["config"]), dict):\n        raise MonthlyError("完整用户缺少协议 config；禁止用精简列表回写。")\n    if not all(isinstance(_canonical(client[key]), list) for key in ("inbounds", "links")):\n        raise MonthlyError("完整用户缺少 inbounds/links；已停止回写。")\n    if any(client["total" + key.capitalize()] + client[key] > MAX_COUNTER for key in ("up", "down")):\n        raise MonthlyError("用户累计计数即将超出服务端整数范围，请先人工核查。")\n    return copy.deepcopy(client)\n\n\ndef _get_client(api, client_id):\n    clients = api.clients(client_id)\n    if not isinstance(clients, list) or len(clients) != 1:\n        raise MonthlyError(f"无法唯一读取用户 {client_id}；用户可能已删除。")\n    return validate_client(clients[0], client_id)\n\n\ndef _static_hash(client):\n    kept = {key: (_canonical(value) if key in JSON_FIELDS else value)\n            for key, value in client.items() if key not in MANAGED_FIELDS}\n    return _fingerprint(kept)\n\n\ndef _check_global(api):\n    settings = api.settings()\n    if not isinstance(settings, dict) or not isinstance(settings.get("globalReset"), str):\n        raise MonthlyError("settings 未提供可核实的 globalReset 字段，当前版本不兼容。")\n    value = settings["globalReset"].strip()\n    if value not in ("", "off"):\n        # 不在此处关闭全局任务：那会影响未选中的用户，须交由交互安装器确认。\n        raise MonthlyError("S-UI 已配置重置全部流量的 globalReset；请先明确处理全局任务与本计划的冲突。")\n\n\ndef _host_key(value):\n    if not isinstance(value, str) or not value:\n        raise MonthlyError("节点链接缺少可核实的服务器 Host。")\n    value = value.strip().strip("[]")\n    try:\n        return str(ipaddress.ip_address(value))\n    except ValueError:\n        return value.lower().rstrip(".")\n\n\ndef _link_host(uri):\n    """只解析现有 URI 的服务器，不输出 UUID/密码；不自行重新生成节点。"""\n    if not isinstance(uri, str):\n        raise MonthlyError("现有 local 链接的 URI 字段不兼容。")\n    try:\n        parsed = urlsplit(uri)\n        if parsed.scheme == "vmess":\n            encoded = uri.split("://", 1)[1].split("#", 1)[0].split("?", 1)[0]\n            decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_").decode("utf-8")\n            return _host_key(json.loads(decoded)["add"])\n        if parsed.scheme == "ss" and "@" not in parsed.netloc:\n            # SIP002 通常将 userinfo 编码；旧格式可能把 userinfo@host:port 全部编码。\n            encoded = uri.split("://", 1)[1].split("#", 1)[0].split("?", 1)[0].rstrip("/")\n            decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_").decode("utf-8")\n            parsed = urlsplit("ss://" + decoded)\n        return _host_key(parsed.hostname)\n    except (ValueError, KeyError, TypeError, UnicodeError):\n        raise MonthlyError("不能解析现有 local 链接的服务器；为避免重建错误，已停止月度写入。") from None\n\n\ndef _check_link_rebuild(config, api, before):\n    """任何写入都可能让官方 editbulk 重建 local links，必须在 POST 前核实 Host。\n\n    空 Addrs 时官方 LinkGenerator 使用 HTTP 请求 Host。API 可以连接 loopback，\n    但 Host 必须与该入站现有 local URI 的服务器一致；有显式 Addrs 时使用\n    入站自己的 server，不依赖面板 Host。无法核实的情形直接停止，不在写后\n    才发现节点已变成 127.0.0.1。即使不选择重新启用，原生到期/流量 Job 也\n    可能在 GET→POST 间修改 DB.enable，因此所有提交都执行这个保守前检。\n    """\n    ids = _canonical(before["inbounds"])\n    ids = [_integer(value, "入站 ID", 1, (1 << 32) - 1) for value in ids]\n    if not ids:\n        return  # 没有入站并集时，官方 editbulk 不调用链接重建函数。\n    if not callable(getattr(api, "inbounds", None)):\n        raise MonthlyError("月度写入需要按 ID 核实完整入站 Addrs；API 适配器缺少 inbounds(id)。")\n    links = _canonical(before["links"])\n    for inbound_id in ids:\n        found = api.inbounds(inbound_id)\n        if (not isinstance(found, list) or len(found) != 1 or not isinstance(found[0], dict) or\n                found[0].get("id") != inbound_id or "addrs" not in found[0]):\n            raise MonthlyError("无法唯一读取完整入站及 Addrs，已停止月度写入。")\n        inbound = found[0]\n        if inbound.get("type") not in LINK_TYPES:\n            continue\n        addrs = _canonical(inbound["addrs"])\n        if addrs is None:\n            addrs = []  # 官方 json.Unmarshal(null) 得到空切片，随后回退到请求 Host。\n        if not isinstance(addrs, list):\n            raise MonthlyError("入站 Addrs 格式不兼容，已停止月度写入。")\n        tagged = [item for item in links if isinstance(item, dict) and item.get("type") == "local" and\n                  item.get("remark") == inbound.get("tag")]\n        if not tagged:\n            raise MonthlyError("入站没有可核实的现有 local 链接，已停止月度写入。")\n        current_hosts = {_link_host(item.get("uri")) for item in tagged}\n        if addrs:\n            if any(not isinstance(item, dict) or not isinstance(item.get("server"), str) or not item["server"]\n                   for item in addrs):\n                raise MonthlyError("入站显式 Addrs 缺少服务器，已停止月度写入。")\n            if current_hosts != {_host_key(item["server"]) for item in addrs}:\n                raise MonthlyError("入站显式 Addrs 与现有 local 节点服务器不同；已在清零前停止，请先核实入站与订阅。")\n            continue\n        if current_hosts != {_host_key(config["endpoint"]["host"])}:\n            raise MonthlyError("空 Addrs 入站的现有节点服务器与 API Host 不同；请保留原公网 Host 或设置显式 Addrs，再启用月度恢复。")\n\n\ndef preflight_selected(config, api):\n    """只读核实所选用户、全局冲突及任何提交所需的 Host/Addrs。\n\n    不要求首次边界仍在未来，适用于重复配置和已核实的同服务 endpoint 重绑定。\n    返回完整对象仅供安装器内存使用，不能把这些含 UUID/密码的对象写入日志。\n    """\n    checked = validate_config(config)\n    _check_global(api)\n    selected = [_get_client(api, client_id) for client_id in checked["client_ids"]]\n    for before in selected:\n        _check_link_rebuild(checked, api, before)\n    return selected\n\n\ndef prepare_selected(config, api, now=None, *, allow_elapsed=False):\n    """只关闭所选用户的原生开关；不提前清零、延期或修改额度。\n\n    官方 v1.6.10 的保存逻辑：up/down 同时为零表示清零，任一个非零则从\n    数据库保留当前计数。使用 up=1/down=0 哨兵，避免“读取时为零、提交前\n    已产生新流量”的竞争条件。此约定只在已核对的完整 API 模型上使用。\n\n    初次安装仍要求首次边界在未来。只有安装器已持锁、核实本实例原计划及\n    完成/未决账本，并完成用户审核后，才可显式传入 allow_elapsed=True，\n    保留既有计划的历史首次边界。本函数即使允许历史边界也只关闭原生开关；\n    它不运行月度重置、不追溯清零、不推进到期时间，也不初始化或更改账本。\n    """\n    config = validate_config(config)\n    schedule = schedule_from_config(config)\n    current = now or datetime.now(UTC)\n    if not isinstance(current, datetime) or current.tzinfo is None:\n        raise MonthlyError("now 必须带时区。")\n    if not isinstance(allow_elapsed, bool):\n        raise MonthlyError("allow_elapsed 必须是显式布尔值。")\n    if not allow_elapsed and schedule.first.astimezone(UTC) <= current.astimezone(UTC):\n        raise MonthlyError("交互配置的首次重置时间需要晚于当前时间；不能在安装时追溯清零。")\n    # 先核实全部所选 ID，避免后面的用户不存在时已经改变前面的开关。\n    selected = preflight_selected(config, api)\n    result = {"selected": [], "changed": [], "first_reset": schedule.first.isoformat(),\n              "next_expiry": schedule.next_after(schedule.first).isoformat()}\n    for before in selected:\n        client_id = before["id"]\n        if before["autoReset"] or before["delayStart"]:\n            desired = copy.deepcopy(before)\n            desired.update(autoReset=False, delayStart=False, up=1, down=0)\n            api.save_client(desired)\n            after = _get_client(api, client_id)\n            if (after["autoReset"] or after["delayStart"] or after["expiry"] != before["expiry"] or\n                    after["enable"] != before["enable"] or _static_hash(after) != _static_hash(before) or\n                    after["totalUp"] != before["totalUp"] or after["totalDown"] != before["totalDown"] or\n                    after["up"] < before["up"] or after["down"] < before["down"]):\n                raise MonthlyError(f"用户 {client_id} 的原生开关修改未通过完整复核；请人工核查。")\n            result["changed"].append(client_id)\n        else:\n            after = before\n        result["selected"].append({"id": client_id, "name": after["name"],\n                                   "current_expiry": after["expiry"], "volume": after["volume"],\n                                   "enable": after["enable"], "autoReset": after["autoReset"],\n                                   "delayStart": after["delayStart"]})\n    return result\n\n\ndef initial_state(config):\n    config = validate_config(config)\n    return {"schema": SCHEMA, "owner": "reality-site-monthly", "plan_hash": _plan_hash(config),\n            "clients": {}}\n\n\ndef rebind_endpoint(config, state, new_endpoint):\n    """传输变化时保留完成/未决账本，仅重绑定 endpoint 与计划指纹。\n\n    安装器必须先核实新旧地址属于同一个已运行的 systemd 服务及数据库，并持有\n    与 helper 相同的月度锁，再同步原子保存配置和状态。本函数不联网、不改\n    用户、不清空账本；若两文件之间断电，指纹不匹配会阻止任务写 API。\n    """\n    checked = validate_config(config)\n    _state_check(checked, state)\n    updated = copy.deepcopy(checked)\n    updated["endpoint"] = validate_endpoint(new_endpoint)\n    updated = validate_config(updated)\n    state["plan_hash"] = _plan_hash(updated)\n    return updated\n\n\ndef _journal_entry_check(entry, *, retired=False):\n    """逐字段核验现有 intent，允许保留旧完成记录与附加审计字段。\n\n    日历迁移后不能用新锚点改写旧 period/due_epoch/target_expiry：它们是\n    真实原请求的证据，必须保留；这里仅核实它们自身的格式与时间一致性。\n    归档用户只允许已经完成的请求，未决请求绝不以“移除用户”方式掩盖。\n    """\n    allowed = ("complete",) if retired else ("complete", "pending", "uncertain", "committed_unconfirmed")\n    if (not isinstance(entry, dict) or entry.get("status") not in allowed or\n            not isinstance(entry.get("before"), dict) or\n            not isinstance(entry.get("static_hash"), str) or\n            not re.fullmatch(r"[a-f0-9]{64}", entry["static_hash"])):\n        raise MonthlyError("月度账本格式损坏；禁止清空账本后自动重试清零。")\n    due_epoch = _integer(entry.get("due_epoch"), "账本 due_epoch")\n    target_expiry = _integer(entry.get("target_expiry"), "账本 target_expiry")\n    if not isinstance(entry.get("period"), str) or not isinstance(entry.get("expected_enable"), bool):\n        raise MonthlyError("月度账本字段不兼容。")\n    try:\n        period = datetime.fromisoformat(entry["period"])\n        if period.tzinfo is None or int(period.timestamp()) != due_epoch or target_expiry <= due_epoch:\n            raise ValueError("inconsistent journal time")\n    except (ValueError, TypeError, OSError, OverflowError):\n        raise MonthlyError("月度账本时间字段不一致；不能改写旧请求或重新清零。") from None\n    for field in ("expiry", "up", "down", "totalUp", "totalDown"):\n        _integer(entry["before"].get(field), "账本 " + field)\n    if not isinstance(entry["before"].get("enable"), bool):\n        raise MonthlyError("月度账本 enable 字段不兼容。")\n    for field in ("acknowledged", "observed", "manually_confirmed"):\n        if field in entry and not isinstance(entry[field], bool):\n            raise MonthlyError("月度账本确认字段不兼容。")\n\n\ndef _state_id_key(key):\n    if (not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]*", key) or\n            int(key) > (1 << 32) - 1):\n        raise MonthlyError("月度归档或水位的用户 ID 不兼容。")\n\n\ndef _state_check(config, state):\n    if not isinstance(state, dict):\n        raise MonthlyError("月度状态必须是 JSON 对象。")\n    if not state:\n        state.update(initial_state(config))\n    if (state.get("schema") != SCHEMA or state.get("owner") != "reality-site-monthly" or\n            state.get("plan_hash") != _plan_hash(config) or not isinstance(state.get("clients"), dict)):\n        raise MonthlyError("状态属于其他服务或账单计划；请在交互安装器中核实后重新建立计划。")\n    active_ids = {str(value) for value in config["client_ids"]}\n    for key, entry in state["clients"].items():\n        if key not in active_ids:\n            raise MonthlyError("月度账本格式损坏；禁止清空账本后自动重试清零。")\n        _journal_entry_check(entry)\n    # 新字段均为 schema=1 的可选扩展：旧账本缺少它们仍正常读取，不能为了\n    # 升级助手而清空已有完成记录。未知的其他顶层字段也保留给审计使用。\n    retired = state.get("retired_clients", {})\n    floors = state.get("completion_floor", {})\n    if not isinstance(retired, dict) or not isinstance(floors, dict):\n        raise MonthlyError("月度归档或完成水位格式损坏；禁止重新初始化账本。")\n    for key, entry in retired.items():\n        _state_id_key(key)\n        if key in active_ids:\n            raise MonthlyError("同一用户同时在活动计划和归档中；不能自动选择旧记录。")\n        _journal_entry_check(entry, retired=True)\n    known_entries = set(state["clients"]) | set(retired)\n    for key, month in floors.items():\n        _state_id_key(key)\n        if (key not in known_entries or not isinstance(month, str) or\n                not re.fullmatch(r"\\d{4}-(?:0[1-9]|1[0-2])", month) or month[:4] == "0000"):\n            raise MonthlyError("月度完成水位不兼容；不能丢弃水位后重复清零。")\n\n\ndef _month_watermark(moment):\n    return f"{moment.year:04d}-{moment.month:02d}"\n\n\ndef reconcile_plan(old_config, state, candidate):\n    """同实例的显式计划迁移：保留原请求，更新绑定，不重置账本。\n\n    调用者必须持有共享锁，并已从运行实例核实 service、数据库、endpoint。\n    本函数只操作内存；安装器再原子保存候选配置与这个完整 state。保存中\n    断电造成两文件指纹不一致时，运行助手会拒绝 API 写入而不是丢弃账本。\n\n    已完成用户离开选择范围时归档；重新加入相同 ID 时恢复原记录。同一\n    自然月换成更晚日号也不能再清零，故另外保留 YYYY-MM 完成水位。原\n    complete intent 的 period、due_epoch、target_expiry 和 before 均不改写。\n    """\n    checked_old = validate_config(old_config)\n    checked_new = validate_config(candidate)\n    if not isinstance(state, dict) or not state:\n        raise MonthlyError("计划迁移缺少已绑定的完整账本；不能以空账本代替原历史。")\n    _state_check(checked_old, state)\n    if checked_old["service"] != checked_new["service"]:\n        raise MonthlyError("新计划不是同一 S-UI 服务；不能迁移原用户账本。")\n    protected = ("first_reset", "anchor_day", "anchor_time", "timezone", "client_ids", "reenable_disabled")\n    plan_changed = any(checked_old[key] != checked_new[key] for key in protected)\n    if not plan_changed:\n        # 连接/令牌更新不改变原请求语义，继续使用原重绑定路径；包括未决\n        # 请求的 acknowledged/observed 等所有字段都保持原样。\n        rebind_endpoint(checked_old, state, checked_new["endpoint"])\n        return checked_new\n    if any(entry["status"] != "complete" for entry in state["clients"].values()):\n        raise MonthlyError("存在未决月度请求；只能更新同实例连接，确认原请求后才能迁移日历或用户。")\n    updated = copy.deepcopy(state)\n    entries = updated["clients"]\n    retired = updated.setdefault("retired_clients", {})\n    floors = updated.setdefault("completion_floor", {})\n    old_ids = {str(value) for value in checked_old["client_ids"]}\n    new_ids = {str(value) for value in checked_new["client_ids"]}\n    for key in old_ids - new_ids:\n        if key in entries:\n            retired[key] = entries.pop(key)\n    for key in new_ids - old_ids:\n        if key in retired:\n            entries[key] = retired.pop(key)\n    schedule = schedule_from_config(checked_new)\n    for key, entry in {**retired, **entries}.items():\n        # 原完成月与新时区换算出的完成月取更晚值：跨时区迁移也不能因\n        # 时间落到前月而降低已处理水位。这个保守水位不改原完成记录。\n        try:\n            original = datetime.fromisoformat(entry["period"])\n            current_zone = datetime.fromtimestamp(entry["due_epoch"], schedule.zone)\n        except (ValueError, TypeError, OSError, OverflowError):\n            raise MonthlyError("完成记录不能换算成新日历；尚未迁移账本。") from None\n        floors[key] = max(floors.get(key, ""), _month_watermark(original), _month_watermark(current_zone))\n    updated["plan_hash"] = _plan_hash(checked_new)\n    _state_check(checked_new, updated)\n    state.update(updated)  # 全部验证后才原地提交，保留未识别的审计/扩展字段。\n    return checked_new\n\n\ndef _check_expiry_schedule(client, schedule):\n    """以当前 API 到期值核对原始自然月锚点；不据此自动改 VPS 账单日。"""\n    expiry = client["expiry"]\n    if expiry == 0:\n        raise ScheduleDrift("用户实际到期时间为不限期；请在月度菜单核对并同步计划，旧定时任务未写入。")\n    try:\n        local = datetime.fromtimestamp(expiry, schedule.zone)\n        expected = schedule.at(local.year, local.month)\n    except (ValueError, TypeError, OSError, OverflowError):\n        raise ScheduleDrift("用户实际到期时间不能匹配当前日历；旧定时任务未写入。") from None\n    if int(expected.timestamp()) != expiry:\n        raise ScheduleDrift("用户实际到期日号、时刻或时区已偏离原月度计划；请在菜单同步，旧定时任务未写入。")\n\n\ndef _persist(state, callback):\n    if callback is not None:\n        # 回调必须同步原子写入并 fsync。失败直接上抛，禁止继续发送写 API。\n        callback(copy.deepcopy(state))\n\n\ndef _intent(before, due, target, config):\n    return {"status": "pending", "period": due.isoformat(), "due_epoch": int(due.timestamp()),\n            "target_expiry": int(target.timestamp()), "expected_enable":\n                True if config["reenable_disabled"] else before["enable"],\n            "static_hash": _static_hash(before),\n            "before": {key: before[key] for key in\n                       ("expiry", "up", "down", "totalUp", "totalDown", "enable")}}\n\n\ndef _observed_commit(client, intent, acknowledged=False):\n    before = intent["before"]\n    if (client["expiry"] != intent["target_expiry"] or client["autoReset"] or client["delayStart"] or\n            client["enable"] != intent["expected_enable"] or _static_hash(client) != intent["static_hash"]):\n        return False\n    # 实时统计会在重置后很快再产生非零 up/down，不能要求回读永远等于 0。\n    # 累计计数至少包含重置前已观测的流量，才有清零曾执行的证据。\n    if any(client["total" + key.capitalize()] < before["total" + key.capitalize()] + before[key]\n           for key in ("up", "down")):\n        return False\n    observable = (before["expiry"] != intent["target_expiry"] or\n                  before["enable"] != intent["expected_enable"] or before["up"] > 0 or before["down"] > 0)\n    # 请求已获确认且原本没有流量、回读也没有流量：期望结果已满足。\n    # 无响应且所有字段原本就匹配时无法判定，必须保守停下，不能盲目重发。\n    return observable or (acknowledged and client["up"] == 0 and client["down"] == 0)\n\n\ndef run_due(config, api, state, now=None, persist=None):\n    """执行最近到期的月度边界，只操作指定用户。\n\n    state 原地更新；返回值包括同一 state。纯函数测试可不提供 persist；\n    正式调用必须提供持久化回调，或直接使用本文件的 CLI（已带锁和 fsync）。\n    API 应实现 settings()、clients(id)、save_client(完整对象) 三个方法。\n    """\n    config = validate_config(config)\n    _state_check(config, state)\n    schedule = schedule_from_config(config)\n    due = schedule.due(now or datetime.now(UTC))\n    result = {"due": due.isoformat() if due else None, "changed": [], "verified": [],\n              "skipped": [], "errors": [], "state": state}\n    if due is None:\n        return result\n    _check_global(api)\n    target = schedule.next_after(due)\n    entries = state["clients"]\n    for client_id in config["client_ids"]:\n        key = str(client_id)\n        previous = entries.get(key)\n        if previous and previous.get("status") in ("pending", "uncertain", "committed_unconfirmed"):\n            try:\n                current = _get_client(api, client_id)\n                observed = _observed_commit(current, previous, previous.get("acknowledged", False))\n            except (MonthlyError, OSError, ValueError, TypeError, KeyError):\n                observed = False\n            if observed and previous.get("acknowledged") is True:\n                # 已持久化 API 成功确认，先前只是回读失败；现在复核通过即可完成。\n                previous.update(status="complete", observed=True)\n                result["verified"].append(client_id)\n                _persist(state, persist)\n                if previous["due_epoch"] >= int(due.timestamp()):\n                    result["skipped"].append(client_id)\n                    continue\n                # 上次已确认的请求属于更早月份；继续处理当前最近周期一次。\n            elif observed:\n                # 崩溃可能发生在收到成功响应、尚未记账时。只能证明数据库已写入，\n                # 无法证明核心已应用，因此仍留待管理员核查，不自动再清零。\n                previous.update(status="committed_unconfirmed", observed=True)\n                result["verified"].append(client_id)\n                _persist(state, persist)\n                result["errors"].append({"id": client_id, "code": "manual_review",\n                                         "message": "先前清零请求仅确认数据库提交；已阻止重复清零，请核查核心。"})\n                continue\n            else:\n                previous.update(status="uncertain", observed=False)\n                _persist(state, persist)\n                result["errors"].append({"id": client_id, "code": "manual_review",\n                                         "message": "先前清零请求结果未完全确认；仅回读，已阻止重复清零，请核查数据库与核心。"})\n                continue\n        if previous and previous.get("status") == "complete":\n            if previous.get("due_epoch", -1) >= int(due.timestamp()):\n                result["skipped"].append(client_id)\n                continue\n        elif previous:\n            result["errors"].append({"id": client_id, "code": "invalid_journal",\n                                     "message": "用户账本状态无效；已停止自动写入。"})\n            continue\n        floor = state.get("completion_floor", {}).get(key)\n        if floor and _month_watermark(due) <= floor:\n            # 旧账单日20已完成，迁移到同月25后due_epoch会变大；不能因此\n            # 重复清掉同一自然月的新流量。水位独立保存，原complete证据不改。\n            result["skipped"].append(client_id)\n            continue\n        try:\n            before = _get_client(api, client_id)\n            _check_expiry_schedule(before, schedule)\n            if before["autoReset"] or before["delayStart"]:\n                raise MonthlyError("原生 autoReset/delayStart 已重新开启，请先处理冲突。")\n            if before["expiry"] > int(target.timestamp()):\n                raise MonthlyError("已有到期时间晚于目标下月边界；已阻止缩短到期时间及清零，请核实计划。")\n            _check_link_rebuild(config, api, before)\n            # 入站/链接核查需要额外请求，管理员可能在此期间刚改到期、额度、\n            # 凭据或原生开关。写意图前再读完整最新对象，并重新检查；实际\n            # 新字段作为本次before保留，不从此前读取或旧账本补回旧值。\n            before = _get_client(api, client_id)\n            _check_expiry_schedule(before, schedule)\n            if before["autoReset"] or before["delayStart"]:\n                raise MonthlyError("原生 autoReset/delayStart 已重新开启，请先处理冲突。")\n            if before["expiry"] > int(target.timestamp()):\n                raise MonthlyError("已有到期时间晚于目标下月边界；已阻止缩短到期时间及清零，请核实计划。")\n            _check_link_rebuild(config, api, before)\n        except (MonthlyError, OSError, ValueError, TypeError) as error:\n            result["errors"].append({"id": client_id, "code": "schedule_drift" if isinstance(error, ScheduleDrift) else "preflight",\n                                     "message": str(error) if isinstance(error, MonthlyError) else "读取完整用户失败；尚未发送清零请求。"})\n            continue\n        intent = _intent(before, due, target, config)\n        entries[key] = intent\n        _persist(state, persist)  # 必须位于 POST 前；崩溃恢复才知道有一个未决请求。\n        desired = copy.deepcopy(before)\n        desired.update(up=0, down=0, expiry=int(target.timestamp()), autoReset=False,\n                       delayStart=False, enable=intent["expected_enable"])\n        acknowledged = False\n        try:\n            api.save_client(desired)\n            acknowledged = True\n        except Exception:\n            # 失败响应也可能发生在数据库提交之后。不要把它当作可安全重试的证据。\n            pass\n        intent["acknowledged"] = acknowledged\n        try:\n            after = _get_client(api, client_id)\n            observed = _observed_commit(after, intent, acknowledged)\n        except (MonthlyError, OSError, ValueError, TypeError):\n            observed = False\n        if observed and acknowledged:\n            intent.update(status="complete", observed=True)\n            result["changed"].append(client_id)\n            result["verified"].append(client_id)\n        else:\n            intent.update(status="committed_unconfirmed" if observed else "uncertain", observed=observed)\n            result["errors"].append({"id": client_id, "code": "manual_review",\n                                     "message": "清零请求结果未完全确认；已记账并停止该用户的重复写入，请核查数据库与核心。"})\n            if observed:\n                result["verified"].append(client_id)\n        _persist(state, persist)\n    return result\n\n\ndef acknowledge_client(config, state, api, client_id):\n    """管理员已核查核心后，解除一个已观察到提交的未决账本；本函数不清零。"""\n    config = validate_config(config)\n    _state_check(config, state)\n    if client_id not in config["client_ids"]:\n        raise MonthlyError("该用户未在当前月度计划中。")\n    entry = state["clients"].get(str(client_id))\n    if not entry or entry.get("status") not in ("pending", "uncertain", "committed_unconfirmed"):\n        raise MonthlyError("该用户没有待确认的请求。")\n    if not _observed_commit(_get_client(api, client_id), entry, acknowledged=True):\n        raise MonthlyError("未观察到原请求完整提交；不能把它标记为完成。请先人工处理，不要直接再次清零。")\n    entry.update(status="complete", observed=True, acknowledged=True, manually_confirmed=True)\n    return state\n\n\ndef _local_connect(address):\n    ip = ipaddress.ip_address(address)\n    if ip.is_loopback:\n        return\n    try:\n        command = subprocess.run(["ip", "-j", "address", "show"], check=True, capture_output=True,\n                                 text=True, timeout=5)\n        local = {str(ipaddress.ip_address(item["local"])) for link in json.loads(command.stdout)\n                 for item in link.get("addr_info", []) if "local" in item}\n    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):\n        raise MonthlyError("无法核实 API 实际连接 IP 是否属于本机；需要 iproute2。") from None\n    if str(ip) not in local:\n        raise MonthlyError("月度 API 只能连接 loopback 或已核实属于本机的地址，不能发送令牌到远端。")\n\n\nclass API:\n    """连接本机 IP，同时保留原 Host、TLS SNI 和完整面板路径。"""\n\n    def __init__(self, endpoint, token, *, ca_file=None):\n        self.endpoint = validate_endpoint(endpoint)\n        _local_connect(self.endpoint["connect"])\n        if not isinstance(token, str) or not token or len(token) > 4096 or any(not 33 <= ord(c) <= 126 for c in token):\n            raise MonthlyError("API 令牌为空或包含不允许的字符。")\n        self._token = token\n        self._ca_file = ca_file or endpoint.get("ca_file")\n\n    def request(self, name, form=None):\n        endpoint = self.endpoint\n        host = "[" + endpoint["host"] + "]" if ":" in endpoint["host"] else endpoint["host"]\n        connection = http.client.HTTPConnection(endpoint["connect"], endpoint["port"], timeout=15)\n        try:\n            connection.connect()\n            if endpoint["scheme"] == "https":\n                context = ssl.create_default_context(cafile=self._ca_file)\n                connection.sock = context.wrap_socket(connection.sock, server_hostname=endpoint["host"])\n            headers = {"Host": host + ":" + str(endpoint["port"]), "Token": self._token}\n            body = None\n            if form is not None:\n                body = urlencode(form).encode("utf-8")\n                headers["Content-Type"] = "application/x-www-form-urlencoded"\n            connection.request("POST" if form is not None else "GET",\n                               endpoint["path"] + "apiv2/" + name, body, headers)\n            response = connection.getresponse()\n            raw = response.read(MAX_RESPONSE + 1)\n            if response.status != 200 or len(raw) > MAX_RESPONSE:\n                raise APIError("S-UI API 状态码或响应长度异常；请核实地址、路径与令牌。")\n            payload = json.loads(raw)\n            if not isinstance(payload, dict) or payload.get("success") is not True:\n                raise APIError("S-UI API 未确认成功；未输出正文或令牌。")\n            return payload.get("obj")\n        except (OSError, ValueError, http.client.HTTPException):\n            raise APIError("S-UI API 请求、TLS 校验或 JSON 解析失败；未输出正文或令牌。") from None\n        finally:\n            connection.close()\n\n    def settings(self):\n        settings = self.request("settings")\n        if not isinstance(settings, dict) or not all(isinstance(k, str) and isinstance(v, str)\n                                                   for k, v in settings.items()):\n            raise APIError("S-UI settings 响应格式不兼容。")\n        return settings\n\n    def clients(self, client_id=None):\n        name = "clients"\n        if client_id is not None:\n            client_id = _integer(client_id, "用户 ID", 1, (1 << 32) - 1)\n            name += "?id=" + str(client_id)\n        rows = normalize_api_rows(self.request(name), "clients", requested_id=client_id,\n                                  single_fields=CLIENT_FIELDS)\n        # 每次调用都重新 GET 当前对象；按 ID 读取的对象需完整校验后才能交给\n        # 月度计划/菜单。空结果留给调用方提示删除，不回退到已保存的旧用户。\n        return [validate_client(row, client_id) for row in rows] if client_id is not None else rows\n\n    def inbounds(self, inbound_id):\n        inbound_id = _integer(inbound_id, "入站 ID", 1, (1 << 32) - 1)\n        name = "inbounds?id=" + str(inbound_id)\n        return normalize_api_rows(self.request(name), "inbounds", requested_id=inbound_id,\n                                  single_fields=frozenset(("id", "type", "tag", "addrs")))\n\n    def save_client(self, client):\n        # edit 无条件重建 local links，空 Addrs 会使用请求 Host 改写 server。\n        # 单元素 editbulk 在 enable/inbounds 不变时从数据库保留 Config/Links；\n        # 原生 Job 可能并发改变 enable，所以任何提交都须执行 _check_link_rebuild 前检。\n        self.request("save", {"object": "clients", "action": "editbulk",\n                              "data": json.dumps([client], ensure_ascii=False, allow_nan=False)})\n\n\ndef require_linux_root():\n    if sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0 or fcntl is None:\n        raise MonthlyError("正式运行需要 Linux root；Windows 仅用于运行纯函数测试。")\n\n\ndef _check_ancestors(path):\n    for parent in reversed(path.parents):\n        if parent.is_symlink():\n            raise MonthlyError("私有文件路径不能经过符号链接。")\n        if not parent.is_dir():\n            raise MonthlyError("私有文件的父目录不存在；请先用安装器创建目录。")\n\n\ndef _check_private_fd(fd):\n    metadata = os.fstat(fd)\n    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or\n            stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):\n        raise MonthlyError("私有文件需要是 root 所有、0600 或更严格的单链接普通文件。")\n\n\ndef read_private(path, limit=MAX_RESPONSE):\n    require_linux_root()\n    path = Path(path)\n    _check_ancestors(path)\n    try:\n        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n    except OSError:\n        raise MonthlyError("无法安全读取私有文件；请核实路径、所有者和权限。") from None\n    try:\n        _check_private_fd(fd)\n        with os.fdopen(fd, "rb", closefd=False) as handle:\n            result = handle.read(limit + 1)\n        if len(result) > limit:\n            raise MonthlyError("私有文件超过允许长度。")\n        return result.decode("utf-8")\n    except UnicodeError:\n        raise MonthlyError("私有文件必须使用 UTF-8 编码。") from None\n    finally:\n        os.close(fd)\n\n\ndef write_private_json(path, value):\n    """原子替换、fsync 文件与目录；权限不依赖调用者当前 umask。"""\n    require_linux_root()\n    path = Path(path)\n    _check_ancestors(path)\n    parent = path.parent.stat()\n    if parent.st_uid != 0 or stat.S_IMODE(parent.st_mode) & 0o022:\n        raise MonthlyError("状态目录需要 root 所有，且不能允许其他用户写入。")\n    if path.is_symlink():\n        raise MonthlyError("禁止替换符号链接状态文件。")\n    if path.exists():\n        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n        try:\n            _check_private_fd(fd)\n        finally:\n            os.close(fd)\n    data = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\\n").encode("utf-8")\n    fd, temporary = tempfile.mkstemp(prefix=".s-ui-monthly-", dir=path.parent)\n    try:\n        os.fchmod(fd, 0o600)\n        with os.fdopen(fd, "wb") as handle:\n            handle.write(data)\n            handle.flush()\n            os.fsync(handle.fileno())\n        os.replace(temporary, path)\n        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)\n        try:\n            os.fsync(directory)\n        finally:\n            os.close(directory)\n    finally:\n        if os.path.exists(temporary):\n            os.unlink(temporary)\n\n\ndef _load_state(config):\n    path = Path(config["state_file"])\n    if not path.exists() and not path.is_symlink():\n        # 安装器会显式建立新计划账本。已运行计划若丢失账本，自动重建会让同一\n        # 周期再清零，因此 CLI 只能失败；纯函数 initial_state 仅用于明确新建。\n        raise MonthlyError("月度账本缺失；已停止全部 API 操作，请核查备份，不能自动重建后重试清零。")\n    try:\n        state = json.loads(read_private(path, 1024 * 1024))\n    except ValueError:\n        raise MonthlyError("月度状态 JSON 损坏；禁止清空账本后自动重试清零。") from None\n    if not isinstance(state, dict) or not state:\n        # _state_check 为纯函数测试允许 {} 明确新建，但正式 CLI 不得用这个捷径：\n        # 被误截断成 {} 的旧账本与明确新计划无法区分，必须保守停止。\n        raise MonthlyError("月度账本为空或不完整；已停止全部 API 操作，不能自动重建后重试清零。")\n    _state_check(config, state)\n    return state\n\n\ndef _acquire_lock(fd, seconds):\n    """默认非阻塞；定时器可明确选择最多 60 秒的有界等待，不轮询 API。"""\n    seconds = _integer(seconds, "--wait-lock", 0, 60)\n    deadline = time.monotonic() + seconds\n    while True:\n        try:\n            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n            return True\n        except BlockingIOError:\n            if seconds == 0:\n                return False\n            remaining = deadline - time.monotonic()\n            if remaining <= 0:\n                raise MonthlyError("等待月度锁超时；本次未发送任何 API 请求，请在安装器释放锁后重新补查。")\n            time.sleep(min(0.1, remaining))\n            if time.monotonic() >= deadline:\n                raise MonthlyError("等待月度锁超时；本次未发送任何 API 请求，请在安装器释放锁后重新补查。")\n\n\ndef main(argv=None):\n    parser = argparse.ArgumentParser(description="S-UI 自然月账单重置；仅操作配置中的用户。")\n    parser.add_argument("--config", default=DEFAULT_CONFIG)\n    parser.add_argument("--status", action="store_true", help="只显示日期与安全摘要，不调用 API")\n    parser.add_argument("--wait-lock", type=int, default=0,\n                        help="定时器专用锁等待秒数，0 默认非阻塞，范围 0～60；不轮询 API")\n    parser.add_argument("--acknowledge-client", type=int, help="人工核查后确认一个已观察到提交的用户")\n    parser.add_argument("--confirm-core-applied", action="store_true", help="确认已人工检查数据库及核心")\n    args = parser.parse_args(argv)\n    lock = None\n    try:\n        _integer(args.wait_lock, "--wait-lock", 0, 60)\n        require_linux_root()\n        config = validate_config(json.loads(read_private(args.config, 1024 * 1024)))\n        original_lock_file = config["lock_file"]\n        lock_path = Path(config["lock_file"])\n        _check_ancestors(lock_path)\n        lock = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)\n        _check_private_fd(lock)\n        if not _acquire_lock(lock, args.wait_lock):\n            print("已有月度任务运行，本次未发送任何请求。")\n            return 0\n        # 等待期间安装器可能已原子替换 endpoint、Token 路径和计划。拿到锁后\n        # 重新读取全部配置，避免请求旧面板；锁路径变化则不能继续沿用旧锁。\n        config = validate_config(json.loads(read_private(args.config, 1024 * 1024)))\n        if config["lock_file"] != original_lock_file:\n            raise MonthlyError("等待期间月度锁路径已改变；未发送 API 请求，请使用新配置重新运行。")\n        state = _load_state(config)\n        schedule = schedule_from_config(config)\n        due = schedule.due(datetime.now(UTC))\n        if args.status:\n            print(json.dumps({"service": config["service"], "first_reset": schedule.first.isoformat(),\n                              "anchor_day": schedule.day, "timezone": config["timezone"],\n                              "due": due.isoformat() if due else None,\n                              "clients": {key: {field: entry.get(field) for field in\n                                               ("status", "period", "target_expiry", "observed")}\n                                          for key, entry in state["clients"].items()}},\n                             ensure_ascii=False, indent=2))\n            return 0\n        if args.acknowledge_client is not None and not args.confirm_core_applied:\n            raise MonthlyError("确认未决请求需要同时指定 --confirm-core-applied，表示已人工核查核心。")\n        if args.confirm_core_applied and args.acknowledge_client is None:\n            raise MonthlyError("--confirm-core-applied 需要同时指定 --acknowledge-client ID。")\n        token = read_private(config["token_file"], 8192).strip()\n        api = API(config["endpoint"], token)\n        if args.acknowledge_client is not None:\n            acknowledge_client(config, state, api, args.acknowledge_client)\n            write_private_json(config["state_file"], state)\n            print(f"已记录用户 {args.acknowledge_client} 的人工核查结果；没有再次清零。")\n            return 0\n        result = run_due(config, api, state, persist=lambda value: write_private_json(config["state_file"], value))\n        print(json.dumps({key: result[key] for key in ("due", "changed", "verified", "skipped", "errors")},\n                         ensure_ascii=False))\n        return 1 if result["errors"] else 0\n    except (MonthlyError, OSError, ValueError) as error:\n        # 标准库/网络原始异常可能含路径、请求正文；仅 MonthlyError 可直接显示。\n        message = str(error) if isinstance(error, MonthlyError) else "配置或私有文件操作失败；未输出令牌或 API 正文。"\n        print("错误：" + message, file=sys.stderr)\n        return 1\n    finally:\n        if lock is not None:\n            os.close(lock)\n\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'
ROUTE_GUARD_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""S-UI 中国目的地路由保护：只修改原生 base config，MIT license。\n\n本文件由 manager 注入其 Deployment / SuiBinder / SuiAPI，正式的一文件\nshell 安装包也嵌入同一份源码。它不读取或修改客户端流量、到期时间、\n入站监听、防火墙、SSH、FRP 或 EasyTier 配置。\n\nToken API 只能读取 stored base config，不能导出由数据库合成的完整\nsing-box 配置。下述独立 checker 因此只验证新增路由/DNS片段及规则集；\n保存后另行检查 base config 回读和核心 Uptime 重置，不把 HTTP 200\n或旧核心仍在运行误当作新配置已经生效。\n"""\nfrom __future__ import annotations\n\nfrom contextlib import contextmanager\nimport copy\nfrom dataclasses import asdict, dataclass\nimport datetime\nimport hashlib\nimport http.client\nimport json\nimport os\nfrom pathlib import Path\nimport platform\nimport re\nimport shutil\nimport stat\nimport tarfile\nimport tempfile\nimport time\nimport urllib.request\n\n\nOWNER = "reality-site-setup"\nSCHEMA = 1\nDOMAIN_TAG = "reality-site-cn-domain"\nIP_TAG = "reality-site-cn-ip"\nDNS_TAG = "reality-site-cn-dns"\nRULE_URLS = {\n    DOMAIN_TAG: "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set/geosite-cn.srs",\n    IP_TAG: "https://raw.githubusercontent.com/SagerNet/sing-geoip/rule-set/geoip-cn.srs",\n}\nPROBE_DOMAINS = (\n    "www.gstatic.com", "connectivitycheck.gstatic.com", "connectivitycheck.android.com",\n    "cp.cloudflare.com", "www.google.com", "www.cloudflare.com",\n    # 谷歌商店下载/更新的第一跳域名。它们在中国境内解析到中国边缘\n    # （如 58.254.149.x），因此被 geosite-cn 收录；从本 VPS 经默认\n    # 解析器得到的是境外 IP，若落入中国域名拒绝规则，商店下载会\n    # 一直转圈。此处按精确域名先行放行，随后仍由解析与中国 IP\n    # 规则决定实际去向。\n    "redirector.gvt1.com", "redirector.xn--ngstr-lra8j.com",\n)\n# 仅允许操作者明确选中代理协议的入站；不把 TUN、direct 或其他业务\n# 的流量自动纳入保护范围。协议名单不是对其监听参数的修改。\nPROXY_TYPES = frozenset(("vless", "vmess", "trojan", "shadowsocks", "hysteria",\n                         "hysteria2", "tuic", "anytls", "socks", "http", "mixed", "snell"))\nNETWORK_ERRORS = (OSError, RuntimeError, ValueError, http.client.HTTPException)\n# S-UI 1.7.0 起 route.rules / dns.servers / dns.rules 迁出 base config，改存\n# 三张独立表；apiv2/config 只返回其余部分，携带这三个键的整份保存会被官方\n# checkBaseConfigLists 拒收，且路由改动热加载、不再重启核心。旧面板仍把\n# 全部列表放在 base JSON 内并以核心重启作为生效证据。脚本按行为探测模型：\n# 新版 apiv2/rules 返回行列表，旧版回 unknown action 错误。\nPANEL_LEGACY = "legacy"\nPANEL_TABLES = "tables"\nTABLE_ENDPOINTS = (("rules", "route", "rules"), ("dnsservers", "dns", "servers"),\n                   ("dnsrules", "dns", "rules"))\n# 表模型的写通道超时放宽：官方保存在事务外还要做整库合成预检（planRouting/\n# checkStart），大账户下可能超过默认 5 秒。\nTABLE_WRITE_TIMEOUT = 30\n\n\ndef canonical(value):\n    """指纹覆盖完整 JSON 语义，不依赖面板序列化后的空格和字典顺序。"""\n    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),\n                      allow_nan=False).encode("utf-8")\n\n\ndef fingerprint(value):\n    return hashlib.sha256(canonical(value)).hexdigest()\n\n\ndef clean_label(value):\n    """列表中的名称不允许借控制字符清屏、伪造提示或回显终端转义序列。"""\n    return "".join(c for c in str(value) if ord(c) >= 32 and ord(c) != 127)\n\n\ndef valid_tag(value):\n    if (not isinstance(value, str) or not value or len(value.encode("utf-8")) > 256 or\n            any(ord(c) < 32 or ord(c) == 127 for c in value)):\n        raise ValueError("入站/出站 tag 为空、过长或含控制字符。")\n    return value\n\n\ndef valid_probe_domain(value):\n    if not isinstance(value, str):\n        raise ValueError("检测例外必须是精确域名。")\n    try:\n        value = value.strip().rstrip(".").lower().encode("idna").decode("ascii")\n    except UnicodeError as error:\n        raise ValueError("检测例外域名编码无效。") from error\n    labels = value.split(".")\n    if (len(value) > 253 or len(labels) < 2 or labels[-1].isdigit() or\n            not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)):\n        raise ValueError("检测例外必须是精确域名，不能填写 URL、IP、通配符或路径。")\n    return value\n\n\ndef parse_version(value):\n    match = re.fullmatch(r"v?(\\d+)\\.(\\d+)\\.(\\d+)", str(value))\n    if not match:\n        raise RuntimeError("无法识别实际 sing-box 稳定版本；未猜测版本或写入配置。")\n    version = tuple(map(int, match.groups()))\n    if version < (1, 14, 0):\n        raise RuntimeError("中国路由功能使用 sing-box 1.14 原生 HTTP client/initial_path，要求核心至少 1.14.0。")\n    return version\n\n\n@dataclass(frozen=True)\nclass ConfigSnapshot:\n    config: dict\n    stamp: str | None = None\n    # 表模型下 config 是"组合视图"：base JSON 加回读并注入的三张表列表，\n    # 与旧面板的整份 base 语义一致，计划/归属/指纹逻辑因此两模通用。\n    # base 与 rows 保留原始片段，供保存路径按官方通道分解写入。\n    model: str = PANEL_LEGACY\n    base: dict | None = None\n    rows: dict | None = None\n\n\ndef detect_panel_model(api):\n    """探测路由存储模型。旧面板对 apiv2/rules 回 unknown action；不猜测。"""\n    try:\n        obj = api.request("rules")\n    except NETWORK_ERRORS:\n        return PANEL_LEGACY\n    if isinstance(obj, dict) and isinstance(obj.get("rules"), list):\n        return PANEL_TABLES\n    return PANEL_LEGACY\n\n\ndef normalize_panel_view(config):\n    """表模型用缺键表示空表；统一候选与回读视图的空列表口径。\n\n    官方通道（import/dnsservers）落地后，空列表在合成配置里表现为键缺失；\n    计划构建器保留 [] 键。两侧同过一个规范化，指纹与相等比较才一致。\n    """\n    result = copy.deepcopy(config)\n    for name, keys in (("route", ("rules", "rule_set")), ("dns", ("servers", "rules"))):\n        section = result.get(name)\n        if isinstance(section, dict):\n            for key in keys:\n                if section.get(key) == []:\n                    section.pop(key, None)\n    return result\n\n\ndef _load_panel_tables(api):\n    """读取三张路由表的行；行形状不符时停止，不把陌生响应当空表。"""\n    rows = {}\n    for name, _section_name, _key in TABLE_ENDPOINTS:\n        obj = api.request(name)\n        if not isinstance(obj, dict) or not isinstance(obj.get(name), list):\n            raise RuntimeError("S-UI " + name + " 响应结构不兼容；尚未发送配置修改。")\n        entries = copy.deepcopy(obj[name])\n        for row in entries:\n            if not isinstance(row, dict):\n                raise RuntimeError("S-UI " + name + " 行不是对象；尚未发送配置修改。")\n        rows[name] = entries\n    for row in rows["rules"] + rows["dnsrules"]:\n        if not isinstance(row.get("rule"), dict):\n            raise RuntimeError("S-UI 路由表行的 rule 不是对象；尚未发送配置修改。")\n    for row in rows["dnsservers"]:\n        if not isinstance(row.get("tag"), str) or not row["tag"]:\n            raise RuntimeError("S-UI DNS server 表行缺少 tag；尚未发送配置修改。")\n    return rows\n\n\ndef load_snapshot(api):\n    """apiv2/config 的 obj.config 是 base JSON；不存在的 stamp 不伪造。\n\n    1.7.0 表模型下另读三张表并组装组合视图；base/rows 随快照保留。\n    """\n    obj = api.request("config")\n    if not isinstance(obj, dict) or not isinstance(obj.get("config"), dict):\n        raise RuntimeError("S-UI config 响应结构不兼容；尚未发送配置修改。")\n    config = copy.deepcopy(obj["config"])\n    canonical(config)\n    stamp = obj.get("configStamp")\n    if stamp is not None and (not isinstance(stamp, str) or not stamp or len(stamp) > 256):\n        raise RuntimeError("S-UI configStamp 不兼容；禁止略去并发保护继续保存。")\n    if detect_panel_model(api) == PANEL_LEGACY:\n        return ConfigSnapshot(config, stamp)\n    rows = _load_panel_tables(api)\n    base = config\n    combined = copy.deepcopy(base)\n    for name, section_name, key in TABLE_ENDPOINTS:\n        section = combined.setdefault(section_name, {})\n        if not isinstance(section, dict):\n            raise RuntimeError("已有 " + section_name + " 不是 JSON 对象，无法合并路由表。")\n        if rows[name]:\n            if name == "dnsservers":\n                # GET 行含 id/stamp 面板字段；组合视图只保留 sing-box 语义。\n                section[key] = [{k: v for k, v in row.items() if k not in ("id", "stamp")}\n                                for row in rows[name]]\n            else:\n                section[key] = [copy.deepcopy(row["rule"]) for row in rows[name]]\n        else:\n            section.pop(key, None)\n    return ConfigSnapshot(normalize_panel_view(combined), stamp, model=PANEL_TABLES,\n                          base=copy.deepcopy(base), rows=rows)\n\n\ndef load_inventory(api):\n    """使用数据库原生 tag，而不是假设名为 direct 的出站一定存在。"""\n    result = {}\n    for name in ("inbounds", "outbounds"):\n        obj = api.request(name)\n        if not isinstance(obj, dict) or not isinstance(obj.get(name), list):\n            raise RuntimeError("S-UI " + name + " 响应结构不兼容。")\n        rows = copy.deepcopy(obj[name])\n        tags = []\n        for row in rows:\n            if not isinstance(row, dict) or not isinstance(row.get("type"), str):\n                raise RuntimeError("S-UI 入站/出站对象不兼容。")\n            tags.append(valid_tag(row.get("tag")))\n            if "enable" in row and not isinstance(row["enable"], bool):\n                raise RuntimeError("S-UI 入站启用状态不兼容。")\n        if len(tags) != len(set(tags)):\n            raise RuntimeError("S-UI 入站/出站 tag 重复；未尝试修复原有对象。")\n        result[name] = rows\n    return result\n\n\ndef core_status(api):\n    obj = api.request("status?r=sys,sbd")\n    if not isinstance(obj, dict) or not isinstance(obj.get("sbd"), dict):\n        raise RuntimeError("S-UI 未提供可核验的核心状态。")\n    sbd = obj["sbd"]\n    uptime = sbd.get("stats", {}).get("Uptime") if isinstance(sbd.get("stats"), dict) else None\n    if (not isinstance(sbd.get("running"), bool) or isinstance(uptime, bool) or\n            not isinstance(uptime, int) or uptime < 0):\n        raise RuntimeError("S-UI running/Uptime 响应不兼容。")\n    maintenance = sbd.get("maintenance", False)\n    if not isinstance(maintenance, bool):\n        raise RuntimeError("S-UI 维护状态不兼容。")\n    sysinfo = obj.get("sys")\n    if not isinstance(sysinfo, dict):\n        raise RuntimeError("S-UI 未返回内置核心版本，禁止凭面板版本猜测。")\n    version = sysinfo.get("coreVersion")\n    parse_version(version)\n    return {"running": sbd["running"], "uptime": uptime,\n            "maintenance": maintenance, "core_version": str(version).lstrip("v")}\n\n\ndef _section(config, name):\n    result = config.get(name, {})\n    if not isinstance(result, dict):\n        raise RuntimeError("已有 " + name + " 不是 JSON 对象，拒绝覆盖。")\n    return copy.deepcopy(result)\n\n\ndef _array(section, name):\n    values = section.get(name, [])\n    if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):\n        raise RuntimeError("已有 " + name + " 不是对象列表，拒绝覆盖。")\n    return copy.deepcopy(values)\n\n\ndef _tags(item):\n    value = item.get("tag")\n    if isinstance(value, str):\n        return [value]\n    if isinstance(value, list) and all(isinstance(tag, str) for tag in value):\n        return value\n    return []\n\n\ndef _remove_owned_items(items, expected, *, label):\n    """只剥离回执记录且完全相同的项；不按 tag 猜测所有权后删除。"""\n    result = copy.deepcopy(items)\n    for item in expected:\n        indices = [index for index, value in enumerate(result) if value == item]\n        if len(indices) != 1:\n            raise RuntimeError("此前托管的 " + label + " 已被修改或重复；保留现状并停止。")\n        result.pop(indices[0])\n    return result\n\n\ndef _contains_reference(value, tag):\n    if isinstance(value, dict):\n        return any(_contains_reference(item, tag) for item in value.values())\n    if isinstance(value, list):\n        return any(_contains_reference(item, tag) for item in value)\n    return value == tag\n\n\ndef _inbound_scope(rule):\n    value = rule.get("inbound")\n    values = [value] if isinstance(value, str) else value\n    if not isinstance(values, list) or not values:\n        return None\n    try:\n        return tuple(sorted(set(valid_tag(item) for item in values)))\n    except ValueError:\n        return None\n\n\ndef _one_rule_set(rule, tag):\n    value = rule.get("rule_set")\n    return value == tag or value == [tag]\n\n\ndef _guard_role(rule, role, *, scope=None, probe_markers=()):\n    """检查已明确定位的五条规则，不扫描符合薄形状的后续替代候选。\n\n    普通 route.rules 没有所有权 tag。保留中国 rule-set tag、共同入站\n    范围和检测标记限制允许的参数编辑；这些形状本身不能证明所有权。\n    调用者只允许唯一完整旧块，或原开头连续五条且身份约束固定的块。\n    不能过滤掉修改后的真正自有规则，再删除后面碰巧合格的外来规则。\n    """\n    current_scope = _inbound_scope(rule)\n    if current_scope is None or (scope is not None and current_scope != scope):\n        return False\n    keys = set(rule)\n    if role == "probe":\n        if keys != {"inbound", "domain", "port", "action", "outbound"} or rule.get("action") != "route":\n            return False\n        names = rule["domain"]\n        names = [names] if isinstance(names, str) else names\n        ports = rule["port"]\n        ports = [ports] if isinstance(ports, int) and not isinstance(ports, bool) else ports\n        if (not isinstance(names, list) or not names or not isinstance(ports, list) or not ports or\n                any(isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535 for value in ports)):\n            return False\n        try:\n            names = [valid_probe_domain(name) for name in names]\n            valid_tag(rule["outbound"])\n        except ValueError:\n            return False\n        return bool(set(names).intersection(probe_markers) and set(ports).intersection((80, 443)))\n    if role == "sniff":\n        return (rule.get("action") == "sniff" and {"inbound", "action"} <= keys and\n                keys <= {"inbound", "action", "sniffer", "timeout"})\n    if role == "resolve":\n        return (rule.get("action") == "resolve" and {"inbound", "action"} <= keys and\n                keys <= {"inbound", "action", "server", "strategy", "disable_cache",\n                         "disable_optimistic_cache", "rewrite_ttl", "client_subnet", "timeout"})\n    tag = DOMAIN_TAG if role == "cn-domain" else IP_TAG if role == "cn-ip" else None\n    return bool(tag and rule.get("action") == "reject" and _one_rule_set(rule, tag) and\n                {"inbound", "rule_set", "action"} <= keys and\n                keys <= {"inbound", "rule_set", "action", "method", "no_drop"})\n\n\ndef live_managed_block(config, previous):\n    """只从明确的边界恢复自有区域，保留所有其他规则及其相对顺序。\n\n    完整旧五规则的唯一连续块允许位于任意位置，前后可以有外来规则。\n    没有完全相等的旧块时，只接受原开头连续五条的参数编辑，并固定\n    历史入站范围、角色顺序、检测标记及保留 tag 的独占引用。普通规则\n    没有所有权标识，不能扫描后面的薄候选来替换一个已被编辑的旧项。\n    外来穿插、同时移位/编辑、额外 matcher 或身份约束变化均保留并停止。\n    """\n    if (not isinstance(previous, dict) or previous.get("owner") != OWNER or\n            previous.get("schema") != SCHEMA or not isinstance(previous.get("managed"), dict)):\n        raise RuntimeError("路由回执格式或所有权异常。")\n    managed = previous["managed"]\n    if any(not isinstance(managed.get(key), list) for key in ("rules", "rule_sets", "dns_servers")):\n        raise RuntimeError("路由回执缺少完整托管块。")\n    expected = managed["rules"]\n    roles = ("probe", "sniff", "cn-domain", "resolve", "cn-ip")\n    if len(expected) != 5 or not all(isinstance(rule, dict) for rule in expected):\n        raise RuntimeError("回执不是本脚本的五条 guard 规则，不能据此恢复所有权。")\n    old_markers = expected[0].get("domain", [])\n    old_markers = [old_markers] if isinstance(old_markers, str) else old_markers\n    if not isinstance(old_markers, list):\n        raise RuntimeError("回执的检测域名形状异常，不能恢复规则所有权。")\n    try:\n        markers = set(PROBE_DOMAINS).union(valid_probe_domain(value) for value in old_markers)\n    except ValueError as error:\n        raise RuntimeError("回执的检测域名无效，不能恢复规则所有权。") from error\n    expected_scope = _inbound_scope(expected[0])\n    if (expected_scope is None or not all(isinstance(rule, dict) and\n            _guard_role(rule, role, scope=expected_scope, probe_markers=markers)\n            for rule, role in zip(expected, roles))):\n        raise RuntimeError("回执不是本脚本的五条 guard 规则，不能据此恢复所有权。")\n    # 旧回执必须记载我们原本创建的两个固定tag；首次运行遇到同名规则\n    # 仍拒绝接管，不能通过碰巧相同的配置建立所有权。\n    leased = managed["rule_sets"]\n    if (len(leased) != 2 or not all(isinstance(item, dict) and isinstance(item.get("tag"), str) for item in leased) or\n            {item["tag"] for item in leased} != set(RULE_URLS) or\n            not all(isinstance(item, dict) and item.get("type") == "remote" and\n                    item.get("url") == RULE_URLS.get(item.get("tag")) for item in leased)):\n        raise RuntimeError("回执缺少本脚本原有的两个中国 rule-set tag，不能接管当前规则集。")\n    if managed["dns_servers"] not in ([], [{"type": "local", "tag": DNS_TAG}]):\n        raise RuntimeError("回执的 DNS 所有权记录不是本脚本创建的 local server，不能据此删除当前解析器。")\n    route, dns = _section(config, "route"), _section(config, "dns")\n    rules, sets, servers = _array(route, "rules"), _array(route, "rule_set"), _array(dns, "servers")\n    set_indices = []\n    for tag in RULE_URLS:\n        indices = [index for index, item in enumerate(sets) if tag in _tags(item)]\n        if len(indices) != 1:\n            raise RuntimeError(f"保留的 rule-set tag {tag} 当前找到 {len(indices)} 项（可能已改名或重复），不能唯一确认自有区域。")\n        if _tags(sets[indices[0]]) != [tag]:\n            raise RuntimeError("保留的 rule-set tag " + tag + " 合并了其他 tag，不能删除其外来别名。")\n        set_indices.extend(indices)\n    # 扫描完整的五条旧规则只产生线性数量的起点，不扫描每个动作后配对\n    # 猜测身份。只有整个内容未变的连续块才有可迁移的历史依据。\n    starts = [index for index in range(max(0, len(rules) - len(expected) + 1))\n              if rules[index:index + len(expected)] == expected]\n    if len(starts) > 1:\n        raise RuntimeError(f"完整旧 guard 连续块当前找到 {len(starts)} 处，存在归属歧义，未选择或删除任何副本。")\n    if starts:\n        indices = tuple(range(starts[0], starts[0] + len(expected)))\n    else:\n        if len(rules) < len(expected):\n            raise RuntimeError("找不到完整旧 guard 连续块，当前规则不足五条，无法证明自有区域，未删除任何规则。")\n        # 参数编辑只检查原开头固定的五条。若原项增加 matcher、移位或\n        # 换了身份范围，不能再从后面的同 action 规则中挑一个替代项。\n        for index, role in enumerate(roles):\n            if not _guard_role(rules[index], role, scope=expected_scope, probe_markers=markers):\n                raise RuntimeError(\n                    f"找不到完整旧 guard 连续块，原开头第 {index + 1} 条 {role} 身份约束不符"\n                    "（额外/未知匹配字段、入站范围不一致、角色/检测标记变化或外来规则穿插）；"\n                    "存在归属歧义，未扫描后续替代候选，未删除任何规则。")\n        for position, tag in ((2, DOMAIN_TAG), (4, IP_TAG)):\n            references = [index for index, rule in enumerate(rules) if _contains_reference(rule, tag)]\n            if references != [position]:\n                raise RuntimeError(\n                    f"参数编辑模式下保留的 {tag} 当前有 {len(references)} 处 guard 引用，"\n                    "存在归属歧义；不能接管原开头的外来块或借用 tag 的其他规则。")\n        indices = tuple(range(len(expected)))\n    # DNS项仍仅凭完整相等证明所有权；不把管理员改造的解析器强制改回local。\n    _remove_owned_items(servers, managed["dns_servers"], label="DNS server")\n    return {"rules": [copy.deepcopy(rules[index]) for index in indices],\n            "rule_indices": indices, "rule_sets": [copy.deepcopy(sets[index]) for index in set_indices],\n            "rule_set_indices": set_indices, "dns_servers": copy.deepcopy(managed["dns_servers"])}\n\n\ndef build_removal_plan(config, previous, core_version):\n    """从本轮实时配置撤销自有五规则，不回放历史完整配置。\n\n    规则集与 DNS 只有在去掉自身定义后不再被整个 base 引用时才移除。\n    保留依赖会随 removed 回执继续记载，供下一次安装证明归属；物理\n    initial_path 种子和私有备份始终保留，其他 tag 可能复用同一文件。\n    """\n    parse_version(core_version)\n    result = copy.deepcopy(config)\n    current = live_managed_block(result, previous)\n    route = _section(result, "route")\n    indices = set(current["rule_indices"])\n    route["rules"] = [rule for index, rule in enumerate(_array(route, "rules")) if index not in indices]\n    result["route"] = route\n    retained = {"rules": [], "rule_sets": [], "dns_servers": []}\n    for section, array, label, values in (\n            ("route", "rule_set", "rule-set", current["rule_sets"]),\n            ("dns", "servers", "DNS server", current["dns_servers"])):\n        for item in values:\n            candidate = copy.deepcopy(result)\n            target = _section(candidate, section)\n            target[array] = _remove_owned_items(_array(target, array), [item], label=label)\n            candidate[section] = target\n            tags = _tags(item)\n            if any(_contains_reference(candidate, tag) for tag in tags):\n                retained["rule_sets" if section == "route" else "dns_servers"].append(copy.deepcopy(item))\n            else:\n                result = candidate\n    parameters = copy.deepcopy(previous.get("parameters", {}))\n    parameters["core_version"] = str(core_version).lstrip("v")\n    canonical(result)\n    return {"config": result, "managed": retained, "parameters": parameters,\n            "former_managed": {key: copy.deepcopy(current[key]) for key in\n                               ("rules", "rule_sets", "dns_servers")},\n            "operation": "remove", "final_status": "removed"}\n\n\ndef reactivated_receipt(config, previous):\n    """取消后若管理员恢复了旧完整块，按实时证据恢复归属视图。\n\n    返回的是内存视图，原私有回执仍用于提交前 CAS；不能直接改旧回执。\n    部分恢复或同时改形状无法证明完整所有权时停止，避免忽略实际块，\n    然后重复添加，或把“回执 removed”误报为真实规则已取消。\n    """\n    if not previous or previous.get("status") != "removed":\n        return previous\n    former = previous.get("former_managed")\n    feature = previous.get("feature", "cn-route")\n    count = 5 if feature == "cn-route" else 4 if feature == "youtube" else 0\n    if (not isinstance(former, dict) or not isinstance(former.get("rules"), list) or\n            len(former["rules"]) != count or not count or\n            not all(isinstance(rule, dict) for rule in former["rules"])):\n        raise RuntimeError("已取消回执缺少完整的历史归属块，不能同步实际状态。")\n    rules = _array(_section(config, "route"), "rules")\n    expected = former["rules"]\n    starts = [index for index in range(max(0, len(rules) - count + 1)) if rules[index:index + count] == expected]\n    if len(starts) > 1:\n        raise RuntimeError("取消后发现多个恢复的旧完整块，归属歧义，未修改规则。")\n    if starts:\n        active = copy.deepcopy(previous)\n        active.update(status="active", managed=copy.deepcopy(former))\n        return active\n    markers = [expected[2], expected[4]] if feature == "cn-route" else expected[1:]\n    identity_keys = ("inbound", "domain", "domain_suffix", "rule_set", "action")\n    identity = lambda value: {key: value[key] for key in identity_keys if key in value}\n    if any(identity(rule) == identity(marker) for rule in rules for marker in markers):\n        raise RuntimeError("取消后发现部分恢复或编辑的历史规则，无法证明完整归属；未重复安装或误报已取消。")\n    return previous\n\n\ndef removed_dependencies(config, previous):\n    """只复用已取消回执保留的完整依赖；不按固定 tag 接管陌生对象。"""\n    managed = previous.get("managed")\n    if not isinstance(managed, dict) or managed.get("rules") != []:\n        raise RuntimeError("已取消回执缺少明确的空规则块，未接管依赖。")\n    sets, servers = managed.get("rule_sets"), managed.get("dns_servers")\n    if (not isinstance(sets, list) or not isinstance(servers, list) or\n            any(not isinstance(item, dict) or item.get("tag") not in RULE_URLS or\n                item.get("type") != "remote" or item.get("url") != RULE_URLS[item["tag"]]\n                for item in sets) or len({item["tag"] for item in sets}) != len(sets) or\n            servers not in ([], [{"type": "local", "tag": DNS_TAG}])):\n        raise RuntimeError("已取消回执的保留规则集或 DNS 归属不兼容，未接管。")\n    route, dns = _section(config, "route"), _section(config, "dns")\n    _remove_owned_items(_array(route, "rule_set"), sets, label="保留 rule-set")\n    _remove_owned_items(_array(dns, "servers"), servers, label="保留 DNS server")\n    return copy.deepcopy(managed)\n\n\ndef build_plan(config, inbound_tags, probe_outbound, core_version, *, previous=None,\n               probe_domains=PROBE_DOMAINS, initial_paths=None):\n    """纯函数：保留完整 base JSON、原规则及顺序，只在前面加入托管块。\n\n    route.rules 没有 tag/comment 字段，因此不能添加假的识别字段。\n    回执记录历史所有权；完整旧五规则可唯一定位迁移，原开头的连续\n    五条允许固定身份约束内的参数编辑；不能证明的穿插或同时移位/编辑\n    保留并停止，不扫描外来薄候选作为旧项的替代品。\n    """\n    parse_version(core_version)\n    if not isinstance(config, dict):\n        raise ValueError("base config 必须是 JSON 对象。")\n    if not isinstance(inbound_tags, (list, tuple)):\n        raise ValueError("所选入站必须是 tag 列表。")\n    tags = list(dict.fromkeys(valid_tag(tag) for tag in inbound_tags))\n    if not tags:\n        raise ValueError("必须明确选择至少一个代理入站；不会默认接管所有入站。")\n    outbound = valid_tag(probe_outbound)\n    domains = list(dict.fromkeys(valid_probe_domain(host) for host in probe_domains))\n    if not domains or not all(isinstance(host, str) and host for host in domains):\n        raise ValueError("连通性检测例外域名不能为空。")\n    initial_paths = dict(initial_paths or {})\n    if set(initial_paths) != set(RULE_URLS) or not all(str(value).startswith("/") for value in initial_paths.values()):\n        raise ValueError("必须提供两份已校验规则集的本机绝对 initial_path。")\n    result = copy.deepcopy(config)\n    previous = reactivated_receipt(result, previous)\n    route, dns = _section(result, "route"), _section(result, "dns")\n    old_rules, rule_sets, dns_servers = (_array(route, "rules"), _array(route, "rule_set"),\n                                         _array(dns, "servers"))\n    retained_dns = []\n    if previous is not None and previous.get("status") == "removed":\n        managed = removed_dependencies(result, previous)\n        rule_sets = _remove_owned_items(rule_sets, managed["rule_sets"], label="保留 rule-set")\n        dns_servers = _remove_owned_items(dns_servers, managed["dns_servers"], label="保留 DNS server")\n        # 保留的 local DNS 可能被外来规则引用，重新安装时用完全相同的\n        # 定义再次加入候选；最终配置始终有该 tag，不能留下悬空依赖。\n        retained_dns = managed["dns_servers"]\n    elif previous is not None:\n        managed = live_managed_block(result, previous)\n        indices = set(managed["rule_indices"])\n        old_rules = [rule for index, rule in enumerate(old_rules) if index not in indices]\n        set_indices = set(managed["rule_set_indices"])\n        rule_sets = [item for index, item in enumerate(rule_sets) if index not in set_indices]\n        dns_servers = _remove_owned_items(dns_servers, managed["dns_servers"], label="DNS server")\n        residual = copy.deepcopy(result)\n        residual["route"] = dict(route, rules=old_rules, rule_set=rule_sets)\n        residual["dns"] = dict(dns, servers=dns_servers)\n        # 解析器也可能被 route.default_domain_resolver、HTTP client 或\n        # 其他原配置引用；检查整个剥离后的 base，不能仅看 dns.final。\n        if managed["dns_servers"] and _contains_reference(residual, DNS_TAG):\n            raise RuntimeError("管理员的新规则引用了托管 DNS tag；请先核对依赖，脚本未删除该解析器。")\n    reserved = {DOMAIN_TAG, IP_TAG}\n    if any(reserved.intersection(_tags(item)) for item in rule_sets):\n        raise RuntimeError("已有同名中国规则集不属于本脚本，拒绝接管。")\n    if any(DNS_TAG in _tags(item) for item in dns_servers):\n        raise RuntimeError("已有同名 DNS server 不属于本脚本，拒绝接管。")\n    # 域名例外在 sniff 前只匹配请求本来携带的目标域名。不会在 sniff 后\n    # 再次放行伪造 Google/Cloudflare SNI 的中国 IP 请求；这仍不是身份 ACL。\n    rules = [{"inbound": tags, "domain": domains, "port": [80, 443],\n              "action": "route", "outbound": outbound},\n             {"inbound": tags, "action": "sniff", "sniffer": ["http", "tls", "quic"]},\n             {"inbound": tags, "rule_set": [DOMAIN_TAG], "action": "reject"}]\n    resolve = {"inbound": tags, "action": "resolve"}\n    owned_dns = retained_dns\n    if retained_dns and not dns_servers:\n        resolve["server"] = DNS_TAG\n    elif not dns_servers:\n        # 有自定义 DNS 策略而没有任何 server 时不强行绕开它。默认空 DNS\n        # 才补 local server，为域名请求的后续中国 IP 规则提供解析结果。\n        if dns.get("rules") or dns.get("final"):\n            raise RuntimeError("已有 DNS 路由策略但没有 server；请先在 S-UI 配置解析器。")\n        owned_dns = [{"type": "local", "tag": DNS_TAG}]\n        resolve["server"] = DNS_TAG\n    # resolve.server 留空时由原有 DNS router/final 选解析器，保留用户策略。\n    rules.extend((resolve, {"inbound": tags, "rule_set": [IP_TAG], "action": "reject"}))\n    owned_sets = [{"type": "remote", "tag": tag, "format": "binary", "url": url,\n                   "initial_path": str(initial_paths[tag]), "http_client": {"detour": outbound},\n                   "update_interval": "1d"} for tag, url in RULE_URLS.items()]\n    route["rules"] = rules + old_rules\n    route["rule_set"] = rule_sets + owned_sets\n    # 无需改变 dns.final、strategy、rules、缓存、outbounds 或系统 DNS。\n    dns["servers"] = dns_servers + owned_dns\n    result["route"], result["dns"] = route, dns\n    canonical(result)\n    return {"config": result, "managed": {"rules": rules, "rule_sets": owned_sets,\n            "dns_servers": owned_dns}, "parameters": {"inbound_tags": tags,\n            "probe_outbound": outbound, "probe_domains": domains,\n            "core_version": str(core_version).lstrip("v")}}\n\n\ndef syntax_fragment(plan):\n    """只检查新增片段：dummy direct/DNS 提供引用，不冒充 DB完整配置。\n\n    使用与线上相同的 remote HTTP client/initial_path 语法。check 不执行\n    box.Start，不能验证规则集内容；调用者另用 rule-set decompile 检查。\n    原有用户路由、DNS、入站/TLS 的运行兼容性由真正的 S-UI 核心决定。\n    """\n    managed = plan["managed"]\n    servers = copy.deepcopy(managed["dns_servers"])\n    if not servers:\n        servers = [{"type": "local", "tag": "reality-site-check-dns"}]\n    return {"log": {"level": "error"}, "dns": {"servers": servers},\n            "outbounds": [{"type": "direct", "tag": plan["parameters"]["probe_outbound"]}],\n            "route": {"rules": copy.deepcopy(managed["rules"]),\n                      "rule_set": copy.deepcopy(managed["rule_sets"])}}\n\n\ndef _safe_parents(path):\n    for parent in Path(path).parents:\n        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):\n            raise RuntimeError("路由文件路径经过符号链接或非目录，拒绝操作：" + str(parent))\n\n\ndef _private_file(path):\n    path = Path(path)\n    _safe_parents(path)\n    if path.is_symlink() or not path.is_file():\n        raise RuntimeError("路由私有文件不是普通文件：" + str(path))\n    metadata = path.stat()\n    if (metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):\n        raise RuntimeError("路由私有文件需 root 所有、0600 或更严格且只有一个硬链接。")\n\n\ndef _sync_directory(path):\n    # Linux 的目录 fsync 保证 intent/receipt 的 rename 本身持久化，防止\n    # 崩溃后丢掉“可能已经发出的 POST”记录而自动重发。Windows仅用于mock测试。\n    if os.name == "posix":\n        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)\n        try:\n            os.fsync(fd)\n        finally:\n            os.close(fd)\n\n\ndef private_json(path, value):\n    path = Path(path)\n    _safe_parents(path)\n    path.parent.mkdir(parents=True, exist_ok=True)\n    if path.exists() or path.is_symlink():\n        _private_file(path)\n    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8") + b"\\n"\n    fd, temporary = tempfile.mkstemp(prefix=".route-", dir=path.parent)\n    temporary = Path(temporary)\n    try:\n        os.fchmod(fd, 0o600) if hasattr(os, "fchmod") else temporary.chmod(0o600)\n        with os.fdopen(fd, "wb") as output:\n            output.write(data)\n            output.flush()\n            os.fsync(output.fileno())\n        os.replace(temporary, path)\n        _sync_directory(path.parent)\n    finally:\n        temporary.unlink(missing_ok=True)\n\n\ndef private_read(path):\n    _private_file(path)\n    with Path(path).open("rb") as source:\n        data = source.read(8 * 1024 * 1024 + 1)\n    if len(data) > 8 * 1024 * 1024:\n        raise RuntimeError("路由私有 JSON 文件过大。")\n    return json.loads(data)\n\n\nclass HTTPSOnly(urllib.request.HTTPRedirectHandler):\n    def redirect_request(self, request, fp, code, msg, headers, newurl):\n        if not newurl.startswith("https://"):\n            raise RuntimeError("规则集/checker 下载被重定向到非 HTTPS 地址。")\n        return super().redirect_request(request, fp, code, msg, headers, newurl)\n\n\ndef download(url, limit, *, timeout=30):\n    if not url.startswith("https://"):\n        raise ValueError("下载仅允许 HTTPS。")\n    # 不读取 HTTP_PROXY/HTTPS_PROXY；核心配置不能依赖操作者当前代理。\n    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), HTTPSOnly())\n    request = urllib.request.Request(url, headers={"User-Agent": "reality-site-setup-route-guard/1"})\n    with opener.open(request, timeout=timeout) as response:\n        if response.status != 200:\n            raise RuntimeError("规则集/checker 下载状态码异常。")\n        data = response.read(limit + 1)\n    if len(data) > limit:\n        raise RuntimeError("规则集/checker 下载超过允许的长度。")\n    return data\n\n\ndef install_seed(folder, tag, data):\n    """规则种子按内容 SHA256命名，已有文件只核对，不覆盖其他内容。"""\n    if len(data) < 8 or data[:3] != b"SRS" or data[3] > 4:\n        raise RuntimeError("下载内容不是兼容的 sing-box SRS 规则集。")\n    folder = Path(folder)\n    _safe_parents(folder / "placeholder")\n    missing = []\n    cursor = folder\n    while not cursor.exists():\n        missing.append(cursor)\n        cursor = cursor.parent\n    for directory in reversed(missing):\n        directory.mkdir(mode=0o755)\n        # mkdir 的 mode 受 umask 限制；只明确设置本次新建的目录，已有\n        # 受限目录不被静默放宽。后续 runuser 检查真实服务读权限。\n        directory.chmod(0o755)\n    if folder.stat().st_uid != 0 or stat.S_IMODE(folder.stat().st_mode) & 0o022:\n        raise RuntimeError("规则种子目录必须由 root 管理，且不能允许其他用户写入。")\n    digest = hashlib.sha256(data).hexdigest()\n    path = folder / (tag + "-" + digest + ".srs")\n    if path.exists() or path.is_symlink():\n        metadata = path.lstat()\n        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_nlink != 1 or\n                stat.S_IMODE(metadata.st_mode) & 0o022 or path.read_bytes() != data):\n            raise RuntimeError("已有同名种子文件的类型、权限或内容异常；未覆盖。")\n    else:\n        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)\n        fd = os.open(path, flags, 0o644)\n        os.fchmod(fd, 0o644) if hasattr(os, "fchmod") else path.chmod(0o644)\n        with os.fdopen(fd, "wb") as output:\n            output.write(data)\n            output.flush()\n            os.fsync(output.fileno())\n        _sync_directory(folder)\n    return path, digest\n\n\nclass RouteGuard:\n    """manager 调用的安装入口；所有修改在共享 S-UI 月度 flock 内完成。"""\n    feature = "cn-route"\n    def __init__(self, deployment, host, *, binder=None, checker=None, sleeper=None, clock=None,\n                 monotonic=None, downloader=None, monthly=None, boot_id=None):\n        self.deployment, self.host = deployment, host\n        self.paths, self.run = deployment.paths, deployment.run\n        self.binder = binder or host.SuiBinder(deployment)\n        self.monthly = monthly or host.SuiMonthlyManager(deployment, binder=self.binder)\n        self.checker = checker\n        self.sleep = sleeper or time.sleep\n        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))\n        self.monotonic = monotonic or time.monotonic\n        self.boot_id = boot_id or self.kernel_boot_id\n        self.download = downloader or download\n        self.receipt_path = self.paths.at("/var/lib/reality-site/s-ui-route-guard.json")\n        self._draft_contexts = []\n        # /var/lib/reality-site 可能已被旧安装设为 0700；规则本身不是秘密，\n        # 放在 share 下供非 root S-UI 服务读，同时只允许 root 写入。\n        self.seed_folder = self.paths.at("/usr/local/share/reality-site/rule-sets")\n\n    def kernel_boot_id(self):\n        path = self.paths.at("/proc/sys/kernel/random/boot_id")\n        try:\n            value = path.read_text("ascii").strip()\n        except OSError as error:\n            raise RuntimeError("无法读取 Linux boot_id，不能可靠确认跨进程核心重建。") from error\n        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value):\n            raise RuntimeError("Linux boot_id 格式不兼容，未猜测重建状态。")\n        return value\n\n    def say(self, message):\n        self.host.say(message)\n\n    def existing(self):\n        if not self.receipt_path.exists() and not self.receipt_path.is_symlink():\n            return None\n        receipt = private_read(self.receipt_path)\n        if (not isinstance(receipt, dict) or receipt.get("owner") != OWNER or\n                receipt.get("schema") != SCHEMA or receipt.get("status") not in\n                ("active", "removed", "pending", "rollback-unconfirmed") or\n                receipt.get("feature", "cn-route") != self.feature):\n            raise RuntimeError("现有路由回执格式、状态或所有权异常，未接管。")\n        return receipt\n\n    def other_pending(self, service):\n        """合作功能共享一份 base，未知提交不能被另一个菜单的保存掩盖。"""\n        self.host.check_pending_sui_restores(self.paths, service)\n        for name in ("s-ui-route-guard.json", "s-ui-youtube.json", "s-ui-dns-unlock.json"):\n            path = self.paths.at("/var/lib/reality-site/" + name)\n            if path == self.receipt_path or (not path.exists() and not path.is_symlink()):\n                continue\n            receipt = private_read(path)\n            if (not isinstance(receipt, dict) or receipt.get("owner") != OWNER or\n                    receipt.get("schema") != SCHEMA or receipt.get("status") not in\n                    ("active", "removed", "pending", "rollback-unconfirmed")):\n                raise RuntimeError("另一路由功能回执异常，未覆盖未知操作：" + str(path))\n            if (receipt.get("service") == service.unit and receipt.get("db_folder") == str(service.db_folder) and\n                    receipt["status"] in ("pending", "rollback-unconfirmed")):\n                raise RuntimeError("另一路由功能仍有未决保存/恢复，请先核验原操作；未提交新配置：" + str(path))\n\n    def connect(self, args):\n        """实时发现服务、入口与令牌；回执只用于同实例归属和审计。"""\n        previous = self.existing()\n        service = self.binder.discover_service(getattr(args, "sui_service", None))\n        if previous and (previous.get("service") != service.unit or\n                         previous.get("db_folder") != str(service.db_folder)):\n            raise RuntimeError("现有回执属于另一个 S-UI 服务/数据库，未接管。")\n        endpoint = self.endpoint(args, service, previous)\n        token = self.binder.access_token(args, service)\n        api = self.binder.api_factory(endpoint, token,\n            ca_file=getattr(args, "sui_ca_file", None), insecure=getattr(args, "sui_api_insecure", False))\n        return previous, service, endpoint, api\n\n    @contextmanager\n    def shared_lock(self):\n        allowed = False\n        try:\n            with self.monthly.lock():\n                if self.paths.sui_monthly_config.exists() or self.paths.sui_monthly_config.is_symlink():\n                    config = self.monthly.existing()\n                    self.monthly.existing_state(config)\n                    allowed = self.monthly.timer_enabled()\n                yield\n        finally:\n            # 仅对原本启用的月度计划补查；不 enable/重启任意用户任务。\n            # 路由菜单不显示账单提示，但仍保留释放锁后的正常补查。\n            self.monthly.post_lock_check(allowed, announce=False)\n\n    def endpoint(self, args, service, previous):\n        # 当前 DB 的端口/路径/监听优先；旧路由回执仅在二进制身份也匹配时\n        # 补充 Host 等缺项。旧版无 binary 的回执仍能审计原规则，不猜其入口。\n        fallback = None\n        if previous and self.host.SuiBinder._record_matches(previous, service):\n            fallback = self.host.SuiBinder._saved_endpoint(previous.get("endpoint"))\n        return self.binder.panel_endpoint(args, service, fallback=fallback)\n\n    def selection(self, args, inventory, previous):\n        selectable = [row for row in inventory["inbounds"]\n                      if row["type"] in PROXY_TYPES and row.get("enable", True)]\n        if not selectable:\n            raise RuntimeError("没有可选的已启用代理入站。")\n        self.say("需要保护的已启用代理入站（仅所选入站受中国目的地规则约束）：")\n        for index, row in enumerate(selectable, 1):\n            self.say(f"  {index}: {clean_label(row[\'tag\'])} / {clean_label(row[\'type\'])}")\n        given = getattr(args, "sui_inbound_tags", None)\n        old_parameters = previous.get("parameters", {}) if previous else {}\n        if given is not None:\n            tags = [valid_tag(tag.strip()) for tag in str(given).split(",") if tag.strip()]\n        else:\n            # 回车始终全选本轮显示的已启用代理入站，包括已有回执时；手工\n            # 输入序号仍可选子集。停用或非代理入站不属于 selectable。\n            default = ",".join(str(index) for index in range(1, len(selectable) + 1))\n            selected = self.host.ask("选择入站序号（回车全选，多个用逗号分隔）", default)\n            if not str(selected).strip():\n                selected = default\n            if not re.fullmatch(r"\\d+(?:\\s*,\\s*\\d+)*", selected):\n                raise ValueError("请明确输入有效的入站序号。")\n            indices = list(dict.fromkeys(int(value.strip()) for value in selected.split(",")))\n            if any(index < 1 or index > len(selectable) for index in indices):\n                raise ValueError("所选入站序号超出列表。")\n            tags = [selectable[index - 1]["tag"] for index in indices]\n        allowed = {row["tag"] for row in selectable}\n        if not tags or not set(tags) <= allowed:\n            raise ValueError("所选 tag 不是已启用的代理入站；没有修改任何对象。")\n        # 无 detour 的 Direct 才从本台 VPS 直连；仅凭名称/类型选中一个\n        # 仍经其他出站的对象，会让检测例外与规则下载走意外的中转路径。\n        # 只展示本轮 API 实际返回且仍启用的对象，不创建虚构的 direct tag。\n        direct = [row["tag"] for row in inventory["outbounds"] if row["type"] == "direct"\n                  and not row.get("detour") and row.get("enable", True)]\n        if not direct:\n            raise RuntimeError("请先在 S-UI 出站管理创建已启用、无 detour 的 direct 出站；不会只在 base JSON 添加被数据库覆盖的假出站。")\n        self.say("连通性检测与规则下载使用本台 VPS 的 Direct 直连（无 detour）；可选出站：")\n        for index, tag in enumerate(direct, 1):\n            self.say(f"  {index}: {clean_label(tag)} / direct")\n        preferred = old_parameters.get("probe_outbound")\n        default_out = preferred if preferred in direct else (direct[0] if len(direct) == 1 else "")\n        supplied = getattr(args, "sui_probe_outbound", None)\n        if supplied is not None:\n            # 显式 CLI 参数保持 tag 语义，避免数字 tag 被当作显示序号。\n            outbound = str(supplied).strip()\n        else:\n            # 显示默认序号而不是默认 tag：即使某个 tag 恰好是数字，\n            # 真实回车也只能采用本轮已核验的默认对象，不会选错另一行。\n            default_index = str(direct.index(default_out) + 1) if default_out else ""\n            selected = self.host.ask("选择 Direct 出站序号或 tag（回车采用有效默认）", default_index)\n            selected = str(selected).strip() or default_index\n            if re.fullmatch(r"\\d+", selected):\n                index = int(selected)\n                outbound = direct[index - 1] if 1 <= index <= len(direct) else ""\n            else:\n                outbound = selected\n        if outbound not in direct:\n            raise ValueError("检测例外/规则下载必须明确选择一个现有 direct 出站；请输入本轮序号或 tag。")\n        extra = getattr(args, "sui_probe_domains", None)\n        if extra is None:\n            old_extra = [name for name in old_parameters.get("probe_domains", []) if name not in PROBE_DOMAINS]\n            extra = self.host.ask("额外放行的精确检测域名（逗号分隔；回车仅保留默认）", ",".join(old_extra))\n        domains = list(PROBE_DOMAINS)\n        if str(extra).strip():\n            domains.extend(self.host.domain(name.strip()) for name in str(extra).split(",") if name.strip())\n        return list(dict.fromkeys(tags)), outbound, list(dict.fromkeys(domains))\n\n    def folder(self):\n        """候选预检使用临时草稿；取消/失败由入口finally清理，不占五份备份额度。"""\n        parent = self.paths.at("/run/reality-site-drafts")\n        _safe_parents(parent)\n        parent.mkdir(parents=True, mode=0o700, exist_ok=True)\n        context = tempfile.TemporaryDirectory(prefix="route-", dir=parent)\n        self._draft_contexts.append(context)\n        path = Path(context.name)\n        path.chmod(0o700)\n        return path\n\n    def cleanup_drafts(self):\n        while self._draft_contexts:\n            self._draft_contexts.pop().cleanup()\n\n    def native_folder(self):\n        name = self.clock().strftime("%Y%m%dT%H%M%S%fZ") + "-s-ui-route-guard"\n        _safe_parents(self.paths.backups / "placeholder")\n        self.paths.backups.mkdir(parents=True, mode=0o700, exist_ok=True)\n        # 随机后缀避免同一秒重复操作或时钟回拨时撞上前一份私有备份。\n        path = Path(tempfile.mkdtemp(prefix=name + "-", dir=self.paths.backups))\n        path.chmod(0o700)\n        if path.stat().st_uid != 0:\n            raise RuntimeError("路由备份目录必须由 root 管理。")\n        self.host.backup_module().claim_current_artifact(path)\n        return path\n\n    def promote_folder(self, draft):\n        """确认和CAS后才认领新的空原生目录，再搬入本轮审核材料。"""\n        folder = self.native_folder()\n        for item in Path(draft).rglob("*"):\n            if item.is_symlink():\n                raise RuntimeError("本轮临时审核材料含符号链接，未提交。")\n        shutil.copytree(draft, folder, dirs_exist_ok=True)\n        return folder\n\n    def checker_version(self, binary, expected):\n        result = self.run([binary, "version"], check=False, quiet=True, timeout=10)\n        match = re.search(r"sing-box version\\s+(\\S+)", result.stdout or "")\n        return bool(result.returncode == 0 and match and match[1].lstrip("v") == expected)\n\n    @contextmanager\n    def matching_checker(self, args, version):\n        """优先同版本已安装 checker，否则临时下载校验后的官方资产。\n\n        临时二进制不会替换系统内核或 S-UI 的嵌入核心；下载失败就停止，\n        不降低为“跳过检查继续保存”。GitHub release digest 通过 HTTPS\n        元数据获取，要求 SHA256且核对实际大小，不执行下载得到的脚本。\n        """\n        specified = getattr(args, "sui_route_checker", None)\n        if self.checker is not None:\n            yield Path(self.checker)\n            return\n        candidates = [specified] if specified else [shutil.which("sing-box"), "/usr/local/bin/sing-box", "/usr/bin/sing-box"]\n        for value in dict.fromkeys(item for item in candidates if item):\n            binary = Path(value)\n            if not binary.is_absolute() or binary.is_symlink() or not binary.is_file():\n                if specified:\n                    raise ValueError("--sui-route-checker 必须是现有绝对路径普通文件。")\n                continue\n            _safe_parents(binary)\n            metadata = binary.stat()\n            if metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o022:\n                if specified:\n                    raise ValueError("checker 必须由 root 管理，其他用户不可写。")\n                continue\n            if self.checker_version(binary, version):\n                yield binary\n                return\n            if specified:\n                raise RuntimeError("指定 checker 版本与 S-UI 实际内置核心不同；未降级检查。")\n        machines = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}\n        arch = machines.get(platform.machine().lower())\n        if platform.system() != "Linux" or not arch:\n            raise RuntimeError("自动 checker 下载仅支持 Debian Linux amd64/arm64；请提供同版本 checker。")\n        self.say("未发现同版本 checker，正在临时下载并校验官方 sing-box " + version + "（不安装或替换核心）…")\n        release = json.loads(self.download("https://api.github.com/repos/SagerNet/sing-box/releases/tags/v" + version,\n                                           2 * 1024 * 1024))\n        name = "sing-box-" + version + "-linux-" + arch + ".tar.gz"\n        assets = release.get("assets", []) if isinstance(release, dict) else []\n        matching = [asset for asset in assets if isinstance(asset, dict) and asset.get("name") == name]\n        if len(matching) != 1 or release.get("tag_name") != "v" + version or release.get("draft") or release.get("prerelease"):\n            raise RuntimeError("没有唯一的同版本官方稳定 checker 资产。")\n        asset = matching[0]\n        digest = asset.get("digest", "")\n        size = asset.get("size")\n        url = "https://github.com/SagerNet/sing-box/releases/download/v" + version + "/" + name\n        if (not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest) or\n                isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= 100 * 1024 * 1024 or\n                asset.get("browser_download_url") != url):\n            raise RuntimeError("官方资产缺少可核验的 SHA256/长度，未执行下载内容。")\n        data = self.download(url, size, timeout=60)\n        if len(data) != size or hashlib.sha256(data).hexdigest() != digest[7:]:\n            raise RuntimeError("官方 checker 资产长度或 SHA256 校验失败。")\n        with tempfile.TemporaryDirectory(prefix="reality-route-check-") as temporary:\n            directory = Path(temporary)\n            directory.chmod(0o700)\n            archive = directory / "checker.tar.gz"\n            archive.write_bytes(data)\n            with tarfile.open(archive, "r:gz") as package:\n                members = [item for item in package.getmembers() if item.isfile() and\n                           item.name == name[:-7] + "/sing-box"]\n                if len(members) != 1 or not 0 < members[0].size <= 200 * 1024 * 1024:\n                    raise RuntimeError("官方 checker 压缩包中的二进制路径或长度异常。")\n                source = package.extractfile(members[0])\n                if source is None:\n                    raise RuntimeError("官方 checker 压缩包缺少二进制。")\n                binary = directory / "sing-box"\n                with source, binary.open("wb") as output:\n                    shutil.copyfileobj(source, output)\n                binary.chmod(0o700)\n            if not self.checker_version(binary, version):\n                raise RuntimeError("校验后的 checker 自报版本仍不匹配。")\n            yield binary\n\n    def syntax_check(self, binary, plan, seeds, folder):\n        for tag, seed in seeds.items():\n            output = folder / (tag + ".decoded.json")\n            self.run([binary, "rule-set", "decompile", "--output", output, seed], quiet=True, timeout=30)\n            if not output.is_file() or output.is_symlink():\n                raise RuntimeError("checker 未输出规则集解析结果。")\n            output.chmod(0o600)\n            decoded = json.loads(output.read_text("utf-8"))\n            if not isinstance(decoded, dict) or not isinstance(decoded.get("rules"), list) or not decoded["rules"]:\n                raise RuntimeError("中国规则集为空或无法解码；未保存配置。")\n        fragment = folder / "route-syntax-fragment.json"\n        private_json(fragment, syntax_fragment(plan))\n        self.run([binary, "check", "-c", fragment], quiet=True, timeout=30)\n        self.say("新增路由/DNS片段和实际 SRS 内容已通过同版本 checker；这不是数据库合成的完整核心预检。")\n\n    def show_plan(self, plan, folder, stamp):\n        params = plan["parameters"]\n        self.say("\\n即将写入的 S-UI 中国目的地路由计划：")\n        self.say("  所选入站：" + ", ".join(map(clean_label, params["inbound_tags"])))\n        self.say("  精确检测域名（仅 80/443，放在 sniff 和拒绝规则前）：" + ", ".join(params["probe_domains"]))\n        self.say("  检测及规则下载出站：" + clean_label(params["probe_outbound"]))\n        self.say("  顺序：显式检测域名 → sniff → 中国域名拒绝 → 原 DNS 策略解析 → 中国 IP 拒绝 → 原路由。")\n        self.say("  中国 IP 规则覆盖 IPv4/IPv6；混合解析结果中有中国地址可能使整次请求被拒绝。")\n        self.say("  IP+嗅探域名不重新匹配检测例外；域名规则不能作为严格身份认证。")\n        self.say("  私有备份、原配置和完整候选：" + str(folder))\n        if stamp is None:\n            self.say("  此面板未提供 configStamp：保存前会重读比对；无法承诺消除其他管理员的同时写入窗口。")\n\n    def baseline(self, api, *, allow_stopped=False):\n        status = core_status(api)\n        if status["maintenance"] or (not status["running"] and not allow_stopped):\n            raise RuntimeError("S-UI 核心未运行或处于维护模式；未强制启用核心或保存配置。")\n        def measured(value):\n            return dict(value, when=self.clock().isoformat(), monotonic=self.monotonic(), boot_id=self.boot_id())\n        if not status["running"]:\n            return measured(status)\n        # 秒级 Uptime 在刚启动时不足以分辨重建，先等它超过观测误差。\n        for _ in range(5):\n            if status["uptime"] >= 3:\n                return measured(status)\n            self.sleep(1)\n            status = core_status(api)\n            if not status["running"] or status["maintenance"]:\n                raise RuntimeError("核心在保存前改变状态，未提交配置。")\n        raise RuntimeError("核心 Uptime 无法形成有效基线，未提交配置。")\n\n    def _save(self, api, config, stamp):\n        form = {"object": "config", "action": "set",\n                "data": json.dumps(config, ensure_ascii=False, allow_nan=False)}\n        if stamp is not None:\n            form["configBase"] = stamp\n        # 仅调用一次，绝不使用 object=settings 的 protected config键。\n        api.request("save", form)\n\n    # ---- S-UI 1.7.0 表模型：分解保存到官方通道 ----\n\n    @staticmethod\n    def _strip_table_lists(config):\n        """去掉三张表持有的列表与 route.rule_set；比较与 base 保存共用同一口径。"""\n        result = copy.deepcopy(config)\n        for name, keys in (("route", ("rules", "rule_set")), ("dns", ("servers", "rules"))):\n            section = result.get(name)\n            if isinstance(section, dict):\n                for key in keys:\n                    section.pop(key, None)\n                if not section:\n                    del result[name]\n        return result\n\n    def _panel_save_base(self, api, current, candidate):\n        """base 剩余部分确有差异时才走 object=config（官方拒收三个表列表键）。"""\n        before = self._strip_table_lists(current.base or {})\n        after = self._strip_table_lists(candidate)\n        if before == after:\n            return\n        latest = load_snapshot(api)\n        if latest.model != PANEL_TABLES:\n            raise RuntimeError("面板存储模型在操作期间改变；未继续分解保存。")\n        if latest.config != current.config or latest.stamp != current.stamp:\n            raise RuntimeError("S-UI 配置在分解保存期间被并发修改；未提交旧计划。")\n        form = {"object": "config", "action": "set",\n                "data": json.dumps(after, ensure_ascii=False, allow_nan=False)}\n        if latest.stamp is not None:\n            form["configBase"] = latest.stamp\n        api.request("save", form, timeout=TABLE_WRITE_TIMEOUT)\n        current = latest\n\n    def _panel_save_dnsservers(self, api, current, desired, *, deletes):\n        """按 tag 对账 DNS server 表：先增改（规则引用前就位），后可删。"""\n        rows = {row["tag"]: row for row in (current.rows or {}).get("dnsservers", [])}\n        wanted = {}\n        for entry in desired:\n            tag = entry.get("tag")\n            if not isinstance(tag, str) or not tag or tag in wanted:\n                raise RuntimeError("候选 DNS server 缺少唯一 tag；未分解写入。")\n            wanted[tag] = {k: v for k, v in entry.items() if k not in ("id", "stamp")}\n        for tag, definition in wanted.items():\n            row = rows.get(tag)\n            if row is None:\n                api.request("save", {"object": "dnsservers", "action": "new",\n                                     "data": json.dumps(definition, ensure_ascii=False, allow_nan=False)},\n                            timeout=TABLE_WRITE_TIMEOUT)\n                continue\n            stored = {k: v for k, v in row.items() if k not in ("id", "stamp")}\n            if stored == definition:\n                continue\n            payload = dict(definition, id=row.get("id"), stamp=row.get("stamp"))\n            api.request("save", {"object": "dnsservers", "action": "edit",\n                                 "data": json.dumps(payload, ensure_ascii=False, allow_nan=False)},\n                        timeout=TABLE_WRITE_TIMEOUT)\n        if deletes:\n            latest = load_snapshot(api)\n            if latest.model != PANEL_TABLES:\n                raise RuntimeError("面板存储模型在操作期间改变；未继续分解保存。")\n            live = {row["tag"]: row for row in (latest.rows or {}).get("dnsservers", [])}\n            for tag in deletes:\n                row = live.get(tag)\n                if row is None:\n                    continue\n                api.request("save", {"object": "dnsservers", "action": "del",\n                                     "data": json.dumps(tag, ensure_ascii=False)},\n                            timeout=TABLE_WRITE_TIMEOUT)\n\n    def _panel_import_rules(self, api, current, candidate):\n        """route 规则与 rule_set 经官方 import 单事务原子替换；继承外来行名称。"""\n        route = candidate.get("route") if isinstance(candidate.get("route"), dict) else {}\n        desired = _array(route, "rules")\n        sets = _array(route, "rule_set") if "rule_set" in route else []\n        rows = (current.rows or {}).get("rules", [])\n        names = {}\n        for row in rows:\n            key = fingerprint(row["rule"])\n            if isinstance(row.get("name"), str) and key not in names:\n                names[key] = row["name"]\n        rules = [{"name": names.get(fingerprint(rule), ""), "rule": rule} for rule in desired]\n        payload = {"mode": "replace", "rules": rules, "rule_set": sets}\n        api.request("save", {"object": "rules", "action": "import",\n                             "data": json.dumps(payload, ensure_ascii=False, allow_nan=False)},\n                    timeout=TABLE_WRITE_TIMEOUT)\n\n    def _save_tables(self, api, candidate):\n        """表模型保存：每步之前重读实际状态并比对预期，漂移即停、不重发。\n\n        顺序固定为 base 剩余 → DNS server 增改 → 规则/rule_set import →\n        多余 DNS server 删除；前一步保证后一步的引用完整性（官方在每次\n        保存前都做整库合成预检，悬空引用会被拒收）。多个事务之间没有\n        整体回滚，失败位置由异常与 pending 回执保留。\n        """\n        current = load_snapshot(api)\n        if current.model != PANEL_TABLES:\n            raise RuntimeError("面板存储模型不是表模型；未分解保存。")\n        self._panel_save_base(api, current, candidate)\n        route = candidate.get("route") if isinstance(candidate.get("route"), dict) else {}\n        dns = candidate.get("dns") if isinstance(candidate.get("dns"), dict) else {}\n        desired_servers = _array(dns, "servers") if "servers" in dns else []\n        current_rows = load_snapshot(api)\n        if current_rows.model != PANEL_TABLES:\n            raise RuntimeError("面板存储模型在操作期间改变；未继续分解保存。")\n        live_tags = {row["tag"] for row in (current_rows.rows or {}).get("dnsservers", [])}\n        wanted_tags = {entry.get("tag") for entry in desired_servers}\n        deletes = sorted(live_tags - wanted_tags) if live_tags - wanted_tags else []\n        self._panel_save_dnsservers(api, current_rows, desired_servers, deletes=[])\n        self._panel_import_rules(api, current_rows, candidate)\n        if deletes:\n            self._panel_save_dnsservers(api, load_snapshot(api), [], deletes=deletes)\n\n    def observe(self, api, receipt, *, seconds=40):\n        """保存回读 + 生效证据；两模共用循环，确认标准按存储模型区分。\n\n        旧模型要求核心重启证据（Uptime 重置或停而复起）；1.7.0 表模型由\n        官方在响应前同步热加载路由，组合读回连续两次一致且核心运行即生效，\n        不再等待重启。超时/结构异常一律返回未确认。\n        """\n        target = receipt["target_hash"]\n        baseline = receipt["baseline"]\n        hot = receipt.get("panel_model") == PANEL_TABLES\n        measured_at = baseline.get("monotonic")\n        if not hot and (isinstance(measured_at, bool) or not isinstance(measured_at, (int, float)) or\n                        not isinstance(baseline.get("boot_id"), str) or self.boot_id() != baseline["boot_id"]):\n            # reboot 改变boot_id；不能拿上次启动的单调时钟数值确认本次\n            # 重建，也不能以wall日期差猜测。保留pending供人工核对。\n            return {"kind": "unknown", "snapshot": None, "status": None}\n        deadline = self.monotonic() + seconds\n        stopped = not baseline["running"]\n        consecutive = 0\n        last_status, last_snapshot = None, None\n        while self.monotonic() <= deadline:\n            try:\n                snapshot = load_snapshot(api)\n                last_snapshot = snapshot\n                current = fingerprint(snapshot.config)\n                if current != target:\n                    if current != receipt["before_hash"]:\n                        return {"kind": "conflict", "snapshot": snapshot, "status": last_status}\n                    consecutive = 0\n                else:\n                    sampled_at = self.monotonic()\n                    status = core_status(api)\n                    last_status = status\n                    if status["core_version"] != receipt["parameters"]["core_version"]:\n                        return {"kind": "conflict", "snapshot": snapshot, "status": status}\n                    if status["maintenance"]:\n                        return {"kind": "maintenance", "snapshot": snapshot, "status": status}\n                    if not status["running"]:\n                        stopped = True\n                        consecutive = 0\n                    else:\n                        if hot:\n                            # 表模型：官方在保存响应返回前已同步热加载；\n                            # 组合读回一致 + 核心运行即生效，无需重启证据。\n                            consecutive += 1\n                            if consecutive >= 2:\n                                return {"kind": "confirmed", "snapshot": snapshot, "status": status}\n                        else:\n                            elapsed = sampled_at - measured_at\n                            # Linux同boot的monotonic可跨进程比较，NTP或人工\n                            # 前/后调wall clock不会制造Uptime重置假阳性。\n                            # 留2秒秒级采样裕量；wall UTC仅用于审计展示。\n                            # sampled_at在请求状态之前取下界，不能把状态回包\n                            # 的网络/调度延迟算进已报告的旧Uptime后制造重启。\n                            reset = elapsed >= 0 and status["uptime"] + 2 < baseline["uptime"] + elapsed\n                            if stopped or reset:\n                                consecutive += 1\n                                if consecutive >= 2:\n                                    return {"kind": "confirmed", "snapshot": snapshot, "status": status}\n                            else:\n                                consecutive = 0\n            except NETWORK_ERRORS:\n                consecutive = 0\n                # 不能用早先一次 stopped 的旧样本，在最后几次API失败后\n                # 猜测‘核心仍停止’并触发回滚。\n                last_status = None\n            if self.monotonic() >= deadline:\n                break\n            self.sleep(1)\n        if (last_snapshot and fingerprint(last_snapshot.config) == target and last_status and\n                not last_status["running"] and not last_status["maintenance"]):\n            return {"kind": "stopped", "snapshot": last_snapshot, "status": last_status}\n        return {"kind": "unknown", "snapshot": last_snapshot, "status": last_status}\n\n    def complete(self, receipt, observation):\n        receipt = copy.deepcopy(receipt)\n        receipt.update(status=receipt.get("final_status", "active"), verified_at=self.clock().isoformat(),\n                       observed_core=observation["status"])\n        private_json(self.receipt_path, receipt)\n        hot = receipt.get("panel_model") == PANEL_TABLES\n        evidence = ("路由表与 base 组合读回连续一致，核心保持运行（官方热加载）"\n                    if hot else "配置读回一致，并观察到核心重新启动")\n        if receipt["status"] == "removed":\n            self.say("已取消本脚本的中国目的地屏蔽；" + evidence + "。")\n            self.say("仍被外来配置引用的依赖、规则种子和私有审计备份已保留。")\n        else:\n            self.say("S-UI 配置已确认生效：" + evidence + "；中国规则仅作用于所选代理入站。")\n            self.say("请用客户端分别验证一个中国域名、中国 IPv4/IPv6 与检测域名；真实访问结果尚未自动测验。")\n        return receipt\n\n    def refresh_active(self, previous, plan, endpoint, service, api, snapshot, inventory, hashes):\n        """完全no-op也同步同实例元数据；历史备份与未决审计字段保留。\n\n        不发save、不强制核心重建。先再读实际配置、对象清单与运行状态，\n        然后核对私有回执仍是本次读取的active版本，避免覆盖另一个intent。\n        """\n        if not previous or previous.get("status") not in ("active", "removed"):\n            raise RuntimeError("无变更元数据同步仅适用于同实例的 active 回执，不能改写未决 intent。")\n        latest, current_inventory, current_core = load_snapshot(api), load_inventory(api), core_status(api)\n        if (latest.config != snapshot.config or latest.stamp != snapshot.stamp or\n                current_inventory != inventory or not current_core["running"] or current_core["maintenance"] or\n                current_core["core_version"] != plan["parameters"]["core_version"]):\n            raise RuntimeError("无变更复核时 S-UI 配置、对象或核心状态已改变，未同步旧元数据。")\n        receipt = self.existing()\n        if (receipt != previous or receipt.get("status") != previous["status"] or receipt.get("service") != service.unit or\n                receipt.get("db_folder") != str(service.db_folder)):\n            raise RuntimeError("路由回执已改变或属于另一实例，未覆盖新回执或未决 intent。")\n        updated = copy.deepcopy(receipt)\n        parameters = copy.deepcopy(updated.get("parameters", {}))\n        managed = copy.deepcopy(updated.get("managed", {}))\n        if not isinstance(parameters, dict) or not isinstance(managed, dict):\n            raise RuntimeError("active 回执的参数或托管元数据格式异常。")\n        parameters.update(copy.deepcopy(plan["parameters"]))\n        managed.update(copy.deepcopy(plan["managed"]))\n        updated.update(endpoint=asdict(endpoint), binary=str(service.binary), parameters=parameters,\n                       managed=managed, seed_sha256=copy.deepcopy(hashes), target_hash=fingerprint(latest.config),\n                       panel_model=latest.model, observed_core=current_core, verified_at=self.clock().isoformat())\n        if "final_status" in plan:\n            updated.update(status=plan["final_status"], final_status=plan["final_status"],\n                           operation=plan.get("operation", "install"))\n        private_json(self.receipt_path, updated)\n        self.say("现有配置与计划完全相同，已同步当前入口、核心版本和核验元数据；无需保存或重建核心。")\n        return updated\n\n    def backup_config(self, receipt, name):\n        folder = Path(receipt["backup"])\n        _safe_parents(folder)\n        try:\n            folder.resolve().relative_to(self.paths.backups.resolve())\n        except ValueError as error:\n            raise RuntimeError("路由备份路径超出本脚本目录。") from error\n        value = private_read(folder / name)\n        if not isinstance(value, dict):\n            raise RuntimeError("路由备份 JSON 不是对象。")\n        return value\n\n    def rollback(self, api, receipt):\n        """只恢复本次配置（两模各自的原生通道），并发修改后禁止回滚；不替换整个数据库。"""\n        current = load_snapshot(api)\n        recorded = receipt.get("panel_model")\n        # 旧回执可能没有 panel_model（升级前创建）；缺失时按当前模型推断，\n        # 有记录且与面板现状冲突时停止，不猜通道。\n        hot = current.model == PANEL_TABLES if recorded is None else recorded == PANEL_TABLES\n        if recorded is not None and current.model != (PANEL_TABLES if hot else PANEL_LEGACY):\n            raise RuntimeError("面板存储模型与回执记录不一致；未执行回滚，请先人工核对。")\n        if fingerprint(current.config) != receipt["target_hash"]:\n            raise RuntimeError("配置已被并发修改，未执行回滚；保留私有备份及未决回执。")\n        before = self.backup_config(receipt, "base-before.json")\n        if fingerprint(before) != receipt["before_hash"]:\n            raise RuntimeError("原配置备份指纹不一致，未执行回滚。")\n        receipt = copy.deepcopy(receipt)\n        baseline = self.baseline(api, allow_stopped=True)\n        current = load_snapshot(api)\n        if fingerprint(current.config) != receipt["target_hash"]:\n            raise RuntimeError("配置在回滚基线采样期间被修改，未执行恢复请求。")\n        receipt["status"] = "rollback-unconfirmed"\n        receipt["rollback_baseline"] = baseline\n        receipt["rollback_attempted_at"] = self.clock().isoformat()\n        private_json(self.receipt_path, receipt)\n        try:\n            if hot:\n                self._save_tables(api, before)\n            else:\n                self._save(api, before, current.stamp)\n        except NETWORK_ERRORS:\n            pass  # 可能已提交，必须读回，不能再发第二次恢复请求。\n        original_target = receipt["target_hash"]\n        reverse = copy.deepcopy(receipt)\n        reverse["target_hash"], reverse["before_hash"] = receipt["before_hash"], original_target\n        # 采真实恢复前状态；候选核心可能已被watchdog拉起，不能强制写\n        # false/0 后把仅DB恢复但旧核心一直运行误判成恢复已生效。\n        reverse["baseline"] = baseline\n        reverse["panel_model"] = PANEL_TABLES if hot else PANEL_LEGACY\n        observed = self.observe(api, reverse, seconds=30)\n        if observed["kind"] != "confirmed":\n            raise RuntimeError("局部恢复结果未确认；保留备份和 rollback-unconfirmed 回执，未重发恢复请求。")\n        previous = self.backup_config(receipt, "receipt-before.json")\n        if previous:\n            private_json(self.receipt_path, previous)\n        else:\n            # 无旧托管配置时恢复为空 active 回执不可用，移走至私有备份\n            # 留审计记录；不会删除面板数据或任何原生功能。\n            destination = Path(receipt["backup"]) / "rolled-back-receipt.json"\n            os.replace(self.receipt_path, destination)\n            _sync_directory(destination.parent)\n            _sync_directory(self.receipt_path.parent)\n        raise RuntimeError(("新核心未成功运行，已按表模型分步恢复本次修改前的配置并核对生效；原数据库和用户数据保留。"\n                            if hot else\n                            "新核心未成功运行，已恢复本次修改前的 base 配置并观察到核心启动；原数据库和用户数据保留。"))\n\n    def resume_pending(self, api, receipt):\n        """重跑先处理原 intent；不能把结果未知当作从未保存后重复写入。"""\n        if receipt["status"] == "rollback-unconfirmed":\n            raise RuntimeError("上次局部恢复结果未确认；请先核对私有备份和核心日志，脚本未重发任何写入。")\n        self.say("发现上次未决配置请求，先只读核验原操作，不提交新配置…")\n        candidate = self.backup_config(receipt, "base-candidate.json")\n        if fingerprint(candidate) != receipt.get("target_hash"):\n            raise RuntimeError("未决候选文件指纹异常。")\n        # 面板可能在两次尝试之间升级；核验标准以当前存储模型为准，\n        # 否则旧模型等重启的证据在热加载面板上永远等不到。\n        current_model = detect_panel_model(api)\n        if receipt.get("panel_model") != current_model:\n            receipt = dict(copy.deepcopy(receipt), panel_model=current_model)\n        observed = self.observe(api, receipt, seconds=15)\n        if observed["kind"] == "confirmed":\n            return self.complete(receipt, observed)\n        if observed["kind"] == "stopped":\n            self.rollback(api, receipt)\n        raise RuntimeError("上次保存/重建仍未确认或配置已改变；未重发。请核对核心日志与私有候选：" + receipt["backup"])\n\n    def submit_plan(self, api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,\n                    *, hashes=None, prompt="确认保存以上路由配置"):\n        """共用单次保存事务：候选先临时审核，确认默认 n，intent 早于 POST。\n\n        安装、撤销与 YouTube 配置共用同一套 CAS、库存及回执复核和\n        核心重建观察；请求结果未知只读重查，不把未知当作失败后重发。\n        """\n        if not self.host.confirm_yes_no(prompt):\n            self.say("已取消；尚未保存 S-UI 配置，未创建操作备份，临时审核草稿随本项清理。")\n            return None\n        baseline = self.baseline(api)\n        if baseline["core_version"] != initial["core_version"]:\n            raise RuntimeError("核心版本在候选校验后改变，未保存旧版本计划。")\n        latest = load_snapshot(api)\n        if latest.config != snapshot.config or latest.stamp != snapshot.stamp or load_inventory(api) != inventory:\n            raise RuntimeError("S-UI 配置或入站/出站已被并发修改，未提交旧计划。")\n        self.other_pending(service)\n        receipt = {"owner": OWNER, "schema": SCHEMA, "status": "pending", "feature": self.feature,\n                   "operation": plan.get("operation", "install"), "final_status": plan.get("final_status", "active"),\n                   "service": service.unit, "binary": str(service.binary), "db_folder": str(service.db_folder),\n                   "endpoint": asdict(endpoint), "backup": str(folder),\n                   "panel_model": latest.model,\n                   "before_hash": fingerprint(snapshot.config), "target_hash": fingerprint(plan["config"]),\n                   "baseline": baseline, "parameters": plan["parameters"], "managed": plan["managed"],\n                   "seed_sha256": hashes or {}, "created_at": self.clock().isoformat()}\n        if "former_managed" in plan:\n            receipt["former_managed"] = copy.deepcopy(plan["former_managed"])\n        if self.existing() != previous:\n            raise RuntimeError("路由回执已被并发修改，未覆盖新回执或未决 intent，也未提交旧计划。")\n        if not getattr(self.host, "SKIP_OPERATION_HISTORY", False):\n            self.host.begin_sui_operation(self.paths, self.feature, service,\n                                          config=snapshot.config, receipt=previous)\n        folder = self.promote_folder(folder)\n        receipt["backup"] = str(folder)\n        private_json(self.receipt_path, receipt)\n        hot = latest.model == PANEL_TABLES\n        self.say("正在按 1.7.0 表模型分步保存路由表与 base，并核对组合读回…" if hot\n                 else "正在原生保存 base config，并等待核心重新启动的可观察证据…")\n        response_unknown = False\n        try:\n            if hot:\n                self._save_tables(api, plan["config"])\n            else:\n                self._save(api, plan["config"], latest.stamp)\n        except NETWORK_ERRORS as error:\n            response_unknown = True\n            self.say("保存响应未确认或分解保存中断；正在只读核验，未重发请求。"\n                     + ("" if not hot else "官方错误：" + clean_label(str(error))[:300]))\n        observed = self.observe(api, receipt)\n        if observed["kind"] == "confirmed":\n            result = self.complete(receipt, observed)\n            if response_unknown:\n                self.say("虽然保存响应未收到，" + ("组合配置读回连续一致且核心运行，已确认热加载生效。"\n                         if hot else "配置回读和核心重建证据已确认。"))\n            return result\n        if observed["kind"] == "stopped":\n            self.rollback(api, receipt)\n        raise RuntimeError(("表模型分步保存部分完成或未落盘；组合读回未连续一致。保留 pending 回执，不重发。"\n                            if hot else "配置保存或核心重建未能确认；保留 pending 回执，不重发、不重启整个面板。")\n                           + "核对：" + str(folder))\n\n    def remove(self, settings, args):\n        try:\n            return self._remove(settings, args)\n        finally:\n            self.cleanup_drafts()\n\n    def _remove(self, settings, args):\n        """撤销仅本功能的当前托管块；后续手工配置和 YouTube 块均保留。"""\n        with self.shared_lock():\n            previous, service, endpoint, api = self.connect(args)\n            if previous and previous["status"] not in ("active", "removed"):\n                return self.resume_pending(api, previous)\n            self.other_pending(service)\n            snapshot, inventory, initial = load_snapshot(api), load_inventory(api), core_status(api)\n            if not initial["running"] or initial["maintenance"]:\n                raise RuntimeError("核心未运行或处于维护模式，尚未撤销任何规则。")\n            if not previous:\n                self.say("未找到本脚本的回国屏蔽回执；未删除可能由管理员创建的规则。")\n                return None\n            ownership_previous = reactivated_receipt(snapshot.config, previous)\n            if ownership_previous["status"] == "removed":\n                managed = removed_dependencies(snapshot.config, previous)\n                plan = {"config": snapshot.config, "managed": managed,\n                        "parameters": dict(previous["parameters"], core_version=initial["core_version"])}\n                return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory,\n                                           previous.get("seed_sha256", {}))\n            plan = build_removal_plan(snapshot.config, ownership_previous, initial["core_version"])\n            if snapshot.model == PANEL_TABLES:\n                plan["config"] = normalize_panel_view(plan["config"])\n            folder = self.folder()\n            private_json(folder / "base-before.json", snapshot.config)\n            private_json(folder / "receipt-before.json", previous)\n            private_json(folder / "base-candidate.json", plan["config"])\n            private_json(folder / "managed-block.json", plan["managed"])\n            self.binder.official_backup(service, folder, api)\n            self.say("即将取消当前可证明归属的五条中国目的地屏蔽规则，保留全部外来规则及其顺序。")\n            if plan["managed"]["rule_sets"] or plan["managed"]["dns_servers"]:\n                self.say("仍被其他配置引用的自有规则集或 local DNS 将保留。")\n            self.say("完整候选与原生数据库备份：" + str(folder))\n            return self.submit_plan(api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,\n                                    hashes=previous.get("seed_sha256", {}), prompt="确认取消本脚本的回国流量屏蔽")\n\n    def setup(self, settings, args):\n        try:\n            return self._setup(settings, args)\n        finally:\n            self.cleanup_drafts()\n\n    def _setup(self, settings, args):\n        """完成计划、规则数据校验及私有备份后，交互确认是最后一步。"""\n        with self.shared_lock():\n            previous, service, endpoint, api = self.connect(args)\n            if previous and previous["status"] not in ("active", "removed"):\n                return self.resume_pending(api, previous)\n            self.other_pending(service)\n            snapshot, inventory = load_snapshot(api), load_inventory(api)\n            initial = core_status(api)\n            if not initial["running"] or initial["maintenance"]:\n                raise RuntimeError("核心未运行或处于维护模式；尚未写入配置。")\n            ownership_previous = reactivated_receipt(snapshot.config, previous)\n            preferences = ownership_previous\n            if ownership_previous and ownership_previous["status"] == "active":\n                # 交互默认值来自当前可证明的块；回执只提供历史所有权，\n                # 不让旧出站tag或旧检测域名覆盖管理员已经修改的实际值。\n                current = live_managed_block(snapshot.config, ownership_previous)\n                probe = current["rules"][0]\n                preferences = copy.deepcopy(ownership_previous)\n                values = copy.deepcopy(preferences.get("parameters", {}))\n                if not isinstance(values, dict):\n                    raise RuntimeError("active 回执参数格式异常，未生成更新候选。")\n                values.update(probe_outbound=probe["outbound"], probe_domains=probe["domain"])\n                if isinstance(values["probe_domains"], str):\n                    values["probe_domains"] = [values["probe_domains"]]\n                preferences["parameters"] = values\n            tags, outbound, domains = self.selection(args, inventory, preferences)\n            folder = self.folder()\n            private_json(folder / "base-before.json", snapshot.config)\n            private_json(folder / "receipt-before.json", previous or {})\n            self.say("正在备份 S-UI 原生数据库并下载中国域名/IP规则集…")\n            self.binder.official_backup(service, folder, api)\n            seeds, hashes, initial_paths = {}, {}, {}\n            for tag, url in RULE_URLS.items():\n                data = self.download(url, 4 * 1024 * 1024)\n                seed, digest = install_seed(self.seed_folder, tag, data)\n                if service.user not in ("root", "0"):\n                    readable = self.run(["runuser", "-u", service.user, "--", "test", "-r", seed],\n                                        check=False, quiet=True, timeout=10)\n                    if readable.returncode:\n                        raise RuntimeError("S-UI 服务用户不能读取规则种子；未放宽私有配置权限或保存配置。")\n                seeds[tag], hashes[tag] = seed, digest\n                # 隔离测试 root 路径不能写入生产配置；生产 root=/ 时一致。\n                relative = seed.relative_to(self.paths.root)\n                initial_paths[tag] = "/" + relative.as_posix()\n            plan = build_plan(snapshot.config, tags, outbound, initial["core_version"], previous=ownership_previous,\n                              probe_domains=domains, initial_paths=initial_paths)\n            if previous and previous["status"] == "removed" and ownership_previous["status"] == "active":\n                plan["final_status"] = "active"\n            if snapshot.model == PANEL_TABLES:\n                plan["config"] = normalize_panel_view(plan["config"])\n            private_json(folder / "base-candidate.json", plan["config"])\n            private_json(folder / "managed-block.json", plan["managed"])\n            # 隔离测试中仅片段的 initial_path 指向测试根，实际候选仍是Linux绝对路径。\n            checked_plan = copy.deepcopy(plan)\n            for item in checked_plan["managed"]["rule_sets"]:\n                item["initial_path"] = str(seeds[item["tag"]])\n            with self.matching_checker(args, initial["core_version"]) as binary:\n                self.syntax_check(binary, checked_plan, seeds, folder)\n            self.show_plan(plan, folder, snapshot.stamp)\n            if plan["config"] == snapshot.config:\n                return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory, hashes)\n            return self.submit_plan(api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,\n                                    hashes=hashes)\n'
NETWORK_TUNE_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""Debian 原生网络测绘与可回滚调优。\n\n该助手需要 Win11 配套程序测量家庭宽带到 VPS 的真实链路。测绘阶段只\n创建本轮测试进程和临时文件；算法对比通过本工具的可审查 socket hook\n设置 iperf 子进程，绝不先修改全机拥塞控制。全机 sysctl 仅在生成候选\n后暂时试用，并通过看门狗和匹配值回滚保护。所有控制请求双向 HMAC，\n不会通过明文 HTTP 传递一次性 secret 或 S-UI 的令牌。\n"""\n\nfrom __future__ import annotations\n\nimport atexit\nimport base64\nimport copy\nimport ctypes\nfrom dataclasses import dataclass\nimport datetime\nimport fnmatch\nimport hashlib\nimport hmac\nfrom http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\nimport ipaddress\nimport json\nimport math\nimport os\nfrom pathlib import Path\nimport re\nimport secrets\nimport shutil\nimport signal\nimport socket\nimport stat\nimport statistics\nimport subprocess\nimport sys\nimport tempfile\nimport threading\nimport time\n\ntry:\n    import fcntl\nexcept ImportError:  # Windows 只运行模拟测试；正式写入仅允许原生 Linux。\n    fcntl = None\n\n\nPROTOCOL = 1\nOWNER = "reality-site-network-tune"\nMARKER = "# Managed by " + OWNER\nMAX_BODY = 2 * 1024 * 1024\nMAX_SESSION_SECONDS = 45 * 60\nMiB = 1024 * 1024\nGiB = 1024 * MiB\nSYSCTL_KEYS = (\n    "net.ipv4.tcp_congestion_control", "net.core.default_qdisc",\n    "net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem", "net.core.rmem_max",\n    "net.core.wmem_max", "net.ipv4.tcp_moderate_rcvbuf",\n    "net.ipv4.tcp_slow_start_after_idle", "vm.swappiness",\n)\nCASE_KINDS = {"ping", "tcp", "udp"}\nCASE_PHASES = {"baseline", "algorithm", "candidate", "fallback", "verify"}\nHEX32 = re.compile(r"[a-f0-9]{32}\\Z")\nHEX64 = re.compile(r"[a-f0-9]{64}\\Z")\n\n\nclass TuneError(RuntimeError):\n    """仅此异常内容允许直接展示，原始网络异常和控制 body 不写入终端。"""\n\n\ndef canonical(value):\n    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),\n                      allow_nan=False).encode("utf-8")\n\n\ndef finite(value, name, minimum=0, maximum=float("inf")):\n    if (isinstance(value, bool) or not isinstance(value, (int, float)) or\n            not math.isfinite(value) or not minimum <= value <= maximum):\n        raise TuneError(name + " 必须是范围内的有限数值。")\n    return value\n\n\ndef integer(value, name, minimum=0, maximum=(1 << 63) - 1):\n    finite(value, name, minimum, maximum)\n    if not isinstance(value, int):\n        raise TuneError(name + " 必须是整数。")\n    return value\n\n\ndef digest(body):\n    return hashlib.sha256(body).hexdigest()\n\n\ndef request_signature(secret, method, path, session_id, timestamp, nonce, body):\n    message = "\\n".join((method, path, session_id, str(timestamp), nonce, digest(body)))\n    return hmac.new(secret, message.encode("utf-8"), hashlib.sha256).hexdigest()\n\n\ndef response_signature(secret, nonce, status, timestamp, body):\n    message = "\\n".join(("RESPONSE", nonce, str(status), str(timestamp), digest(body)))\n    return hmac.new(secret, message.encode("utf-8"), hashlib.sha256).hexdigest()\n\n\nclass Authenticator:\n    """校验原始字节，timestamp 限时，nonce 全会话防重放且有固定上限。"""\n\n    def __init__(self, secret, session_id, *, clock=time.time, lifetime=MAX_SESSION_SECONDS):\n        if not isinstance(secret, bytes) or len(secret) != 32 or not HEX32.fullmatch(session_id):\n            raise TuneError("控制会话身份格式错误。")\n        self.secret, self.session_id, self.clock = secret, session_id, clock\n        self.expires = clock() + lifetime\n        self.seen = set()\n        self.lock = threading.Lock()\n\n    def verify(self, method, path, headers, body):\n        if path not in ("/api/v1/join", "/api/v1/next", "/api/v1/result", "/api/v1/abort"):\n            raise TuneError("未知控制路径。")\n        nonce = headers.get("X-RT-Nonce", "")\n        stamp = headers.get("X-RT-Time", "")\n        signature = headers.get("X-RT-Signature", "")\n        if (headers.get("X-RT-Session") != self.session_id or not HEX32.fullmatch(nonce) or\n                not re.fullmatch(r"0|[1-9][0-9]{0,11}", stamp) or not HEX64.fullmatch(signature)):\n            raise TuneError("控制认证字段缺失或非法。")\n        now = self.clock()\n        if now > self.expires:\n            raise TuneError("一次性测试会话已过期。")\n        timestamp = int(stamp)\n        if not (path == "/api/v1/join" and timestamp == 0) and abs(now - timestamp) > 60:\n            raise TuneError("控制请求时间已超出窗口。")\n        expected = request_signature(self.secret, method, path, self.session_id, timestamp, nonce, body)\n        if not hmac.compare_digest(expected, signature):\n            raise TuneError("控制请求签名无效。")\n        with self.lock:\n            if nonce in self.seen:\n                raise TuneError("控制请求 nonce 已使用，拒绝重放。")\n            if len(self.seen) >= 16384:\n                raise TuneError("本轮控制请求数量超过上限。")\n            self.seen.add(nonce)\n        return nonce\n\n\ndef validate_case(value):\n    if not isinstance(value, dict):\n        raise TuneError("测试任务必须是对象。")\n    case = copy.deepcopy(value)\n    if (not isinstance(case.get("id"), str) or not re.fullmatch(r"[a-z0-9-]{1,80}", case["id"]) or\n            case.get("kind") not in CASE_KINDS or case.get("family") not in (4, 6) or\n            isinstance(case["family"], bool) or case.get("direction") not in ("upload", "download") or\n            case.get("phase") not in CASE_PHASES):\n        raise TuneError("测试任务标识、家族或方向错误。")\n    try:\n        address = ipaddress.ip_address(case["address"])\n    except (KeyError, TypeError, ValueError):\n        raise TuneError("测试地址必须为明确的公网 IP。") from None\n    if address.version != case["family"] or not address.is_global:\n        raise TuneError("测试 IP 与协议家族不一致或不是公网地址。")\n    integer(case.get("port"), "测试端口", 1024, 65535)\n    integer(case.get("streams"), "测试流数", 1, 4)\n    integer(case.get("seconds"), "测试秒数", 5, 30)\n    integer(case.get("omit"), "启动忽略秒数", 0, min(5, case["seconds"] - 1))\n    integer(case.get("count"), "ping 数量", 4 if case["kind"] == "ping" else 0,\n            60 if case["kind"] == "ping" else 0)\n    integer(case.get("payload_bytes"), "测试载荷", 0, 1472)\n    integer(case.get("bitrate_bps"), "UDP 发送速率", 0, 2_000_000_000)\n    if case["kind"] == "udp" and (case["bitrate_bps"] < 1 or case["payload_bytes"] != 1200 or\n                                  case["streams"] != 1):\n        raise TuneError("UDP 测试必须指定速率和 1200 字节载荷。")\n    if case.get("algorithm") not in ("", "bbr", "cubic"):\n        raise TuneError("算法标签格式错误。")\n    if case["kind"] == "tcp" and (case["payload_bytes"] or case["bitrate_bps"]):\n        raise TuneError("TCP 描述不得包含 UDP 速率或载荷。")\n    if case["kind"] in ("ping", "udp") and case["algorithm"]:\n        raise TuneError("ICMP/UDP 描述不得指定 TCP 拥塞算法。")\n    if case["kind"] == "ping" and not (32 <= case["payload_bytes"] <= 1472 and\n            case["direction"] == "download" and case["streams"] == 1 and\n            case["seconds"] == 5 and case["omit"] == 0 and case["bitrate_bps"] == 0):\n        raise TuneError("ICMP 描述字段与协议约定不一致。")\n    return case\n\n\ndef validate_result(value, case, session_id):\n    if not isinstance(value, dict) or value.get("protocol") != PROTOCOL or value.get("session_id") != session_id:\n        raise TuneError("测试结果协议或会话不匹配。")\n    for key in ("id", "kind", "family", "direction"):\n        if value.get(key) != case[key] or isinstance(value.get(key), bool):\n            raise TuneError("测试结果与已下发任务不匹配。")\n    if not isinstance(value.get("success"), bool):\n        raise TuneError("测试成功标记必须为布尔值。")\n    error = value.get("error", "")\n    if not isinstance(error, str) or len(error.encode("utf-8")) > 4096:\n        raise TuneError("测试错误文本超过上限。")\n    # 只复制协议字段。phase、streams、algorithm、服务端证据等字段必须由已下发\n    # 的 Case 和本机观测补充，绝不能由客户端提交的同名字段覆盖。\n    result = {key: copy.deepcopy(value[key]) for key in\n              ("protocol", "session_id", "id", "kind", "family", "direction", "success", "error",\n               "ping", "iperf") if key in value}\n    if not result["success"]:\n        return result\n    if case["kind"] == "ping":\n        metric = result.get("ping")\n        if not isinstance(metric, dict):\n            raise TuneError("ping 结果缺少统计。")\n        sent = integer(metric.get("sent"), "ping 已发送", 1, 60)\n        received = integer(metric.get("received"), "ping 已收到", 0, sent)\n        samples = metric.get("samples_ms")\n        if not isinstance(samples, list) or len(samples) != received or sent != case["count"]:\n            raise TuneError("ping 样本数量不一致。")\n        for sample in samples:\n            finite(sample, "RTT 样本", 0, 60_000)\n        finite(metric.get("loss_percent"), "ping 丢包率", 0, 100)\n        for key in ("min_ms", "mean_ms", "p95_ms", "max_ms"):\n            finite(metric.get(key), "ping " + key, 0, 60_000)\n        if abs(metric["loss_percent"] - (sent - received) * 100 / sent) > 0.05:\n            raise TuneError("ping 丢包率与包计数不一致。")\n        if received == 0:\n            raise TuneError("ping 没有有效 RTT 样本。")\n        expected = {"min_ms": min(samples), "mean_ms": statistics.mean(samples),\n                    "p95_ms": percentile(samples, 0.95), "max_ms": max(samples)}\n        if any(abs(metric[key] - amount) > max(0.1, amount * 0.001)\n               for key, amount in expected.items()):\n            raise TuneError("ping 汇总与原始 RTT 样本不一致。")\n    else:\n        metric = result.get("iperf")\n        if not isinstance(metric, dict) or metric.get("protocol") != ("UDP" if case["kind"] == "udp" else "TCP"):\n            raise TuneError("iperf 协议统计不匹配。")\n        finite(metric.get("seconds"), "iperf 时间", 0.1, case["seconds"] + case["omit"] + 30)\n        for key in ("sender_bytes", "receiver_bytes", "sender_bps", "receiver_bps"):\n            finite(metric.get(key), "iperf " + key, 0, 100_000_000_000)\n        if metric["receiver_bytes"] <= 0 or metric["receiver_bps"] <= 0:\n            raise TuneError("iperf 未测得有效接收吞吐。")\n        calculated = metric["receiver_bytes"] * 8 / metric["seconds"]\n        # 两端结束时刻可相差少量时间；超过 10% 的算术偏差不能成为调优依据。\n        if abs(metric["receiver_bps"] - calculated) > max(1000, calculated * 0.10):\n            raise TuneError("iperf 接收字节、时长和吞吐不一致。")\n        for key in ("retransmits", "lost_packets", "packets", "max_rtt_us"):\n            if key in metric and metric[key] is not None:\n                finite(metric[key], "iperf " + key, 0, (1 << 53) - 1)\n        for key in ("jitter_ms", "loss_percent", "local_cpu_percent", "remote_cpu_percent"):\n            if key in metric and metric[key] is not None:\n                finite(metric[key], "iperf " + key, 0, 100 if key == "loss_percent" else\n                       (60_000 if key == "jitter_ms" else 100_000))\n        if case["kind"] == "udp":\n            packets = integer(metric.get("packets"), "UDP 包数量", 1, (1 << 53) - 1)\n            lost = integer(metric.get("lost_packets"), "UDP 丢包数量", 0, packets)\n            if abs(metric["loss_percent"] - lost * 100 / packets) > 0.1:\n                raise TuneError("UDP 丢包率与计数不一致。")\n    return result\n\n\ndef percentile(samples, fraction):\n    if not samples:\n        raise TuneError("缺少 RTT 样本。")\n    ordered = sorted(samples)\n    return ordered[max(0, min(len(ordered) - 1, math.ceil(len(ordered) * fraction) - 1))]\n\n\ndef round_mib(value):\n    return math.ceil(value / MiB) * MiB\n\n\ndef buffer_plan(baseline, results, capacities, devices):\n    """BDP 是链路所需在途字节，socket 上限另给记账余量并受物理 RAM 限制。\n\n    默认和最低阈值沿用当前系统，不根据一次低吞吐无限减小窗口；带宽\n    上限由套餐/家庭宽带输入和实测值共同约束。tcp_mem 的页数阈值保持\n    内核原生内存压力控制，不能把参考脚本的 102 GiB 粘到小内存 VPS。\n    """\n    integer(devices, "设备数", 1, 100)\n    memory = integer(baseline["memory"].get("effective_total", baseline["memory"]["mem_total"]),\n                     "可用物理内存", 64 * MiB)\n    families = {row["family"] for row in results if row.get("kind") in ("tcp", "ping")}\n    rtt_by_family = {}\n    for family in families:\n        rtts = [sample for row in results if row.get("kind") == "ping" and row.get("success") and\n                row["family"] == family for sample in row["ping"]["samples_ms"] if sample > 0]\n        if len(rtts) < 4:\n            raise TuneError("IPv" + str(family) + " RTT 样本不足，不能计算 BDP；原缓冲保持原值。")\n        # 每个家族独立判断。IPv4/IPv6 可有不同而稳定的路由，不能混合后把较慢\n        # 的家族当成异常，也不能让较多的 IPv4 样本掩盖少量较慢的 IPv6 样本。\n        if max(rtts) > max(50, statistics.median(rtts) * 3) or percentile(rtts, 0.95) > 3000:\n            raise TuneError("IPv" + str(family) + " RTT 波动异常，请空载重测。")\n        rtt_by_family[family] = percentile(rtts, 0.95)\n    if not rtt_by_family:\n        raise TuneError("缺少真实链路的 TCP/RTT 样本，未生成固定调优值。")\n    rtt = max(rtt_by_family.values())\n    down = min(finite(capacities["vps_mbps"], "VPS Mbps", 1, 100000),\n               finite(capacities["down_mbps"], "家庭下行 Mbps", 1, 100000)) * 1_000_000\n    up = min(capacities["vps_mbps"], finite(capacities["up_mbps"], "家庭上行 Mbps", 1, 100000)) * 1_000_000\n    bandwidth = max(down, up)\n    bdp = math.ceil(bandwidth * rtt / 8000)\n    # TCP skb 记账/应用读取余量不等于 BDP 本身。采用 1.5 倍起点，复测\n    # 必须证明收益；每 socket 上限最高 32 MiB 和物理 RAM 的 1/16。\n    desired = round_mib(max(2 * MiB, bdp * 1.5))\n    reserve = max(64 * MiB, math.ceil(memory * 0.20))\n    available = baseline["memory"]["mem_available"]\n    # 设备数不是实际连接数：每台设备仅用两个活跃方向作为保守预算起点。节点\n    # 的真实连接数仍可能更多，最终要通过同期内存压力复测，不能承诺十台设备\n    # 各有一个最大 socket 就等于所有业务的内存上限。\n    concurrent_units = devices * 2\n    pool = max(0, min(math.floor(memory * 0.60), available - reserve))\n    memory_cap = max(0, min(32 * MiB, memory // 16, pool // concurrent_units))\n    if memory_cap < MiB:\n        memory_cap = 0  # 没有至少 1 MiB 新预算时不为兜底突破保留量。\n    maximum = min(desired, memory_cap)\n    values = baseline["sysctl"]\n    rmem = parse_triplet(values["net.ipv4.tcp_rmem"])\n    wmem = parse_triplet(values["net.ipv4.tcp_wmem"])\n    # 不为满足新预算而静默降低已有最大值。已有配置超过预算时不再扩大；\n    # 算法候选仍可单独复测，内存保护会拒绝进一步恶化的窗口候选。\n    receive = max(rmem[2], maximum)\n    send = max(wmem[2], maximum)\n    within_budget = max(receive, send) <= memory_cap\n    if not within_budget:\n        receive, send = rmem[2], wmem[2]\n    candidate = {\n        "net.ipv4.tcp_rmem": " ".join(map(str, (rmem[0], rmem[1], receive))),\n        "net.ipv4.tcp_wmem": " ".join(map(str, (wmem[0], wmem[1], send))),\n        # TCP 自动调节上限和 SO_RCVBUF/SO_SNDBUF 的 core 上限是不同\n        # 控制项。core 只按本轮受 RAM 限制的目标扩大，不能用保留下来的\n        # 旧 TCP 巨大上限作为扩大依据；已有超预算 core 也只保留，不缩小。\n        "net.core.rmem_max": str(max(int(values["net.core.rmem_max"]), maximum)) if within_budget\n                             else values["net.core.rmem_max"],\n        "net.core.wmem_max": str(max(int(values["net.core.wmem_max"]), maximum)) if within_budget\n                             else values["net.core.wmem_max"],\n        "net.ipv4.tcp_moderate_rcvbuf": "1" if within_budget\n                                     else values.get("net.ipv4.tcp_moderate_rcvbuf", "1"),\n    }\n    return {"candidate": candidate, "rtt_p95_ms": rtt, "bandwidth_bps": int(bandwidth),\n            "bdp_bytes": bdp, "buffer_bytes": maximum, "memory_cap_bytes": memory_cap,\n            "memory_capped": desired > memory_cap, "devices": devices, "budget_units": concurrent_units,\n            "socket_pool_budget_bytes": pool, "rtt_by_family_ms": rtt_by_family,\n            "paths": {str(family): {"rtt_p95_ms": latency,\n                       "download_bdp_bytes": math.ceil(down * latency / 8000),\n                       "upload_bdp_bytes": math.ceil(up * latency / 8000)}\n                      for family, latency in rtt_by_family.items()},\n            "note": "BDP 是在途数据而非精确 socket 记账大小；受 RAM 约束时不能承诺填满额定链路。"\n                    "设备数只是并发预算起点；socket 缓冲不能由 Swap 承担，tcp_mem 保持原值。"}\n\n\ndef parse_triplet(value):\n    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\\s+[0-9]+\\s+[0-9]+", value.strip()):\n        raise TuneError("当前 TCP 缓冲三元组格式错误。")\n    values = list(map(int, value.split()))\n    if not 0 < values[0] <= values[1] <= values[2] <= (1 << 31) - 1:\n        raise TuneError("当前 TCP 缓冲三元组范围错误。")\n    return values\n\n\ndef swap_plan(baseline, samples, disk_free):\n    """仅根据本轮用户态内存压力与已有 Swap 决定是否补充，不调整旧 Swap。"""\n    if len(samples) < 3:\n        raise TuneError("有效内存压力样本不足，保留现有 Swap；不能声明已测得所需容量。")\n    rows = [baseline["memory"], *samples]\n    total = baseline["memory"].get("effective_total", baseline["memory"]["mem_total"])\n    minimum = min(row["mem_available"] for row in rows)\n    pressure = max(row.get("psi_some_avg10", 0) for row in rows)\n    reserve = max(64 * MiB, math.ceil(total * 0.20))\n    existing = baseline["memory"]["swap_total"]\n    if minimum >= reserve and pressure < 1.0:\n        target = existing\n        reason = "本轮短时测试未提供补充 Swap 的依据，保留现有容量；不能代表长期业务足够。"\n    else:\n        deficit = max(0, reserve - minimum)\n        used = max(row.get("swap_total", existing) - row.get("swap_free", existing) for row in rows)\n        target = min(2 * GiB, max(512 * MiB,\n                     round_mib(used + max(256 * MiB, deficit * 2 + total / 2))))\n        target = max(existing, target)\n        reason = "实测可用内存/PSI 出现压力，按缺口补充用户态 Swap；不以 Swap 代替 socket RAM。"\n    added = max(0, target - existing)\n    if added and baseline["memory"].get("cgroup_swap_max") == 0:\n        raise TuneError("当前 cgroup 禁止 Swap，保留原配置，不在宿主机盲目创建交换文件。")\n    if added and disk_free < added + max(2 * GiB, total):\n        raise TuneError("磁盘余量不足以新增 Swap 并保留系统空间；现有 Swap 未改变。")\n    return {"target_bytes": target, "existing_bytes": existing, "add_bytes": added,\n            "minimum_available_bytes": minimum, "psi_some_avg10": pressure, "reason": reason}\n\n\ndef result_matrix(results):\n    matrix = {}\n    for row in results:\n        if not row.get("success") or row.get("kind") not in CASE_KINDS:\n            raise TuneError("受测矩阵包含失败项，保留原配置。")\n        key = (row["kind"], row["family"], row.get("direction", "download"),\n               row.get("streams", 1), row.get("bitrate_bps", 0),\n               row.get("payload_bytes", 32 if row["kind"] == "ping" else 0))\n        matrix[key] = matrix.get(key, 0) + 1\n    if not matrix:\n        raise TuneError("缺少受测矩阵。")\n    return matrix\n\n\ndef score(results):\n    """按家族/方向/单流四流分别比较，不用多流掩盖单流退化。"""\n    grouped = {}\n    for result in results:\n        if result.get("kind") != "tcp":\n            continue\n        if not result.get("success"):\n            raise TuneError("TCP 测试有失败，不能自动接受候选。")\n        key = (result["family"], result["direction"], result.get("streams", 1))\n        amount = finite(result["iperf"]["receiver_bps"], "TCP 接收吞吐", 0.001, 100_000_000_000)\n        grouped.setdefault(key, []).append(amount)\n    if not grouped:\n        raise TuneError("缺少有效 TCP 吞吐样本。")\n    return {key: statistics.median(values) for key, values in grouped.items()}\n\n\ndef accepts_candidate(before, after, *, minimum_gain=1.08):\n    """任何家族/方向明显回退都拒绝，UDP 和 RTT 也有独立保护门槛。"""\n    try:\n        if result_matrix(before) != result_matrix(after):\n            return False, "复测没有覆盖相同的 TCP、UDP 与 RTT 矩阵，保留原配置。"\n        old, new = score(before), score(after)\n    except (TuneError, KeyError, TypeError, ValueError):\n        return False, "基线或复测缺少有效统计，保留原配置。"\n    if set(old) != set(new):\n        return False, "复测没有覆盖相同的双栈/方向/流数，保留原配置。"\n    ratios = [new[key] / old[key] for key in old]\n    if min(ratios) < 0.90:\n        return False, "至少一项 TCP 吞吐下降超过 10%，回滚候选。"\n    for result in after:\n        if not result.get("success"):\n            return False, "复测有失败，回滚候选。"\n        if result["kind"] == "ping":\n            peers = [row for row in before if row["kind"] == "ping" and row["family"] == result["family"]]\n            if peers and result["ping"]["p95_ms"] > max(row["ping"]["p95_ms"] for row in peers) * 1.20 + 5:\n                return False, "空载 RTT 明显上升，回滚候选。"\n        elif result["kind"] == "udp":\n            peers = [row for row in before if row["kind"] == "udp" and row["family"] == result["family"] and\n                     row["direction"] == result["direction"] and row.get("bitrate_bps") == result.get("bitrate_bps")]\n            if peers and result["iperf"]["loss_percent"] > max(row["iperf"]["loss_percent"] for row in peers) + 1:\n                return False, "UDP 丢包率明显增加，回滚候选。"\n    gain = statistics.geometric_mean(ratios)\n    if gain < minimum_gain:\n        return False, f"综合吞吐收益 {100 * (gain - 1):.1f}% 未达到 {100 * (minimum_gain - 1):.1f}%，保留原配置。"\n    return True, f"复测综合吞吐提高 {100 * (gain - 1):.1f}%，未发现受测家族/方向明显退化。"\n\n\nSOCKET_SHIM_C = r\'\'\'/* 本工具只对子进程的普通 TCP socket 显式选择算法。\n * 不更改 sysctl，不触碰业务进程，不替换内核或删除任何原生功能。\n * 显式 TCP_CONGESTION 能被被动连接继承；最终仍用 ss/iperf 核实实际算法。\n */\n#define _GNU_SOURCE\n#include <dlfcn.h>\n#include <errno.h>\n#include <netinet/in.h>\n#include <netinet/tcp.h>\n#include <stdlib.h>\n#include <string.h>\n#include <sys/socket.h>\n#include <unistd.h>\nint socket(int domain, int type, int protocol) {\n    static int (*real_socket)(int,int,int);\n    if (!real_socket) real_socket = dlsym(RTLD_NEXT, "socket");\n    if (!real_socket) { errno=ENOSYS; return -1; }\n    int fd=real_socket(domain,type,protocol);\n    const char *cc=getenv("REALITY_TUNE_CC");\n    if (fd>=0 && cc && *cc && (domain==AF_INET || domain==AF_INET6)\n        && (type & 0xf)==SOCK_STREAM && (protocol==0 || protocol==IPPROTO_TCP)) {\n        size_t n=strlen(cc);\n        /* Python 调用端只允许当前可用的算法；这里再限制标识字符和长度。 */\n        int valid=n>0 && n<=32;\n        for (size_t i=0; i<n; i++) if (!((cc[i]>=\'a\' && cc[i]<=\'z\') ||\n            (cc[i]>=\'0\' && cc[i]<=\'9\') || cc[i]==\'_\' || cc[i]==\'-\')) valid=0;\n        if (!valid || setsockopt(fd,IPPROTO_TCP,TCP_CONGESTION,cc,(socklen_t)n)<0) {\n            int saved=valid ? errno : EINVAL; close(fd); errno=saved; return -1;\n        }\n    }\n    return fd;\n}\n\'\'\'\n\n\ndef private_json(path, value):\n    """同目录原子写入并 fsync；文件/目录只让 root 访问。"""\n    path = Path(path)\n    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)\n    if path.is_symlink() or (path.exists() and not path.is_file()):\n        raise TuneError("私有测试文件不是普通文件，未覆盖其他路径。")\n    descriptor, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)\n    try:\n        os.fchmod(descriptor, 0o600)\n        with os.fdopen(descriptor, "wb") as output:\n            output.write(canonical(value) + b"\\n")\n            output.flush()\n            os.fsync(output.fileno())\n        os.replace(temporary, path)\n        if hasattr(os, "O_DIRECTORY"):\n            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)\n            try:\n                os.fsync(directory)\n            finally:\n                os.close(directory)\n    finally:\n        if os.path.exists(temporary):\n            os.unlink(temporary)\n\n\ndef memory_stats(root=Path("/")):\n    values = {}\n    for line in (root / "proc/meminfo").read_text("utf-8").splitlines():\n        match = re.fullmatch(r"([A-Za-z_()]+):\\s+([0-9]+)\\s+kB", line)\n        if match:\n            values[match.group(1)] = int(match.group(2)) * 1024\n    if "MemTotal" not in values or "MemAvailable" not in values:\n        raise TuneError("内核没有提供 MemAvailable，不能按内存压力分配 Swap。")\n    row = {"mem_total": values["MemTotal"], "mem_available": values["MemAvailable"],\n           "swap_total": values.get("SwapTotal", 0), "swap_free": values.get("SwapFree", 0),\n           "psi_some_avg10": 0.0, "psi_full_avg10": 0.0}\n    psi = root / "proc/pressure/memory"\n    if psi.is_file():\n        for line in psi.read_text("ascii").splitlines():\n            match = re.match(r"(some|full)\\s+avg10=([0-9.]+)", line)\n            if match:\n                row["psi_" + match.group(1) + "_avg10"] = float(match.group(2))\n    # 某些容器展示宿主机 MemTotal；将 cgroup v2 的实际配额纳入预算。KVM VPS\n    # 没有较小配额时沿用原值。此处只读，不更改 cgroup 或宿主机限制。\n    row["effective_total"] = row["mem_total"]\n    cgroup = root / "proc/self/cgroup"\n    if cgroup.is_file():\n        for line in cgroup.read_text("utf-8").splitlines():\n            if not line.startswith("0::"):\n                continue\n            relative = line[3:].lstrip("/")\n            if any(piece in (".", "..") for piece in relative.split("/")):\n                raise TuneError("cgroup 路径异常，未使用宿主机 RAM 计算预算。")\n            folder = root / "sys/fs/cgroup" / relative\n            for name in ("memory.max", "memory.swap.max"):\n                path = folder / name\n                if path.is_file():\n                    text = path.read_text("ascii").strip()\n                    if text != "max" and text.isdecimal():\n                        amount = int(text)\n                        if name == "memory.max":\n                            row["effective_total"] = min(row["mem_total"], amount)\n                            current = folder / "memory.current"\n                            if current.is_file():\n                                used = int(current.read_text("ascii").strip())\n                                row["mem_available"] = min(row["mem_available"], max(0, amount - used))\n                        else:\n                            row["cgroup_swap_max"] = amount\n    return row\n\n\nclass NativeBackend:\n    """原生命令和私有临时子进程；可注入 runner 供不连接 VPS 的测试。"""\n\n    def __init__(self, deployment, folder):\n        self.deployment, self.folder = deployment, Path(folder)\n        self.root = deployment.paths.root\n        self.process = None\n        self.current_case = None\n        self.samples = []\n        self.algorithms = set()\n        self.child_output = None\n        self.shim = None\n        self.stop_sample = threading.Event()\n        self.sample_thread = None\n        self.sample_failures = 0\n        self.expected_algorithm = None\n        self.guard = None\n        self.status = None\n\n    def call(self, command, *, check=True, timeout=20):\n        return self.deployment.run(command, check=check, quiet=True, timeout=timeout)\n\n    def get_sysctl(self, key):\n        if key not in SYSCTL_KEYS:\n            raise TuneError("未知 sysctl 键，未运行命令。")\n        return " ".join(self.call(["sysctl", "-n", key]).stdout.split())\n\n    def baseline(self):\n        available = self.call(["sysctl", "-n", "net.ipv4.tcp_available_congestion_control"]).stdout.split()\n        if any(not re.fullmatch(r"[a-z0-9_-]{1,32}", item) for item in available):\n            raise TuneError("可用算法列表不兼容。")\n        values = {key: self.get_sysctl(key) for key in SYSCTL_KEYS}\n        parse_triplet(values["net.ipv4.tcp_rmem"])\n        parse_triplet(values["net.ipv4.tcp_wmem"])\n        qdiscs = self.call(["tc", "-j", "qdisc", "show"], check=False)\n        try:\n            actual_qdisc = json.loads(qdiscs.stdout) if qdiscs.returncode == 0 else []\n        except ValueError:\n            actual_qdisc = []\n        return {"kernel": self.call(["uname", "-r"]).stdout.strip(), "available_algorithms": available,\n                "sysctl": values, "memory": memory_stats(self.root), "actual_qdisc": actual_qdisc}\n\n    def compile_shim(self, available):\n        compiler = shutil.which("cc") or shutil.which("gcc")\n        if not compiler:\n            return False\n        source, target = self.folder / "tcp-socket.c", self.folder / "tcp-socket.so"\n        source.write_text(SOCKET_SHIM_C, "utf-8")\n        source.chmod(0o600)\n        result = self.call([compiler, "-shared", "-fPIC", "-O2", "-Wall", "-Wextra", "-Werror",\n                            "-o", str(target), str(source), "-ldl"], check=False)\n        if result.returncode != 0 or not target.is_file():\n            return False\n        target.chmod(0o700)\n        # 不启动网络服务：普通 socket 的 getsockopt 先证明显式选择生效。\n        script = "import socket; s=socket.socket(); print(s.getsockopt(socket.IPPROTO_TCP,socket.TCP_CONGESTION,32).split(b\'\\\\0\')[0].decode())"\n        for algorithm in available:\n            if algorithm not in ("bbr", "cubic"):\n                continue\n            env = dict(os.environ, LD_PRELOAD=str(target), REALITY_TUNE_CC=algorithm)\n            checked = subprocess.run(["python3", "-B", "-c", script], env=env, text=True,\n                                     capture_output=True, timeout=10)\n            if checked.returncode or checked.stdout.strip() != algorithm:\n                return False\n        self.shim = target\n        return True\n\n    def addresses(self):\n        rows = json.loads(self.call(["ip", "-j", "address", "show"]).stdout)\n        result = []\n        for interface in rows:\n            if "UP" not in interface.get("flags", []):\n                continue\n            for info in interface.get("addr_info", []):\n                try:\n                    address = ipaddress.ip_address(info.get("local", ""))\n                except ValueError:\n                    continue\n                if address.is_global and not info.get("temporary") and str(address) not in result:\n                    result.append(str(address))\n        return sorted(result, key=lambda text: (ipaddress.ip_address(text).version, text))\n\n    def choose_port(self, family):\n        kind = socket.AF_INET6 if family == 6 else socket.AF_INET\n        with socket.socket(kind, socket.SOCK_STREAM) as listener:\n            if family == 6:\n                listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)\n            listener.bind(("::" if family == 6 else "0.0.0.0", 0))\n            return listener.getsockname()[1]\n\n    def begin_sampling(self):\n        self.stop_sample.clear()\n\n        def sample():\n            while not self.stop_sample.wait(1):\n                try:\n                    self.samples.append(memory_stats(self.root))\n                    process, case = self.process, self.current_case\n                    if process and case and case["kind"] == "tcp":\n                        found = self.call(["ss", "-tinp", "( sport = :" + str(case["port"]) + " )"], check=False)\n                        owned = False\n                        for line in found.stdout.splitlines():\n                            if "pid=" in line:\n                                owned = re.search(r"\\bpid=" + str(process.pid) + r"\\b", line) is not None\n                            elif owned:\n                                match = re.match(r"\\s*([a-z0-9_-]+)\\s+wscale:", line)\n                                if match:\n                                    self.algorithms.add(match.group(1))\n                except (OSError, ValueError, TuneError, subprocess.SubprocessError, RuntimeError):\n                    # 不把缺失样本当成「没有压力」。最终内存保护/Swap 规划会\n                    # 检查失败计数，不能在读数失效时自动保存候选。\n                    self.sample_failures += 1\n\n        self.sample_thread = threading.Thread(target=sample, name="network-tune-sampler", daemon=True)\n        self.sample_thread.start()\n\n    def prepare(self, case):\n        case["port"] = self.choose_port(case["family"])\n        if self.status:\n            self.status(copy.deepcopy(case))\n        if case["kind"] == "ping":\n            return\n        self.finish_process()\n        self.current_case = copy.deepcopy(case)\n        self.algorithms = set()\n        stdout_path = self.folder / (case["id"] + "-server.json")\n        stderr_path = self.folder / (case["id"] + "-server.err")\n        self.child_output = stdout_path\n        env = dict(os.environ)\n        if case["kind"] == "tcp" and self.shim and case["algorithm"]:\n            env.update(LD_PRELOAD=str(self.shim), REALITY_TUNE_CC=case["algorithm"])\n        with stdout_path.open("wb") as output, stderr_path.open("wb") as error:\n            stdout_path.chmod(0o600)\n            stderr_path.chmod(0o600)\n            # prctl 的 parent-death signal 由新 Python 子进程设置后 exec iperf，\n            # 不使用多线程父进程中的 preexec_fn。即使主程序在登记 PID 前被\n            # SIGKILL，临时 iperf 仍随父进程退出，不遗留后台测速服务。\n            wrapper = ("import ctypes,os,sys; p=int(sys.argv[1]); "\n                       "c=ctypes.CDLL(None,use_errno=True); "\n                       "ok=c.prctl(1,15,0,0,0)==0 and os.getppid()==p; "\n                       "sys.exit(70) if not ok else os.execvp(sys.argv[2],sys.argv[2:])")\n            command = ["python3", "-B", "-c", wrapper, str(os.getpid()), "iperf3", "-s", "-1",\n                       "-p", str(case["port"]), "-B", case["address"], "-J", "--forceflush",\n                       "-6" if case["family"] == 6 else "-4"]\n            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,\n                stdout=output, stderr=error, env=env, start_new_session=True)\n        if self.guard:\n            self.guard.track_child(self.process.pid)\n        deadline = time.monotonic() + 5\n        while time.monotonic() < deadline:\n            if self.process.poll() is not None:\n                raise TuneError("临时 iperf 服务启动失败，未改变全机算法。")\n            listen = self.call(["ss", "-H", "-lntp", "-6" if case["family"] == 6 else "-4"], check=False)\n            if any(re.search(r"\\bpid=" + str(self.process.pid) + r"\\b", row) and\n                   re.search(r":" + str(case["port"]) + r"\\s", row) for row in listen.stdout.splitlines()):\n                return\n            time.sleep(0.05)\n        raise TuneError("没有确认临时 iperf 监听，未向客户端下发测试。")\n\n    def complete(self, result):\n        if self.current_case and self.process:\n            case = self.current_case\n            try:\n                self.process.wait(timeout=5 if result.get("success") else 0.1)\n            except subprocess.TimeoutExpired:\n                self.finish_process()\n                result["success"] = False\n                result["error"] = "服务端未按期结束，结果不可用于调优。"\n            if self.child_output and self.child_output.is_file() and self.child_output.stat().st_size <= MAX_BODY:\n                try:\n                    server = json.loads(self.child_output.read_text("utf-8"))\n                    end = server.get("end", {})\n                    name = ("sender_tcp_congestion" if case["direction"] == "download"\n                            else "receiver_tcp_congestion")\n                    # 另一个字段表示 Windows 对端算法，不能混入 VPS 的证据。\n                    if isinstance(end.get(name), str):\n                        self.algorithms.add(end[name])\n                    if server.get("error") or not isinstance(end, dict):\n                        raise TuneError("服务端 iperf 结果不可用。")\n                    role = "sender" if case["direction"] == "download" else "receiver"\n                    # 服务端 reverse 模式的 sum_received 可能只是零值占位，\n                    # 而客户端已交换到真实接收统计。只核验 VPS 本地角色：\n                    # download=sum_sent，upload=sum_received；不能强求两个\n                    # 端点的服务端 JSON 都有有效 sum_received。\n                    local = end.get("sum_sent" if role == "sender" else "sum_received")\n                    if isinstance(local, dict) and "bits_per_second" in local:\n                        actual = finite(local["bits_per_second"], "本机吞吐", 0.001,\n                                        100_000_000_000)\n                        submitted = result.get("iperf", {}).get(role + "_bps", 0)\n                        if result.get("success") and abs(actual - submitted) > max(1000, actual * 0.10):\n                            raise TuneError("两端同一角色的吞吐统计不一致。")\n                        result["server_local_bps"] = actual\n                        result["server_local_role"] = role\n                    else:\n                        raise TuneError("服务端没有有效的本地角色统计。")\n                    result["server_result_verified"] = True\n                except (TuneError, ValueError, KeyError, TypeError, AttributeError):\n                    result["success"] = False\n                    result["error"] = "两端 iperf 统计无法核实，结果不可用于调优。"\n                    result["server_result_verified"] = False\n            else:\n                result["success"] = False\n                result["error"] = "服务端 iperf 统计缺失，结果不可用于调优。"\n            result["server_algorithms"] = sorted(self.algorithms)\n            expected = case["algorithm"] or self.expected_algorithm\n            result["algorithm_verified"] = bool(expected) and self.algorithms == {expected}\n        self.finish_process()\n        return result\n\n    def finish_process(self):\n        process, self.process = self.process, None\n        if process and process.poll() is None:\n            process.terminate()\n            try:\n                process.wait(timeout=3)\n            except subprocess.TimeoutExpired:\n                process.kill()\n                process.wait(timeout=3)\n        if process and self.guard:\n            try:\n                self.guard.untrack_child(process.pid)\n            except TuneError:\n                # 看门狗到期后账本可能已恢复，进程仍须完成准确清理。\n                pass\n        self.current_case = None\n\n    def close(self):\n        self.stop_sample.set()\n        if self.sample_thread:\n            self.sample_thread.join(timeout=3)\n        self.finish_process()\n\n\nclass SessionController:\n    """服务端决定测试参数；客户端只能完成当前任务或取消。"""\n\n    def __init__(self, backend, *, clock=time.time, lifetime=MAX_SESSION_SECONDS):\n        self.backend, self.clock = backend, clock\n        self.secret, self.session_id = secrets.token_bytes(32), secrets.token_hex(16)\n        self.auth = Authenticator(self.secret, self.session_id, clock=clock, lifetime=lifetime)\n        self.condition = threading.Condition()\n        self.client = None\n        self.client_peer = None\n        self.queue, self.active = [], None\n        self.results, self.result_hashes = {}, {}\n        self.finished = False\n        self.aborted = False\n        self.failure = None\n        self.summary = {}\n        self.active_deadline = None\n        self.preparing = False\n        self.done_delivered = threading.Event()\n\n    def bootstrap(self, endpoints):\n        return base64.urlsafe_b64encode(canonical({"protocol": PROTOCOL, "session_id": self.session_id,\n            "secret": self.secret.hex(), "endpoints": endpoints, "expires_unix": int(self.auth.expires)})).rstrip(b"=").decode()\n\n    def join(self, value, peer):\n        if (not isinstance(value, dict) or value.get("protocol") != PROTOCOL or\n                value.get("session_id") != self.session_id or not isinstance(value.get("client"), dict)):\n            raise TuneError("客户端协议不匹配。")\n        client = value["client"]\n        if (client.get("platform") != "windows" or not isinstance(client.get("iperf_version"), str) or\n                not client["iperf_version"] or len(client["iperf_version"]) > 512 or\n                not isinstance(client.get("ipv4"), bool) or not isinstance(client.get("ipv6"), bool) or\n                client.get("direct_confirmed") is not True):\n            raise TuneError("客户端工具或直连状态未确认。")\n        with self.condition:\n            if self.client is not None and (self.client != client or self.client_peer != peer):\n                raise TuneError("会话已绑定另一客户端，拒绝重新绑定。")\n            self.client, self.client_peer = copy.deepcopy(client), peer\n            self.condition.notify_all()\n        return {"ok": True, "protocol": PROTOCOL, "session_id": self.session_id}\n\n    def next(self):\n        with self.condition:\n            if not self.client:\n                raise TuneError("请先完成已认证的客户端登记。")\n            if self.aborted or self.failure:\n                return {"state": "error", "message": self.failure or "测试已取消。"}\n            if self.finished:\n                return {"state": "done", "summary": self.summary}\n            # 测试服务由持久的 run_phase 协调线程准备。Linux PDEATHSIG 绑定的\n            # 「父亲」是创建子进程的线程；若在短命 HTTP 线程 Popen，响应结束\n            # 会让 iperf 被误杀，不能把 prepare 放在 next 的 HTTP 调用栈。\n            if self.active:\n                return {"state": "case", "case": copy.deepcopy(self.active)}\n            return {"state": "wait", "retry_after_ms": 1000}\n\n    def submit(self, value):\n        with self.condition:\n            if not isinstance(value, dict):\n                raise TuneError("结果必须为对象。")\n            task_id = value.get("id")\n            value_hash = digest(canonical(value))\n            if task_id in self.result_hashes:\n                if self.result_hashes[task_id] != value_hash:\n                    raise TuneError("同一任务重复上报了不同结果，未继续。")\n                return {"ok": True, "duplicate": True}\n            if self.active is None or task_id != self.active["id"]:\n                raise TuneError("结果不是当前已下发任务。")\n            result = validate_result(value, self.active, self.session_id)\n            result.update(phase=self.active["phase"], streams=self.active["streams"],\n                          bitrate_bps=self.active["bitrate_bps"], algorithm=self.active["algorithm"],\n                          payload_bytes=self.active["payload_bytes"], case_seconds=self.active["seconds"],\n                          case_omit=self.active["omit"], server_address=self.active["address"],\n                          server_port=self.active["port"])\n            result = self.backend.complete(result)\n            self.results[task_id], self.result_hashes[task_id] = result, value_hash\n            self.active = None\n            self.active_deadline = None\n            self.condition.notify_all()\n        return {"ok": True}\n\n    def run_phase(self, cases, *, timeout=15 * 60):\n        ids = [case["id"] for case in cases]\n        if len(set(ids)) != len(ids):\n            raise TuneError("本轮任务 ID 重复。")\n        with self.condition:\n            if self.active or self.queue or self.preparing:\n                raise TuneError("上一阶段尚未结束，不能覆盖任务。")\n            if any(task_id in self.results for task_id in ids):\n                raise TuneError("任务 ID 已经完成，不能再次使用。")\n            self.queue = [validate_case(case) for case in cases]\n            self.condition.notify_all()\n            deadline = time.monotonic() + timeout\n        while True:\n            with self.condition:\n                if not self.queue:\n                    break\n                if self.aborted or self.failure or self.clock() > self.auth.expires:\n                    raise TuneError(self.failure or "测试取消或一次性会话到期。")\n                active = self.queue.pop(0)\n                self.preparing = True\n            try:\n                # 本方法的线程从准备开始一直活到结果收齐，确保 PR_SET_PDEATHSIG\n                # 不会因某个 HTTP 请求线程正常结束而杀掉待测监听。\n                self.backend.prepare(active)\n            except Exception:\n                with self.condition:\n                    self.preparing = False\n                    self.failure = "临时测试服务准备失败，未下发错误参数。"\n                    self.condition.notify_all()\n                raise TuneError(self.failure) from None\n            with self.condition:\n                self.preparing = False\n                if self.aborted or self.failure or self.clock() > self.auth.expires:\n                    raise TuneError(self.failure or "测试取消或一次性会话到期。")\n                self.active = active\n                self.active_deadline = time.monotonic() + (active["count"] * 2 + 30\n                        if active["kind"] == "ping" else active["seconds"] + active["omit"] + 45)\n                self.condition.notify_all()\n                while self.active:\n                    if self.aborted or self.failure or self.clock() > self.auth.expires:\n                        raise TuneError(self.failure or "测试取消或一次性会话到期。")\n                    if time.monotonic() > deadline or time.monotonic() > self.active_deadline:\n                        raise TuneError("客户端测试超时，原配置/候选将保持或回滚。")\n                    self.condition.wait(timeout=1)\n        return [copy.deepcopy(self.results[task_id]) for task_id in ids]\n\n    def abort(self, value=None):\n        with self.condition:\n            self.aborted = True\n            self.condition.notify_all()\n        return {"ok": True}\n\n    def done(self, summary):\n        with self.condition:\n            self.summary = copy.deepcopy(summary)\n            self.finished = True\n            self.condition.notify_all()\n\n\nclass ControlHandler(BaseHTTPRequestHandler):\n    """只接受小型 JSON 和四条固定路径；不把请求体、签名或 secret 写日志。"""\n    server_version = "Network-Tune"\n    sys_version = ""\n    protocol_version = "HTTP/1.0"\n\n    def log_message(self, *_):\n        pass\n\n    def setup(self):\n        self.request.settimeout(10)\n        super().setup()\n\n    def do_GET(self):\n        self.handle_api()\n\n    def do_POST(self):\n        self.handle_api()\n\n    def handle_api(self):\n        controller = self.server.controller\n        status, nonce = 200, self.headers.get("X-RT-Nonce", "")\n        try:\n            raw_length = self.headers.get("Content-Length", "0")\n            if not re.fullmatch(r"0|[1-9][0-9]{0,7}", raw_length) or int(raw_length) > MAX_BODY:\n                raise TuneError("控制请求体超过上限。")\n            if self.headers.get("Transfer-Encoding"):\n                raise TuneError("不接受分块控制请求。")\n            deadline = time.monotonic() + 10\n            chunks, remaining = [], int(raw_length)\n            while remaining:\n                budget = deadline - time.monotonic()\n                if budget <= 0:\n                    raise TuneError("控制请求整体读取超时。")\n                if hasattr(self, "request"):\n                    self.request.settimeout(budget)\n                reader = getattr(self.rfile, "read1", self.rfile.read)\n                chunk = reader(min(65536, remaining))\n                if not chunk:\n                    break\n                chunks.append(chunk)\n                remaining -= len(chunk)\n            body = b"".join(chunks)\n            if len(body) != int(raw_length):\n                raise TuneError("控制请求体未完整到达。")\n            nonce = controller.auth.verify(self.command, self.path, self.headers, body)\n            if self.command == "GET" and self.path == "/api/v1/next" and not body:\n                output = controller.next()\n            elif self.command == "POST" and self.path != "/api/v1/next":\n                value = json.loads(body.decode("utf-8"))\n                if not isinstance(value, dict):\n                    raise TuneError("控制 JSON 顶层必须是对象。")\n                if self.path == "/api/v1/join":\n                    output = controller.join(value, self.client_address[0])\n                elif self.path == "/api/v1/result":\n                    output = controller.submit(value)\n                elif self.path == "/api/v1/abort":\n                    if value.get("protocol") != PROTOCOL or value.get("session_id") != controller.session_id:\n                        raise TuneError("取消请求不是当前会话。")\n                    output = controller.abort(value)\n                else:\n                    raise TuneError("控制方法与路径不匹配。")\n            else:\n                raise TuneError("控制方法与路径不匹配。")\n            output = dict(output, protocol=PROTOCOL, session_id=controller.session_id)\n        except (TuneError, ValueError, UnicodeError, RecursionError) as error:\n            status = 409 if isinstance(error, TuneError) else 400\n            output = {"protocol": PROTOCOL, "session_id": controller.session_id, "state": "error",\n                      "message": str(error) if isinstance(error, TuneError) else "控制 JSON 无效。"}\n        except (OSError, KeyError, TypeError):\n            status = 500\n            output = {"state": "error", "message": "控制请求处理失败，未输出原始请求。"}\n        payload, stamp = canonical(output), int(controller.clock())\n        self.send_response(status)\n        self.send_header("Content-Type", "application/json; charset=utf-8")\n        self.send_header("Content-Length", str(len(payload)))\n        self.send_header("Cache-Control", "no-store")\n        self.send_header("X-RT-Time", str(stamp))\n        if HEX32.fullmatch(nonce):\n            self.send_header("X-RT-Nonce", nonce)\n            self.send_header("X-RT-Signature", response_signature(controller.secret, nonce, status, stamp, payload))\n        self.end_headers()\n        self.wfile.write(payload)\n        self.wfile.flush()\n        if status == 200 and output.get("state") == "done":\n            controller.done_delivered.set()\n\n\nclass ControlServer(ThreadingHTTPServer):\n    daemon_threads = True\n    block_on_close = False\n    request_queue_size = 16\n\n    def __init__(self, family, port, controller):\n        self.address_family = socket.AF_INET6 if family == 6 else socket.AF_INET\n        self.controller = controller\n        self.capacity = threading.BoundedSemaphore(16)\n        self.connections = set()\n        self.connection_lock = threading.Lock()\n        super().__init__(("::" if family == 6 else "0.0.0.0", port), ControlHandler, bind_and_activate=False)\n        if family == 6:\n            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)\n        self.server_bind()\n        self.server_activate()\n\n    def process_request(self, request, client_address):\n        if not self.capacity.acquire(blocking=False):\n            self.shutdown_request(request)\n            return\n        try:\n            super().process_request(request, client_address)\n        except Exception:\n            self.capacity.release()\n            raise\n\n    def process_request_thread(self, request, client_address):\n        try:\n            super().process_request_thread(request, client_address)\n        finally:\n            self.capacity.release()\n\n    def get_request(self):\n        request, address = super().get_request()\n        with self.connection_lock:\n            self.connections.add(request)\n        return request, address\n\n    def shutdown_request(self, request):\n        try:\n            super().shutdown_request(request)\n        finally:\n            with self.connection_lock:\n                self.connections.discard(request)\n\n    def close_connections(self):\n        """关闭本轮已经接受的 socket，清理时不只关闭新连接的 listener。"""\n        with self.connection_lock:\n            current = tuple(self.connections)\n        for request in current:\n            try:\n                request.shutdown(socket.SHUT_RDWR)\n            except OSError:\n                pass\n\n\ndef process_start(pid, root=Path("/")):\n    """PID 加 /proc 的 starttime 一起识别，防止 PID 重用后误杀业务进程。"""\n    try:\n        text = (root / "proc" / str(pid) / "stat").read_text("ascii")\n        # comm 字段可以含空格和括号，不能直接对整行 split。\n        fields = text[text.rfind(")") + 2:].split()\n        # zombie 已没有可运行的代码或活动 listener，不能因为尚待父进程\n        # waitpid 就把它误报成清理失败；看门狗也应把 zombie 父进程视为死亡。\n        return None if fields[0] in ("Z", "X") else fields[19]\n    except (OSError, IndexError):\n        return None\n\n\ndef sysctl_value(key, value):\n    """允许恢复原值，但仅写入显式 allowlist 中的原生参数。"""\n    if key not in SYSCTL_KEYS or not isinstance(value, str):\n        raise TuneError("sysctl 候选包含未知字段。")\n    value = " ".join(value.split())\n    if key in ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem"):\n        parse_triplet(value)\n    elif key in ("net.ipv4.tcp_congestion_control", "net.core.default_qdisc"):\n        if not re.fullmatch(r"[a-z0-9_-]{1,32}", value):\n            raise TuneError("sysctl 算法/队列标识无效。")\n    elif not value.isdecimal() or int(value) > (1 << 31) - 1:\n        raise TuneError("sysctl 数值无效。")\n    return value\n\n\ndef safe_directory(path, mode=0o700):\n    """检查祖先目录，拒绝沿符号链接创建私有账本/临时文件。"""\n    path = Path(path)\n    for ancestor in (*reversed(path.parents), path):\n        if ancestor.is_symlink() or (ancestor.exists() and not ancestor.is_dir()):\n            raise TuneError("私有测试目录存在符号链接或非目录，未写入。")\n    path.mkdir(parents=True, exist_ok=True, mode=mode)\n    path.chmod(mode)\n    return path\n\n\ndef operation_history_host(deployment):\n    """仅接受调用者明确挂载的历史接口；直接隔离夹具保持原有行为。\n\n    独立 Persistence/Swap 单元测试通常没有 history_host，此时不导入管理器，\n    不创建新的永久历史。正式入口一旦挂载接口，就必须完整可用；不能因为\n    缺少备份核心而静默继续真正的持久修改。\n    """\n    host = getattr(deployment, "history_host", None)\n    if host is None:\n        return None\n    if any(not callable(getattr(host, name, None)) for name in\n           ("prepare_network_operation", "begin_host_operation", "backup_module")):\n        raise TuneError("网络操作历史接口不完整，未继续持久修改。")\n    return host\n\n\ndef begin_network_history(deployment):\n    """最早持久修改边界惰性落盘；同一轮的 sysctl/Swap 共用一条记录。"""\n    host = operation_history_host(deployment)\n    return host.begin_host_operation(deployment.paths) if host is not None else None\n\n\ndef new_native_backup(deployment, folder):\n    """只创建直属新空目录，立即认领后再写材料，不接管已有空目录。\n\n    claim_current_artifact 使用统一备份核心的当前操作 ContextVar。没有该\n    上下文时保持原生备份行为；有上下文而认领失败则停止，不能回退成未\n    受保护的材料目录。父路径检查先于 mkdir，拒绝沿链接创建文件。\n    """\n    folder = Path(folder)\n    host = operation_history_host(deployment)\n    claim = None\n    if host is not None:\n        module = host.backup_module()\n        claim = getattr(module, "claim_current_artifact", None)\n        if not callable(claim):\n            raise TuneError("备份核心缺少原生材料认领接口，未创建备份目录。")\n    for ancestor in (*reversed(folder.parents), folder):\n        if ancestor.is_symlink() or (ancestor.exists() and not ancestor.is_dir()):\n            raise TuneError("原生备份路径存在链接或非目录，未创建材料。")\n    folder.mkdir(parents=True, mode=0o700, exist_ok=False)\n    folder.chmod(0o700)\n    if claim is not None:\n        claim(folder)\n    return folder\n\n\ndef file_version(path, maximum=1024 * 1024):\n    """在同一 fd 上获取字节与元数据，再复核路径仍指向同一版本。"""\n    path = Path(path)\n    if any(ancestor.is_symlink() for ancestor in (*path.parents, path)):\n        raise TuneError("配置路径含符号链接，停止使用快照。")\n    if not path.exists():\n        return None, None, None\n    if not path.is_file():\n        raise TuneError("配置目标不是普通文件。")\n    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))\n    with os.fdopen(descriptor, "rb") as source:\n        before = os.fstat(source.fileno())\n        body = source.read(maximum + 1)\n        after = os.fstat(source.fileno())\n    latest = path.stat()\n    signature = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,\n                               stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)\n    if signature(before) != signature(after) or signature(after) != signature(latest):\n        raise TuneError("配置文件在读取过程中变化，停止使用不一致快照。")\n    if len(body) > maximum:\n        raise TuneError("配置文件过大，停止自动合并。")\n    return body, after, (digest(body), *signature(after))\n\n\ndef atomic_bytes(path, value, *, mode=0o600, uid=None, gid=None):\n    path = Path(path)\n    if any(ancestor.is_symlink() for ancestor in path.parents):\n        raise TuneError("配置祖先目录含符号链接，未写入。")\n    if path.is_symlink() or (path.exists() and not path.is_file()):\n        raise TuneError("配置目标不是普通文件，未覆盖。")\n    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)\n    try:\n        os.fchmod(fd, mode)\n        if uid is not None and hasattr(os, "fchown"):\n            os.fchown(fd, uid, gid)\n        with os.fdopen(fd, "wb") as output:\n            output.write(value)\n            output.flush()\n            os.fsync(output.fileno())\n        os.replace(name, path)\n        if hasattr(os, "O_DIRECTORY"):\n            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)\n            try:\n                os.fsync(fd)\n            finally:\n                os.close(fd)\n    finally:\n        if os.path.exists(name):\n            os.unlink(name)\n\n\n# 独立看门狗只执行本工具固定的恢复逻辑，不接收客户端命令。它不继承 SSH\n# 会话或终端：父进程被 SIGKILL、SSH 断线、心跳停滞或 45 分钟到期时，仍能\n# 按「当前值等于本轮候选」恢复。发现管理员新值时保留新值并记为未覆盖。\n# 以下源码随安装器公开，避免依赖不可审查的后台二进制。\nWATCHDOG_SOURCE = r\'\'\'\nimport base64,fcntl,hashlib,json,os,pathlib,re,shutil,signal,stat,subprocess,sys,tempfile,time\nfolder=pathlib.Path(sys.argv[1])\nroot=pathlib.Path(sys.argv[2])\nexpected=root/"run/reality-site"\nif folder.is_symlink() or folder.parent.resolve()!=expected.resolve() or not folder.name.startswith("network-tune-"):\n    raise SystemExit(70)\nif folder.stat().st_uid!=os.getuid() or stat.S_IMODE(folder.stat().st_mode)&0o077:\n    raise SystemExit(70)\njournal=folder/"transaction.json"\nheartbeat=folder/"heartbeat"\nlock=folder/"transaction.lock"\nallowed={"net.ipv4.tcp_congestion_control","net.core.default_qdisc","net.ipv4.tcp_rmem",\n         "net.ipv4.tcp_wmem","net.core.rmem_max","net.core.wmem_max",\n         "net.ipv4.tcp_moderate_rcvbuf","net.ipv4.tcp_slow_start_after_idle","vm.swappiness"}\ndef read():\n    if journal.is_symlink() or journal.stat().st_size>2097152:\n        raise ValueError("journal")\n    return json.loads(journal.read_text("utf-8"))\ndef atomic(path,body,mode=0o600,uid=None,gid=None):\n    if any(p.is_symlink() for p in (*path.parents,path)) or (path.exists() and not path.is_file()):\n        return False\n    fd,name=tempfile.mkstemp(prefix="."+path.name+".",dir=path.parent)\n    try:\n        os.fchmod(fd,mode)\n        if uid is not None:\n            os.fchown(fd,uid,gid)\n        with os.fdopen(fd,"wb") as out:\n            out.write(body);out.flush();os.fsync(out.fileno())\n        os.replace(name,path)\n        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)\n        try:os.fsync(fd)\n        finally:os.close(fd)\n        return True\n    finally:\n        if os.path.exists(name):os.unlink(name)\ndef start(pid):\n    try:\n        text=(root/"proc"/str(pid)/"stat").read_text("ascii")\n        fields=text[text.rfind(")")+2:].split()\n        return None if fields[0] in ("Z","X") else fields[19]\n    except (OSError,IndexError):return None\ndef command(args):\n    return subprocess.run(args,capture_output=True,text=True,timeout=10,\n                          env=dict(os.environ,LC_ALL="C"))\ndef recover(data):\n    outcomes=[]\n    if data.get("status") not in ("committed","closed") and not data.get("network_committed"):\n        for entry in reversed(data.get("files",[])):\n            try:\n                path=pathlib.Path(entry["path"])\n                if path!=root/"etc/sysctl.d/99-bbr-direct.conf":\n                    outcomes.append({"file":"invalid","restored":False});continue\n                if any(p.is_symlink() for p in (*path.parents,path)) or not path.is_file():\n                    outcomes.append({"file":str(path),"restored":False});continue\n                current=path.read_bytes()\n                if hashlib.sha256(current).hexdigest()!=entry["after_sha256"]:\n                    outcomes.append({"file":str(path),"external_change":True});continue\n                if entry["before_b64"] is None:\n                    path.unlink()\n                    restored=not path.exists()\n                else:\n                    original=base64.b64decode(entry["before_b64"])\n                    restored=atomic(path,original,entry["mode"],entry["uid"],entry["gid"])\n                    restored=restored and path.is_file() and path.read_bytes()==original\n                outcomes.append({"file":str(path),"restored":restored})\n            except (OSError,ValueError,KeyError,TypeError):\n                # 某个配置恢复失败不能阻断所有内核参数恢复。\n                outcomes.append({"file":entry.get("path","invalid"),"restored":False})\n        for key,entry in reversed(list(data.get("keys",{}).items())):\n            if entry.get("attempted") is not True:\n                continue\n            if key not in allowed or not all(isinstance(entry.get(k),str) and\n                    re.fullmatch(r"[a-z0-9_ -]{1,128}",entry[k]) for k in ("before","candidate")):\n                outcomes.append({"key":"invalid","restored":False});continue\n            try:\n                current=command(["sysctl","-n",key])\n                value=" ".join(current.stdout.split())\n                if current.returncode:\n                    outcomes.append({"key":key,"restored":False});continue\n                if value==entry["before"]:\n                    outcomes.append({"key":key,"restored":True});continue\n                if value!=entry["candidate"]:\n                    outcomes.append({"key":key,"external_change":True});continue\n                changed=command(["sysctl","-w",key+"="+entry["before"]])\n                verified=command(["sysctl","-n",key])\n                outcomes.append({"key":key,"restored":changed.returncode==0 and\n                                 " ".join(verified.stdout.split())==entry["before"]})\n            except (OSError,subprocess.SubprocessError):\n                outcomes.append({"key":key,"restored":False})\n    # 只杀由本次 Popen 登记、且 starttime 未变的进程，绝不 pkill / killall。\n    remaining=[]\n    for child in data.get("children",[]):\n        pid=child.get("pid");birth=child.get("start")\n        if not isinstance(pid,int) or pid<=1 or not isinstance(birth,str) or start(pid)!=birth:\n            continue\n        try:\n            os.kill(pid,signal.SIGTERM)\n            deadline=time.monotonic()+3\n            while time.monotonic()<deadline and start(pid)==birth:time.sleep(0.05)\n            if start(pid)==birth:\n                os.kill(pid,signal.SIGKILL)\n                deadline=time.monotonic()+1\n                while time.monotonic()<deadline and start(pid)==birth:time.sleep(0.05)\n            cleaned=start(pid)!=birth\n        except ProcessLookupError:cleaned=True\n        except OSError:cleaned=False\n        outcomes.append({"child":pid,"restored":cleaned})\n        if not cleaned:remaining.append(child)\n    data["children"]=remaining\n    pending=any(not row.get("restored") and not row.get("external_change") for row in outcomes)\n    data["status"]="recovery_pending" if pending else "recovered"\n    data["recovery"]=outcomes\n    atomic(journal,json.dumps(data,ensure_ascii=False,separators=(",",":")).encode()+b"\\n")\n    return outcomes\natomic(folder/"watchdog.ready",b"ready\\n")\nwhile True:\n    try:\n        data=read()\n        if data.get("status")=="closed":break\n        alive=start(data["parent_pid"])==data["parent_start"]\n        stale=time.time()-heartbeat.stat().st_mtime>60\n        expired=time.time()>data["expires_unix"]\n        if not alive or stale or expired:\n            with lock.open("a+b") as handle:\n                fcntl.flock(handle,fcntl.LOCK_EX)\n                data=read()\n                if data.get("status")!="closed":\n                    recover(data)\n            if not alive and data.get("status")=="recovered":\n                # shutil 的 Linux 实现避免沿目录中的符号链接递归删除。\n                if folder.parent.resolve()==expected.resolve() and not folder.is_symlink():\n                    shutil.rmtree(folder)\n            break\n        time.sleep(1)\n    except (OSError,ValueError,KeyError,TypeError):\n        # 账本不可读时不可构造恢复参数。保留目录，主程序会因看门狗退出而停止。\n        break\n\'\'\'\n\n\nclass RuntimeTransaction:\n    """运行值、持久配置与独立看门狗共用的原子账本。"""\n\n    def __init__(self, backend, folder, baseline, *, start_watchdog=True):\n        self.backend, self.folder, self.root = backend, Path(folder), backend.root\n        self.original = copy.deepcopy(baseline["sysctl"])\n        self.journal = self.folder / "transaction.json"\n        self.lock = self.folder / "transaction.lock"\n        self.heartbeat = self.folder / "heartbeat"\n        self.stop = threading.Event()\n        self.heart_thread = None\n        self.watcher = None\n        self.closed = False\n        self.mutex = threading.RLock()\n        lease = self.root / "run/lock/reality-site-network-tune.lock"\n        if any(ancestor.is_symlink() for ancestor in (*lease.parents, lease)):\n            raise TuneError("实例调优锁路径含符号链接，未启动事务。")\n        lease.parent.mkdir(parents=True, exist_ok=True)\n        self.lease = lease.open("a+b")\n        os.chmod(lease, 0o600)\n        if fcntl:\n            try:\n                fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)\n            except OSError:\n                self.lease.close()\n                raise TuneError("本 VPS 已有测绘/恢复事务运行，请等待该事务完成。") from None\n        for sibling in self.folder.parent.glob("network-tune-*"):\n            old = sibling / "transaction.json"\n            if sibling == self.folder or sibling.is_symlink() or not old.is_file() or old.is_symlink():\n                continue\n            try:\n                if old.stat().st_size <= MAX_BODY and json.loads(old.read_text("utf-8")).get("status") == "recovery_pending":\n                    self.lease.close()\n                    raise TuneError("本 VPS 存在未完成的恢复账本：" + str(old) + "；先核对原生恢复失败原因。")\n            except (ValueError, AttributeError):\n                self.lease.close()\n                raise TuneError("旧调优账本不可核实，停止新增事务。") from None\n        self.data = {"schema": 1, "parent_pid": os.getpid(),\n                     "parent_start": process_start(os.getpid(), self.root),\n                     "expires_unix": int(time.time() + MAX_SESSION_SECONDS),\n                     "status": "measuring", "keys": {}, "files": [], "children": []}\n        private_json(self.journal, self.data)\n        atomic_bytes(self.heartbeat, b"active\\n")\n        atomic_bytes(self.lock, b"")\n        if start_watchdog:\n            if fcntl is None or not self.data["parent_start"]:\n                raise TuneError("不能建立原生进程身份/文件锁，未试用 sysctl。")\n            self.watcher = subprocess.Popen(["python3", "-B", "-c", WATCHDOG_SOURCE,\n                str(self.folder), str(self.root)], stdin=subprocess.DEVNULL,\n                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,\n                pass_fds=(self.lease.fileno(),))\n            deadline = time.monotonic() + 5\n            while not (self.folder / "watchdog.ready").is_file():\n                if self.watcher.poll() is not None or time.monotonic() > deadline:\n                    self.close()\n                    raise TuneError("恢复看门狗未就绪，未修改 sysctl。")\n                time.sleep(0.05)\n            self.heart_thread = threading.Thread(target=self._beat, name="network-tune-heartbeat",\n                                                daemon=True)\n            self.heart_thread.start()\n\n    def _beat(self):\n        while not self.stop.wait(1):\n            try:\n                os.utime(self.heartbeat, None)\n            except OSError:\n                return\n\n    def _update(self, change):\n        # Linux flock 保护主线程、HTTP 线程和看门狗；Windows 单元测试采用\n        # 同步模拟，不启动独立恢复进程。\n        with self.mutex, self.lock.open("a+b") as handle:\n            if fcntl:\n                fcntl.flock(handle, fcntl.LOCK_EX)\n            current = json.loads(self.journal.read_text("utf-8"))\n            if current.get("status") in ("recovered", "recovery_pending"):\n                raise TuneError("看门狗已恢复本轮候选，停止继续写入。")\n            change(current)\n            private_json(self.journal, current)\n            self.data = current\n\n    def ensure_active(self):\n        if self.closed or (self.watcher and self.watcher.poll() is not None):\n            raise TuneError("恢复看门狗已停止，不能继续保存候选。")\n        current = json.loads(self.journal.read_text("utf-8"))\n        if current["status"] in ("recovered", "recovery_pending") or time.time() > current["expires_unix"]:\n            raise TuneError("调优事务到期或已恢复，停止写入。")\n\n    def track_child(self, pid):\n        birth = process_start(pid, self.root)\n        if birth:\n            self._update(lambda data: data["children"].append({"pid": pid, "start": birth}))\n\n    def untrack_child(self, pid):\n        if not self.closed and self.journal.is_file():\n            self._update(lambda data: data.update(\n                children=[row for row in data["children"] if row["pid"] != pid]))\n\n    def apply(self, candidate):\n        self.ensure_active()\n        if self.data["keys"]:\n            raise TuneError("上一候选尚未恢复，禁止叠加未知配置。")\n        values = {key: sysctl_value(key, value) for key, value in candidate.items()}\n        # 复核当前运行值，管理员已经更新的参数不能从旧 baseline 覆盖回来。\n        for key in values:\n            if self.backend.get_sysctl(key) != self.original[key]:\n                raise TuneError("运行参数已被其他操作改变，停止试用；未覆盖新设置。")\n        records = {key: {"before": self.original[key], "candidate": value, "attempted": False}\n                   for key, value in values.items()}\n        changed = {key: entry for key, entry in records.items() if entry["candidate"] != entry["before"]}\n        def write_values(data):\n            self.ensure_active()\n            data.update(status="trial", keys=records, files=[])\n            # 先持久化 intent，再在同一个锁内完成所有写入；看门狗不能在\n            # apply 途中恢复后让主线程继续写尚未处理的候选。\n            private_json(self.journal, data)\n            self.data = copy.deepcopy(data)\n            for key, entry in changed.items():\n                self.ensure_active()\n                if self.backend.get_sysctl(key) != entry["before"]:\n                    raise TuneError("该键在写入前已被管理员改变，未覆盖新值。")\n                # 尚未尝试的键不能凭值相等认领。写入尝试前持久化归属证据，\n                # SIGKILL 后看门狗只处理确已进入本轮写调用的键。\n                entry["attempted"] = True\n                private_json(self.journal, data)\n                self.data = copy.deepcopy(data)\n                self.backend.call(["sysctl", "-w", key + "=" + entry["candidate"]])\n                if self.backend.get_sysctl(key) != entry["candidate"]:\n                    raise TuneError("sysctl 热加载核验失败，恢复本轮候选。")\n        try:\n            self._update(write_values)\n            return bool(changed)\n        except BaseException:\n            self.rollback()\n            raise\n\n    def register_file(self, path, before, after, metadata):\n        self.ensure_active()\n        entry = {"path": str(path), "before_b64": None if before is None else\n                 base64.b64encode(before).decode(), "after_sha256": digest(after),\n                 "mode": metadata["mode"], "uid": metadata.get("uid"), "gid": metadata.get("gid")}\n        self._update(lambda data: data["files"].append(entry))\n\n    def write_file(self, path, before, after, metadata, check):\n        """文件 intent 与 rename 共用恢复锁，避免过期恢复后迟到的写入。"""\n        entry = {"path": str(path), "before_b64": None if before is None else\n                 base64.b64encode(before).decode(), "after_sha256": digest(after),\n                 "mode": metadata["mode"], "uid": metadata.get("uid"), "gid": metadata.get("gid")}\n\n        def replace(data):\n            self.verify()\n            if not check():\n                raise TuneError("配置文件在写入前变化，未覆盖。")\n            data["files"].append(entry)\n            private_json(self.journal, data)\n            self.data = copy.deepcopy(data)\n            atomic_bytes(path, after, **metadata)\n        self._update(replace)\n\n    def verify(self):\n        self.ensure_active()\n        for key, entry in self.data["keys"].items():\n            if self.backend.get_sysctl(key) != entry["candidate"]:\n                raise TuneError("候选运行值已变化，未保存；恢复仅处理仍属于本轮的值。")\n        for entry in self.data["files"]:\n            path = Path(entry["path"])\n            if path.is_symlink() or not path.is_file() or digest(path.read_bytes()) != entry["after_sha256"]:\n                raise TuneError("候选配置文件已变化，未完成提交。")\n\n    def commit(self):\n        def finish(data):\n            self.verify()\n            # 若后续仅子进程清理失败而进入 recovery_pending，仍需保留\n            # 已完成验收和提交的网络配置，不能把它当成未验收候选回滚。\n            data.update(status="committed", network_committed=True)\n        self._update(finish)\n\n    def rollback(self):\n        with self.mutex, self.lock.open("a+b") as handle:\n            if fcntl:\n                fcntl.flock(handle, fcntl.LOCK_EX)\n            return self._rollback_locked()\n\n    def _rollback_locked(self):\n        outcomes = []\n        if not self.journal.is_file():\n            return outcomes\n        current = json.loads(self.journal.read_text("utf-8"))\n        if current["status"] in ("committed", "closed") or current.get("network_committed"):\n            return outcomes\n        if current["status"] == "recovered":\n            return current.get("recovery", [])\n        for entry in reversed(current["files"]):\n            try:\n                path = Path(entry["path"])\n                if any(ancestor.is_symlink() for ancestor in (*path.parents, path)):\n                    raise TuneError("恢复路径祖先发生变化。")\n                if not path.is_file() or digest(path.read_bytes()) != entry["after_sha256"]:\n                    outcomes.append({"file": str(path), "external_change": True})\n                    continue\n                if entry["before_b64"] is None:\n                    path.unlink()\n                else:\n                    atomic_bytes(path, base64.b64decode(entry["before_b64"]), mode=entry["mode"],\n                                 uid=entry["uid"], gid=entry["gid"])\n                outcomes.append({"file": str(path), "restored": True})\n            except (OSError, ValueError, KeyError, TypeError, TuneError):\n                outcomes.append({"file": entry.get("path", "invalid"), "restored": False})\n        for key, entry in reversed(list(current["keys"].items())):\n            if entry.get("attempted") is not True:\n                continue\n            try:\n                value = self.backend.get_sysctl(key)\n                if value == entry["before"]:\n                    outcomes.append({"key": key, "restored": True})\n                    continue\n                if value != entry["candidate"]:\n                    outcomes.append({"key": key, "external_change": True})\n                    continue\n                self.backend.call(["sysctl", "-w", key + "=" + entry["before"]])\n                outcomes.append({"key": key, "restored": self.backend.get_sysctl(key) == entry["before"]})\n            except (OSError, RuntimeError, subprocess.SubprocessError):\n                outcomes.append({"key": key, "restored": False})\n        failed = any(not row.get("restored") and not row.get("external_change") for row in outcomes)\n        # 若原生命令失败，保留恢复记录让独立看门狗再处理；不能假称已回滚。\n        if not failed:\n            current.update(status="measuring", keys={}, files=[], recovery=outcomes)\n            private_json(self.journal, current)\n            self.data = current\n        else:\n            current.update(status="recovery_pending", recovery=outcomes)\n            private_json(self.journal, current)\n            self.data = current\n        return outcomes\n\n    def cleanup_children(self):\n        """后端清理失败时仍独立回收本轮准确登记的测速进程。"""\n        with self.mutex, self.lock.open("a+b") as handle:\n            if fcntl:\n                fcntl.flock(handle, fcntl.LOCK_EX)\n            if not self.journal.is_file():\n                return []\n            data = json.loads(self.journal.read_text("utf-8"))\n            outcomes, remaining = [], []\n            for child in data.get("children", []):\n                pid, birth = child.get("pid"), child.get("start")\n                if (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or\n                        not isinstance(birth, str) or process_start(pid, self.root) != birth):\n                    continue\n                # 每次发信号前核实 PID 与 starttime；从不 pkill/killall，\n                # 也不把复用到同一 PID 的其他业务进程认领为本轮资源。\n                try:\n                    if process_start(pid, self.root) == birth:\n                        os.kill(pid, signal.SIGTERM)\n                    deadline = time.monotonic() + 3\n                    while time.monotonic() < deadline and process_start(pid, self.root) == birth:\n                        time.sleep(0.05)\n                    if process_start(pid, self.root) == birth:\n                        os.kill(pid, signal.SIGKILL)\n                        deadline = time.monotonic() + 1\n                        while time.monotonic() < deadline and process_start(pid, self.root) == birth:\n                            time.sleep(0.05)\n                    cleaned = process_start(pid, self.root) != birth\n                except ProcessLookupError:\n                    cleaned = True\n                except OSError:\n                    cleaned = False\n                outcomes.append({"child": pid, "restored": cleaned})\n                if not cleaned:\n                    remaining.append(child)\n                elif sys.platform == "linux":\n                    # 登记的 Popen 是本进程的直接子进程，尽可能回收已退出\n                    # 状态；看门狗先回收或 init 已接管时不能因此中止清理。\n                    try:\n                        os.waitpid(pid, os.WNOHANG)\n                    except (OSError, ChildProcessError):\n                        pass\n            data["children"] = remaining\n            data["child_cleanup"] = outcomes\n            if remaining:\n                if data["status"] == "committed":\n                    data["network_committed"] = True\n                data["status"] = "recovery_pending"\n            private_json(self.journal, data)\n            self.data = data\n            if remaining:\n                raise TuneError("本轮测速进程仍未全部退出，保留看门狗与恢复账本。")\n            return outcomes\n\n    def close(self):\n        if self.closed:\n            return\n        try:\n            try:\n                self.rollback()\n            finally:\n                # 后端 finish_process/close 或某个恢复文件失败不能跳过\n                # 这一步；必须先确认准确登记的子进程退出再关闭看门狗。\n                self.cleanup_children()\n            if self.journal.is_file():\n                state = json.loads(self.journal.read_text("utf-8"))\n                if state["status"] not in ("recovered", "recovery_pending"):\n                    # 有尚未恢复的键时不能撤销看门狗；它会在心跳停止后再恢复。\n                    if state["status"] == "committed" or (state["status"] == "measuring" and\n                            not state.get("keys") and not state.get("files")):\n                        self._update(lambda data: data.update(status="closed"))\n                if state["status"] == "recovery_pending" and self.watcher and self.watcher.poll() is None:\n                    # 主线程恢复失败时立即让独立看门狗再试，不能继续活跃心跳\n                    # 将恢复拖到会话到期。\n                    self.stop.set()\n                    os.utime(self.heartbeat, (0, 0))\n        finally:\n            self.stop.set()\n            if self.watcher and self.watcher.poll() is None and self.heartbeat.is_file():\n                try:\n                    if json.loads(self.journal.read_text("utf-8")).get("status") != "closed":\n                        os.utime(self.heartbeat, (0, 0))\n                except (OSError, ValueError, AttributeError):\n                    # 账本不可读时不能猜测恢复参数，更不能杀掉承担恢复的\n                    # 看门狗；停止心跳并保留其文件以便核对。\n                    pass\n            if self.heart_thread:\n                self.heart_thread.join(timeout=2)\n            if self.watcher:\n                try:\n                    self.watcher.wait(timeout=3)\n                except subprocess.TimeoutExpired:\n                    # 不杀仍承担恢复任务的看门狗。清理方必须因此保留账本目录。\n                    pass\n            if self.lease and not self.lease.closed:\n                self.lease.close()\n            self.closed = True\n\n\ndef parse_sysctl_assignments(content, keys):\n    """识别唯一、简单的赋值；重复项、通配项或复杂语法不能猜测后覆盖。"""\n    found = {}\n    for number, line in enumerate(content.splitlines(keepends=True)):\n        body = line.strip()\n        if not body or body.startswith(("#", ";")):\n            continue\n        token = re.split(r"[\\s=]", body, maxsplit=1)[0].lstrip("-").replace("/", ".")\n        touched = [key for key in keys if token == key or\n                   (any(character in token for character in "*?[") and fnmatch.fnmatchcase(key, token))]\n        if not touched:\n            continue\n        match = re.fullmatch(r"(\\s*-?[A-Za-z0-9_.\\/]+\\s*=\\s*)([^#;\\r\\n]*?)(\\s*(?:[#;].*)?)(\\r?\\n)?", line)\n        if not match or token not in keys or token in found:\n            raise TuneError("sysctl 配置包含重复或复杂的受管赋值，未覆盖原文。")\n        found[token] = (number, match)\n    return found\n\n\ndef merge_sysctl_content(content, candidate, note=""):\n    """原样保留非候选键、中文注释、缩进与换行，只替换已确认简单赋值的值。"""\n    values = {key: sysctl_value(key, value) for key, value in candidate.items()}\n    assignments = parse_sysctl_assignments(content, values)\n    lines = content.splitlines(keepends=True)\n    for key, (number, match) in assignments.items():\n        lines[number] = match[1] + values[key] + match[3] + (match[4] or "")\n    combined = "".join(lines)\n    if combined and not combined.endswith("\\n"):\n        combined += "\\n"\n    if MARKER not in combined:\n        combined += "\\n" + MARKER + "\\n"\n        combined += "# 本段仅保存经家里联通↔VPS 实测及复测接受的原生参数；失败由账本回滚。\\n"\n        if note:\n            combined += "# " + note.replace("\\n", " ") + "\\n"\n    for key, value in values.items():\n        if key not in assignments:\n            combined += key + " = " + value + "\\n"\n    return combined\n\n\nclass SysctlPersistence:\n    """只管理固定文件；备份、并发复核后原子写入，不执行 sysctl --system。"""\n    def __init__(self, deployment):\n        self.deployment = deployment\n        self.paths = deployment.paths\n        self.path = self.paths.at("/etc/sysctl.d/99-bbr-direct.conf")\n        self.original = None\n        self.metadata = {"mode": 0o644, "uid": None, "gid": None}\n        self.fingerprint = None\n\n    def capture(self):\n        self.original, info, self.fingerprint = self._version()\n        if info is not None:\n            self.metadata = {"mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid, "gid": info.st_gid}\n        return self\n\n    def _version(self):\n        return file_version(self.path, 512 * 1024)\n\n    def _fingerprint(self):\n        return self._version()[2]\n\n    def conflicts(self, candidate):\n        # 同名配置采用 /etc、/run、/usr/local/lib、/usr/lib 的原生优先级。\n        # 比目标文件更早的默认值可以被本文件正常覆盖；更晚的冲突值会在\n        # 重启/其他原生 reload 时反覆盖候选，因此拒绝保存而不删别的文件。\n        effective = {}\n        for relative in ("/etc/sysctl.d", "/run/sysctl.d", "/usr/local/lib/sysctl.d",\n                         "/usr/lib/sysctl.d", "/lib/sysctl.d"):\n            folder = self.paths.at(relative)\n            if folder.is_dir():\n                for path in sorted(folder.glob("*.conf")):\n                    effective.setdefault(path.name, path)\n        suspects = [path for name, path in effective.items() if name > self.path.name]\n        last = self.paths.at("/etc/sysctl.conf")\n        if last.is_file():\n            suspects.append(last)\n        for path in suspects:\n            if not path.is_file():\n                continue\n            if path.stat().st_size > 512 * 1024:\n                raise TuneError("后续 sysctl 文件过大，无法核实启动冲突。")\n            content = path.read_text("utf-8")\n            for key, (_, match) in parse_sysctl_assignments(content, candidate).items():\n                if sysctl_value(key, match[2].strip()) != candidate[key]:\n                    raise TuneError("较晚的 sysctl 配置与候选冲突：" + str(path) +\n                                    "；未修改其他文件。")\n\n    def write(self, candidate, guard, note=""):\n        values = {key: sysctl_value(key, value) for key, value in candidate.items()}\n        if self.fingerprint != self._fingerprint():\n            raise TuneError("sysctl 文件已被修改，未用旧快照覆盖新设置。")\n        self.conflicts(values)\n        content = (self.original or b"").decode("utf-8")\n        after = merge_sysctl_content(content, values, note).encode("utf-8")\n        if after == self.original:\n            return None\n        # 候选真正通过复测且持久文件有变化后，才保存试验前已在内存捕获\n        # 的状态。guard.apply 的临时试验或无变化候选不会走到这里。\n        begin_network_history(self.deployment)\n        folder = self.paths.at("/var/lib/reality-site/backups") / (\n            datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-network-tune")\n        new_native_backup(self.deployment, folder)\n        if self.original is not None:\n            atomic_bytes(folder / "99-bbr-direct.conf.backup", self.original)\n        private_json(folder / "manifest.json", {"path": str(self.path), "absent": self.original is None,\n                                              **self.metadata})\n        self.path.parent.mkdir(parents=True, exist_ok=True)\n        # 最接近 rename 的一次复核与写入共用恢复锁；恢复仍匹配摘要。\n        guard.write_file(self.path, self.original, after, self.metadata,\n                         lambda: self.fingerprint == self._fingerprint())\n        return str(folder)\n\n\ndef accepts_memory(before, after, *, read_failures=0):\n    """网络收益不能以新内存压力换取；Swap 也不能抵消 socket RAM 耗尽。"""\n    if len(before) < 3 or len(after) < 3 or read_failures:\n        return False, "内存压力采样缺失，未接受候选。"\n    total = min(row.get("effective_total", row["mem_total"]) for row in before)\n    reserve = max(64 * MiB, math.ceil(total * 0.20))\n    previous = min(row["mem_available"] for row in before)\n    current = min(row["mem_available"] for row in after)\n    # 原系统已低于保留量时，要求候选至少不再明显恶化；不承诺原配置健康。\n    floor = max(16 * MiB, min(reserve, math.floor(previous * 0.90)))\n    if current < floor:\n        return False, "候选使可用物理内存进一步不足，恢复窗口；不会以 Swap 补偿。"\n    for key, allowance in (("psi_some_avg10", 1.0), ("psi_full_avg10", 0.5)):\n        if max(row.get(key, 0) for row in after) > max(row.get(key, 0) for row in before) + allowance:\n            return False, "候选增加了内存停顿，恢复原参数。"\n    return True, "本轮物理内存与 PSI 未出现明显退化；仍需观察长期业务负载。"\n\n\ndef stable_tcp(results, *, maximum_spread=1.35):\n    """至少两轮、相同维度的吞吐不能相差过大，否则不从噪声中挑出赢家。"""\n    grouped = {}\n    for row in results:\n        if row["kind"] == "tcp":\n            if not row.get("success"):\n                return False\n            key = (row["family"], row["direction"], row.get("streams", 1))\n            grouped.setdefault(key, []).append(row["iperf"]["receiver_bps"])\n    return bool(grouped) and all(len(values) >= 2 and min(values) > 0 and\n                                max(values) / min(values) <= maximum_spread\n                                for values in grouped.values())\n\n\ndef native_swaps(root=Path("/")):\n    result = []\n    lines = (root / "proc/swaps").read_text("utf-8").splitlines()\n    for line in lines[1:]:\n        fields = line.split()\n        if len(fields) != 5 or not fields[2].isdecimal() or not fields[3].isdecimal():\n            raise TuneError("原生 Swap 列表格式异常，未创建新交换文件。")\n        result.append({"path": fields[0], "size_bytes": int(fields[2]) * 1024,\n                       "used_bytes": int(fields[3]) * 1024})\n    return result\n\n\nclass SwapAllocator:\n    """只新增本工具自有文件，绝不缩小、swapoff 或删除原有交换区。"""\n    def __init__(self, deployment, *, activator=None):\n        self.deployment, self.paths = deployment, deployment.paths\n        self.folder = self.paths.at("/var/lib/reality-site/swap")\n        self.fstab = self.paths.at("/etc/fstab")\n        if activator is not None and not callable(activator):\n            raise TuneError("隔离 Swap 激活器必须是明确的可调用测试对象。")\n        # mount/PID/network namespace 都不能隔离系统 Swap。测试必须显式\n        # 注入假激活器，不能因为使用临时 root 就回落到真实系统调用。\n        self.injected_activator = activator is not None\n        self.activator = self._native_activate if activator is None else activator\n\n    def _require_native(self):\n        if (sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0 or\n                self.paths.root != Path("/")):\n            raise TuneError("真实 Swap 激活仅允许原生 Linux/root /；隔离测试必须注入假激活器。")\n\n    def _native_activate(self, descriptor_path):\n        self._require_native()\n        # util-linux 的 swapon 会先 canonicalize 输入，将 /proc/PID/fd/N\n        # 还原成原路径再打开；不能据此保证打开的仍是本轮持有的 inode。\n        # glibc 的 swapon wrapper 直接传递原字符串给内核。内核沿 procfd\n        # 取到已持有的 f_path；原文件若已 unlink，系统调用会失败而非打开\n        # 同名替换文件。这里绝不使用 swapon CLI 作为失败后的回退。\n        try:\n            library = ctypes.CDLL(None, use_errno=True)\n            activate = library.swapon\n        except (OSError, AttributeError):\n            raise TuneError("系统 libc 不提供原生 swapon，未启用新交换文件。") from None\n        activate.argtypes = (ctypes.c_char_p, ctypes.c_int)\n        activate.restype = ctypes.c_int\n        if activate(os.fsencode(descriptor_path), 0) != 0:\n            error = ctypes.get_errno()\n            raise TuneError("原生 swapon 失败：errno " + str(error) + "（" +\n                            os.strerror(error) + "）；保留活动状态核验与安全清理。")\n\n    def apply(self, plan, session_id):\n        amount = plan["add_bytes"]\n        if not amount:\n            return {"added_bytes": 0, "reason": plan["reason"]}\n        if not self.injected_activator:\n            self._require_native()\n        integer(amount, "新增 Swap 字节", MiB, 2 * GiB)\n        if not HEX32.fullmatch(session_id):\n            raise TuneError("Swap 会话编号无效。")\n        if any(ancestor.is_symlink() for ancestor in (*self.fstab.parents, self.fstab)) or not self.fstab.is_file():\n            raise TuneError("fstab 不是安全的普通文件，未创建 Swap。")\n        before, metadata, fingerprint = file_version(self.fstab)\n        safe_directory(self.folder)\n        filesystem = self.deployment.run(["findmnt", "-n", "-o", "FSTYPE", "--target", str(self.folder)],\n                                         quiet=True).stdout.strip()\n        if filesystem not in ("ext2", "ext3", "ext4", "xfs"):\n            raise TuneError("Swap 目录文件系统不是受支持的 ext/XFS，未猜测创建方式。")\n        free = shutil.disk_usage(self.folder).free\n        if free < amount + max(2 * GiB, plan.get("effective_total", 0)):\n            raise TuneError("Swap 创建前磁盘余量已变化，未占满系统盘。")\n        current = native_swaps(self.paths.root)\n        if sum(row["size_bytes"] for row in current) > plan["existing_bytes"] + MiB:\n            raise TuneError("现有 Swap 已被其他操作新增，请重新测绘后计算差额。")\n        path = self.folder / ("swap-" + session_id + ".swap")\n        if path.exists() or path.is_symlink():\n            raise TuneError("本轮 Swap 文件名已存在，未覆盖。")\n        # 文件系统、磁盘、现有 Swap 与新文件名都通过预检后，在第一次\n        # O_EXCL 分配之前落操作前备份；失败也保留该记录，不重发分配。\n        begin_network_history(self.deployment)\n        # O_EXCL 明确取得本轮文件所有权；清理时还会核实 inode 与活动状态。\n        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)\n        created = os.fstat(fd)\n        inode, device = created.st_ino, created.st_dev\n        descriptor_path = "/proc/" + str(os.getpid()) + "/fd/" + str(fd)\n        active = False\n        def owns_path():\n            if any(ancestor.is_symlink() for ancestor in (*path.parents, path)) or not path.exists():\n                return False\n            current, held = path.lstat(), os.fstat(fd)\n            return (stat.S_ISREG(current.st_mode) and current.st_ino == inode and\n                    current.st_dev == device and current.st_nlink == 1 and\n                    held.st_ino == inode and held.st_dev == device and held.st_nlink == 1)\n\n        def check_owned():\n            if not owns_path():\n                raise TuneError("Swap 路径所有权发生变化，停止所有格式化/启用操作。")\n\n        def is_active():\n            for row in native_swaps(self.paths.root):\n                if row["path"] in (str(path), descriptor_path):\n                    return True\n                try:\n                    current = os.stat(row["path"])\n                    if (current.st_dev, current.st_ino) == (device, inode):\n                        return True\n                except OSError:\n                    continue\n            return False\n\n        def drift_receipt():\n            return {"added_bytes": amount, "path": str(path), "persistent": False,\n                    "reason": "新 Swap 已活动，fstab 同时发生变化，保留文件等待人工核对。"}\n\n        try:\n            check_owned()\n            # /proc/本进程/fd 保持指向已取得的 inode。即使路径在两个复核点\n            # 之间被替换，原生命令也不能格式化管理员的另一个文件。\n            self.deployment.run(["fallocate", "-l", str(amount), descriptor_path], quiet=True)\n            check_owned()\n            if hasattr(os, "fchmod"):\n                os.fchmod(fd, 0o600)\n            else:  # 仅供 Windows 假命令回归；正式分配已限定 Linux。\n                path.chmod(0o600)\n            check_owned()\n            self.deployment.run(["mkswap", "--label", "reality-tune", descriptor_path], quiet=True)\n            check_owned()\n            self.activator(descriptor_path)\n            active = is_active()\n            if not active:\n                raise TuneError("新增 Swap 未在内核活动列表中出现。")\n            check_owned()\n            # 如果管理员同时改 fstab，宁可保留已经使用中的新文件，也不能\n            # 删除活动交换文件或用旧 fstab 覆盖管理员设置。\n            if file_version(self.fstab)[2] != fingerprint:\n                return drift_receipt()\n            backup = self.paths.at("/var/lib/reality-site/backups") / (\n                datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-swap")\n            new_native_backup(self.deployment, backup)\n            atomic_bytes(backup / "fstab.backup", before)\n            text = before.decode("utf-8")\n            if text and not text.endswith("\\n"):\n                text += "\\n"\n            text += "\\n# Managed by " + OWNER + "；保留原有全部交换区。\\n"\n            text += str(path) + " none swap sw 0 0\\n"\n            check_owned()\n            if file_version(self.fstab)[2] != fingerprint:\n                return drift_receipt()\n            atomic_bytes(self.fstab, text.encode("utf-8"), mode=stat.S_IMODE(metadata.st_mode),\n                         uid=metadata.st_uid, gid=metadata.st_gid)\n            return {"added_bytes": amount, "path": str(path), "persistent": True,\n                    "backup": str(backup), "reason": plan["reason"]}\n        except BaseException:\n            try:\n                active = active or is_active()\n            except (OSError, TuneError):\n                active = True  # 活动状态无法确认时保留，绝不能删除可能正在使用的文件。\n            if not active and owns_path():\n                path.unlink()\n            raise\n        finally:\n            os.close(fd)\n\n\nclass NetworkTuner:\n    """与主菜单衔接；没有有效两端测量时不套固定值、不使用随机外部测速站。"""\n\n    def __init__(self, deployment, host_module, *, backend_factory=NativeBackend,\n                 transaction_factory=RuntimeTransaction):\n        self.deployment, self.host = deployment, host_module\n        # 正式管理器/独立 CLI 提供完整历史接口时挂载；普通隔离 fixture\n        # 的 say/ask 不被推断成历史后端，也不改变它们的旧测试流程。\n        if getattr(deployment, "history_host", None) is None and any(\n                callable(getattr(host_module, name, None)) for name in\n                ("prepare_network_operation", "begin_host_operation", "backup_module")):\n            deployment.history_host = host_module\n        self.paths = deployment.paths\n        self.backend_factory, self.transaction_factory = backend_factory, transaction_factory\n        self.case_number = 0\n        self.controller = None\n        self.backend = None\n        self.address_map = {}\n        self.seconds = 10\n        self.capacities = {}\n\n    def require_native(self):\n        if sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0:\n            raise TuneError("正式测绘/调优必须在 Debian Linux 以 root 运行。")\n        if self.paths.root != Path("/"):\n            raise TuneError("非真实系统 root 仅允许隔离单元测试，不能执行正式网络调优。")\n        # 共享宿主网络的容器可能把 sysctl 写入宿主机。此功能部署到原生 VPS，\n        # 不猜测容器隔离权限；KVM 等虚拟机不受此检查影响。\n        probe = self.deployment.run(["systemd-detect-virt", "--container"], check=False, quiet=True)\n        if probe.returncode == 0:\n            raise TuneError("检测到容器环境，请在 VPS 原生系统执行，未修改宿主机参数。")\n\n    def dependencies(self, skip_compare):\n        wanted = []\n        for executable, package in (("iperf3", "iperf3"), ("ip", "iproute2"), ("ss", "iproute2"),\n                                    ("tc", "iproute2"), ("sysctl", "procps"), ("findmnt", "util-linux")):\n            if not shutil.which(executable) and package not in wanted:\n                wanted.append(package)\n        if not skip_compare and not (shutil.which("cc") or shutil.which("gcc")):\n            wanted.extend(("gcc", "libc6-dev"))\n        if wanted:\n            self.host.say("安装缺少的 Debian 原生依赖：" + "、".join(wanted))\n            self.deployment.run(["apt-get", "update"], quiet=True, timeout=240)\n            self.deployment.run(["apt-get", "-y", "--no-install-recommends",\n                                 "-o", "Dpkg::Options::=--force-confold", "install", *wanted],\n                                quiet=True, timeout=600)\n\n    @staticmethod\n    def arg(args, name, default=None):\n        value = getattr(args, name, None)\n        return default if value is None else value\n\n    def inputs(self, args, actual_addresses):\n        previous = {}\n        receipt = self.paths.at("/var/lib/reality-site/network-tune/latest.json")\n        if receipt.is_file() and not receipt.is_symlink() and receipt.stat().st_size < 8 * MiB:\n            try:\n                previous = json.loads(receipt.read_text("utf-8")).get("capacities", {})\n            except (ValueError, TypeError, AttributeError):\n                previous = {}\n        capacities = {}\n        for name, default, prompt in (("vps_mbps", 1000, "VPS 套餐带宽 Mbps"),\n                                      ("down_mbps", 1000, "家里联通下行带宽 Mbps"),\n                                      ("up_mbps", 200, "家里联通上行带宽 Mbps")):\n            value = getattr(args, "tune_" + name, None)\n            if value is None:\n                try:\n                    default = finite(previous.get(name, default), name, 1, 100000)\n                except TuneError:\n                    pass\n                try:\n                    value = float(self.host.ask(prompt, default))\n                except (TypeError, ValueError):\n                    raise TuneError(prompt + " 必须是数字。") from None\n            capacities[name] = finite(value, prompt, 1, 100000)\n        devices = getattr(args, "tune_devices", None)\n        if devices is None:\n            try:\n                devices = int(self.host.ask("预计同时使用的设备数（不是精确连接数）", 10))\n            except (TypeError, ValueError):\n                raise TuneError("设备数必须是整数。") from None\n        integer(devices, "设备数", 1, 100)\n        self.seconds = integer(self.arg(args, "tune_seconds", 10), "单项测试秒数", 5, 30)\n        wait = integer(self.arg(args, "tune_join_timeout", 300), "加入等待秒数", 30, 900)\n        for family in (4, 6):\n            rows = [value for value in actual_addresses if ipaddress.ip_address(value).version == family]\n            selected = getattr(args, "tune_address" + str(family), None)\n            if selected is not None:\n                try:\n                    selected = str(ipaddress.ip_address(selected))\n                except (TypeError, ValueError):\n                    raise TuneError("手工测速地址必须是本机公网 IP。") from None\n                if selected not in rows:\n                    raise TuneError("指定 IPv" + str(family) + " 不属于本机可用公网地址。")\n            elif len(rows) > 1:\n                self.host.say("检测到本机多个 IPv" + str(family) + "：" + "、".join(rows))\n                selected = self.host.ask("选择该家族的测速地址", rows[0])\n                if selected not in rows:\n                    raise TuneError("请选择已列出的本机地址。")\n            elif rows:\n                selected = rows[0]\n            if selected:\n                self.address_map[family] = selected\n        if not self.address_map:\n            raise TuneError("未发现本机公网 IPv4/IPv6，不能测试真实家里链路。")\n        self.capacities = capacities\n        return capacities, devices, wait\n\n    def case(self, phase, kind, family, direction="download", *, streams=1,\n             bitrate=0, payload=0, algorithm=""):\n        self.case_number += 1\n        return validate_case({"id": phase + "-" + str(self.case_number) + "-" + secrets.token_hex(4),\n            "phase": phase, "kind": kind, "family": family, "address": self.address_map[family],\n            "port": 30000, "direction": direction, "streams": streams,\n            "seconds": 5 if kind == "ping" else self.seconds,\n            "omit": 0 if kind == "ping" else min(2, self.seconds - 1),\n            "count": 20 if kind == "ping" else 0, "bitrate_bps": bitrate,\n            "payload_bytes": payload, "algorithm": algorithm})\n\n    def matrix(self, phase):\n        cases = []\n        for family in self.address_map:\n            for payload in (32, 1200):\n                cases.append(self.case(phase, "ping", family, payload=payload))\n            # 两轮固定维度，四流只能用于测量并行瓶颈，不能掩盖单流退化。\n            for repeat in range(2):\n                for direction in ("download", "upload"):\n                    for streams in (1, 4):\n                        cases.append(self.case(phase, "tcp", family, direction, streams=streams))\n            for direction, limit in (("download", self.capacities["down_mbps"]),\n                                     ("upload", self.capacities["up_mbps"])):\n                link = min(limit, self.capacities["vps_mbps"]) * 1_000_000\n                rates = sorted({int(max(100_000, min(2_000_000_000, link * part)))\n                                for part in (0.02, 0.10)})\n                for rate in rates:\n                    cases.append(self.case(phase, "udp", family, direction, bitrate=rate, payload=1200))\n        return cases\n\n    def phase(self, label, cases):\n        self.host.say(label + "：共 " + str(len(cases)) + " 项；逐项测速并采样内存。")\n        start = len(self.backend.samples)\n        failures = self.backend.sample_failures\n        rows = self.controller.run_phase(cases, timeout=min(20 * 60,\n                        max(120, len(cases) * (self.seconds + 35))))\n        samples = copy.deepcopy(self.backend.samples[start:])\n        return rows, samples, self.backend.sample_failures - failures\n\n    def algorithm_candidate(self, baseline):\n        available = baseline["available_algorithms"]\n        current = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]\n        if not {"bbr", "cubic"} <= set(available) or not self.backend.shim:\n            return current, {"compared": False, "reason": "缺少原生 BBR/CUBIC 或可验证 socket hook。"}\n        cases = []\n        # ABBA 交错排列减少时间漂移；每种算法、家族、方向和流数各有两轮。\n        for algorithm in ("bbr", "cubic", "cubic", "bbr"):\n            for family in self.address_map:\n                for direction in ("download", "upload"):\n                    for streams in (1, 4):\n                        cases.append(self.case("algorithm", "tcp", family, direction,\n                                               streams=streams, algorithm=algorithm))\n        rows, samples, failures = self.phase("原生 BBR/CUBIC 对比（不改全机默认）", cases)\n        grouped = {algorithm: [row for row in rows if row["algorithm"] == algorithm]\n                   for algorithm in ("bbr", "cubic")}\n        evidence = {"compared": True, "results": rows}\n        if failures or any(not row.get("algorithm_verified") for row in rows) or not all(\n                stable_tcp(values) for values in grouped.values()):\n            evidence["reason"] = "实际 socket 算法/重复吞吐/内存采样不可靠，保留原算法。"\n            return current, evidence\n        choose_bbr, reason_bbr = accepts_candidate(grouped["cubic"], grouped["bbr"])\n        choose_cubic, reason_cubic = accepts_candidate(grouped["bbr"], grouped["cubic"])\n        if choose_bbr:\n            selected, reason = "bbr", reason_bbr\n        elif choose_cubic:\n            selected, reason = "cubic", reason_cubic\n        else:\n            selected, reason = current, "对比收益不足，保留当前默认算法；窗口候选仍单独完整复测。"\n        evidence.update(selected=selected, reason=reason)\n        return selected, evidence\n\n    @staticmethod\n    def fallback_candidate(baseline, plan, algorithm):\n        # 只取参考脚本中可解释的起点，绝不复制 tcp_mem、百万队列/并发、\n        # TIME_WAIT、keepalive、重传次数等没有测量依据的全局改动。\n        cap = plan["memory_cap_bytes"]\n        values = baseline["sysctl"]\n        candidate = dict(plan["candidate"])\n        originals = {key: parse_triplet(values[key]) for key in\n                     ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem")}\n        within_budget = max(row[2] for row in originals.values()) <= cap\n        maximum = min(32 * MiB, cap)\n        for key, original in originals.items():\n            target = max(original[2], maximum) if within_budget else original[2]\n            candidate[key] = " ".join(map(str, (*original[:2], target)))\n        for key in ("net.core.rmem_max", "net.core.wmem_max"):\n            candidate[key] = str(max(int(values[key]), maximum)) if within_budget else values[key]\n        if not within_budget:\n            candidate["net.ipv4.tcp_moderate_rcvbuf"] = values.get("net.ipv4.tcp_moderate_rcvbuf", "1")\n        candidate["net.ipv4.tcp_congestion_control"] = algorithm\n        return candidate\n\n    def report(self, value):\n        folder = safe_directory(self.paths.at("/var/lib/reality-site/network-tune"))\n        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")\n        path = folder / (stamp + ".json")\n        cleaned = self.report_value(value)\n        private_json(path, cleaned)\n        private_json(folder / "latest.json", cleaned)\n        return str(path)\n\n    @staticmethod\n    def report_value(value):\n        if isinstance(value, dict):\n            return {key: NetworkTuner.report_value(item) for key, item in value.items()\n                    if key not in ("session_id", "secret", "signature", "nonce", "bootstrap")}\n        if isinstance(value, list):\n            return [NetworkTuner.report_value(item) for item in value]\n        return value\n\n    def setup(self, settings, args):\n        del settings  # 网络调优不从网站/S-UI 缓存补造环境。\n        self.require_native()\n        self.dependencies(bool(self.arg(args, "tune_skip_compare", False)))\n        history = operation_history_host(self.deployment)\n        if history is not None:\n            # 这里只缓存有限原状态，不创建永久历史。必须早于本轮临时目录\n            # 和 RuntimeTransaction，以免恢复预检把本轮账本当成并发事务。\n            history.prepare_network_operation(self.deployment)\n        run_folder = safe_directory(self.paths.at("/run/reality-site"))\n        folder = Path(tempfile.mkdtemp(prefix="network-tune-", dir=run_folder))\n        folder.chmod(0o700)\n        servers, threads = [], []\n        guard = None\n        report = {"schema": 1, "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),\n                  "applied": False, "results": [], "swap": {"added_bytes": 0},\n                  "scope": "家里联通↔本 VPS；Linux TCP 不改变 TUIC/Hysteria2 的应用 QUIC 算法。"}\n        completed = False\n        report_path = None\n        try:\n            self.backend = self.backend_factory(self.deployment, folder)\n            initial = self.backend.call(["sysctl", "-n", "net.ipv4.tcp_available_congestion_control"]).stdout.split()\n            loaded = False\n            if "bbr" not in initial and shutil.which("modprobe"):\n                # 注册当前内核已经提供的原生模块，绝不升级内核或改全局默认算法。\n                probe = self.backend.call(["modprobe", "tcp_bbr"], check=False)\n                loaded = probe.returncode == 0\n            baseline = self.backend.baseline()\n            baseline["initial_available_algorithms"] = initial\n            baseline["native_bbr_module_load_requested"] = "bbr" not in initial\n            baseline["native_bbr_module_loaded"] = loaded\n            report["baseline"] = baseline\n            capacities, devices, join_timeout = self.inputs(args, self.backend.addresses())\n            report.update(capacities=capacities, devices=devices, addresses=self.address_map)\n            persistence = SysctlPersistence(self.deployment).capture()\n            guard = self.transaction_factory(self.backend, folder, baseline)\n            self.backend.guard = guard\n            self.backend.status = lambda case: self.host.say(\n                "IPv" + str(case["family"]) + " " + case["kind"].upper() +\n                " " + case["direction"] + " 临时入口 " + case["address"] + ":" + str(case["port"]))\n            self.backend.expected_algorithm = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]\n            if not self.arg(args, "tune_skip_compare", False):\n                report["socket_hook_compiled"] = self.backend.compile_shim(baseline["available_algorithms"])\n            self.controller = SessionController(self.backend)\n            endpoints = []\n            for family, address in self.address_map.items():\n                server = ControlServer(family, 0, self.controller)\n                servers.append(server)\n                port = server.server_address[1]\n                host = "[" + address + "]" if family == 6 else address\n                endpoints.append({"family": family, "url": "http://" + host + ":" + str(port)})\n                self.host.say("已创建本轮 IPv" + str(family) + " 控制入口：" + endpoints[-1]["url"])\n                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1},\n                                          name="network-tune-http-" + str(family), daemon=True)\n                thread.start()\n                threads.append(thread)\n            self.host.say("请在 Win11 配套 exe 中确认直连，并隐藏粘贴下面的一次性连接码；45 分钟后失效。")\n            self.host.say("测速会产生真实双向流量。IPv4/IPv6、TCP 单流/四流、UDP 分级均会独立测试；"\n                          "临时端口不自动修改防火墙，取消或失败时保留/恢复原参数。")\n            self.host.say(self.controller.bootstrap(endpoints))\n            deadline = time.monotonic() + join_timeout\n            with self.controller.condition:\n                while self.controller.client is None:\n                    guard.ensure_active()\n                    if self.controller.aborted or time.monotonic() > deadline:\n                        raise TuneError("未等到有效 Win11 客户端，未应用固定调优值。")\n                    self.controller.condition.wait(timeout=1)\n            missing = [family for family in self.address_map\n                       if not self.controller.client["ipv" + str(family)]]\n            if missing:\n                raise TuneError("Windows 缺少 IPv" + "、".join(map(str, missing)) +\n                                " 能力；双栈测绘不完整，未跳过家族保存配置。")\n            self.backend.begin_sampling()\n            before, before_memory, before_failures = self.phase("基线双栈 TCP/UDP/RTT 测绘",\n                                                               self.matrix("baseline"))\n            report["results"].extend(before)\n            report["baseline_memory_samples"] = before_memory\n            if before_failures or not stable_tcp(before) or any(not row.get("success") for row in before):\n                raise TuneError("基线存在失败、重复吞吐波动或内存采样缺失；不能以固定参数掩盖。")\n            if any(row["kind"] == "tcp" and not row.get("algorithm_verified") for row in before):\n                raise TuneError("没有核实 VPS 当前 TCP 算法，不能判断调优收益。")\n            planner_baseline = copy.deepcopy(baseline)\n            planner_baseline["memory"]["mem_available"] = min(\n                row["mem_available"] for row in [baseline["memory"], *before_memory])\n            plan = buffer_plan(planner_baseline, before, capacities, devices)\n            report["buffer_plan"] = plan\n            self.host.say("BDP = " + str(plan["bandwidth_bps"]) + " bit/s × " +\n                          str(plan["rtt_p95_ms"]) + " ms ÷ 8000 = " +\n                          str(plan["bdp_bytes"]) + " 字节；本轮缓冲预算 " +\n                          str(plan["buffer_bytes"] // MiB) + " MiB。")\n            if plan["memory_capped"]:\n                self.host.say("物理内存/设备预算限制了窗口，不能承诺填满套餐带宽；Swap 不承担 socket RAM。")\n            algorithm = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]\n            if not self.arg(args, "tune_skip_compare", False):\n                algorithm, evidence = self.algorithm_candidate(baseline)\n                report["algorithm_comparison"] = evidence\n                report["results"].extend(evidence.get("results", []))\n            candidate = dict(plan["candidate"], **{"net.ipv4.tcp_congestion_control": algorithm})\n            report["candidate"] = candidate\n            if self.arg(args, "tune_dry_run", False):\n                report["decision"] = "仅测绘和预算，未临时写全机 sysctl，未新增 Swap。"\n            else:\n                accepted = False\n                candidates = [("candidate", candidate)]\n                if not self.arg(args, "tune_no_fallback", False):\n                    fallback = self.fallback_candidate(baseline, plan, algorithm)\n                    if fallback != candidate:\n                        candidates.append(("fallback", fallback))\n                for phase, trial in candidates:\n                    # 剩余时限不足时不启动不能完成的复测。\n                    workload = self.matrix(phase)\n                    estimate = sum(row["count"] * 2 + 5 if row["kind"] == "ping" else\n                                   row["seconds"] + row["omit"] + 5 for row in workload)\n                    if time.time() + estimate + 30 >= self.controller.auth.expires:\n                        report["decision"] = "会话剩余时间不足，原参数保持；未启动额外候选。"\n                        break\n                    if all(trial[key] == baseline["sysctl"][key] for key in trial):\n                        report["decision"] = "实测候选与现有原生参数一致，不重复写入。"\n                        continue\n                    guard.apply(trial)\n                    self.backend.expected_algorithm = trial["net.ipv4.tcp_congestion_control"]\n                    try:\n                        after, after_memory, failures = self.phase(\n                            "BDP 候选完整复测" if phase == "candidate" else "受内存约束的参考备选复测",\n                            workload)\n                        report["results"].extend(after)\n                        report.setdefault("trial_memory_samples", {})[phase] = after_memory\n                        network_ok, message = accepts_candidate(before, after)\n                        memory_ok, memory_message = accepts_memory(before_memory, after_memory,\n                                                                   read_failures=failures)\n                        reliable = stable_tcp(after) and all(row.get("algorithm_verified", True)\n                                                           for row in after if row["kind"] == "tcp")\n                        report.setdefault("trials", []).append({"phase": phase, "values": trial,\n                            "accepted": network_ok and memory_ok and reliable, "network": message,\n                            "memory": memory_message, "repeat_reliable": reliable})\n                        if network_ok and memory_ok and reliable:\n                            guard.verify()\n                            backup = persistence.write(trial, guard, "BDP " + str(plan["bdp_bytes"]) +\n                                                       " 字节；socket 最大值受物理 RAM 约束。")\n                            guard.commit()\n                            report.update(applied=True, selected=trial, backup=backup, decision=message)\n                            accepted = True\n                            break\n                    finally:\n                        if not accepted:\n                            report.setdefault("rollbacks", []).append(guard.rollback())\n                            self.backend.expected_algorithm = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]\n                if not accepted and "decision" not in report:\n                    report["decision"] = "候选没有达到收益/稳定性门槛，原配置已保留/恢复。"\n                # Swap 独立于窗口收益，仅使用未临时改全机参数的基线证据。\n                if not self.arg(args, "tune_no_swap", False):\n                    if self.backend.sample_failures:\n                        report["swap"]["reason"] = "内存读数存在失效，未自动新增 Swap。"\n                    else:\n                        disk = shutil.disk_usage(self.paths.root).free\n                        swap = swap_plan(baseline, before_memory, disk)\n                        swap["effective_total"] = baseline["memory"].get("effective_total",\n                                                                        baseline["memory"]["mem_total"])\n                        report["swap_plan"] = swap\n                        report["swap"] = SwapAllocator(self.deployment).apply(swap, self.controller.session_id)\n                else:\n                    report["swap"]["reason"] = "用户参数要求不新增 Swap。"\n            report["final_sysctl"] = {key: self.backend.get_sysctl(key) for key in SYSCTL_KEYS}\n            report["completed_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()\n            report_path = self.report(report)\n            self.host.say(report["decision"])\n            self.host.say("本轮报告：" + report_path)\n            # 完成结果先交给客户端；等待它取走已签名摘要后再关闭 listener。\n            self.controller.done({"applied": report["applied"], "decision": report["decision"],\n                                  "algorithm": report["final_sysctl"]["net.ipv4.tcp_congestion_control"],\n                                  "buffer_bytes": plan["buffer_bytes"],\n                                  "swap_added_bytes": report["swap"]["added_bytes"]})\n            completed = True\n            delivered = getattr(self.controller, "done_delivered", None)\n            report["client_done_delivered"] = bool(delivered and delivered.wait(timeout=15))\n            return report\n        except BaseException as error:\n            if guard:\n                report["rollbacks"] = [guard.rollback()]\n            report["error"] = str(error) if isinstance(error, TuneError) else "测试或原生操作未完成，已进入恢复。"\n            if report["applied"]:\n                report["partial_completion"] = "网络候选已经验收并提交；后续独立操作失败不撤销该已提交结果。"\n            report["failed_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()\n            report_path = self.report(report)\n            if self.controller:\n                with self.controller.condition:\n                    self.controller.failure = report["error"]\n                    self.controller.condition.notify_all()\n                time.sleep(1)\n            self.host.say("本轮没有完成全部验收；报告：" + report_path)\n            raise\n        finally:\n            active_exception = sys.exc_info()[0] is not None\n            cleanup_errors = []\n            if self.controller and not completed:\n                try:\n                    self.controller.abort()\n                except Exception:\n                    cleanup_errors.append("控制会话取消失败")\n            for server in servers:\n                for action in ("close_connections", "shutdown", "server_close"):\n                    method = getattr(server, action, None)\n                    if method:\n                        try:\n                            method()\n                        except Exception:\n                            cleanup_errors.append("控制监听 " + action + " 失败")\n            for thread in threads:\n                try:\n                    thread.join(timeout=2)\n                except Exception:\n                    cleanup_errors.append("控制线程清理失败")\n            if self.backend:\n                try:\n                    self.backend.close()\n                except Exception:\n                    cleanup_errors.append("测速进程清理失败")\n            if guard:\n                try:\n                    guard.close()\n                except Exception:\n                    cleanup_errors.append("事务恢复/关闭失败")\n            # 仅清理本轮目录。若原生恢复失败，看门狗仍在运行则保留其账本，\n            # 不能为了「无痕」删除还承担恢复任务的文件，更不清系统日志。\n            watcher = getattr(guard, "watcher", None)\n            watcher_running = bool(watcher and watcher.poll() is None)\n            pending = False\n            if guard and getattr(guard, "journal", None) and guard.journal.is_file():\n                try:\n                    ledger = json.loads(guard.journal.read_text("utf-8"))\n                    unresolved = any(row.get("attempted") for row in ledger.get("keys", {}).values()) or ledger.get("files")\n                    pending = (ledger.get("status") == "recovery_pending" or\n                               (unresolved and ledger.get("status") not in ("committed", "closed", "recovered")))\n                    report["recovery_outcomes"] = ledger.get("recovery", [])\n                except (OSError, ValueError, TypeError):\n                    pending = True\n            removed = False\n            if not watcher_running and not pending and not cleanup_errors:\n                if folder.parent.resolve() == run_folder.resolve() and not folder.is_symlink():\n                    try:\n                        shutil.rmtree(folder)\n                        removed = True\n                    except OSError:\n                        cleanup_errors.append("本轮临时目录清理失败")\n            report["cleanup"] = {"temporary_directory_removed": removed,\n                                 "watchdog_running": watcher_running, "recovery_pending": bool(pending),\n                                 "errors": cleanup_errors}\n            if not removed:\n                report["cleanup"]["retained_ledger_directory"] = str(folder)\n            if report_path:\n                try:\n                    cleaned = self.report_value(report)\n                    private_json(report_path, cleaned)\n                    private_json(self.paths.at("/var/lib/reality-site/network-tune/latest.json"), cleaned)\n                except Exception:\n                    cleanup_errors.append("清理后的报告更新失败")\n            if cleanup_errors and not active_exception:\n                raise TuneError("本轮资源清理未全部完成，已保留恢复账本；请查看报告。")\n'
SOCKS_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""在已安装的 S-UI 中创建专用、带密码认证的 SOCKS5 入站。MIT license。\n\n本助手由 manager 注入 Deployment、SuiBinder 和 SuiMonthlyManager，既可\n作为维护源码加载，也可完整嵌入发布脚本。它不安装第二套代理服务、不修改\n已有用户的凭据、不接管已有入站、不配置防火墙或 Nginx，不重启整个面板。\n\nS-UI 入站 DTO 会丢弃顶层 users，真正认证数据来自 clients.config.socks。\n因此这里严格执行：新用户（尚未分配入站）→ 停用的新入站并绑定用户 →\n实时读回密码与绑定 → 只启用该新入站 → 本机认证握手。每次 POST 之前\n持久保存未决回执，超时或丢失响应不自动重发，不自动删除任何对象。\n"""\nfrom __future__ import annotations\n\nfrom contextlib import contextmanager\nimport copy\nfrom dataclasses import asdict\nimport datetime\nimport getpass\nimport hashlib\nimport http.client\nimport ipaddress\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport secrets\nimport socket\nimport stat\nimport tempfile\nimport warnings\n\n\nOWNER = "reality-site-setup"\nSCHEMA = 1\nRECEIPT = "/var/lib/reality-site/s-ui-socks.json"\nMAX_JSON = 8 * 1024 * 1024\nSOCKS_ARGUMENTS = ("socks_listen", "socks_port", "socks_tag", "socks_username",\n                   "socks_server", "socks_password_file")\n\n\nclass SocksError(RuntimeError):\n    """只包含预先写好的提示；不把 API 原始正文或认证资料放进异常。"""\n\n\ndef canonical(value):\n    return json.dumps(value, ensure_ascii=False, sort_keys=True,\n                      separators=(",", ":"), allow_nan=False).encode("utf-8")\n\n\ndef fingerprint(value):\n    return hashlib.sha256(canonical(value)).hexdigest()\n\n\ndef integer(value, label, low=1, high=(1 << 32) - 1):\n    # bool 是 int 的子类，但 true 绝不能悄悄变成 ID/端口 1。\n    if isinstance(value, bool):\n        raise ValueError(label + "必须是有效整数。")\n    if isinstance(value, str):\n        if not re.fullmatch(r"[0-9]+", value):\n            raise ValueError(label + "必须是有效整数。")\n        value = int(value)\n    if not isinstance(value, int) or not low <= value <= high:\n        raise ValueError(label + "超出允许范围。")\n    return value\n\n\ndef username(value):\n    # 这是新增专用账号的规则，不用于改名或限制面板已有的任意用户名。\n    # ASCII 名称同时适用于 SOCKS 的字节长度和 S-UI 的订阅标识。\n    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{2,63}", value):\n        raise ValueError("SOCKS 用户名需为 3–64 个英文字母、数字、点、下划线或横杠。")\n    return value\n\n\ndef tag(value):\n    if (not isinstance(value, str) or not value or len(value.encode("utf-8")) > 256 or\n            any(ord(c) < 32 or ord(c) == 127 for c in value)):\n        raise ValueError("SOCKS 入站标签为空、过长或含控制字符。")\n    return value\n\n\ndef password(value):\n    # RFC 1929 的用户名、密码长度字段都是一个字节。按 UTF-8 字节数\n    # 检查，不能把“255 个汉字”误当成 255 字节。手工密码至少 12 字节。\n    if (not isinstance(value, str) or not 12 <= len(value.encode("utf-8")) <= 255 or\n            any(ord(c) < 32 or ord(c) == 127 for c in value)):\n        raise ValueError("SOCKS 密码需为 12–255 个 UTF-8 字节，不能包含控制字符。")\n    return value\n\n\ndef safe_parents(path):\n    for parent in Path(path).absolute().parents:\n        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):\n            raise SocksError("SOCKS 私有文件路径经过符号链接或非目录，拒绝操作。")\n\n\ndef private_metadata(metadata):\n    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or\n            stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):\n        raise SocksError("SOCKS 私有文件必须是 root 所有、0600 或更严格的单链接普通文件。")\n\n\ndef private_bytes(path, limit=MAX_JSON):\n    """有界读取自己的回执/凭据；拒绝软链接、FIFO、硬链接与读取竞态。"""\n    path = Path(path).absolute()\n    safe_parents(path)\n    try:\n        before = path.lstat()\n        private_metadata(before)\n        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)\n        fd = os.open(path, flags)\n        try:\n            actual = os.fstat(fd)\n            private_metadata(actual)\n            if (before.st_dev, before.st_ino) != (actual.st_dev, actual.st_ino):\n                raise SocksError("SOCKS 私有文件身份在读取时改变，拒绝操作。")\n            with os.fdopen(fd, "rb", closefd=False) as source:\n                data = source.read(limit + 1)\n        finally:\n            os.close(fd)\n    except OSError:\n        raise SocksError("不能安全读取 SOCKS 私有文件。") from None\n    if len(data) > limit:\n        raise SocksError("SOCKS 私有文件超过允许长度。")\n    return data\n\n\ndef private_read(path):\n    try:\n        return json.loads(private_bytes(path))\n    except (ValueError, UnicodeError):\n        raise SocksError("SOCKS 私有 JSON 文件格式不兼容。") from None\n\n\ndef sync_directory(path):\n    # Linux 目录 fsync 保证 rename 持久化，崩溃后仍保留“可能已发出”的\n    # 请求标记。Windows 只运行 mock 测试，不承担生产权限语义。\n    if os.name == "posix":\n        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)\n        try:\n            os.fsync(fd)\n        finally:\n            os.close(fd)\n\n\ndef private_json(path, value):\n    path = Path(path).absolute()\n    safe_parents(path)\n    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)\n    if path.exists() or path.is_symlink():\n        private_metadata(path.lstat())\n    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8") + b"\\n"\n    fd, temporary = tempfile.mkstemp(prefix=".socks-", dir=path.parent)\n    temporary = Path(temporary)\n    try:\n        os.fchmod(fd, 0o600) if hasattr(os, "fchmod") else temporary.chmod(0o600)\n        with os.fdopen(fd, "wb") as output:\n            output.write(data)\n            output.flush()\n            os.fsync(output.fileno())\n        os.replace(temporary, path)\n        sync_directory(path.parent)\n    finally:\n        temporary.unlink(missing_ok=True)\n\n\ndef password_from_file(path):\n    try:\n        value = private_bytes(path, 4096).decode("utf-8")\n    except UnicodeError:\n        raise SocksError("SOCKS 密码文件必须使用 UTF-8。") from None\n    # 允许文本文件末尾的一次换行，保留密码本身的空格；不能用 strip()\n    # 使输入的密码与客户端使用的密码不一致。多个换行仍会被控制字符检查拒绝。\n    value = value.removesuffix("\\r\\n") if value.endswith("\\r\\n") else value.removesuffix("\\n")\n    return password(value)\n\n\ndef hidden_password():\n    """无 TTY 时禁止 getpass 降级回显；留空生成密码并只写入私有文件。"""\n    try:\n        with warnings.catch_warnings():\n            warnings.simplefilter("error", getpass.GetPassWarning)\n            first = getpass.getpass("SOCKS5 密码（输入不显示；回车生成随机密码）：")\n            if first == "":\n                return secrets.token_urlsafe(24), True\n            password(first)\n            second = getpass.getpass("再次输入 SOCKS5 密码（输入不显示）：")\n    except (EOFError, OSError, getpass.GetPassWarning):\n        raise SocksError("无法安全隐藏输入；非交互运行请使用 --socks-password-file。") from None\n    if first != second:\n        raise ValueError("两次 SOCKS5 密码不一致，尚未创建对象。")\n    return first, False\n\n\ndef json_field(value, label):\n    # 原生 json.RawMessage 返回 JSON 对象/数组。兼容已经确认过的旧数据\n    # 字符串编码，但不把缺字段、非法 JSON 或 null 伪造为有效配置。\n    if isinstance(value, str):\n        try:\n            return json.loads(value)\n        except (ValueError, UnicodeError):\n            raise SocksError(label + "不是有效 JSON。") from None\n    return copy.deepcopy(value)\n\n\ndef rows(api, name, selected_id=None):\n    request = name + ("?id=" + str(integer(selected_id, "对象 ID")) if selected_id is not None else "")\n    obj = api.request(request)\n    if not isinstance(obj, dict) or name not in obj:\n        raise SocksError("S-UI " + name + " 响应格式不兼容，未猜测对象。")\n    values = obj[name]\n    # Go 的 nil slice 在空查询时为 null，等价于没有对象，绝不等价于\n    # 一份可回写的完整用户/入站。所有非空结果都要求真实 ID。\n    if values is None:\n        return []\n    if not isinstance(values, list) or not all(isinstance(row, dict) for row in values):\n        raise SocksError("S-UI " + name + " 列表格式不兼容。")\n    result = copy.deepcopy(values)\n    ids = [integer(row.get("id"), "对象 ID") for row in result]\n    for row, value in zip(result, ids):\n        row["id"] = value\n    if len(ids) != len(set(ids)):\n        raise SocksError("S-UI 对象 ID 重复，尚未写入配置。")\n    if selected_id is not None and any(value != selected_id for value in ids):\n        raise SocksError("S-UI 按 ID 查询返回其他对象，拒绝操作。")\n    return result\n\n\ndef inventory(api):\n    current = {name: rows(api, name) for name in ("clients", "inbounds")}\n    for client in current["clients"]:\n        if not isinstance(client.get("name"), str) or not isinstance(client.get("enable"), bool):\n            raise SocksError("S-UI 用户摘要缺少名称或启用状态。")\n    for inbound in current["inbounds"]:\n        if (not isinstance(inbound.get("tag"), str) or not isinstance(inbound.get("type"), str) or\n                not isinstance(inbound.get("enable"), bool)):\n            raise SocksError("S-UI 入站摘要缺少标签、类型或启用状态。")\n    return current\n\n\ndef one_by_name(current, name, field, value):\n    found = [row for row in current[name] if row.get(field) == value]\n    if len(found) != 1:\n        raise SocksError("新增 SOCKS 对象未唯一读回；没有自动重发请求。")\n    return found[0]\n\n\ndef full_client(api, client_id, parameters, secret, inbound_ids):\n    found = rows(api, "clients", client_id)\n    if len(found) != 1:\n        raise SocksError("新增 SOCKS 用户已删除或没有唯一读回。")\n    client = found[0]\n    required = ("id", "name", "enable", "config", "inbounds", "links", "volume", "expiry")\n    if any(key not in client for key in required):\n        raise SocksError("新增 SOCKS 用户缺少完整字段，未把摘要当作完整用户。")\n    config = json_field(client["config"], "用户配置")\n    assigned = json_field(client["inbounds"], "用户入站列表")\n    links = json_field(client["links"], "用户链接列表")\n    expected = {"socks": {"username": parameters["username"], "password": secret}}\n    if (client["name"] != parameters["username"] or client["enable"] is not True or\n            config != expected or assigned != inbound_ids or not isinstance(links, list) or\n            client["volume"] != 0 or client["expiry"] != 0 or client.get("autoReset", False) is not False):\n        raise SocksError("专用 SOCKS 用户的认证、入站绑定或独立限制已改变，未启用/接管。")\n    return client\n\n\ndef full_inbound(api, inbound_id, parameters, enabled):\n    found = rows(api, "inbounds", inbound_id)\n    if len(found) != 1:\n        raise SocksError("新增 SOCKS 入站已删除或没有唯一读回。")\n    inbound = found[0]\n    required = ("id", "type", "tag", "enable", "tls_id", "addrs", "out_json", "listen", "listen_port")\n    if any(key not in inbound for key in required):\n        raise SocksError("新增 SOCKS 入站缺少完整字段，未把摘要回写为完整入站。")\n    expected_addrs = [{"server": parameters["server"], "server_port": parameters["port"]}]\n    if (inbound["type"] != "socks" or inbound["tag"] != parameters["tag"] or\n            inbound["enable"] is not enabled or inbound["tls_id"] != 0 or\n            inbound["listen"] != parameters["listen"] or inbound["listen_port"] != parameters["port"] or\n            json_field(inbound["addrs"], "入站连接地址") != expected_addrs or\n            not isinstance(json_field(inbound["out_json"], "入站客户端配置"), dict) or\n            any(key in inbound for key in ("users", "tls", "transport", "detour"))):\n        raise SocksError("新增 SOCKS 入站的身份、监听、连接地址或协议已改变，拒绝接管。")\n    return inbound\n\n\ndef read_exact(sock, length):\n    result = bytearray()\n    while len(result) < length:\n        chunk = sock.recv(length - len(result))\n        if not chunk:\n            raise SocksError("SOCKS 本机认证握手提前关闭，未确认认证生效。")\n        result.extend(chunk)\n    return bytes(result)\n\n\ndef auth_probe(address, number, user, secret, *, connector=None):\n    """只做本机握手，不发送 CONNECT/UDP ASSOCIATE，不访问任何代理目标。\n\n    错误密码完全独立随机生成。上游 SOCKS 库可能把错误的尝试密码写入\n    日志，不能用“真实密码改一个字符”的方式泄漏真实密码的大部分内容。\n    """\n    connector = connector or socket.create_connection\n    user_bytes, password_bytes = user.encode("utf-8"), secret.encode("utf-8")\n    wrong = secrets.token_urlsafe(24)\n    while wrong == secret:\n        wrong = secrets.token_urlsafe(24)\n    try:\n        with connector((address, number), timeout=5) as sock:\n            sock.settimeout(5)\n            sock.sendall(b"\\x05\\x01\\x00")\n            if read_exact(sock, 2) != b"\\x05\\xff":\n                raise SocksError("SOCKS 入站没有拒绝无密码认证，验收失败。")\n        for candidate, expected_success in ((password_bytes, True), (wrong.encode("ascii"), False)):\n            with connector((address, number), timeout=5) as sock:\n                sock.settimeout(5)\n                sock.sendall(b"\\x05\\x01\\x02")\n                if read_exact(sock, 2) != b"\\x05\\x02":\n                    raise SocksError("SOCKS 入站未选择用户名密码认证，验收失败。")\n                sock.sendall(b"\\x01" + bytes((len(user_bytes),)) + user_bytes +\n                             bytes((len(candidate),)) + candidate)\n                response = read_exact(sock, 2)\n                if response[0] != 1 or (response[1] == 0) is not expected_success:\n                    raise SocksError("SOCKS 正确/错误密码验收不一致。")\n    except (OSError, http.client.HTTPException):\n        raise SocksError("SOCKS 本机认证握手失败，未输出认证资料。") from None\n    return {"no_auth_rejected": True, "correct_password_accepted": True,\n            "wrong_password_rejected": True, "proxy_target_requested": False}\n\n\nclass SocksInstaller:\n    """manager 的独立入口；创建专用对象，不替用户改变既有认证/账单。"""\n\n    def __init__(self, deployment, host, *, binder=None, monthly=None, clock=None, probe=None):\n        self.deployment, self.host = deployment, host\n        self.paths, self.run = deployment.paths, deployment.run\n        self.binder = binder or host.SuiBinder(deployment)\n        self.monthly = monthly or host.SuiMonthlyManager(deployment, binder=self.binder)\n        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))\n        self.probe = probe or auth_probe\n        self.receipt_path = self.paths.at(RECEIPT)\n\n    def say(self, message):\n        self.host.say(message)\n\n    @contextmanager\n    def shared_lock(self):\n        allowed = False\n        try:\n            with self.monthly.lock():\n                if self.paths.sui_monthly_config.exists() or self.paths.sui_monthly_config.is_symlink():\n                    config = self.monthly.existing()\n                    self.monthly.existing_state(config)\n                    allowed = self.monthly.timer_enabled()\n                yield\n        finally:\n            # SOCKS 操作不打印账单提示；原已启用计划仍在释放共享锁后补查。\n            self.monthly.post_lock_check(allowed, announce=False)\n\n    def existing(self):\n        if not self.receipt_path.exists() and not self.receipt_path.is_symlink():\n            return None\n        value = private_read(self.receipt_path)\n        if (not isinstance(value, dict) or value.get("owner") != OWNER or value.get("schema") != SCHEMA or\n                value.get("status") not in ("pending", "active", "cancelled", "disabled", "verification-failed") or\n                not isinstance(value.get("parameters"), dict) or not isinstance(value.get("backup"), str)):\n            raise SocksError("已有 SOCKS 回执格式、状态或所有权异常，未覆盖。")\n        return value\n\n    def folder(self):\n        safe_parents(self.paths.backups / "placeholder")\n        self.paths.backups.mkdir(parents=True, mode=0o700, exist_ok=True)\n        metadata = self.paths.backups.stat()\n        if metadata.st_uid != 0 or (os.name == "posix" and stat.S_IMODE(metadata.st_mode) & 0o022):\n            raise SocksError("SOCKS 备份父目录必须由 root 管理且其他用户不可写。")\n        prefix = self.clock().strftime("%Y%m%dT%H%M%S%fZ") + "-s-ui-socks-"\n        folder = Path(tempfile.mkdtemp(prefix=prefix, dir=self.paths.backups))\n        folder.chmod(0o700)\n        return folder\n\n    def check_service(self, service):\n        current = self.binder.discover_service(service.unit)\n        fields = ("unit", "binary", "db_folder", "database", "pid")\n        if any(getattr(current, key) != getattr(service, key) for key in fields):\n            raise SocksError("S-UI 实例或进程在操作中改变；未把旧计划提交到新实例。")\n\n    def core_running(self, api):\n        obj = api.request("status?r=sbd")\n        status = obj.get("sbd") if isinstance(obj, dict) else None\n        if (not isinstance(status, dict) or status.get("running") is not True or\n                status.get("maintenance", False) is not False):\n            raise SocksError("S-UI 核心未运行、处于维护模式或状态不兼容，尚未提交 SOCKS 修改。")\n\n    def ports_available(self, current, number, *, own_id=None):\n        # 本功能没有端口复用逻辑；同端口的其他 TCP/UDP socket 或已配置\n        # 入站都停止。不会猜测它能停用，更不会挪走 443/Nginx/SSH/FRP。\n        if any(row.get("id") != own_id and row.get("listen_port") == number for row in current["inbounds"]):\n            raise SocksError("SOCKS 端口已被其他 S-UI 入站配置使用，请选择空闲端口。")\n        result = self.run(["ss", "-H", "-lntup"], quiet=True, timeout=10)\n        if result.returncode != 0:\n            raise SocksError("读取 TCP/UDP 监听端口失败，未猜测空闲状态。")\n        parsed = self.host.parse_listening_ports(result.stdout)\n        if len(parsed) != len([line for line in result.stdout.splitlines() if line.strip()]):\n            raise SocksError("不能完整识别当前 TCP/UDP 监听端口，未猜测空闲状态。")\n        if any(row["port"] == number for row in parsed):\n            raise SocksError("SOCKS 端口已有 TCP/UDP 监听；不会停止或覆盖已有服务。")\n\n    def parameters(self, args, current):\n        def value(key, prompt, default):\n            provided = getattr(args, key, None)\n            return provided if provided is not None else self.host.ask(prompt, default)\n\n        address = str(ipaddress.ip_address(value("socks_listen", "SOCKS5 监听地址（默认仅本机；可选 0.0.0.0 / ::）", "127.0.0.1")))\n        local = self.binder.local_addresses()\n        parsed = ipaddress.ip_address(address)\n        if not parsed.is_unspecified and address not in local:\n            raise ValueError("SOCKS 监听地址必须是本机已配置的 IP，或 0.0.0.0 / ::。")\n        number = integer(value("socks_port", "SOCKS5 TCP 监听端口", "1080"), "SOCKS 端口", 1, 65535)\n        if number in (80, 443):\n            raise ValueError("SOCKS 本功能不复用 80/443，请为 ACME、HTTPS 和 REALITY 保留这些端口。")\n        chosen_user = username(value("socks_username", "新专用 SOCKS5 用户名（即 S-UI 用户名称）", "socks-user"))\n        chosen_tag = tag(value("socks_tag", "新 SOCKS5 入站标签", "socks5-" + str(number)))\n        if any(row["name"] == chosen_user for row in current["clients"]):\n            raise SocksError("该 SOCKS 用户名称已存在；本功能不会修改或复用已有凭据。")\n        if any(row["tag"] == chosen_tag for row in current["inbounds"]):\n            raise SocksError("该 SOCKS 入站标签已存在；本功能不会修改或接管已有入站。")\n        self.ports_available(current, number)\n        default_server = ("::1" if address == "::" else "127.0.0.1" if address == "0.0.0.0" else address)\n        server = str(value("socks_server", "SOCKS5 客户端连接地址（域名或 IP；用于订阅链接）", default_server)).strip()\n        try:\n            server = str(ipaddress.ip_address(server))\n        except ValueError:\n            server = self.host.domain(server)\n        if server in ("0.0.0.0", "::"):\n            raise ValueError("客户端连接地址不能填写通配监听地址。")\n        return {"listen": address, "port": number, "tag": chosen_tag,\n                "username": chosen_user, "server": server}\n\n    def persist(self, receipt, *, expected):\n        # 共享锁约束本脚本的合作进程；外部管理员可能不持锁。保存前还要\n        # 核对自己的上次回执，禁止把新写入的未决记录覆盖为另一次请求。\n        if self.existing() != expected:\n            raise SocksError("SOCKS 回执已被并发修改，未覆盖新记录或发送请求。")\n        receipt = copy.deepcopy(receipt)\n        receipt["updated_at"] = self.clock().isoformat()\n        private_json(Path(receipt["backup"]) / "receipt.json", receipt)\n        private_json(self.receipt_path, receipt)\n        return receipt\n\n    def post(self, api, service, receipt, step, form):\n        self.check_service(service)\n        receipt = self.persist({**receipt, "status": "pending", "step": step}, expected=receipt)\n        try:\n            api.request("save", form)\n        except Exception as error:\n            # HTTP 200 中的 success=false 同样是失败。只保存异常类型，\n            # 不记录 str(error)、响应正文、POST data 或认证资料。\n            failed = {**receipt, "request_error": type(error).__name__, "not_retried": True}\n            self.persist(failed, expected=receipt)\n            raise SocksError("S-UI 未确认 SOCKS 保存成功；请求可能已提交，未自动重发。回执：" +\n                             str(self.receipt_path)) from None\n        return receipt\n\n    def bound_pair(self, api, receipt, secret, *, enabled):\n        parameters = receipt["parameters"]\n        current = inventory(api)\n        client_row = one_by_name(current, "clients", "name", parameters["username"])\n        inbound_row = one_by_name(current, "inbounds", "tag", parameters["tag"])\n        if client_row["id"] != receipt["client_id"] or inbound_row["id"] != receipt["inbound_id"]:\n            raise SocksError("新增 SOCKS 对象的 ID 已改变，拒绝接管其他对象。")\n        # GetAll 的 users 是关联用户名称摘要（包括停用用户），不是可回写\n        # 的认证数组。这里只用来确认没有其他用户被并发绑定到专用入站。\n        if inbound_row.get("users") != [parameters["username"]]:\n            raise SocksError("专用 SOCKS 入站不再仅绑定本次新用户，未启用或修改。")\n        client = full_client(api, receipt["client_id"], parameters, secret, [receipt["inbound_id"]])\n        inbound = full_inbound(api, receipt["inbound_id"], parameters, enabled)\n        return current, client, inbound\n\n    def local_probe(self, api, service, receipt, secret):\n        self.check_service(service)\n        self.core_running(api)\n        current, client, inbound = self.bound_pair(api, receipt, secret, enabled=True)\n        parameters = receipt["parameters"]\n        address = parameters["listen"]\n        connect = "::1" if address == "::" else "127.0.0.1" if address == "0.0.0.0" else address\n        # 复用现有监听所有权核验，确认这确实是所选 S-UI 主进程的\n        # TCP socket，不能把另一服务碰巧回应 SOCKS 当成验收成功。\n        endpoint = self.host.SuiEndpoint("http", connect, parameters["port"], "/", connect)\n        self.binder.listeners(service, [endpoint])\n        observed = self.probe(connect, parameters["port"], parameters["username"], secret)\n        if observed != {"no_auth_rejected": True, "correct_password_accepted": True,\n                        "wrong_password_rejected": True, "proxy_target_requested": False}:\n            raise SocksError("SOCKS 本机认证验收未返回完整证据。")\n        # 握手期间可能有独立管理员改配置，再读一次，不能把旧认证证据\n        # 与新用户状态拼接成成功。此锁不被描述为跨 API 的数据库 CAS。\n        self.bound_pair(api, receipt, secret, enabled=True)\n        return observed, client, inbound\n\n    def review_pending(self, api, service, previous):\n        """重新进入时实时观察未决创建；不重发，不自动继续剩余写入。"""\n        current = inventory(api)\n        parameters = previous["parameters"]\n        clients = [row for row in current["clients"] if row["name"] == parameters.get("username")]\n        inbounds = [row for row in current["inbounds"] if row["tag"] == parameters.get("tag")]\n        self.say("上次 SOCKS 创建尚未确认；当前同名用户 " + str(len(clients)) +\n                 " 个、同标签入站 " + str(len(inbounds)) + " 个，未重新提交。")\n        # 只有“启用请求已发出”的阶段且 ID 都已经确认，才能以只读\n        # 验收把迟到的成功恢复为 active。其他半完成阶段不自动续写。\n        if previous.get("step") == "enable-sent" and previous.get("client_id") and previous.get("inbound_id"):\n            credentials = private_read(Path(previous["backup"]) / "credentials.json")\n            if not isinstance(credentials, dict) or credentials.get("username") != parameters.get("username"):\n                raise SocksError("未决 SOCKS 的私有凭据不兼容，未猜测认证。")\n            secret = password(credentials.get("password"))\n            observed, client, inbound = self.local_probe(api, service, previous, secret)\n            active = self.persist({**previous, "status": "active", "step": "verified",\n                                   "authentication": observed}, expected=previous)\n            self.say("上次启用现已通过实时认证读回；没有发送新的保存请求。")\n            return active\n        raise SocksError("请先在 S-UI 核对未决专用用户/入站及回执；本功能不会重复创建、删除或接管：" +\n                         str(self.receipt_path))\n\n    def disable_new_inbound(self, api, service, receipt):\n        """认证验收失败时只停用本次已确认的新入站，绝不恢复全数据库。\n\n        ID 在本次创建后已经确认，且在操作前列表中不存在；停用前再次\n        检查协议/标签/监听/客户端地址和服务进程。若身份改变或 API 不可用，\n        保留未决回执停止，不能盲目停用另一个管理员改变后的对象。\n        """\n        self.check_service(service)\n        current = full_inbound(api, receipt["inbound_id"], receipt["parameters"], True)\n        disabled = copy.deepcopy(current)\n        disabled["enable"] = False\n        private_json(Path(receipt["backup"]) / "inbound-disable-after-failure.json", disabled)\n        receipt = self.post(api, service, receipt, "disable-sent",\n                            {"object": "inbounds", "action": "edit", "data": canonical(disabled).decode("utf-8")})\n        full_inbound(api, receipt["inbound_id"], receipt["parameters"], False)\n        return self.persist({**receipt, "status": "disabled", "step": "disabled-after-verification-failure"},\n                            expected=receipt)\n\n    def install(self, args):\n        """直接命令入口；所有提示只在调用本功能时显示，与主菜单无关。"""\n        self.say("SOCKS5 使用用户名密码认证，本身不提供 TLS；默认仅监听本机 127.0.0.1。")\n        self.say("公网监听请使用可信网络或外层加密；本功能不修改防火墙、Nginx 或已有协议。")\n        with self.shared_lock():\n            previous = self.existing()\n            service = self.binder.discover_service(getattr(args, "sui_service", None))\n            if previous and (previous.get("service") != service.unit or\n                             previous.get("binary") != str(service.binary) or\n                             previous.get("db_folder") != str(service.db_folder)):\n                raise SocksError("已有 SOCKS 回执属于另一 S-UI 实例，未覆盖或接管。")\n            endpoint = self.binder.panel_endpoint(args, service)\n            api = self.binder.api_factory(endpoint, self.binder.access_token(args, service),\n                                         ca_file=getattr(args, "sui_ca_file", None),\n                                         insecure=getattr(args, "sui_api_insecure", False))\n            self.core_running(api)\n            if previous and previous["status"] == "pending":\n                return self.review_pending(api, service, previous)\n            current = inventory(api)\n            parameters = self.parameters(args, current)\n            supplied_file = getattr(args, "socks_password_file", None)\n            secret, generated = ((password_from_file(supplied_file), False) if supplied_file else hidden_password())\n            client = {"enable": True, "name": parameters["username"],\n                      "config": {"socks": {"username": parameters["username"], "password": secret}},\n                      "inbounds": [], "links": [], "volume": 0, "expiry": 0,\n                      "up": 0, "down": 0, "desc": "专用 SOCKS5 认证用户（由 reality-site 创建）",\n                      "group": "reality-site-socks", "remark": "", "delayStart": False,\n                      "autoReset": False, "resetDays": 0, "nextReset": 0,\n                      "totalUp": 0, "totalDown": 0}\n            inbound = {"type": "socks", "tag": parameters["tag"], "enable": False, "tls_id": 0,\n                       "listen": parameters["listen"], "listen_port": parameters["port"],\n                       "addrs": [{"server": parameters["server"], "server_port": parameters["port"]}],\n                       "out_json": {}}\n            folder = self.folder()\n            private_json(folder / "inventory-before.json", current)\n            private_json(folder / "receipt-before.json", previous or {})\n            private_json(folder / "credentials.json", {"username": parameters["username"], "password": secret,\n                                                       "generated": generated})\n            private_json(folder / "client-new.json", client)\n            private_json(folder / "inbound-new-disabled.json", inbound)\n            self.binder.official_backup(service, folder)\n            self.say("即将新建专用 SOCKS5：" + parameters["username"] + " / " + parameters["tag"] +\n                     "；监听 " + parameters["listen"] + ":" + str(parameters["port"]))\n            self.say("客户端连接地址：" + parameters["server"] + ":" + str(parameters["port"]) + "。")\n            self.say("该专用用户：流量不限、永不过期、不开原生自动重置，不共享其他用户的月度账单。")\n            self.say("后续须保持至少一个有效认证用户；停用/删除最后一个用户前应先停用 SOCKS 入站。")\n            self.say("私有备份与认证资料：" + str(folder) + "（目录 0700，文件 0600；密码不回显）。")\n            explicit = all(getattr(args, key, None) is not None for key in SOCKS_ARGUMENTS)\n            if not explicit and not self.host.confirm_yes_no("确认创建以上专用用户和入站"):\n                self.say("已保留私有候选和备份，尚未发送任何 S-UI 保存请求。")\n                return None\n            # 备份/确认期间不能沿用旧列表或旧实例；名称及端口须再次核实。\n            self.check_service(service)\n            self.core_running(api)\n            latest = inventory(api)\n            if (any(row["name"] == parameters["username"] for row in latest["clients"]) or\n                    any(row["tag"] == parameters["tag"] for row in latest["inbounds"])):\n                raise SocksError("确认期间出现同名 SOCKS 对象，尚未发送创建请求。")\n            self.ports_available(latest, parameters["port"])\n            receipt = {"owner": OWNER, "schema": SCHEMA, "status": "pending", "step": "prepared",\n                       "service": service.unit, "binary": str(service.binary), "db_folder": str(service.db_folder),\n                       "database": str(service.database), "pid": service.pid, "endpoint": asdict(endpoint),\n                       "parameters": parameters, "backup": str(folder), "credential_file": str(folder / "credentials.json"),\n                       "client_id": None, "inbound_id": None, "created_at": self.clock().isoformat(),\n                       "operation_id": secrets.token_hex(16), "before_inventory_hash": fingerprint(latest)}\n            receipt = self.persist(receipt, expected=previous)\n            receipt = self.post(api, service, receipt, "client-sent",\n                                {"object": "clients", "action": "new", "data": canonical(client).decode("utf-8")})\n            saved = one_by_name(inventory(api), "clients", "name", parameters["username"])\n            if any(row["id"] == saved["id"] for row in latest["clients"]):\n                raise SocksError("SOCKS 创建返回已有用户 ID，未继续创建入站。")\n            confirmed = full_client(api, saved["id"], parameters, secret, [])\n            private_json(folder / "client-before-inbound.json", confirmed)\n            receipt = self.persist({**receipt, "client_id": saved["id"], "step": "client-confirmed"}, expected=receipt)\n            # 即使面板核心正在运行，这次 new 的 enable=false 也不启动监听；\n            # initUsers 会在数据库事务中把新入站 ID 加到专用用户 inbounds。\n            self.ports_available(inventory(api), parameters["port"])\n            receipt = self.post(api, service, receipt, "inbound-sent",\n                                {"object": "inbounds", "action": "new", "data": canonical(inbound).decode("utf-8"),\n                                 "initUsers": str(receipt["client_id"])})\n            saved_inbound = one_by_name(inventory(api), "inbounds", "tag", parameters["tag"])\n            if any(row["id"] == saved_inbound["id"] for row in latest["inbounds"]):\n                raise SocksError("SOCKS 创建返回已有入站 ID，拒绝启用。")\n            receipt = self.persist({**receipt, "inbound_id": saved_inbound["id"],\n                                    "step": "inbound-confirmed"}, expected=receipt)\n            current, confirmed, disabled = self.bound_pair(api, receipt, secret, enabled=False)\n            private_json(folder / "client-bound.json", confirmed)\n            private_json(folder / "inbound-before-enable.json", disabled)\n            self.check_service(service)\n            self.core_running(api)\n            self.ports_available(current, parameters["port"], own_id=receipt["inbound_id"])\n            # 对完整的最新专用入站仅改 enable，一律不把列表摘要或 users\n            # 回写给 API；后端启用时从已确认的数据库客户端注入真实认证。\n            current, confirmed, disabled = self.bound_pair(api, receipt, secret, enabled=False)\n            candidate = copy.deepcopy(disabled)\n            candidate["enable"] = True\n            private_json(folder / "inbound-enable.json", candidate)\n            receipt = self.post(api, service, receipt, "enable-sent",\n                                {"object": "inbounds", "action": "edit", "data": canonical(candidate).decode("utf-8")})\n            # 出错不重发启用或全库恢复。对于已确认创建的新入站，认证\n            # 验收失败会尝试单独停用；保存响应不明则在 post() 内停止。\n            try:\n                observed, confirmed, enabled = self.local_probe(api, service, receipt, secret)\n            except Exception as error:\n                receipt = self.persist({**receipt, "verification_error": type(error).__name__}, expected=receipt)\n                try:\n                    self.disable_new_inbound(api, service, receipt)\n                except Exception:\n                    raise SocksError("SOCKS 认证验收失败，停用新入站也未能确认；未重试或删除对象，请立即核对回执：" +\n                                     str(self.receipt_path)) from None\n                raise SocksError("SOCKS 认证验收失败，已停用本次新建入站；用户和备份保留，请核对回执：" +\n                                 str(self.receipt_path)) from None\n            private_json(folder / "client-after.json", confirmed)\n            private_json(folder / "inbound-after.json", enabled)\n            receipt = self.persist({**receipt, "status": "active", "step": "verified",\n                                    "authentication": observed}, expected=receipt)\n            self.say("SOCKS5 已创建并验证：无认证被拒绝，正确密码可认证，错误密码被拒绝。")\n            self.say("回执：" + str(self.receipt_path) + "；认证资料：" + str(folder / "credentials.json"))\n            return receipt\n\n\n# 保留简单别名，便于与其他独立助手一样从测试或维护代码加载。\nInstaller = SocksInstaller\n'
YOUTUBE_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""S-UI 服务端 YouTube/Music 域名路由；独立回执，可从实时配置撤销。\n\nGUARD_MODULE 由 manager 显式注入，单文件部署也使用相同的保存事务。\n使用上游 Music、YouTube 各一套规则集，Music 优先，另保留 sniff。\n旧版内联规则块只能凭原私有回执证明归属后，\n在候选审核和 y/n 确认事务内迁移，不能静默移除或接管手工规则。\n"""\nfrom __future__ import annotations\n\nfrom collections import Counter\nimport copy\n\n\nguard = GUARD_MODULE\nLAYOUT = "senshinya-youtube-v1"\nMUSIC_TAG = "reality-site-youtube-music"\nYOUTUBE_TAG = "reality-site-youtube"\nUPSTREAM_BASE = "https://raw.githubusercontent.com/senshinya/singbox_ruleset/main/rule/"\nRULE_URLS = {\n    MUSIC_TAG: UPSTREAM_BASE + "YouTubeMusic/YouTubeMusic.srs",\n    YOUTUBE_TAG: UPSTREAM_BASE + "YouTube/YouTube.srs",\n}\n# 内联域名仅用于识别本脚本的历史回执，绝不生成新版路由。\nLEGACY_MUSIC = ("music.youtube.com",)\nLEGACY_SHARED = ("youtubei.youtube.com", "youtubei.googleapis.com", "youtube.googleapis.com",\n                 "yt3.ggpht.com", "yt4.ggpht.com")\nLEGACY_MEDIA = ("googlevideo.com", "ytimg.com")\nLEGACY_YOUTUBE = ("youtube.com", "youtu.be", "youtube-nocookie.com")\n# 用于诊断现有手工路由是否可能抢先命中，不作为新版规则的匹配数据。\nMEDIA_SUFFIXES = ("youtu.be", "yt.be", "ggpht.com", "ggpht.cn", "ytimg.com", "video.google.com",\n                  "gvt1.com", "gvt2.com", "googlevideo.com", "withyoutube.com")\nPROXY_OUTBOUND_TYPES = frozenset(("socks", "http", "shadowsocks", "vmess", "vless", "trojan",\n                                 "hysteria", "hysteria2", "tuic", "wireguard", "ssh", "tor",\n                                 "anytls", "shadowtls", "naive"))\n\n\ndef _names(value):\n    return [value] if isinstance(value, str) else value if isinstance(value, list) else []\n\n\ndef _scope_matches(rule, inbound_tags):\n    # 无作用域或反向匹配保守视为可能影响所选入站；不凭未知 logical\n    # 条件宣称“肯定不匹配”后越过已有安全策略。\n    scope = guard._inbound_scope(rule)\n    return rule.get("invert", False) or scope is None or bool(set(scope).intersection(inbound_tags))\n\n\ndef _dns_only(rule):\n    return set(_names(rule.get("protocol"))) == {"dns"} and not rule.get("invert", False)\n\n\ndef _is_route(rule):\n    return rule.get("action", "route" if "outbound" in rule else "") == "route"\n\n\ndef _media_overlap(rule):\n    """仅对明确的精确域名/后缀证明不重叠；未知 matcher 保守报告冲突。"""\n    if _dns_only(rule):\n        return False\n    if rule.get("invert") or rule.get("type") == "logical" or any(\n            key in rule for key in ("domain_keyword", "domain_regex", "rule_set", "ip_cidr", "ip_is_private")):\n        return True\n    domains, suffixes = _names(rule.get("domain")), _names(rule.get("domain_suffix"))\n    if not domains and not suffixes:\n        return True\n    for name in domains:\n        if not isinstance(name, str):\n            return True\n        name = name.lower().rstrip(".")\n        if "youtube" in name or any(name == suffix or name.endswith("." + suffix) for suffix in MEDIA_SUFFIXES):\n            return True\n    for suffix in suffixes:\n        if not isinstance(suffix, str):\n            return True\n        suffix = suffix.lower().strip(".")\n        if "youtube" in suffix or any(suffix == other or suffix.endswith("." + other) or other.endswith("." + suffix)\n                                      for other in MEDIA_SUFFIXES):\n            return True\n    return False\n\n\ndef _planted_probe_names(cn_previous):\n    """回执 parameters 里脚本植入的检测域名清单；小写去尾点便于比对。"""\n    if not isinstance(cn_previous, dict) or not isinstance(cn_previous.get("parameters"), dict):\n        return set()\n    values = cn_previous["parameters"].get("probe_domains", [])\n    if isinstance(values, str):\n        values = [values]\n    return {item.lower().rstrip(".") for item in values if isinstance(item, str) and item}\n\n\ndef _probe_only_route(rule, probe_names):\n    """前置路由的全部精确域名都是脚本植入项时放行。\n\n    回国屏蔽的检测例外（含 redirector.gvt1.com / redirector.xn--ngstr-\n    lra8j.com 这类命中媒体后缀的商店下载跳转域）只抢先匹配这些明确域名，\n    不影响 YouTube/Music 规则集的主体流量；管理员手写的宽泛匹配仍照旧拒绝。\n    """\n    if not probe_names or _dns_only(rule):\n        return False\n    if any(key in rule for key in ("domain_suffix", "domain_keyword", "domain_regex", "rule_set")):\n        return False\n    names = _names(rule.get("domain"))\n    if not names:\n        return False\n    return all(isinstance(name, str) and name.lower().rstrip(".") in probe_names for name in names)\n\n\ndef _role(rule, role, scope):\n    """固定匹配范围和入站身份，只允许出站值及 sniff 参数手工编辑。"""\n    if not isinstance(rule, dict) or guard._inbound_scope(rule) != scope:\n        return False\n    if role == "sniff":\n        return (rule.get("action") == "sniff" and {"inbound", "action"} <= set(rule) and\n                set(rule) <= {"inbound", "action", "sniffer", "timeout"})\n    try:\n        guard.valid_tag(rule.get("outbound"))\n    except ValueError:\n        return False\n    expected = {"inbound", "action", "outbound"}\n    if role in ("music", "youtube"):\n        return (set(rule) == expected | {"rule_set"} and rule.get("action") == "route" and\n                guard._one_rule_set(rule, MUSIC_TAG if role == "music" else YOUTUBE_TAG))\n    domain, suffix = {\n        "inline-music": (LEGACY_MUSIC, ()),\n        "inline-shared": (LEGACY_SHARED, LEGACY_MEDIA),\n        "inline-youtube": ((), LEGACY_YOUTUBE),\n        "inline-combined": (LEGACY_SHARED, LEGACY_YOUTUBE + LEGACY_MEDIA),\n    }[role]\n    if domain:\n        expected.add("domain")\n    if suffix:\n        expected.add("domain_suffix")\n    ordered = lambda values: sorted(values) if all(isinstance(value, str) for value in values) else None\n    return (set(rule) == expected and rule.get("action") == "route" and\n            ordered(_names(rule.get("domain"))) == sorted(domain) and\n            ordered(_names(rule.get("domain_suffix"))) == sorted(suffix))\n\n\ndef _definition(tag, detour):\n    return {"type": "remote", "tag": tag, "format": "binary", "url": RULE_URLS[tag],\n            "update_interval": "1d", "http_client": {"detour": guard.valid_tag(detour)}}\n\n\ndef _definitions_index(items):\n    if not isinstance(items, list):\n        raise RuntimeError("YouTube 回执的规则集列表不兼容。")\n    indexed = {}\n    for item in items:\n        try:\n            tag = item["tag"]\n            if tag in indexed or item != _definition(tag, item["http_client"]["detour"]):\n                raise ValueError("Unexpected rule set.")\n        except (KeyError, TypeError, ValueError):\n            raise RuntimeError("YouTube 回执的规则集名称、下载路径或选项不兼容。") from None\n        indexed[tag] = item\n    return indexed\n\n\ndef _block_roles(managed):\n    """同时识别新旧完整块，不按单个域名或 tag 猜测所有权。"""\n    if (not isinstance(managed, dict) or managed.get("dns_servers") != [] or\n            not isinstance(managed.get("rules"), list) or not managed["rules"] or\n            not all(isinstance(rule, dict) for rule in managed["rules"])):\n        raise RuntimeError("YouTube 回执缺少完整的业务及辅助规则块，未猜测删除对象。")\n    count, layout = len(managed["rules"]), managed.get("layout")\n    if layout == LAYOUT and count == 3 and set(_definitions_index(managed.get("rule_sets"))) == set(RULE_URLS):\n        roles = ("sniff", "music", "youtube")\n    elif managed.get("rule_sets") == [] and count == 4 and layout is None:\n        roles = ("sniff", "inline-music", "inline-shared", "inline-youtube")\n    elif managed.get("rule_sets") == [] and count == 3 and layout in (None, "music-youtube-v2"):\n        roles = ("sniff", "inline-music", "inline-combined")\n    else:\n        raise RuntimeError("YouTube 回执的规则布局或版本异常，未猜测删除对象。")\n    scope = guard._inbound_scope(managed["rules"][0])\n    if scope is None or not all(_role(rule, role, scope) for rule, role in zip(managed["rules"], roles)):\n        raise RuntimeError("YouTube 回执的域名范围或入站身份异常。")\n    return roles, scope\n\n\ndef _live_definitions(route, expected):\n    """管理员可引用本脚本的定义，但修改或重复同名定义后不再推断归属。"""\n    index = _definitions_index(expected)\n    rows = guard._array(route, "rule_set") if index else []\n    for tag, saved in index.items():\n        matches = [row for row in rows if tag in guard._tags(row)]\n        if matches != [saved]:\n            raise RuntimeError("YouTube 规则集 " + tag + " 已被修改、移除或重复，无法确认归属。")\n    return copy.deepcopy(expected)\n\n\ndef _rule_markers(rules, roles, scope):\n    """记录已经存在的同形手工规则，撤销后仍把新增/修改的部分旧块视为歧义。"""\n    return Counter(guard.fingerprint(rule) for rule in rules\n                   if any(_role(rule, role, scope) for role in roles[1:]))\n\n\ndef reactivated_receipt(config, previous):\n    """新旧布局的撤销后回读；只恢复内存归属视图，原回执保留给提交前 CAS。\n\n    只有完整块和依赖同时存在才能重新确认归属；部分恢复不能当作已停用。\n    """\n    if not previous or previous.get("status") != "removed":\n        return previous\n    former = previous.get("former_managed")\n    roles, scope = _block_roles(former)\n    expected = former["rules"]\n    count = len(expected)\n    rules = guard._array(guard._section(config, "route"), "rules")\n    starts = [index for index in range(len(rules) - count + 1)\n              if all(_role(rule, role, scope) for rule, role in zip(rules[index:index + count], roles))]\n    if len(starts) > 1:\n        raise RuntimeError("取消后发现多个恢复的旧完整块，归属歧义，未修改规则。")\n    if starts:\n        if rules[starts[0]:starts[0] + count] != expected:\n            raise RuntimeError("取消后的历史规则已恢复但有编辑，无法证明完整归属。")\n        active = copy.deepcopy(previous)\n        active.update(status="active", managed=copy.deepcopy(former))\n        live_block(config, active)\n        return active\n    remaining = former.get("remaining_markers", [])\n    if not isinstance(remaining, list) or any(\n            not isinstance(value, str) or not guard.re.fullmatch(r"[0-9a-f]{64}", value) for value in remaining):\n        raise RuntimeError("YouTube 回执缺少可核验的撤销后规则边界。")\n    if _rule_markers(rules, roles, scope) - Counter(remaining):\n        raise RuntimeError("取消后发现部分恢复或编辑的历史规则，无法证明完整归属；未重复安装或误报已取消。")\n    retained = previous.get("managed")\n    if (not isinstance(retained, dict) or retained.get("rules") != [] or retained.get("dns_servers") != [] or\n            any(item not in former["rule_sets"] for item in\n                _live_definitions(guard._section(config, "route"), retained.get("rule_sets")))):\n        raise RuntimeError("已取消的 YouTube 回执无法证明保留定义的归属。")\n    return previous\n\n\ndef live_block(config, previous):\n    """唯一完整新/旧块可移位；编辑模式只检查历史位置与未改变的前缀。"""\n    if (not isinstance(previous, dict) or previous.get("owner") != guard.OWNER or\n            previous.get("schema") != guard.SCHEMA or previous.get("feature") != "youtube"):\n        raise RuntimeError("YouTube 回执归属或版本异常。")\n    managed = previous.get("managed")\n    roles, scope = _block_roles(managed)\n    expected = managed["rules"]\n    count = len(expected)\n    route = guard._section(config, "route")\n    rules = guard._array(route, "rules")\n    starts = [index for index in range(len(rules) - count + 1)\n              if all(_role(rule, role, scope) for rule, role in zip(rules[index:index + count], roles))]\n    if len(starts) > 1:\n        raise RuntimeError("存在多个完整 YouTube 旧块，归属歧义，未删除任何规则。")\n    if not starts:\n        raise RuntimeError("YouTube 规则已被插入其他规则或改变身份，无法证明完整归属。")\n    start = starts[0]\n    if rules[start:start + count] != expected and (\n            start != managed.get("rule_start") or guard.fingerprint(rules[:start]) != managed.get("prefix_hash")):\n        raise RuntimeError("YouTube 规则同时移位并编辑，无法证明归属；保留现状并停止。")\n    return {"rules": rules[start:start + count], "start": start, "legacy": managed.get("layout") != LAYOUT,\n            "rule_sets": _live_definitions(route, managed["rule_sets"])}\n\n\ndef insertion_index(config, inbound_tags, *, cn_previous=None):\n    """不越过中国屏蔽和前置 reject/DNS，只在普通路由之前加入新策略。"""\n    rules = guard._array(guard._section(config, "route"), "rules")\n    lower = 0\n    if cn_previous and cn_previous.get("status") == "active":\n        current = guard.live_managed_block(config, cn_previous)\n        lower = max(current["rule_indices"]) + 1\n    allowed = {"reject", "sniff", "resolve", "hijack-dns", "route-options"}\n    # 不能在第一条普通 route 处直接结束扫描：它可能只匹配 example.com，\n    # 后面却还有 private IP reject。提前加入媒体 Direct 会绕过原本可达的\n    # 拒绝。以整份实时规则中最后一条适用保护为下界，再检查此前路由。\n    for index, rule in enumerate(rules):\n        if not _scope_matches(rule, inbound_tags):\n            continue\n        if rule.get("action") in allowed or _dns_only(rule):\n            lower = max(lower, index + 1)\n        elif not _is_route(rule):\n            raise RuntimeError(f"第 {index + 1} 条路由动作无法安全判断插入位置；未修改其优先级。")\n    probe_names = _planted_probe_names(cn_previous)\n    for index, rule in enumerate(rules[:lower]):\n        if _scope_matches(rule, inbound_tags) and _is_route(rule) and _media_overlap(rule):\n            if _probe_only_route(rule, probe_names):\n                continue\n            raise RuntimeError(f"第 {index + 1} 条前置 route 会抢先匹配 YouTube/Music；未越过已有拒绝、DNS 或中国屏蔽规则。")\n    for index in range(lower, len(rules)):\n        rule = rules[index]\n        if not _scope_matches(rule, inbound_tags) or _dns_only(rule):\n            continue\n        if _is_route(rule):\n            return index\n    return len(rules)\n\n\ndef _replace_definitions(config, owned, desired):\n    """只操作已证明归属的定义；被管理员引用的定义及其下载选项保持原样。"""\n    existing, requested = _definitions_index(owned), _definitions_index(desired)\n    if not existing and not requested:\n        return []\n    route = guard._section(config, "route")\n    rows = guard._array(route, "rule_set")\n    others = {**config, "route": {key: value for key, value in route.items() if key != "rule_set"}}\n    actual = []\n    for tag in RULE_URLS:\n        matches = [index for index, row in enumerate(rows) if tag in guard._tags(row)]\n        old, target = existing.get(tag), requested.get(tag)\n        if old is None:\n            if target is None:\n                continue\n            if matches or guard._contains_reference(others, tag):\n                raise RuntimeError("YouTube 规则集 " + tag + " 已被其他配置占用，未接管。")\n            rows.append(target)\n        else:\n            if len(matches) != 1 or rows[matches[0]] != old:\n                raise RuntimeError("YouTube 规则集 " + tag + " 归属不明确，未改动。")\n            # 读整个 base（包括 DNS、嵌套规则和其他规则集），避免撤销后悬空。\n            foreign_definitions = [row for index, row in enumerate(rows) if index != matches[0]]\n            if guard._contains_reference(others, tag) or guard._contains_reference(foreign_definitions, tag):\n                target = old\n            if target is None:\n                rows.pop(matches[0])\n            else:\n                rows[matches[0]] = target\n        if target is not None:\n            actual.append(target)\n    if rows:\n        route["rule_set"] = rows\n    else:\n        route.pop("rule_set", None)\n    config["route"] = route\n    return copy.deepcopy(actual)\n\n\ndef actual_outbounds(rules):\n    """按角色读取新旧布局，不依赖历史共享规则的出站。"""\n    return rules[1]["outbound"], rules[-1]["outbound"]\n\n\ndef available_outbounds(inventory):\n    enabled = [row for row in inventory["outbounds"] if row.get("enable", True)]\n    direct = [row for row in enabled if row["type"] == "direct" and not row.get("detour")]\n    return direct, [row for row in enabled if row in direct or row["type"] in PROXY_OUTBOUND_TYPES]\n\n\ndef validate_download_detours(definitions, inventory):\n    direct, _ = available_outbounds(inventory)\n    if any(item["http_client"]["detour"] not in {row["tag"] for row in direct} for item in definitions):\n        raise RuntimeError("规则集下载使用的 Direct 已删除、停用或设置 detour；请检查出站后重选整组配置。")\n\n\ndef _managed_plan(config, rules, definitions, start, core_version):\n    guard.canonical(config)\n    direct, youtube = actual_outbounds(rules)\n    return {"config": config, "managed": {"layout": LAYOUT, "rules": copy.deepcopy(rules),\n            "rule_sets": definitions, "dns_servers": [], "rule_start": start,\n            "prefix_hash": guard.fingerprint(config["route"]["rules"][:start])},\n            "parameters": {"inbound_tags": list(dict.fromkeys(_names(rules[0]["inbound"]))),\n                           "direct_outbound": direct, "youtube_outbound": youtube,\n                           "core_version": str(core_version).lstrip("v")}}\n\n\ndef build_plan(config, inbound_tags, direct_outbound, youtube_outbound, core_version,\n               *, previous=None, cn_previous=None, sniff=None, definitions=None, keep_position=False):\n    """在实时配置上建立两条业务路由；入站探测仍是单独的辅助动作。"""\n    guard.parse_version(core_version)\n    tags = list(dict.fromkeys(guard.valid_tag(tag) for tag in inbound_tags))\n    direct, youtube = guard.valid_tag(direct_outbound), guard.valid_tag(youtube_outbound)\n    if not tags:\n        raise ValueError("必须选择已启用代理入站、Music 的现有 Direct 和 YouTube 的现有出站。")\n    result = copy.deepcopy(config)\n    previous = reactivated_receipt(result, previous)\n    route = guard._section(result, "route")\n    old_rules = guard._array(route, "rules")\n    current, owned = None, []\n    if previous and previous.get("status") == "active":\n        current = live_block(result, previous)\n        del old_rules[current["start"]:current["start"] + len(current["rules"])]\n        owned = current["rule_sets"]\n    elif previous and previous.get("status") == "removed":\n        owned = copy.deepcopy(previous["managed"]["rule_sets"])\n    route["rules"] = old_rules\n    result["route"] = route\n    start = insertion_index(result, tags, cn_previous=cn_previous)\n    if keep_position and current:\n        old_start = current["start"]\n        probe_names = _planted_probe_names(cn_previous)\n        if old_start >= start and not any(\n                _scope_matches(rule, tags) and _is_route(rule) and _media_overlap(rule)\n                and not _probe_only_route(rule, probe_names)\n                for rule in old_rules[start:old_start]):\n            start = old_start\n        elif not current["legacy"]:\n            raise RuntimeError("当前 YouTube 规则位置与前置保护或手工路由冲突；请重配整组确认新位置。")\n    if definitions is None:\n        definitions = [_definition(tag, direct) for tag in RULE_URLS]\n    if set(_definitions_index(definitions)) != set(RULE_URLS):\n        raise RuntimeError("YouTube 新配置必须包含上游的两个规则集。")\n    # 在插入自己的引用之前判定哪些规则集还被其他配置借用。\n    applied_definitions = _replace_definitions(result, owned, definitions)\n    helper = {"action": "sniff", "sniffer": ["http", "tls", "quic"]} if sniff is None else copy.deepcopy(sniff)\n    helper["inbound"] = tags\n    if not _role(helper, "sniff", tuple(sorted(tags))):\n        raise RuntimeError("YouTube 入站探测动作不兼容。")\n    # 两个规则固定按 Music → YouTube。上游 YouTube 也包含 music.youtube.com，\n    # 不论先进入哪个菜单，都不能让它抢先命中；不添加独立媒体规则。\n    rules = [helper,\n             {"inbound": tags, "rule_set": [MUSIC_TAG], "action": "route", "outbound": direct},\n             {"inbound": tags, "rule_set": [YOUTUBE_TAG], "action": "route", "outbound": youtube}]\n    result["route"]["rules"] = old_rules[:start] + rules + old_rules[start:]\n    return _managed_plan(result, rules, applied_definitions, start, core_version)\n\n\ndef build_app_update_plan(config, previous, app, outbound, core_version, *, cn_previous=None):\n    """保留另一应用的实时出站与入站范围；仅旧布局需要迁移规则本身。"""\n    guard.parse_version(core_version)\n    if app not in ("youtube", "music"):\n        raise ValueError("应用只接受 youtube 或 music。")\n    target = guard.valid_tag(outbound)\n    previous = reactivated_receipt(config, previous)\n    if not previous or previous.get("status") != "active":\n        raise RuntimeError("单应用局部更新需要已有且可证明归属的规则块。")\n    current = live_block(config, previous)\n    rules = current["rules"]\n    direct, youtube = actual_outbounds(rules)\n    if current["legacy"]:\n        return build_plan(config, _names(rules[0]["inbound"]), target if app == "music" else direct,\n                          target if app == "youtube" else youtube, core_version, previous=previous,\n                          cn_previous=cn_previous, sniff=rules[0], keep_position=True)\n    result = copy.deepcopy(config)\n    all_rules = result["route"]["rules"]\n    start = current["start"]\n    del all_rules[start:start + len(rules)]\n    tags = _names(rules[0]["inbound"])\n    safe_start = insertion_index(result, tags, cn_previous=cn_previous)\n    if start < safe_start or any(_scope_matches(rule, tags) and _is_route(rule) and _media_overlap(rule)\n                                 for rule in all_rules[safe_start:start]):\n        raise RuntimeError("当前 YouTube 规则位置与前置保护或手工路由冲突；请重配整组确认新位置。")\n    rules[1 if app == "music" else -1]["outbound"] = target\n    all_rules[start:start] = copy.deepcopy(rules)\n    return _managed_plan(result, rules, current["rule_sets"], start, core_version)\n\n\ndef build_removal_plan(config, previous, core_version):\n    guard.parse_version(core_version)\n    current = live_block(config, previous)\n    roles, scope = _block_roles(previous["managed"])\n    result = copy.deepcopy(config)\n    route = guard._section(result, "route")\n    rules = guard._array(route, "rules")\n    del rules[current["start"]:current["start"] + len(current["rules"])]\n    route["rules"] = rules\n    result["route"] = route\n    retained = _replace_definitions(result, current["rule_sets"], [])\n    former = {"rules": current["rules"], "rule_sets": current["rule_sets"], "dns_servers": []}\n    markers = _rule_markers(rules, roles, scope)\n    if markers:\n        former["remaining_markers"] = sorted(markers.elements())\n    if "layout" in previous["managed"]:\n        former["layout"] = previous["managed"]["layout"]\n    return {"config": result, "managed": {"rules": [], "rule_sets": retained, "dns_servers": []},\n            "parameters": dict(previous["parameters"], core_version=str(core_version).lstrip("v")),\n            "former_managed": former,\n            "operation": "remove", "final_status": "removed"}\n\n\ndef syntax_fragment(managed):\n    """验证规则集引用和 HTTP client 的 detour，不复制任何代理凭据。"""\n    rules, sets = managed["rules"], managed["rule_sets"]\n    tags = list(dict.fromkeys([rule["outbound"] for rule in rules if "outbound" in rule] +\n                              [item["http_client"]["detour"] for item in sets]))\n    return {"log": {"level": "error"}, "outbounds": [{"type": "direct", "tag": tag} for tag in tags],\n            "route": {"rules": copy.deepcopy(rules), "rule_set": copy.deepcopy(sets)}}\n\n\nclass YouTubeRouter(guard.RouteGuard):\n    """与中国屏蔽共享锁及提交观察，使用独立回执证明媒体规则归属。"""\n    feature = "youtube"\n\n    def __init__(self, deployment, host, **kwargs):\n        super().__init__(deployment, host, **kwargs)\n        self.receipt_path = self.paths.at("/var/lib/reality-site/s-ui-youtube.json")\n\n    def china_receipt(self, service):\n        path = self.paths.at("/var/lib/reality-site/s-ui-route-guard.json")\n        if not path.exists() and not path.is_symlink():\n            return None\n        receipt = guard.private_read(path)\n        if receipt.get("service") != service.unit or receipt.get("db_folder") != str(service.db_folder):\n            return None\n        return receipt\n\n    def selection(self, args, inventory, previous, *, app=None, config=None, current=None):\n        """首次建立完整块；已有块的单应用选择保留另一应用实时范围。\n\n        单应用局部更新不能把入站回车全选结果套给另一应用。因此已有完整\n        块时直接展示、保留其实时入站；首次配置仍使用原多选并支持回车全选。\n        未被选择的应用出站若已失效，明确停止，不能自动改成另一条出口。\n        """\n        if app not in (None, "youtube", "music"):\n            raise ValueError("应用只接受 youtube 或 music。")\n        selectable = [row for row in inventory["inbounds"]\n                      if row["type"] in guard.PROXY_TYPES and row.get("enable", True)]\n        if not selectable:\n            raise RuntimeError("没有可选的已启用代理入站。")\n        given = getattr(args, "sui_inbound_tags", None)\n        partial = app is not None and current is not None\n        if partial:\n            tags = list(dict.fromkeys(_names(current["rules"][0]["inbound"])))\n            self.say("仅更新" + (" YouTube" if app == "youtube" else " YouTube Music") +\n                     " 出站；保留实时入站范围：" + ", ".join(guard.clean_label(tag) for tag in tags))\n            if given is not None:\n                requested = list(dict.fromkeys(guard.valid_tag(value.strip())\n                    for value in given.split(",") if value.strip()))\n                if set(requested) != set(tags):\n                    raise ValueError("单应用更新保留两条规则的现有入站范围；要更换入站请重配整组。")\n        elif given is not None:\n            tags = [guard.valid_tag(value.strip()) for value in given.split(",") if value.strip()]\n        else:\n            self.say("应用 YouTube/Music 分流的已启用代理入站：")\n            for index, row in enumerate(selectable, 1):\n                self.say(f"  {index}: {guard.clean_label(row[\'tag\'])} / {guard.clean_label(row[\'type\'])}")\n            default = ",".join(str(index) for index in range(1, len(selectable) + 1))\n            entered = self.host.ask("选择入站序号（回车全选，多个用逗号分隔）", default) or default\n            if not guard.re.fullmatch(r"\\d+(?:\\s*,\\s*\\d+)*", entered):\n                raise ValueError("入站多选仅接受本轮列表的数字序号。")\n            indices = list(dict.fromkeys(int(value.strip()) for value in entered.split(",")))\n            if any(value < 1 or value > len(selectable) for value in indices):\n                raise ValueError("入站序号超出当前可选列表。")\n            tags = [selectable[value - 1]["tag"] for value in indices]\n        if not tags or not set(tags) <= {row["tag"] for row in selectable}:\n            raise ValueError("所选入站不在当前已启用代理列表。")\n        # direct 的非空 detour 表示仍经另一出站；不能以 type 或名称冒充\n        # VPS 本机直连。YouTube 可选真实 Direct 或代理，代理的澳门出口\n        # 位置无法由标签证明；最终保存仍需展示实际选择并经过 y/n 确认。\n        direct_rows, youtube_rows = available_outbounds(inventory)\n        if not partial and not direct_rows:\n            raise RuntimeError("请先在 S-UI 出站管理创建已启用且无 detour 的 Direct（本台 VPS 直连）出站。")\n        parameters = previous.get("parameters", {}) if previous else {}\n\n        def choose(rows, argument, key, title):\n            self.say(title + "：")\n            for index, row in enumerate(rows, 1):\n                self.say(f"  {index}: {guard.clean_label(row[\'tag\'])} / {guard.clean_label(row[\'type\'])}")\n            supplied = getattr(args, argument, None)\n            preferred = parameters.get(key)\n            tags = {row["tag"] for row in rows}\n            # 单选只有一个实时候选时可直接作为回车默认；多个候选只复用本轮\n            # 核验仍存在的当前出站，不根据“澳门”等标签猜测哪条出口更合适。\n            default = preferred if preferred in tags else rows[0]["tag"] if len(rows) == 1 else ""\n            if supplied is not None:\n                # 命令参数始终表示稳定 tag，不把纯数字 tag 当成当前列表序号。\n                # 列表序号只用于交互，避免库存顺序变动改变非交互调用的含义。\n                if supplied not in tags:\n                    raise ValueError("必须明确选择本轮列出的一个现有出站 tag。")\n                return supplied\n            default_index = next((str(index) for index, row in enumerate(rows, 1)\n                                  if row["tag"] == default), "")\n            hint = ("回车采用 " + guard.clean_label(default)) if default else "多个候选须明确选择"\n            entered = self.host.ask("选择出站序号或 tag（单选；" + hint + "）", default_index)\n            entered = (entered or default_index).strip()\n            # 使用序号作为交互默认，纯数字输入也始终按序号解释。即使某个\n            # 实际 tag 本身是数字，仍能按其展示序号选择，不与默认 tag 混淆。\n            if guard.re.fullmatch(r"\\d+", entered):\n                index = int(entered)\n                if not 1 <= index <= len(rows):\n                    raise ValueError("出站序号超出本轮可选列表。")\n                return rows[index - 1]["tag"]\n            if entered not in tags:\n                raise ValueError("必须明确选择本轮列出的一个现有出站序号或 tag。")\n            return entered\n\n        if partial:\n            direct, youtube = actual_outbounds(current["rules"])\n            if app == "youtube":\n                if direct not in {row["tag"] for row in direct_rows}:\n                    raise RuntimeError("另一应用 Music 的实时出站已失效或不是无 detour 的 Direct；请先修复 Music，本轮未自动更改它。")\n                self.say("保留 Music 的实时出站（本台 VPS 直连）：" + guard.clean_label(direct))\n                youtube = choose(youtube_rows, "sui_youtube_outbound", "youtube_outbound",\n                                 "选择 YouTube 出站（Direct 为本台 VPS 直连；代理需自行确认澳门出口）")\n            else:\n                if youtube not in {row["tag"] for row in youtube_rows}:\n                    raise RuntimeError("另一应用 YouTube 的实时出站已失效；请先修复 YouTube，本轮未自动更改它。")\n                self.say("保留 YouTube 的实时出站：" + guard.clean_label(youtube))\n                if not direct_rows:\n                    raise RuntimeError("没有可选的无 detour Direct，请先在 S-UI 创建 Music 使用的本机直连出站。")\n                direct = choose(direct_rows, "sui_music_outbound", "direct_outbound", "选择 Music 的本台 VPS Direct 直连出站（无 detour）")\n        else:\n            if app == "youtube" and getattr(args, "sui_music_outbound", None) is None and len(direct_rows) == 1:\n                direct = direct_rows[0]["tag"]\n                self.say("首次配置：Music 使用本轮唯一的 Direct：" + guard.clean_label(direct) + "（本台 VPS 直连）")\n            else:\n                direct = choose(direct_rows, "sui_music_outbound", "direct_outbound", "选择 Music 的本台 VPS Direct 直连出站（无 detour）")\n            if app == "music":\n                self.say("首次建立两条规则，还需确认 YouTube 的出站；可选本机 Direct 或现有代理。")\n                # 只有实际 final 已是有效 Direct/代理出站时才能预填；仍列出并请求\n                # 单选，最终 y 确认会展示两个应用的完整首次配置。\n                final = guard._section(config or {}, "route").get("final")\n                if final in {row["tag"] for row in youtube_rows}:\n                    parameters = dict(parameters, youtube_outbound=final)\n                youtube = choose(youtube_rows, "sui_youtube_outbound", "youtube_outbound",\n                                 "选择 YouTube 首次默认出站（Direct 为本台 VPS 直连；代理需自行确认澳门出口）")\n            else:\n                youtube = choose(youtube_rows, "sui_youtube_outbound", "youtube_outbound",\n                                 "选择 YouTube 出站（Direct 为本台 VPS 直连；代理需自行确认澳门出口）")\n        return list(dict.fromkeys(tags)), direct, youtube\n\n    def complete(self, receipt, observation):\n        receipt = copy.deepcopy(receipt)\n        receipt.update(status=receipt.get("final_status", "active"), verified_at=self.clock().isoformat(),\n                       observed_core=observation["status"])\n        guard.private_json(self.receipt_path, receipt)\n        if receipt["status"] == "removed":\n            self.say("已取消本脚本的 YouTube/Music 配置，保留中国屏蔽及其他原路由；核心重建已确认。")\n        else:\n            self.say("YouTube/Music 路由已读回一致并确认核心重建。匹配顺序：Music → YouTube。")\n        return receipt\n\n    def setup(self, settings, args, *, remove=False):\n        try:\n            return self._setup(settings, args, remove=remove)\n        finally:\n            self.cleanup_drafts()\n\n    def _setup(self, settings, args, *, remove=False):\n        app = getattr(args, "sui_youtube_app", None)\n        if app not in (None, "youtube", "music"):\n            raise ValueError("应用只接受 youtube 或 music。")\n        with self.shared_lock():\n            previous, service, endpoint, api = self.connect(args)\n            if previous and previous["status"] not in ("active", "removed"):\n                return self.resume_pending(api, previous)\n            self.other_pending(service)\n            snapshot, inventory, initial = guard.load_snapshot(api), guard.load_inventory(api), guard.core_status(api)\n            if not initial["running"] or initial["maintenance"]:\n                raise RuntimeError("核心未运行或处于维护模式，尚未修改 YouTube 配置。")\n            ownership_previous = reactivated_receipt(snapshot.config, previous)\n            if remove:\n                if not previous:\n                    self.say("没有本脚本创建的 YouTube 回执，未删除管理员规则。")\n                    return None\n                if ownership_previous["status"] == "removed":\n                    plan = {"config": snapshot.config, "managed": previous["managed"],\n                            "parameters": dict(previous["parameters"], core_version=initial["core_version"])}\n                    return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory, {})\n                plan = build_removal_plan(snapshot.config, ownership_previous, initial["core_version"])\n            else:\n                preferences = ownership_previous\n                current = None\n                if ownership_previous and ownership_previous["status"] == "active":\n                    current = live_block(snapshot.config, ownership_previous)\n                    preferences = copy.deepcopy(ownership_previous)\n                    live_music, live_youtube = actual_outbounds(current["rules"])\n                    preferences["parameters"].update(direct_outbound=live_music, youtube_outbound=live_youtube)\n                tags, direct, youtube = self.selection(args, inventory, preferences, app=app,\n                                                       config=snapshot.config, current=current)\n                china = self.china_receipt(service)\n                if app is not None and current is not None:\n                    plan = build_app_update_plan(snapshot.config, ownership_previous, app,\n                        direct if app == "music" else youtube, initial["core_version"], cn_previous=china)\n                else:\n                    plan = build_plan(snapshot.config, tags, direct, youtube, initial["core_version"],\n                                      previous=ownership_previous, cn_previous=china,\n                                      sniff=current["rules"][0] if current else None)\n                validate_download_detours(plan["managed"]["rule_sets"], inventory)\n                if previous and previous["status"] == "removed" and ownership_previous["status"] == "active":\n                    plan["final_status"] = "active"\n            if snapshot.model == guard.PANEL_TABLES:\n                # 表模型的空列表在官方通道落地后表现为缺键；先统一口径再比较。\n                plan["config"] = guard.normalize_panel_view(plan["config"])\n            if plan["config"] == snapshot.config:\n                return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory, {})\n            folder = self.folder()\n            guard.private_json(folder / "base-before.json", snapshot.config)\n            guard.private_json(folder / "receipt-before.json", previous or {})\n            guard.private_json(folder / "base-candidate.json", plan["config"])\n            guard.private_json(folder / "managed-block.json", plan["managed"])\n            self.binder.official_backup(service, folder)\n            if remove:\n                self.say("即将移除可证明归属的 YouTube/Music 规则与未被其他配置引用的定义。")\n            else:\n                checked = folder / "youtube-syntax-fragment.json"\n                guard.private_json(checked, syntax_fragment(plan["managed"]))\n                with self.matching_checker(args, initial["core_version"]) as binary:\n                    self.run([binary, "check", "-c", checked], quiet=True, timeout=30)\n                if current and current["legacy"]:\n                    self.say("本次会把原内联规则迁为 senshinya 的两条规则，并保留 sniff 辅助。")\n                if app is not None and current is not None:\n                    self.say("保留另一应用的实时出站与现有入站范围。")\n                self.say("1. YouTube Music：" + guard.clean_label(direct))\n                self.say("2. YouTube：" + guard.clean_label(youtube))\n                self.say("按上游规则集的域名/IP 匹配；Direct 指本台 VPS 出口。前置拒绝、DNS 和中国屏蔽仍优先。")\n                self.say("两条路由与规则集定义已通过同版本 checker；真实媒体访问需要客户端验证。")\n            self.say("完整候选与原生数据库备份：" + str(folder))\n            if snapshot.stamp is None:\n                self.say("面板无 configStamp：会保存前复核，但无法消除外部管理员同时写入的窗口。")\n            return self.submit_plan(api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,\n                                    prompt="确认取消 YouTube/Music 配置" if remove else "确认保存以上 YouTube/Music 路由")\n'
DNS_UNLOCK_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""修改实际 DNS 配置来源的交互助手；临时校验在私有目录，保留原生网络设置。\n\n本模块不把运行时 resolvectl 命令当成持久配置，不解引用覆盖 resolv.conf。\nNetplan 只编辑真正生效的 YAML；native networkd 编辑原 .network 文件；\nNetworkManager 通过当前 keyfile connection 的原生属性保存；独立 resolved\n使用受管 drop-in。不能证明来源时停止，而不是任选一种文件写入。\nDNS 服务器可达与媒体地区解锁是两件事，验证结果不承诺某个媒体已经解锁。\n"""\nfrom __future__ import annotations\n\nfrom contextlib import contextmanager, ExitStack, nullcontext\nimport copy\nfrom dataclasses import dataclass, field\nimport hashlib\nimport ipaddress\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport socket\nimport stat\nimport tempfile\nimport time\nimport urllib.parse\n\nOWNER = "reality-site-setup"\nSCHEMA = 1\nFEATURE = "dns"\nBACKUP_MODULE = None\nGUARD_MODULE = None\nNETPLAN_DNS_LEAVES = (("nameservers", "addresses"), ("dhcp4-overrides", "use-dns"),\n                      ("dhcp6-overrides", "use-dns"), ("ra-overrides", "use-dns"))\nNETWORKD_DNS_FIELDS = {"dns": ("Network", "DNS"), "dhcp": ("DHCP", "UseDNS"),\n                       "dhcp4": ("DHCPv4", "UseDNS"), "dhcp6": ("DHCPv6", "UseDNS"),\n                       "ra": ("IPv6AcceptRA", "UseDNS")}\n\n\ndef digest(value):\n    return hashlib.sha256(value if isinstance(value, bytes) else value.encode("utf-8")).hexdigest()\n\n\ndef addresses(value):\n    """DNS 输入是完整的新上游列表；空输入不能悄悄加入旧普通/解锁 DNS。"""\n    if not isinstance(value, str) or not value.strip():\n        raise ValueError("请输入至少一个 DNS IP 地址，多个使用逗号或空格分隔。")\n    result = []\n    for item in re.split(r"[,\\s]+", value.strip()):\n        try:\n            address = ipaddress.ip_address(item)\n        except ValueError as error:\n            raise ValueError("DNS 需填写 IPv4/IPv6 地址，不填写协议、端口或域名：" + item) from error\n        if address.is_unspecified or address.is_loopback or address.is_multicast or address.is_link_local:\n            raise ValueError("DNS 地址不能是空地址、回环、组播或无接口范围的链路本地地址：" + item)\n        if str(address) not in result:\n            result.append(str(address))\n    return result\n\n\ndef yaml_document(content):\n    """拒绝重复键、合并键和别名；否则一个地址节点可能实际关联多个接口。"""\n    try:\n        import yaml\n    except ImportError as error:\n        raise RuntimeError("Netplan 来源校验需要 python3-yaml；请安装此原生依赖后重试。") from error\n    for token in yaml.scan(content):\n        if isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken)):\n            raise ValueError("Netplan YAML 含别名、锚点或显式标签，不能证明局部编辑范围。")\n\n    class UniqueLoader(yaml.SafeLoader):\n        pass\n\n    def mapping(loader, node, deep=False):\n        result = {}\n        for key_node, value_node in node.value:\n            if key_node.value == "<<":\n                raise ValueError("Netplan YAML 含合并键。")\n            key = loader.construct_object(key_node, deep=deep)\n            if not isinstance(key, str) or key == "<<" or key in result:\n                raise ValueError("Netplan YAML 含重复、非字符串或合并键。")\n            result[key] = loader.construct_object(value_node, deep=deep)\n        return result\n\n    UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)\n    value = yaml.load(content, Loader=UniqueLoader)\n    if not isinstance(value, dict):\n        raise ValueError("Netplan YAML 顶层不是映射。")\n    return yaml, value, yaml.compose(content, Loader=UniqueLoader)\n\n\ndef yaml_patch(content, changes):\n    """依照 AST 的字符区间替换叶节点，保留不相关原文、缩进、注释及顺序。\n\n    PyYAML 的 end_mark 对 block sequence 包含末尾换行和下一字段前的缩进，\n    不能直接把整区间替换成 flow list 后拼接下一 key。逐节点检查原区间的\n    尾部换行并补回同一缩进，再用完整语义比较证明只改允许的叶字段。\n    """\n    yaml, original, _ = yaml_document(content)\n    expected = copy.deepcopy(original)\n    for path, value in changes.items():\n        cursor = expected\n        for key in path[:-1]:\n            if key not in cursor:\n                cursor[key] = {}\n            if not isinstance(cursor[key], dict):\n                raise ValueError("Netplan 目标父节点不是映射：" + ".".join(path))\n            cursor = cursor[key]\n        cursor[path[-1]] = copy.deepcopy(value)\n\n    for path, value in changes.items():\n        _, _, root = yaml_document(content)\n        node = root\n        remaining = list(path)\n        while remaining:\n            if not isinstance(node, yaml.nodes.MappingNode) or node.flow_style:\n                raise ValueError("Netplan 目标需要普通 block mapping，不编辑内联或异常映射。")\n            matches = [(key, child) for key, child in node.value if key.value == remaining[0]]\n            if not matches:\n                break\n            key_node, child = matches[0]\n            remaining.pop(0)\n            if not remaining:\n                start, end = child.start_mark.index, child.end_mark.index\n                old = content[start:end]\n                replacement = json.dumps(value, ensure_ascii=False)\n                if (isinstance(child, yaml.nodes.SequenceNode) and not child.flow_style and\n                        child.start_mark.line > key_node.start_mark.line and\n                        child.start_mark.column <= key_node.start_mark.column):\n                    # YAML允许 "- item" 与父key同缩进，flow值不允许；保留\n                    # 原父key行，只把替代flow值增加到合法的下一层缩进。\n                    replacement = " " * (key_node.start_mark.column + 2 - child.start_mark.column) + replacement\n                if "\\n" in old:\n                    # 仅恢复此节点原本占用的换行/下一 key 缩进；不吞并下一字段。\n                    tail = re.search(r"\\n([ \\t]*)$", old)\n                    replacement += "\\n" + (tail.group(1) if tail else "")\n                content = content[:start] + replacement + content[end:]\n                break\n            node = child\n        else:\n            continue\n        if remaining:\n            nested = copy.deepcopy(value)\n            for key in reversed(remaining):\n                nested = {key: nested}\n            fragment = yaml.safe_dump(nested, sort_keys=False, allow_unicode=True).rstrip("\\n")\n            indent = node.start_mark.column\n            fragment = "\\n".join(" " * indent + line for line in fragment.splitlines()) + "\\n"\n            # 插入位置在下一同级字段行首，不能插到它已有的前导空格中间。\n            end = node.end_mark.index\n            line_start = content.rfind("\\n", 0, end) + 1\n            if content[line_start:end].strip():\n                line_start = end\n                fragment = "\\n" + fragment\n            content = content[:line_start] + fragment + content[line_start:]\n    _, actual, _ = yaml_document(content)\n    if actual != expected:\n        raise RuntimeError("Netplan 局部编辑改变了非目标字段；未保存候选。")\n    return content\n\n\ndef yaml_drop(content, path):\n    """只删除一个 DNS 叶键；空父映射显式保留为 {}，避免 YAML 解析成 null。\n\n    不把完整旧 YAML 回放到生产来源。管理员后来增添的 search、use-routes、\n    地址、路由和注释继续保留；内联映射不能证明行范围时明确停止。\n    """\n    yaml, before, node = yaml_document(content)\n    data = before\n    for key in path[:-1]:\n        if not isinstance(data, dict) or key not in data:\n            return content\n        if not isinstance(node, yaml.nodes.MappingNode) or node.flow_style:\n            raise ValueError("Netplan 删除目标不是可局部编辑的 block mapping。")\n        pairs = [(name, value) for name, value in node.value if name.value == key]\n        if len(pairs) != 1:\n            raise ValueError("Netplan 删除目标身份不唯一。")\n        node, data = pairs[0][1], data[key]\n    if not isinstance(data, dict) or path[-1] not in data:\n        return content\n    if not isinstance(node, yaml.nodes.MappingNode) or node.flow_style:\n        raise ValueError("Netplan 删除目标不是可局部编辑的 block mapping。")\n    if len(data) == 1 and len(path) > 1:\n        return yaml_patch(content, {path[:-1]: {}})\n    pairs = [(key, value) for key, value in node.value if key.value == path[-1]]\n    if len(pairs) != 1:\n        raise ValueError("Netplan 删除目标身份不唯一。")\n    key, child = pairs[0]\n    start = content.rfind("\\n", 0, key.start_mark.index) + 1\n    if content[start:key.start_mark.index].strip():\n        raise ValueError("Netplan DNS 键与其他内容共用一行，未尝试删除。")\n    end = child.end_mark.index\n    line_start = content.rfind("\\n", 0, end) + 1\n    if line_start > start and not content[line_start:end].strip():\n        end = line_start\n    else:\n        newline = content.find("\\n", end)\n        end = len(content) if newline < 0 else newline + 1\n    result = content[:start] + content[end:]\n    expected = copy.deepcopy(before)\n    parent = expected\n    for part in path[:-1]:\n        parent = parent[part]\n    parent.pop(path[-1])\n    if yaml_document(result)[1] != expected:\n        raise RuntimeError("Netplan DNS 删除改变了其他字段，未保存。")\n    return result\n\n\ndef netplan_dns_fields(definition):\n    """备份仅记录四个 DNS 叶的原值/存在性，不捕获整个 override 映射。"""\n    result = []\n    for parent_name, key in NETPLAN_DNS_LEAVES:\n        parent = definition.get(parent_name, {})\n        if not isinstance(parent, dict):\n            raise ValueError("Netplan DNS 父节点不是映射。")\n        result.append({"path": [parent_name, key], "parent_present": parent_name in definition,\n                       "present": key in parent, "value": copy.deepcopy(parent.get(key))})\n    return result\n\n\ndef validate_netplan_fields(fields):\n    if not isinstance(fields, list) or len(fields) != len(NETPLAN_DNS_LEAVES):\n        raise ValueError("Netplan DNS 备份缺少完整的有限字段描述。")\n    result = []\n    for expected, item in zip(NETPLAN_DNS_LEAVES, fields):\n        if (not isinstance(item, dict) or set(item) != {"path", "parent_present", "present", "value"} or\n                item["path"] != list(expected) or type(item["parent_present"]) is not bool or\n                type(item["present"]) is not bool or (item["present"] and not item["parent_present"])):\n            raise ValueError("Netplan DNS 备份的字段范围或存在性异常。")\n        if not item["present"]:\n            if item["value"] is not None:\n                raise ValueError("缺省 DNS 字段不能携带值。")\n        elif expected[-1] == "addresses":\n            if not isinstance(item["value"], list) or not all(isinstance(value, str) for value in item["value"]):\n                raise ValueError("Netplan DNS 地址备份不是列表。")\n            if item["value"] and addresses(",".join(item["value"])) != item["value"]:\n                raise ValueError("Netplan DNS 地址备份不是明确、去重的 IP 列表。")\n        elif type(item["value"]) is not bool:\n            raise ValueError("Netplan use-dns 备份必须为布尔值。")\n        result.append(copy.deepcopy(item))\n    return result\n\n\ndef restore_netplan_fields(content, prefix, fields):\n    """应用旧 DNS 叶到本轮源；新出现的非 DNS 父键从不整块覆盖。"""\n    for item in validate_netplan_fields(fields):\n        path = prefix + tuple(item["path"])\n        content = (yaml_patch(content, {path: item["value"]}) if item["present"] else yaml_drop(content, path))\n        # 原先不存在的父映射仅在本轮也没有任何其他键时移除。管理员新增\n        # 的 use-routes/search 等会让此分支保留父节点，不被旧存在性吞掉。\n        _, current, _ = yaml_document(content)\n        definition = current\n        for key in prefix:\n            definition = definition[key]\n        parent = item["path"][0]\n        if not item["parent_present"] and parent in definition and definition[parent] == {}:\n            content = yaml_drop(content, prefix + (parent,))\n    return content\n\n\ndef capture_ini_fields(content, fields):\n    values = ini_values(content)\n    return {name: [value for section, key, value in values if (section, key) == pair]\n            for name, pair in fields.items()}\n\n\ndef validate_ini_fields(fields, expected):\n    """只允许固定 DNS 键的有限单行值，不让备份新增 section 或注入命令。"""\n    if not isinstance(fields, dict) or set(fields) != set(expected):\n        raise ValueError("DNS INI 备份的字段范围异常。")\n    for name, values in fields.items():\n        if (not isinstance(values, list) or len(values) > 128 or\n                any(not isinstance(value, str) or len(value) > 1024 or\n                    any(ord(char) < 32 for char in value) for value in values)):\n            raise ValueError("DNS INI 备份不是有限的普通单行值。")\n        if name != "dns" and expected is NETWORKD_DNS_FIELDS and any(\n                value.lower() not in ("", "yes", "no", "true", "false", "1", "0") for value in values):\n            raise ValueError("UseDNS 备份不是原生布尔值。")\n    return copy.deepcopy(fields)\n\n\ndef ini_values(content):\n    """读取 networkd/resolved/keyfile 的有效键序列，保留重复键的顺序语义。"""\n    section = None\n    result = []\n    for line in content.splitlines():\n        value = line.strip()\n        if not value or value.startswith(("#", ";")):\n            continue\n        if value.startswith("[") and value.endswith("]"):\n            section = value[1:-1]\n        elif "=" in value and section:\n            key, field_value = value.split("=", 1)\n            result.append((section, key.strip(), field_value.strip()))\n        else:\n            raise ValueError("配置包含不能安全解释的 continuation 或 INI 语法。")\n    return result\n\n\ndef network_without_dns(content):\n    return [(section, key, value) for section, key, value in ini_values(content)\n            if not (section == "Network" and key == "DNS")\n            and not (section in ("DHCP", "DHCPv4", "DHCPv6", "IPv6AcceptRA") and key == "UseDNS")]\n\n\ndef ini_patch(content, fields):\n    """仅替换指定 section/key；保留其余原文，并以空值清空旧累加 DNS。"""\n    lines = content.splitlines(keepends=True)\n    result, section, emitted, found_sections = [], None, set(), set()\n    for line in lines:\n        stripped = line.strip()\n        if stripped.startswith("[") and stripped.endswith("]"):\n            section = stripped[1:-1]\n            found_sections.add(section)\n            result.append(line)\n            for (target_section, key), values in fields.items():\n                if target_section == section and (section, key) not in emitted:\n                    result.extend(key + "=" + value + "\\n" for value in values)\n                    emitted.add((section, key))\n            continue\n        if section and "=" in stripped and not stripped.startswith(("#", ";")):\n            key = stripped.split("=", 1)[0].strip()\n            if (section, key) in fields:\n                continue\n        result.append(line)\n    for (section, key), values in fields.items():\n        if (section, key) in emitted:\n            continue\n        if not values:\n            continue\n        if result and not result[-1].endswith("\\n"):\n            result[-1] += "\\n"\n        result.append("\\n[" + section + "]\\n")\n        result.extend(key + "=" + value + "\\n" for value in values)\n        emitted.add((section, key))\n    candidate = "".join(result)\n    allowed = set(fields)\n    before = [(s, k, v) for s, k, v in ini_values(content) if (s, k) not in allowed]\n    after = [(s, k, v) for s, k, v in ini_values(candidate) if (s, k) not in allowed]\n    if before != after:\n        raise RuntimeError("INI DNS 编辑改变了非目标键，未保存。")\n    return candidate\n\n\ndef file_snapshot(path):\n    """同一文件描述符读取正文和身份；读取期间换源或改写即拒绝。\n\n    DNS 候选、有限字段备份和 staging 必须来自这一份正文，不能分别\n    再读文件后把旧定义、新候选及第三份哈希拼成一个可提交计划。\n    """\n    path = Path(path)\n    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):\n        raise RuntimeError("权威 DNS 配置不能是未核验的符号链接：" + str(path))\n    if not path.exists():\n        return {"absent": True}, None\n    def signature(metadata):\n        return (metadata.st_dev, metadata.st_ino, metadata.st_nlink, metadata.st_size,\n                metadata.st_mtime_ns, metadata.st_ctime_ns, metadata.st_mode,\n                metadata.st_uid, metadata.st_gid)\n    initial = path.lstat()\n    if not stat.S_ISREG(initial.st_mode) or initial.st_nlink != 1:\n        raise RuntimeError("权威 DNS 配置需要普通单链接文件：" + str(path))\n    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)\n    with os.fdopen(os.open(path, flags), "rb") as source:\n        metadata = os.fstat(source.fileno())\n        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1 or\n                signature(initial) != signature(metadata)):\n            raise RuntimeError("权威 DNS 配置需要普通单链接文件：" + str(path))\n        content = source.read()\n        after = os.fstat(source.fileno())\n        current = path.lstat()\n        if (path.is_symlink() or any(parent.is_symlink() for parent in path.parents) or\n                signature(metadata) != signature(after) or\n                signature(metadata) != signature(current)):\n            raise RuntimeError("DNS 配置在读取期间被改写或替换，未使用混合快照：" + str(path))\n    return {"sha256": digest(content), "mode": stat.S_IMODE(metadata.st_mode),\n            "uid": metadata.st_uid, "gid": metadata.st_gid}, content\n\n\ndef file_identity(path):\n    return file_snapshot(path)[0]\n\n\ndef resolv_link(path):\n    """链接身份只记录原链接字符串；从不把 /run 的目标写回 /etc。"""\n    if path.is_symlink():\n        return {"link": os.readlink(path)}\n    return file_identity(path)\n\n\ndef dns_status(content):\n    result = {}\n    for line in content.splitlines():\n        match = re.match(r"\\s*(?:Link\\s+\\d+\\s+\\(([^)]+)\\)|(Global)):\\s*(.*)$", line)\n        if not match:\n            if line.strip():\n                raise ValueError("resolvectl dns 输出格式不兼容。")\n            continue\n        values = []\n        for item in match[3].split():\n            # resolved 支持 DNS#TLS-name；显示保留原信息，地址比较单独处理。\n            address_part = item.partition("#")[0]\n            try:\n                ipaddress.ip_address(address_part)\n            except ValueError as error:\n                raise ValueError("resolvectl 包含非普通 DNS 地址；需完整端点配置：" + item) from error\n            values.append(item)\n        result[match[1] or "global"] = values\n    return result\n\n\ndef stable_network(link, addr, routes):\n    """排除自然倒计时和统计计数；地址、路由、MTU及管理状态必须保持原语义。"""\n    links = [{key: item.get(key) for key in ("ifname", "mtu", "flags", "operstate", "master", "link_type")}\n             for item in link]\n    addrs = []\n    for item in addr:\n        for entry in item.get("addr_info", []):\n            addrs.append({"ifname": item.get("ifname"), **{key: entry.get(key)\n                for key in ("family", "local", "prefixlen", "scope", "label", "flags")}})\n    route_values = [{key: item.get(key) for key in\n        ("dst", "gateway", "dev", "table", "metric", "protocol", "scope", "type", "pref", "nexthops")}\n        for item in routes]\n    order = lambda value: json.dumps(value, sort_keys=True, ensure_ascii=False)\n    return {"links": sorted(links, key=order), "addresses": sorted(addrs, key=order),\n            "routes": sorted(route_values, key=order)}\n\n\ndef dns_server_fields(server):\n    """仅捕获 DNS 端点字段；detour/strategy/其他路由策略不属于恢复范围。"""\n    keys = ("address", "server", "server_port", "path")\n    result = {key: {"present": key in server, "value": copy.deepcopy(server.get(key))} for key in keys}\n    tls = server.get("tls", {})\n    if not isinstance(tls, dict):\n        raise ValueError("DNS TLS 配置不是对象。")\n    result["tls"] = {key: {"present": key in tls, "value": copy.deepcopy(tls.get(key))}\n                     for key in ("enabled", "server_name")}\n    return result\n\n\ndef validate_sui_payload(value):\n    """只接收同实例的选中 DNS 端点；历史字段不能新增出站、规则或用户。"""\n    if (not isinstance(value, dict) or set(value) != {"service", "db_folder", "servers"} or\n            not isinstance(value["service"], str) or not re.fullmatch(r"[A-Za-z0-9_.@:-]+\\.service", value["service"]) or\n            not isinstance(value["db_folder"], str) or not Path(value["db_folder"]).is_absolute() or\n            not isinstance(value["servers"], list) or not 0 < len(value["servers"]) <= 128):\n        raise ValueError("DNS 复合备份的 S-UI 实例或端点列表异常。")\n    tags = []\n    for item in value["servers"]:\n        if (not isinstance(item, dict) or set(item) != {"tag", "type", "fields"} or\n                not isinstance(item["tag"], str) or not item["tag"] or len(item["tag"]) > 256 or\n                any(ord(char) < 32 for char in item["tag"]) or item["type"] not in\n                (None, "udp", "tcp", "https", "tls") or not isinstance(item["fields"], dict) or\n                set(item["fields"]) != {"address", "server", "server_port", "path", "tls"}):\n            raise ValueError("DNS 备份的 server 类型或字段范围异常。")\n        tags.append(item["tag"])\n        fields = item["fields"]\n        if not isinstance(fields["tls"], dict) or set(fields["tls"]) != {"enabled", "server_name"}:\n            raise ValueError("DNS TLS 备份超出允许字段。")\n        for key, field in list((key, fields[key]) for key in ("address", "server", "server_port", "path")) + list(fields["tls"].items()):\n            if not isinstance(field, dict) or set(field) != {"present", "value"} or type(field["present"]) is not bool:\n                raise ValueError("DNS 端点备份缺少字段存在性。")\n            value_part = field["value"]\n            if not field["present"]:\n                if value_part is not None:\n                    raise ValueError("缺省 DNS 端点字段不能携带值。")\n            elif key == "server_port":\n                if type(value_part) is not int or not 1 <= value_part <= 65535:\n                    raise ValueError("DNS 端点端口备份无效。")\n            elif key == "enabled":\n                if type(value_part) is not bool:\n                    raise ValueError("DNS TLS enabled 备份需为布尔值。")\n            elif not isinstance(value_part, str) or len(value_part) > 4096 or any(ord(char) < 32 for char in value_part):\n                raise ValueError("DNS 端点备份不是普通单行字符串。")\n    if len(tags) != len(set(tags)):\n        raise ValueError("DNS 端点备份 tag 重复。")\n    return copy.deepcopy(value)\n\n\ndef sui_component_payload(context, *, target=False):\n    if target:\n        servers = context["plan"]["managed"]["dns_servers"]\n        rows = [{"tag": server["tag"], "type": server.get("type"), "fields": dns_server_fields(server)}\n                for server in servers]\n    else:\n        rows = context["before"]\n    return {"service": context["service"].unit, "db_folder": str(context["service"].db_folder),\n            "servers": copy.deepcopy(rows)}\n\n\ndef patch_dns_servers(config, selected, targets, *, encrypted=None, restore=None):\n    """在最新 DNS 的选中 server tag 上只改端点；规则、final、detour 等原样保留。"""\n    result = copy.deepcopy(config)\n    dns = result.get("dns", {})\n    servers = dns.get("servers", [])\n    if not isinstance(dns, dict) or not isinstance(servers, list):\n        raise ValueError("S-UI DNS 配置格式不兼容。")\n    if not all(isinstance(server, dict) and isinstance(server.get("tag"), str) for server in servers):\n        raise ValueError("S-UI DNS server 缺少可证明身份的唯一 tag。")\n    tags = [server["tag"] for server in servers]\n    if len(set(tags)) != len(tags) or any(tag not in tags for tag in selected):\n        raise ValueError("DNS server tag 重复或所选 tag 已不存在。")\n    changed, before = [], []\n    for server in servers:\n        if server["tag"] not in selected:\n            continue\n        tag, kind = server["tag"], server.get("type")\n        before.append({"tag": tag, "type": kind, "fields": dns_server_fields(server)})\n        if restore is not None:\n            entries = [entry for entry in restore if entry.get("tag") == tag and entry.get("type") == kind]\n            if len(entries) != 1:\n                raise RuntimeError("DNS server 类型或身份改变，未回放旧端点。")\n            fields = entries[0]["fields"]\n            for key in ("address", "server", "server_port", "path"):\n                field = fields[key]\n                if field["present"]:\n                    server[key] = copy.deepcopy(field["value"])\n                else:\n                    server.pop(key, None)\n            tls = copy.deepcopy(server.get("tls", {}))\n            for key in ("enabled", "server_name"):\n                field = fields["tls"][key]\n                if field["present"]:\n                    tls[key] = copy.deepcopy(field["value"])\n                else:\n                    tls.pop(key, None)\n            if tls:\n                server["tls"] = tls\n            else:\n                server.pop("tls", None)\n        elif kind in ("udp", "tcp"):\n            server["server"] = targets[0]\n        elif kind in ("https", "tls"):\n            value = (encrypted or {}).get(tag)\n            parsed = urllib.parse.urlsplit(value or "")\n            scheme = "https" if kind == "https" else "tls"\n            if (parsed.scheme != scheme or not parsed.hostname or parsed.username or parsed.password or\n                    parsed.query or parsed.fragment or (kind == "tls" and parsed.path not in ("", "/"))):\n                raise ValueError("加密 DNS 需要完整 " + scheme + "://域名端点；不能只替换IP并保留旧TLS身份。")\n            try:\n                ipaddress.ip_address(parsed.hostname)\n            except ValueError:\n                hostname = parsed.hostname.encode("idna").decode("ascii")\n            else:\n                raise ValueError("加密 DNS 端点需提供证书匹配的域名；不猜测IP对应的TLS server_name。")\n            server["server"] = hostname\n            server["server_port"] = parsed.port or (443 if kind == "https" else 853)\n            if kind == "https":\n                server["path"] = parsed.path or "/dns-query"\n            tls = copy.deepcopy(server.get("tls", {}))\n            tls.update(enabled=True, server_name=hostname)\n            server["tls"] = tls\n        elif kind is None:\n            raw = server.get("address")\n            if not isinstance(raw, str) or raw in ("local", "") or raw.startswith(("rcode://", "dhcp://")):\n                raise ValueError("所选 legacy DNS 不是普通远程UDP/TCP上游。")\n            parsed = urllib.parse.urlsplit(raw if "://" in raw else "udp://" + raw)\n            if parsed.scheme not in ("udp", "tcp"):\n                raise ValueError("legacy 加密 DNS 需要完整协议迁移；首版不猜测端点。")\n            value = "[" + targets[0] + "]" if ":" in targets[0] else targets[0]\n            suffix = ":" + str(parsed.port) if parsed.port else ""\n            server["address"] = (parsed.scheme + "://" if "://" in raw else "") + value + suffix\n        elif kind == "local":\n            # local 直接读取系统解析器；其 tag、规则和字段都不改。\n            continue\n        else:\n            raise ValueError("所选 DNS 类型不能安全按输入IP修改：" + str(kind))\n        changed.append(copy.deepcopy(server))\n    return result, before, changed\n\n\ndef sui_router(deployment, host, binder=None):\n    """复用已有 CAS/单次保存/核心重建，避免写 S-UI 原生整库。"""\n    if GUARD_MODULE is None:\n        raise RuntimeError("缺少完整 S-UI 路由事务模块，未修改 DNS。")\n    guard = GUARD_MODULE\n\n    class Router(guard.RouteGuard):\n        feature = "dns"\n\n        def __init__(self):\n            super().__init__(deployment, host, binder=binder)\n            self.receipt_path = self.paths.at("/var/lib/reality-site/s-ui-dns-unlock.json")\n\n        def complete(self, receipt, observation):\n            result = copy.deepcopy(receipt)\n            result.update(status="active", verified_at=self.clock().isoformat(),\n                          observed_core=observation["status"])\n            guard.private_json(self.receipt_path, result)\n            self.say("S-UI 所选 DNS 端点已读回一致，并观察到核心重建；原 DNS 路由及出站保持。")\n            return result\n\n        def rollback(self, api, receipt):\n            if getattr(self, "restoring_dns", False):\n                raise RuntimeError("DNS 恢复结果未确认，保留本轮候选和未决回执，未回放旧 base。")\n            return super().rollback(api, receipt)\n\n        def prepare_dns(self, args, targets, *, restore=None):\n            previous, service, endpoint, api = self.connect(args)\n            self.other_pending(service)\n            if previous and previous["status"] in ("pending", "rollback-unconfirmed"):\n                if restore is not None:\n                    raise RuntimeError("S-UI DNS 仍有未决请求，恢复不会回放或重新发送旧请求。")\n                self.resume_pending(api, previous)\n                raise RuntimeError("原 DNS 请求已核验；本轮没有重复发送，请重新进入菜单审核新配置。")\n            snapshot, inventory, status = guard.load_snapshot(api), guard.load_inventory(api), guard.core_status(api)\n            if not status["running"] or status["maintenance"]:\n                raise RuntimeError("S-UI 核心未运行或维护中，尚未修改系统或 S-UI DNS。")\n            dns = snapshot.config.get("dns", {})\n            if not isinstance(dns, dict) or not isinstance(dns.get("servers", []), list):\n                raise ValueError("S-UI DNS 不是兼容对象。")\n            servers = dns.get("servers", [])\n            remote = [server for server in servers if isinstance(server, dict) and\n                      server.get("type") != "local" and server.get("address") != "local"]\n            if not remote:\n                if restore:\n                    raise RuntimeError("备份中的显式 DNS 上游已不存在或类型改变，未忽略复合恢复的 S-UI 部分。")\n                self.say("S-UI DNS 使用 local/系统解析；本次系统来源切换即可生效，保留其原规则。")\n                return None\n            if not all(isinstance(server.get("tag"), str) for server in remote):\n                raise RuntimeError("S-UI 有未命名 DNS 上游，无法证明应编辑对象。")\n            if restore is not None:\n                selected = [entry["tag"] for entry in restore]\n                encrypted = {}\n            else:\n                self.say("S-UI 显式 DNS 上游（未选项保留其原端点）：")\n                for index, server in enumerate(remote, 1):\n                    self.say(f"  {index}: {guard.clean_label(server[\'tag\'])} / " +\n                             str(server.get("type") or server.get("address", "")))\n                given = getattr(args, "dns_sui_tags", None)\n                if given is not None:\n                    selected = [tag.strip() for tag in given.split(",") if tag.strip()]\n                else:\n                    default = ",".join(str(index) for index in range(1, len(remote) + 1))\n                    value = host.ask("选择 DNS 上游序号（回车全选本轮实时列表）", default) or default\n                    if not re.fullmatch(r"\\d+(?:\\s*,\\s*\\d+)*", value):\n                        raise ValueError("请输入本轮 DNS 上游序号。")\n                    indices = list(dict.fromkeys(int(item.strip()) for item in value.split(",")))\n                    if any(index < 1 or index > len(remote) for index in indices):\n                        raise ValueError("所选 DNS 上游序号不存在。")\n                    selected = [remote[index - 1]["tag"] for index in indices]\n                encrypted = {}\n                for server in remote:\n                    if server["tag"] in selected and server.get("type") in ("https", "tls"):\n                        encrypted[server["tag"]] = host.ask("DNS " + server["tag"] +\n                            " 使用的完整新加密端点（" +\n                            ("https://dns.example.com/dns-query" if server["type"] == "https" else "tls://dns.example.com") + "）")\n            if not selected:\n                raise ValueError("需明确选择当前 DNS 上游；未使用旧缓存选择。")\n            candidate, before, managed_servers = patch_dns_servers(snapshot.config, selected, targets,\n                encrypted=encrypted, restore=restore)\n            parameters = {"core_version": status["core_version"], "probe_outbound": "reality-site-dns-check",\n                          "server_tags": selected}\n            plan = {"config": candidate, "managed": {"rules": [], "rule_sets": [],\n                    "dns_servers": managed_servers}, "parameters": parameters}\n            if snapshot.model == guard.PANEL_TABLES:\n                # 表模型下空列表经官方通道落地后表现为缺键；先统一口径。\n                plan["config"] = guard.normalize_panel_view(plan["config"])\n            if restore is None:\n                self.say("S-UI 本次端点：普通 UDP/TCP 使用 " + targets[0] +\n                         "；其余输入IP只用于系统完整上游列表。")\n            else:\n                self.say("S-UI 恢复选中上游的原 DNS 端点；不替换其他上游或路由策略。")\n            for server in managed_servers:\n                self.say("  " + server["tag"] + " → " + str(server.get("server") or server.get("address")))\n            return {"previous": previous, "service": service, "endpoint": endpoint, "api": api, "args": args,\n                    "snapshot": snapshot, "inventory": inventory, "status": status, "plan": plan, "before": before,\n                    "restoring": restore is not None}\n\n        def assert_current(self, context):\n            latest = guard.load_snapshot(context["api"])\n            if (latest.config != context["snapshot"].config or latest.stamp != context["snapshot"].stamp or\n                    guard.load_inventory(context["api"]) != context["inventory"] or self.existing() != context["previous"]):\n                raise RuntimeError("S-UI 实际配置或回执在确认期间改变，未提交旧 DNS 计划。")\n            self.other_pending(context["service"])\n\n        def check_dns(self, context):\n            # DNS 部分检查使用原 DNS 引用及有限 dummy 出站；不把它称作整库\n            # 合成的核心配置。保留所有 detour/server tag 可检查原生引用关系。\n            fragment = {"dns": copy.deepcopy(context["plan"]["config"].get("dns", {})),\n                        "outbounds": [{"type": "direct", "tag": row["tag"]}\n                                      for row in context["inventory"]["outbounds"]],\n                        "route": {"rule_set": copy.deepcopy(context["snapshot"].config.get("route", {}).get("rule_set", []))}}\n            with tempfile.TemporaryDirectory(prefix="reality-site-dns-core-check-") as temporary:\n                with self.matching_checker(args=context["args"], version=context["status"]["core_version"]) as binary:\n                    path = Path(temporary) / "dns-syntax-fragment.json"\n                    guard.private_json(path, fragment)\n                    self.run([binary, "check", "-c", path], quiet=True, timeout=30)\n\n        def apply_dns(self, context):\n            self.assert_current(context)\n            if context["snapshot"].config == context["plan"]["config"]:\n                self.say("S-UI DNS 端点已经与本轮一致，无需保存或重建。")\n                return {"status": "active"}\n            # 审核材料先放草稿；submit_plan 在最终 CAS 之后创建、认领唯一\n            # 原生备份目录。不把已认领 marker 复制到第二个原生目录。\n            folder = self.folder()\n            guard.private_json(folder / "base-before.json", context["snapshot"].config)\n            guard.private_json(folder / "base-candidate.json", context["plan"]["config"])\n            guard.private_json(folder / "receipt-before.json", context["previous"] or {})\n\n            class ApprovedHost:\n                # 只有完整计划已经确认后才实例化，普通菜单仍遵循默认n。\n                SKIP_OPERATION_HISTORY = True\n                def __getattr__(self, key):\n                    return getattr(host, key)\n                def confirm_yes_no(self, prompt):\n                    return True\n\n            original_host = self.host\n            self.host = ApprovedHost()\n            self.restoring_dns = context.get("restoring", False)\n            try:\n                return self.submit_plan(context["api"], context["snapshot"], context["inventory"],\n                    context["status"], context["plan"], context["previous"], folder,\n                    context["service"], context["endpoint"])\n            finally:\n                self.host = original_host\n                self.restoring_dns = False\n                self.cleanup_drafts()\n\n    return Router()\n\n\n@dataclass\nclass DNSPlan:\n    kind: str\n    interface: str | None\n    source: str\n    current: list[str]\n    desired: list[str]\n    changes: dict = field(default_factory=dict)\n    files: dict = field(default_factory=dict)\n    identities: dict = field(default_factory=dict)\n    generated: dict = field(default_factory=dict)\n    runtime: dict = field(default_factory=dict)\n    details: dict = field(default_factory=dict)\n    source_documents: dict = field(default_factory=dict)\n\n\nclass DNSManager:\n    def __init__(self, deployment, host, *, sleeper=None, binder=None, backup_store=None):\n        self.deployment, self.host = deployment, host\n        self.paths, self.run = deployment.paths, deployment.run\n        self.sleep = sleeper or time.sleep\n        self.binder = binder\n        self.store = backup_store\n        self.receipt = self.paths.at("/var/lib/reality-site/dns-unlock.json")\n        self.lock_path = self.paths.at("/run/lock/reality-site-dns.lock")\n\n    def say(self, text):\n        self.host.say(text)\n\n    def active(self, unit):\n        return self.run(["systemctl", "is-active", unit], quiet=True, check=False, timeout=10).returncode == 0\n\n    def json_run(self, args):\n        value = json.loads(self.run(args, quiet=True, timeout=15).stdout)\n        if not isinstance(value, list):\n            raise RuntimeError("网络原生命令未返回 JSON 列表。")\n        return value\n\n    def network(self):\n        return stable_network(self.json_run(["ip", "-j", "link", "show"]),\n            self.json_run(["ip", "-j", "addr", "show"]),\n            self.json_run(["ip", "-j", "-4", "route", "show", "table", "all"]) +\n            self.json_run(["ip", "-j", "-6", "route", "show", "table", "all"]))\n\n    def resolved_dns(self):\n        if not self.active("systemd-resolved.service"):\n            return {}\n        return dns_status(self.run(["resolvectl", "dns"], quiet=True, timeout=10).stdout)\n\n    @contextmanager\n    def lock(self):\n        if self.host.fcntl is None:\n            raise RuntimeError("正式 DNS 配置需要 Linux flock；测试须注入临时锁。")\n        self.lock_path.parent.mkdir(parents=True, exist_ok=True)\n        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)\n        with os.fdopen(os.open(self.lock_path, flags, 0o600), "w") as output:\n            self.host.fcntl.flock(output.fileno(), self.host.fcntl.LOCK_EX)\n            yield\n\n    def interface(self, requested=None):\n        candidates = set()\n        for family in ("-4", "-6"):\n            for route in self.json_run(["ip", "-j", family, "route", "show", "default"]):\n                if route.get("dev"):\n                    candidates.add(route["dev"])\n        if requested:\n            if requested not in candidates:\n                raise ValueError("所选接口不在本轮实际默认路由列表中：" + requested)\n            return requested\n        if len(candidates) == 1:\n            return next(iter(candidates))\n        if not candidates:\n            return None\n        self.say("本轮存在多个默认路由接口：" + ", ".join(sorted(candidates)))\n        selected = self.host.ask("请选择要修改 DNS 的接口名（其余接口及 DNS 域路由保留）")\n        if selected not in candidates:\n            raise ValueError("多个接口需要明确选择；未修改 DNS。")\n        return selected\n\n    def netplan_sources(self):\n        """同名文件按 lib→etc→run 覆盖；不同名文件仍按 Netplan 的合并规则核验。"""\n        sources = {}\n        for directory in ("/lib/netplan", "/etc/netplan", "/run/netplan"):\n            folder = self.paths.at(directory)\n            if not folder.exists():\n                continue\n            for path in sorted(folder.glob("*.yaml")):\n                file_identity(path)\n                sources[path.name] = path\n        return [sources[key] for key in sorted(sources)]\n\n    def netplan(self, interface, network_file, desired, *, restore=None):\n        identifier = Path(network_file).name.removeprefix("10-netplan-").removesuffix(".network")\n        matches, all_files = [], self.netplan_sources()\n        identities, documents = {}, {}\n        for path in all_files:\n            metadata, content = file_snapshot(path)\n            if content is None:\n                raise RuntimeError("Netplan 来源在读取期间消失，未生成候选。")\n            identities[str(path)] = metadata\n            documents[str(path)] = content.decode("utf-8")\n            text = documents[str(path)]\n            _, data, _ = yaml_document(text)\n            network = data.get("network", {})\n            if not isinstance(network, dict):\n                raise ValueError("Netplan network 节点异常。")\n            for category in ("ethernets", "bridges", "bonds", "vlans", "wifis", "tunnels"):\n                collection = network.get(category, {})\n                if not isinstance(collection, dict):\n                    raise ValueError("Netplan 接口集合异常。")\n                for key, value in collection.items():\n                    if key == identifier:\n                        if not isinstance(value, dict):\n                            raise ValueError("Netplan 接口节点异常。")\n                        matches.append((path, category, key, value))\n        if len(matches) != 1:\n            raise RuntimeError("Netplan 接口定义不唯一或有多文件合并；未猜测要修改的 YAML。")\n        source, category, key, definition = matches[0]\n        if source.parent != self.paths.at("/etc/netplan"):\n            raise RuntimeError("Netplan 当前 YAML 不是唯一 /etc 持久来源；生成型来源需先修改其上游。")\n        renderer = definition.get("renderer")\n        if renderer and renderer != "networkd":\n            raise RuntimeError("当前 Netplan renderer 不是 networkd；不能套用 networkd 重载。")\n        name = definition.get("set-name", key)\n        if name != interface and definition.get("match", {}).get("name") != interface:\n            raise RuntimeError("Netplan 定义与当前默认路由接口身份不一致。")\n        current = definition.get("nameservers", {}).get("addresses", [])\n        if not isinstance(current, list) or not all(isinstance(value, str) for value in current):\n            raise ValueError("Netplan 当前 nameservers.addresses 格式异常。")\n        prefix = ("network", category, key)\n        changes = {prefix + ("nameservers", "addresses"): list(desired)}\n        # DHCP 或明确启用 RA 的接口须同时停止自动加入其他 DNS。其地址/路由、\n        # use-routes、search/route domains 等其他键不改；不支持的版本由 generate\n        # 在私有 staging root 拒绝，不能先写生产来源再尝试。\n        for family in (4, 6):\n            if definition.get("dhcp" + str(family)) is True:\n                changes[prefix + ("dhcp" + str(family) + "-overrides", "use-dns")] = False\n        if definition.get("accept-ra") is True or "ra-overrides" in definition:\n            changes[prefix + ("ra-overrides", "use-dns")] = False\n        source_text = documents[str(source)]\n        before_fields = netplan_dns_fields(definition)\n        candidate = (restore_netplan_fields(source_text, prefix, restore["fields"])\n                     if restore is not None else yaml_patch(source_text, changes))\n        automatic = any(definition.get("dhcp" + str(family)) is True and\n            definition.get("dhcp" + str(family) + "-overrides", {}).get("use-dns") is not False\n            for family in (4, 6)) or (definition.get("accept-ra") is True and\n                definition.get("ra-overrides", {}).get("use-dns") is not False)\n        plan = DNSPlan("netplan", interface, str(source), list(current), list(desired),\n            changes={"/".join(path): value for path, value in changes.items()},\n            files={str(source): candidate},\n            identities=identities, source_documents=documents,\n            details={"network_file": network_file, "category": category, "id": key,\n                     "source_files": [str(path) for path in all_files], "before_fields": before_fields,\n                     "before_runtime_exact": not automatic,\n                     "runtime_exact": True if restore is None else restore["runtime_exact"]})\n        self.check_netplan_sources(plan)\n        self.stage_netplan(plan)\n        return plan\n\n    def check_netplan_sources(self, plan):\n        current = [str(path) for path in self.netplan_sources()]\n        if current != plan.details["source_files"]:\n            raise RuntimeError("Netplan 权威来源集合在确认期间改变，未提交旧 DNS 计划。")\n        for value, expected in plan.identities.items():\n            if file_identity(value) != expected:\n                raise RuntimeError("Netplan 权威来源在确认期间改变，未使用混合快照：" + value)\n\n    def netplan_generated_files(self, folder):\n        """完整枚举 networkd 的 Netplan 生成文件，辅助设备/链路也不能遗漏。"""\n        files = sorted(Path(folder).glob("*netplan*"))\n        for path in files:\n            if path.suffix not in (".network", ".netdev", ".link") or not path.is_file():\n                raise RuntimeError("Netplan 存在不支持的辅助生成物，未猜测其网络影响：" + str(path))\n            file_identity(path)\n        return files\n\n    def stage_netplan(self, plan):\n        """在临时 root generate；不执行 netplan apply，不触碰宿主 /run 生成物。"""\n        # TemporaryDirectory 清理由 context 自动完成；测试、候选检查没有留存下载、\n        # 系统服务或新的路由。正式备份仅在用户同意相关操作后创建。\n        temp_parent = self.paths.at("/dev/shm")\n        if not temp_parent.is_dir():\n            temp_parent = None\n        with tempfile.TemporaryDirectory(prefix="reality-site-dns-check-", dir=temp_parent) as folder:\n            root = Path(folder)\n            for value in plan.details["source_files"]:\n                path = Path(value)\n                relative = path.relative_to(self.paths.root)\n                target = root / relative\n                target.parent.mkdir(parents=True, exist_ok=True)\n                target.write_bytes(plan.source_documents[value].encode("utf-8"))\n                target.chmod(0o600)\n            for value, content in plan.files.items():\n                target = root / Path(value).relative_to(self.paths.root)\n                target.write_bytes(content.encode("utf-8"))\n            self.run(["netplan", "generate", "--root-dir", root], quiet=True, timeout=30)\n            staged = root / "run/systemd/network"\n            if not staged.is_dir():\n                raise RuntimeError("Netplan staging 未生成可核验的 networkd 配置。")\n            staged_files = self.netplan_generated_files(staged)\n            actual_files = self.netplan_generated_files(self.paths.at("/run/systemd/network"))\n            if {path.name for path in staged_files} != {path.name for path in actual_files}:\n                raise RuntimeError("Netplan staging 将新增或删除当前生成接口集合，未修改来源。")\n            plan.details["generated_identities"] = {}\n            for candidate in staged_files:\n                relative = candidate.relative_to(root).as_posix()\n                actual = self.paths.at("/" + relative)\n                if not actual.is_file() or actual.is_symlink():\n                    raise RuntimeError("Netplan staging 与当前生效生成物集合不同；未修改来源。")\n                metadata, content = file_snapshot(actual)\n                plan.details["generated_identities"][str(actual)] = metadata\n                before, after = content.decode("utf-8"), candidate.read_text("utf-8")\n                if actual.suffix == ".network":\n                    if network_without_dns(before) != network_without_dns(after):\n                        raise RuntimeError("Netplan generate 将改变地址、路由或其他网络字段，未保存 DNS 候选。")\n                    if str(actual) != str(self.paths.at(plan.details["network_file"])):\n                        if ini_values(before) != ini_values(after):\n                            raise RuntimeError("Netplan generate 将改变其他接口的 DNS，未保存。")\n                elif before != after:\n                    raise RuntimeError("Netplan generate 将改变辅助设备或链路生成物，未保存 DNS 候选。")\n                plan.generated[str(actual)] = after\n            target = str(self.paths.at(plan.details["network_file"]))\n            if target not in plan.generated:\n                raise RuntimeError("没有找到所选接口的 staging network 配置。")\n            final_dns = [value for section, key, value in ini_values(plan.generated[target])\n                         if section == "Network" and key == "DNS" and value]\n            if final_dns != plan.desired:\n                raise RuntimeError("Netplan 实际生成的 DNS 与完整目标列表不一致。")\n            self.check_netplan_sources(plan)\n\n    def native_networkd(self, interface, network_file, desired, *, restore=None):\n        source = self.paths.at(network_file)\n        if not network_file.startswith("/etc/systemd/network/"):\n            raise RuntimeError("networkd 配置来自生成目录或发行版来源，无法证明持久源；未改运行时文件。")\n        metadata, content = file_snapshot(source)\n        if content is None:\n            raise RuntimeError("native networkd 持久来源不存在，未提交 DNS 候选。")\n        # 其他 drop-in 可能覆盖 DNS，先识别完整来源；首版不猜测多个作者的合并意图。\n        dropins = []\n        for directory in ("/usr/lib/systemd/network", "/run/systemd/network", "/etc/systemd/network"):\n            dropins.extend(self.paths.at(directory).joinpath(source.name + ".d").glob("*.conf"))\n        if dropins:\n            raise RuntimeError("native networkd 有额外 drop-in，需先核验合并来源；未覆盖其 DNS。")\n        text = content.decode("utf-8")\n        before_fields = capture_ini_fields(text, NETWORKD_DNS_FIELDS)\n        fields = {("Network", "DNS"): ["", *desired],\n                  ("DHCPv4", "UseDNS"): ["no"], ("DHCPv6", "UseDNS"): ["no"],\n                  ("IPv6AcceptRA", "UseDNS"): ["no"]}\n        if restore is not None:\n            values = validate_ini_fields(restore["fields"], NETWORKD_DNS_FIELDS)\n            fields = {pair: values[name] for name, pair in NETWORKD_DNS_FIELDS.items()}\n        candidate = ini_patch(text, fields)\n        current = [value for section, key, value in ini_values(text)\n                   if section == "Network" and key == "DNS" and value]\n        return DNSPlan("networkd", interface, str(source), current, list(desired),\n            files={str(source): candidate}, identities={str(source): metadata},\n            details={"network_file": network_file, "before_fields": before_fields,\n                     "before_runtime_exact": all(before_fields[name] and\n                         before_fields[name][-1].lower() in ("no", "false", "0") for name in ("dhcp4", "dhcp6", "ra")),\n                     "runtime_exact": True if restore is None else restore["runtime_exact"]})\n\n    def networkmanager(self, interface, desired, *, restore=None):\n        uuid = self.run(["nmcli", "-g", "GENERAL.CON-UUID", "device", "show", interface],\n                        quiet=True, timeout=10).stdout.strip()\n        if not re.fullmatch(r"[0-9a-fA-F-]{36}", uuid):\n            return None\n        candidates, profiles = [], {}\n        for directory in ("/etc/NetworkManager/system-connections", "/run/NetworkManager/system-connections"):\n            for path in self.paths.at(directory).glob("*.nmconnection"):\n                identity, raw = file_snapshot(path)\n                if raw is None:\n                    raise RuntimeError("NetworkManager profile 在读取期间消失，未生成候选。")\n                profiles[path] = (identity, raw.decode("utf-8"))\n                if any(section == "connection" and key == "uuid" and value == uuid\n                       for section, key, value in ini_values(profiles[path][1])):\n                    candidates.append(path)\n        if len(candidates) != 1 or "/run/" in str(candidates[0]):\n            raise RuntimeError("NetworkManager profile 不在唯一持久 keyfile；生成型 profile 必须修改其上游来源。")\n        source = candidates[0]\n        metadata, source_text = profiles[source]\n        properties = self.run(["nmcli", "-g", "ipv4.dns,ipv6.dns,ipv4.ignore-auto-dns,ipv6.ignore-auto-dns",\n                               "connection", "show", uuid], quiet=True, timeout=10).stdout.splitlines()\n        if len(properties) != 4 or any(value not in ("yes", "no") for value in properties[2:]):\n            raise RuntimeError("NetworkManager DNS 属性格式不兼容。")\n        current = [item for value in properties[:2] for item in re.split(r"[,;\\s]+", value) if item]\n        new = [",".join(value for value in desired if ipaddress.ip_address(value).version == family)\n               for family in (4, 6)] + ["yes", "yes"]\n        if restore is not None:\n            if restore.get("uuid") != uuid:\n                raise RuntimeError("NetworkManager connection UUID 改变，未回放旧 DNS 属性。")\n            new = list(restore["properties"])\n        return DNSPlan("networkmanager", interface, str(source), current, list(desired),\n            identities={str(source): metadata}, details={"uuid": uuid, "before_properties": properties,\n                                                       "properties": new,\n                "source_non_dns": [(section, key, value) for section, key, value in ini_values(source_text)\n                    if not (section in ("ipv4", "ipv6") and key in ("dns", "ignore-auto-dns"))\n                    and not (section == "connection" and key == "timestamp")],\n                "before_runtime_exact": properties[2:] == ["yes", "yes"],\n                "runtime_exact": True if restore is None else restore["runtime_exact"]})\n\n    def independent_resolved(self, desired, status, *, restore=None):\n        if any(values for key, values in status.items() if key != "global"):\n            raise RuntimeError("resolved 正在使用每链路 DNS；全局 DNS 不能替代它们，需要核验链路权威来源。")\n        source = self.paths.at("/etc/systemd/resolved.conf.d/zz-reality-site-dns.conf")\n        metadata, content = file_snapshot(source)\n        old_text = content.decode("utf-8") if content is not None else ""\n        if content is not None and "# Managed by reality-site-setup" not in old_text:\n            raise RuntimeError("resolved 受管 drop-in 路径已有其他配置，未覆盖。")\n        for directory in ("/usr/lib/systemd/resolved.conf.d", "/run/systemd/resolved.conf.d",\n                          "/etc/systemd/resolved.conf.d"):\n            for path in self.paths.at(directory).glob("*.conf"):\n                if path.name > source.name and any(key in ("DNS", "FallbackDNS")\n                    for section, key, _ in ini_values(path.read_text("utf-8")) if section == "Resolve"):\n                    raise RuntimeError("resolved 存在更晚的 DNS 覆盖来源，未猜测全局有效配置。")\n        candidate = ini_patch(old_text or "# Managed by reality-site-setup\\n[Resolve]\\n",\n                              {("Resolve", "DNS"): ["", " ".join(desired)],\n                               ("Resolve", "FallbackDNS"): [""]})\n        fields = {"dns": ("Resolve", "DNS"), "fallback": ("Resolve", "FallbackDNS")}\n        before_fields = capture_ini_fields(old_text, fields)\n        if restore is not None:\n            values = validate_ini_fields(restore["fields"], fields)\n            candidate = ini_patch(old_text, {pair: values[name] for name, pair in fields.items()})\n            if not restore["source_present"] and not ini_values(candidate):\n                candidate = None\n        return DNSPlan("resolved", None, str(source), list(status.get("global", [])), list(desired),\n            files={str(source): candidate}, identities={str(source): metadata},\n            details={"before_fields": before_fields, "before_source_present": content is not None,\n                     "before_runtime_exact": content is not None and bool(before_fields["dns"]),\n                     "runtime_exact": True if restore is None else restore["runtime_exact"]})\n\n    def regular_resolv(self, desired):\n        path = self.paths.at("/etc/resolv.conf")\n        if path.is_symlink() or not path.is_file():\n            raise RuntimeError("resolv.conf 是生成链接或未知来源；不会解引用后覆盖。")\n        metadata, content = file_snapshot(path)\n        if content is None:\n            raise RuntimeError("静态 resolv.conf 在读取期间消失，未提交 DNS 候选。")\n        text = content.decode("utf-8")\n        if re.search(r"(?im)^\\s*#.*(?:generated|dynamic|resolvconf|networkmanager|dhclient)", text):\n            raise RuntimeError("resolv.conf 声明由其他服务生成，需识别其权威来源。")\n        current, kept = [], []\n        for line in text.splitlines(keepends=True):\n            words = line.partition("#")[0].split()\n            if words and words[0] == "nameserver":\n                if len(words) != 2:\n                    raise ValueError("当前 resolv.conf nameserver 格式异常。")\n                current.append(words[1])\n            else:\n                kept.append(line)\n        candidate = "".join("nameserver " + value + "\\n" for value in desired) + "".join(kept)\n        return DNSPlan("resolv.conf", None, str(path), current, list(desired),\n            files={str(path): candidate}, identities={str(path): metadata})\n\n    def prepare(self, desired, *, interface=None, restore=None):\n        interface = self.interface(interface)\n        status = self.resolved_dns()\n        network_file = ""\n        if interface and self.active("NetworkManager.service"):\n            plan = self.networkmanager(interface, desired, restore=restore)\n            if plan:\n                return self.with_runtime(plan, status)\n        if interface and self.active("systemd-networkd.service"):\n            output = self.run(["networkctl", "status", interface, "--no-pager", "--no-legend"],\n                              quiet=True, check=False, timeout=10).stdout\n            match = re.search(r"(?m)^\\s*Network File:\\s+(/\\S+)\\s*$", output)\n            if match:\n                network_file = match[1]\n                if Path(network_file).name.startswith("10-netplan-"):\n                    plan = self.netplan(interface, network_file, desired, restore=restore)\n                else:\n                    plan = self.native_networkd(interface, network_file, desired, restore=restore)\n                return self.with_runtime(plan, status)\n            raise RuntimeError("networkd 已管理默认路由，但没有可核验 Network File；未改其他配置。")\n        if self.active("systemd-resolved.service"):\n            return self.with_runtime(self.independent_resolved(desired, status, restore=restore), status)\n        return self.with_runtime(self.regular_resolv(desired), status)\n\n    def with_runtime(self, plan, status):\n        key = plan.interface or "global"\n        # 原来源允许自动上游或本轮原生列表不同于静态值时，恢复不能把旧\n        # 租约 DNS 固定成新的静态配置；只核验 DNS 字段、网络身份和解析。\n        plan.details["before_runtime_exact"] = (plan.details.get("before_runtime_exact", True) and\n            (not status or status.get(key, []) == plan.current))\n        plan.runtime = {"network": self.network(), "resolved": status,\n                        "resolv": resolv_link(self.paths.at("/etc/resolv.conf"))}\n        return plan\n\n    def probe(self, values):\n        """直接询问每个目标上游的 UDP/TCP DNS；IPv6 不可达时不伪造 IPv4 映射。"""\n        for value in values:\n            for tcp in (False, True):\n                for kind in ("A", "AAAA"):\n                    command = ["dig", "@" + value, "example.com", kind, "+time=3", "+tries=1", "+nocookie"]\n                    if tcp:\n                        command.append("+tcp")\n                    result = self.run(command, quiet=True, check=False, timeout=8)\n                    if (result.returncode or not re.search(r"status:\\s*NOERROR", result.stdout) or\n                            not re.search(r"\\sIN\\s+" + kind + r"\\s+\\S+", result.stdout)):\n                        raise RuntimeError("目标 DNS " + value + " 的 " + ("TCP" if tcp else "UDP") +\n                                           "/" + kind + " 查询未通过；尚未修改系统。")\n\n    def cas(self, plan):\n        if plan.kind == "netplan":\n            self.check_netplan_sources(plan)\n            generated = [str(path) for path in self.netplan_generated_files(self.paths.at("/run/systemd/network"))]\n            if set(generated) != set(plan.details.get("generated_identities", {})):\n                raise RuntimeError("Netplan 生成物集合在确认期间改变，未提交旧计划。")\n        for value, identity in plan.identities.items():\n            if file_identity(value) != identity:\n                raise RuntimeError("DNS 权威来源在确认期间被修改，未提交旧计划：" + value)\n        for value, identity in plan.details.get("generated_identities", {}).items():\n            if file_identity(value) != identity:\n                raise RuntimeError("Netplan 当前生成物在确认期间被修改，未覆盖：" + value)\n        if self.network() != plan.runtime["network"]:\n            raise RuntimeError("地址、路由或接口状态在确认期间改变，未提交旧 DNS 计划。")\n        if resolv_link(self.paths.at("/etc/resolv.conf")) != plan.runtime["resolv"]:\n            raise RuntimeError("resolv.conf 来源在确认期间改变，未提交。")\n        if self.resolved_dns() != plan.runtime["resolved"]:\n            raise RuntimeError("有效 DNS 在确认期间被修改，未提交旧计划。")\n\n    def reload(self, plan):\n        if plan.kind in ("netplan", "networkd"):\n            if plan.kind == "netplan":\n                self.run(["netplan", "generate"], quiet=True, timeout=30)\n                if plan.generated and {str(path) for path in self.netplan_generated_files(\n                        self.paths.at("/run/systemd/network"))} != set(plan.generated):\n                    raise RuntimeError("生产 Netplan 生成物集合与已核验候选不一致。")\n                for value, expected in plan.generated.items():\n                    actual = Path(value).read_text("utf-8")\n                    if (Path(value).suffix != ".network" and actual != expected) or (\n                            Path(value).suffix == ".network" and ini_values(actual) != ini_values(expected)):\n                        raise RuntimeError("生产 Netplan 生成物与已核验候选不一致。")\n            self.run(["networkctl", "reload"], quiet=True, timeout=15)\n            status = self.resolved_dns()\n            if not (plan.details.get("runtime_exact", True) and status.get(plan.interface) == plan.desired):\n                self.run(["networkctl", "reconfigure", plan.interface], quiet=True, timeout=30)\n        elif plan.kind == "networkmanager":\n            if plan.details.get("rollback_source"):\n                self.run(["nmcli", "connection", "reload"], quiet=True, timeout=20)\n            else:\n                arguments = ["nmcli", "connection", "modify", plan.details["uuid"]]\n                for key, value in zip(("ipv4.dns", "ipv6.dns", "ipv4.ignore-auto-dns", "ipv6.ignore-auto-dns"),\n                                      plan.details["properties"]):\n                    arguments += [key, value]\n                self.run(arguments, quiet=True, timeout=20)\n                plan.details["written_identity"] = file_identity(plan.source)\n            self.run(["nmcli", "device", "reapply", plan.interface], quiet=True, timeout=30)\n        elif plan.kind == "resolved":\n            self.run(["systemctl", "restart", "systemd-resolved.service"], quiet=True, timeout=20)\n        if self.active("systemd-resolved.service"):\n            self.run(["resolvectl", "flush-caches"], quiet=True, timeout=10)\n\n    def verify(self, plan):\n        if self.network() != plan.runtime["network"]:\n            raise RuntimeError("DNS 应用后地址、路由、MTU或接口状态改变，需要核验；未声明成功。")\n        if plan.kind != "resolv.conf" and resolv_link(self.paths.at("/etc/resolv.conf")) != plan.runtime["resolv"]:\n            raise RuntimeError("DNS 应用后 resolv.conf 来源改变，未声明成功。")\n        for value, content in plan.files.items():\n            if (content is None and Path(value).exists()) or (content is not None and\n                    (not Path(value).is_file() or Path(value).read_text("utf-8") != content)):\n                raise RuntimeError("DNS 权威源读回与目标不一致：" + value)\n        if plan.kind == "networkmanager":\n            properties = self.run(["nmcli", "-g", "ipv4.dns,ipv6.dns,ipv4.ignore-auto-dns,ipv6.ignore-auto-dns",\n                                   "connection", "show", plan.details["uuid"]], quiet=True, timeout=10).stdout.splitlines()\n            if properties != plan.details["properties"]:\n                raise RuntimeError("NetworkManager 持久 DNS 属性与目标不一致。")\n            non_dns = [(section, key, value) for section, key, value in ini_values(Path(plan.source).read_text("utf-8"))\n                       if not (section in ("ipv4", "ipv6") and key in ("dns", "ignore-auto-dns"))\n                       and not (section == "connection" and key == "timestamp")]\n            if non_dns != plan.details["source_non_dns"]:\n                raise RuntimeError("NetworkManager 保存改变了非 DNS 网络属性，未声明成功。")\n        status = self.resolved_dns()\n        if status:\n            key = plan.interface if plan.kind in ("netplan", "networkd", "networkmanager") else "global"\n            actual = status.get(key, [])\n            if plan.details.get("runtime_exact", True) and actual != plan.desired:\n                raise RuntimeError("运行中的完整 DNS 列表与目标不一致（含旧 DNS 或自动上游）；未声明成功。")\n            for other, values in plan.runtime["resolved"].items():\n                if other != key and status.get(other, []) != values:\n                    raise RuntimeError("其他链路或域路由 DNS 发生变化，需要核验。")\n        try:\n            results = socket.getaddrinfo("example.com", 443, type=socket.SOCK_STREAM)\n        except socket.gaierror as error:\n            raise RuntimeError("系统实际解析查询失败，未声明 DNS 配置成功。") from error\n        if not results:\n            raise RuntimeError("系统实际解析没有地址，未声明成功。")\n        return True\n\n    def capture_payload(self, plan):\n        """有限功能描述供恢复；不把完整 YAML/网络快照作为可回放命令。"""\n        details = {"runtime_exact": plan.details.get("before_runtime_exact", True)}\n        if plan.kind in ("netplan", "networkd", "resolved"):\n            details["fields"] = copy.deepcopy(plan.details["before_fields"])\n        if plan.kind == "resolved":\n            details["source_present"] = plan.details["before_source_present"]\n        if plan.kind == "networkmanager":\n            details.update(uuid=plan.details["uuid"], properties=list(plan.details["before_properties"]))\n        return {"schema": SCHEMA, "kind": plan.kind, "interface": plan.interface, "source": plan.source,\n                "addresses": list(plan.current), "details": details}\n\n    def validate_payload(self, payload):\n        """只接受已定义 DNS 字段，源路径仍由本轮原生发现决定，备份不能扩展写入范围。"""\n        if (not isinstance(payload, dict) or set(payload) - {"schema", "kind", "interface", "source", "addresses", "details", "sui"} or\n                not set(payload) >= {"schema", "kind", "interface", "source", "addresses", "details"} or\n                payload["schema"] != SCHEMA or payload["kind"] not in\n                ("netplan", "networkd", "networkmanager", "resolved", "resolv.conf") or\n                not isinstance(payload["source"], str) or\n                (payload["interface"] is not None and not isinstance(payload["interface"], str)) or\n                not isinstance(payload["addresses"], list) or\n                not all(isinstance(value, str) for value in payload["addresses"]) or\n                not isinstance(payload["details"], dict) or type(payload["details"].get("runtime_exact")) is not bool):\n            raise ValueError("DNS 备份不是兼容的有限来源描述。")\n        result = copy.deepcopy(payload)\n        if payload["addresses"] and addresses(",".join(payload["addresses"])) != payload["addresses"]:\n            raise ValueError("DNS 备份地址不是明确、去重的完整 IP 列表。")\n        details, kind = result["details"], result["kind"]\n        keys = {"runtime_exact"}\n        if kind == "netplan":\n            keys.add("fields")\n            details["fields"] = validate_netplan_fields(details.get("fields"))\n            static = details["fields"][0]["value"] if details["fields"][0]["present"] else []\n            if static != payload["addresses"]:\n                raise ValueError("Netplan 静态 DNS 字段与地址描述不一致。")\n        elif kind == "networkd":\n            keys.add("fields")\n            details["fields"] = validate_ini_fields(details.get("fields"), NETWORKD_DNS_FIELDS)\n        elif kind == "resolved":\n            keys.update(("fields", "source_present"))\n            details["fields"] = validate_ini_fields(details.get("fields"),\n                {"dns": ("Resolve", "DNS"), "fallback": ("Resolve", "FallbackDNS")})\n            if type(details.get("source_present")) is not bool:\n                raise ValueError("resolved 备份缺少原受管来源存在性。")\n        elif kind == "networkmanager":\n            keys.update(("uuid", "properties"))\n            values = details.get("properties")\n            if (not isinstance(details.get("uuid"), str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", details["uuid"]) or\n                    not isinstance(values, list) or len(values) != 4 or\n                    not all(isinstance(value, str) for value in values) or values[2:] not in\n                    (["yes", "yes"], ["yes", "no"], ["no", "yes"], ["no", "no"])):\n                raise ValueError("NetworkManager 备份的 DNS 属性不兼容。")\n            static = [item for value in values[:2] for item in re.split(r"[,;\\s]+", value) if item]\n            if static != payload["addresses"]:\n                raise ValueError("NetworkManager 静态 DNS 与原生属性不一致。")\n        if set(details) != keys:\n            raise ValueError("DNS 备份含范围外的来源字段。")\n        if "sui" in result:\n            result["sui"] = validate_sui_payload(result["sui"])\n        return result\n\n    def prepare_restore(self, payload):\n        payload = self.validate_payload(payload)\n        if (self.receipt.exists() or self.receipt.is_symlink()) and self.private_receipt()["status"] == "pending":\n            raise RuntimeError("系统 DNS 仍有未决操作，未创建新恢复或覆盖当前来源。")\n        current = self.prepare(payload["addresses"], interface=payload["interface"], restore=payload["details"])\n        if current.kind != payload["kind"] or current.source != payload["source"]:\n            raise RuntimeError("DNS 权威来源已经迁移，未向另一后端回放旧备份。")\n        return current\n\n    def candidate_payload(self, plan):\n        """从本轮局部候选生成有限目标；父节点里后加的非 DNS 字段继续存在。"""\n        result = self.capture_payload(plan)\n        result["addresses"] = list(plan.desired)\n        result["details"]["runtime_exact"] = plan.details.get("runtime_exact", True)\n        if plan.kind == "netplan":\n            definition = yaml_document(plan.files[plan.source])[1]["network"][plan.details["category"]][plan.details["id"]]\n            result["details"]["fields"] = netplan_dns_fields(definition)\n        elif plan.kind == "networkd":\n            result["details"]["fields"] = capture_ini_fields(plan.files[plan.source], NETWORKD_DNS_FIELDS)\n        elif plan.kind == "resolved":\n            content = plan.files[plan.source]\n            result["details"].update(source_present=content is not None,\n                fields=capture_ini_fields(content or "", {"dns": ("Resolve", "DNS"), "fallback": ("Resolve", "FallbackDNS")}))\n            if not result["details"]["runtime_exact"]:\n                result["addresses"] = list(plan.current)\n        elif plan.kind == "networkmanager":\n            result["details"]["properties"] = list(plan.details["properties"])\n        return result\n\n    def apply_plan(self, plan, *, approved=False, operation="unlock"):\n        if not approved:\n            raise RuntimeError("DNS 事务缺少本轮确认；不会修改。")\n        self.cas(plan)\n        if self.unchanged(plan):\n            self.say("系统 DNS 来源和本轮目标完全一致，无需写入或创建备份。")\n            return {"status": "active", "unchanged": True}\n        previous = self.private_receipt()\n        if previous and previous.get("status") == "pending":\n            raise RuntimeError("DNS 回执仍有未决操作；未覆盖。")\n        if self.store is None:\n            # RestoreCoordinator 或复合 DNS 菜单已经提供当前 native context。\n            return self._apply_plan(plan, approved=True, operation=operation)\n        history = self.store.create(FEATURE, self.capture_payload(plan),\n            summary=(plan.kind + " " + plan.source, "DNS：" + ", ".join(plan.current)), operation=operation)\n        with self.store.native_operation(history) as scope:\n            return self._apply_plan(plan, approved=True, operation=operation, native_scope=scope)\n\n    def _apply_plan(self, plan, *, approved=False, operation="unlock", native_scope=None):\n        if not approved:\n            raise RuntimeError("DNS 事务缺少本轮确认；不会修改。")\n        self.cas(plan)\n        if self.unchanged(plan):\n            self.say("系统 DNS 来源和本轮目标完全一致，无需写入或创建备份。")\n            return {"status": "active", "unchanged": True}\n        previous = self.private_receipt()\n        if previous and previous.get("status") == "pending":\n            raise RuntimeError("DNS 回执仍有未决操作；未覆盖。")\n        snapshot = self.host.Snapshot(self.paths, "dns-" + operation)\n        for value in plan.files:\n            snapshot.capture(value)\n        if plan.kind == "networkmanager":\n            snapshot.capture(plan.source)\n        record = {"owner": OWNER, "schema": SCHEMA, "status": "pending", "operation": operation,\n                  "kind": plan.kind, "interface": plan.interface, "source": plan.source,\n                  "desired": plan.desired, "backup": str(snapshot.folder),\n                  "created_at": self.host.datetime.datetime.now(self.host.datetime.timezone.utc).isoformat()}\n        self.host.save_json(self.receipt, record)\n        history = native_scope.record if native_scope is not None else None\n        applied = {}\n        try:\n            for value, content in plan.files.items():\n                identity = plan.identities[value]\n                if file_identity(value) != identity:\n                    raise RuntimeError("DNS 来源在写入前被修改，未覆盖。")\n                if content is None:\n                    Path(value).unlink(missing_ok=True)\n                else:\n                    snapshot.replace(value, content, identity.get("mode", 0o644))\n                applied[value] = content\n            self.reload(plan)\n            self.verify(plan)\n        except Exception:\n            # 只能恢复本次仍未被并发编辑的来源。未知 API 请求另有 S-UI 回执，\n            # 本分支不覆盖它，也不因系统回滚而重新发送 S-UI 保存请求。\n            conflict = any((content is None and Path(value).exists()) or (content is not None and\n                (not Path(value).is_file() or Path(value).read_text("utf-8") != content))\n                for value, content in applied.items())\n            if plan.kind == "netplan":\n                conflict = conflict or any(file_identity(value) != plan.identities[value]\n                    for value in plan.details["source_files"] if value not in applied)\n            if plan.kind == "networkmanager":\n                conflict = conflict or file_identity(plan.source) != plan.details.get("written_identity", plan.identities[plan.source])\n            if conflict:\n                if history:\n                    self.store.finish(native_scope.record, status="recovery_pending",\n                                      result={"reason": "source-conflict"})\n                raise RuntimeError("DNS 来源已被并发修改，保留未决回执和备份，未覆盖新来源。")\n            try:\n                snapshot.restore()\n                reverse = copy.deepcopy(plan)\n                reverse.desired = list(plan.current)\n                reverse.generated = {}\n                if plan.kind == "netplan":\n                    self.run(["netplan", "generate"], quiet=True, timeout=30)\n                    reverse.kind = "networkd"\n                if plan.kind == "networkmanager":\n                    reverse.details["properties"] = list(plan.details["before_properties"])\n                    reverse.details["rollback_source"] = True\n                self.reload(reverse)\n                if self.network() != plan.runtime["network"]:\n                    raise RuntimeError("恢复后的地址/路由不一致。")\n                record["status"] = "failed"\n                self.host.save_json(self.receipt, record)\n                if history:\n                    self.store.finish(native_scope.record, status="failed", result={"rolled_back": True})\n            except Exception as rollback_error:\n                if history:\n                    self.store.finish(native_scope.record, status="recovery_pending", result={"rolled_back": False})\n                raise RuntimeError("DNS 局部恢复未确认，保留未决回执和备份：" + str(snapshot.folder)) from rollback_error\n            raise\n        record["status"] = "active"\n        record["verified_at"] = self.host.datetime.datetime.now(self.host.datetime.timezone.utc).isoformat()\n        self.host.save_json(self.receipt, record)\n        if history:\n            self.store.finish(native_scope.record, status="complete", result={"source_verified": True, "runtime_verified": True})\n        self.say("DNS 已修改实际来源并读回、运行核验通过；地址、路由、MTU和 resolv.conf 来源保持。")\n        self.say("该结果仅证明 DNS 配置及查询，不承诺 YouTube、Netflix 等地区已经解锁。")\n        return record\n\n    def unchanged(self, plan):\n        return (all((not Path(value).exists() if content is None else\n                    Path(value).is_file() and Path(value).read_text("utf-8") == content)\n                    for value, content in plan.files.items())\n                and (plan.kind != "networkmanager" or\n                     plan.details["properties"] == plan.details["before_properties"])\n                and (not plan.details.get("runtime_exact", True) or not plan.runtime["resolved"] or\n                     plan.runtime["resolved"].get(plan.interface if plan.interface else "global", []) == plan.desired))\n\n    def private_receipt(self):\n        if not self.receipt.exists() and not self.receipt.is_symlink():\n            return None\n        if GUARD_MODULE is None:\n            raise RuntimeError("DNS 私有回执校验模块缺失，未读取未知文件。")\n        value = GUARD_MODULE.private_read(self.receipt)\n        if (not isinstance(value, dict) or value.get("owner") != OWNER or value.get("schema") != SCHEMA or\n                value.get("status") not in ("active", "pending", "failed")):\n            raise RuntimeError("DNS 回执归属、版本或状态异常；未覆盖。")\n        return value\n\n    def setup(self, args, *, unlock):\n        operation = "unlock" if unlock else "normal"\n        desired_text = getattr(args, "dns_servers", None)\n        if desired_text is None:\n            desired_text = self.host.ask("请输入" + ("解锁" if unlock else "普通") +\n                " DNS 的完整 IP 列表（逗号分隔；不自动混入其他 DNS）")\n        desired = addresses(desired_text)\n        self.deployment.packages(["dnsutils", "python3-yaml"])\n        with ExitStack() as stack:\n            stack.enter_context(self.lock())\n            if self.receipt.exists() or self.receipt.is_symlink():\n                existing = self.private_receipt()\n                if existing.get("status") == "pending":\n                    raise RuntimeError("上次 DNS 操作仍未决；先核对来源与运行 DNS，未重新应用旧请求。")\n            plan = self.prepare(desired, interface=getattr(args, "dns_interface", None))\n            # 系统 DNS 菜单只修改本轮识别的原生来源，不能因为安装了 S-UI\n            # 就自动进入面板 API。只有明确指定 --dns-sui 的调用才联动核心\n            # 显式上游；其 DoH/DoT/UDP/TCP 和 local 语义仍由既有助手校验。\n            router, context = None, None\n            if getattr(args, "dns_sui", False):\n                binder = self.binder or self.host.SuiBinder(self.deployment)\n                service = binder.discover_service(getattr(args, "sui_service", None))\n                router = sui_router(self.deployment, self.host, binder)\n                stack.enter_context(router.shared_lock())\n                actual_args = copy.copy(args)\n                actual_args.sui_service = service.unit\n                context = router.prepare_dns(actual_args, desired)\n            self.say("实际 DNS 来源：" + plan.kind + " / " + plan.source)\n            if plan.interface:\n                self.say("本次接口：" + plan.interface + "；其他接口/域 DNS 保留。")\n            self.say("原 DNS：" + (", ".join(plan.current) or "无静态列表"))\n            self.say("新 DNS（完整列表）：" + ", ".join(plan.desired))\n            self.probe(desired)\n            if context is not None:\n                router.check_dns(context)\n            if self.unchanged(plan) and (context is None or context["snapshot"].config == context["plan"]["config"]):\n                self.say(("系统与所选 S-UI DNS" if context is not None else "系统 DNS") +\n                         "已符合本轮目标，未创建备份或重建服务。")\n                return {"status": "active", "unchanged": True}\n            if not self.host.confirm_yes_no("确认" + ("开启解锁 DNS" if unlock else "切换普通 DNS")):\n                self.say("已取消；未修改配置来源，未创建操作备份。")\n                return None\n            if context is None:\n                return self.apply_plan(plan, approved=True, operation=operation)\n            router.assert_current(context)\n            # 一份有限功能备份覆盖本菜单的系统和所选核心 DNS 端点；两个组件\n            # 分开保存原生回退证据，任何未知结果都标记未决，不称全部成功。\n            history = None\n            if self.store is not None:\n                payload = self.capture_payload(plan)\n                payload["sui"] = sui_component_payload(context)\n                history = self.store.create(FEATURE, payload,\n                    summary=("实际来源：" + plan.source, "原 DNS：" + ", ".join(plan.current)),\n                    operation=operation)\n            original_store, self.store = self.store, None\n            native_context = original_store.native_operation(history) if history else nullcontext()\n            with native_context as native_scope:\n                try:\n                    result = self.apply_plan(plan, approved=True, operation=operation)\n                    sui_result = router.apply_dns(context)\n                    if sui_result.get("status") != "active":\n                        raise RuntimeError("S-UI DNS 应用尚未核验。")\n                except Exception as error:\n                    if history:\n                        original_store.finish(native_scope.record, status="recovery_pending",\n                            result={"error_type": type(error).__name__, "components_verified": False})\n                    raise\n                finally:\n                    self.store = original_store\n                if history:\n                    original_store.finish(native_scope.record, status="complete", result={"components_verified": True})\n                return result\n\n\ndef register_handlers(registry, deployment, host, args):\n    """复合恢复同时检查系统与选中核心 DNS，两个组件都不能被静默省略。"""\n    if BACKUP_MODULE is None:\n        raise RuntimeError("DNS 恢复缺少完整备份模块，未执行。")\n    manager = DNSManager(deployment, host)\n    applied_context = {}\n    restore_scope = {"sui": False, "confirmed": bool(getattr(args, "dns_sui", False))}\n\n    def confirm_sui_restore():\n        """旧复合快照不能静默降级，也不能在用户了解范围前索取面板令牌。\n\n        交互恢复明确展示两个组件，y 才允许读取 API；无人值守 --apply\n        必须显式带 --dns-sui。确认在本次 handler 中保留，复核和提交前的\n        CAS 重读不会重复弹问或把一次拒绝转换成授权。\n        """\n        if restore_scope["confirmed"]:\n            return\n        if getattr(args, "apply", False):\n            raise RuntimeError("该历史 DNS 备份同时包含系统与 S-UI DNS；自动完整恢复需显式 --dns-sui，未读取 API 或修改配置。")\n        if not host.confirm_yes_no("此历史备份同时包含系统 DNS 和 S-UI DNS，确认完整恢复两部分（将连接面板 API）"):\n            raise RuntimeError("已取消复合 DNS 恢复；未读取 S-UI API，未修改配置或创建备份。")\n        restore_scope["confirmed"] = True\n\n    def components(payload):\n        payload = manager.validate_payload(payload)\n        if "sui" in payload:\n            confirm_sui_restore()\n        system = manager.prepare_restore(payload)\n        if system.desired and system.details.get("runtime_exact", True):\n            manager.probe(system.desired)\n        before, candidate = manager.capture_payload(system), manager.candidate_payload(system)\n        identity = {"kind": system.kind, "source": system.source, "files": system.identities,\n                    "generated": system.details.get("generated_identities", {}),\n                    "runtime": system.runtime, "system_receipt": manager.private_receipt()}\n        summary = ["实际来源：" + system.source, "恢复静态 DNS：" +\n                   (", ".join(system.desired) or "恢复原先无静态列表"),\n                   "同时恢复原 DNS 的自动获取字段；地址、路由及其他原生键保留。"]\n        router, context = None, None\n        if "sui" in payload:\n            # 同实例的原端点必须仍存在。不能在 S-UI 被卸载、改类型或\n            # 查询失败时把复合恢复降级成仅系统来源成功。\n            router = sui_router(deployment, host)\n            context = router.prepare_dns(args, system.desired, restore=payload["sui"]["servers"])\n            if context is None or (context["service"].unit != payload["sui"]["service"] or\n                    str(context["service"].db_folder) != payload["sui"]["db_folder"]):\n                raise RuntimeError("DNS 复合备份的 S-UI 实例已改变，未提交任何组件。")\n            router.check_dns(context)\n            before["sui"], candidate["sui"] = sui_component_payload(context), sui_component_payload(context, target=True)\n            identity["sui"] = {"service": context["service"].unit, "binary": str(context["service"].binary),\n                               "db_folder": str(context["service"].db_folder),\n                               "base_hash": GUARD_MODULE.fingerprint(context["snapshot"].config),\n                               "target_hash": GUARD_MODULE.fingerprint(context["plan"]["config"]),\n                               "stamp": context["snapshot"].stamp,\n                               "inventory_hash": GUARD_MODULE.fingerprint(context["inventory"]),\n                               "receipt_hash": GUARD_MODULE.fingerprint(context["previous"]),\n                               "core_version": context["status"]["core_version"]}\n            summary.append("S-UI 同时恢复选中端点：" + ", ".join(row["tag"] for row in candidate["sui"]["servers"]))\n            summary.append("核心 DNS 的 detour、strategy、rules、final、其他上游和用户数据保留。")\n        if manager.unchanged(system) and (context is None or context["snapshot"].config == context["plan"]["config"]):\n            # 实际源字段及运行状态已经符合目标；纯存在性/默认值表示差异\n            # 不应让 Coordinator 为没有任何写入的恢复动作生成一份备份。\n            candidate = copy.deepcopy(before)\n        return BACKUP_MODULE.RestorePlan(before, candidate, tuple(summary), identity), (system, router, context)\n\n    def prepare(payload):\n        plan = components(payload)[0]\n        # Coordinator 在准备后才获取功能锁；只有此次审核的复合恢复需要\n        # S-UI 共享锁。纯系统备份不实例化面板 router 或触发月度账本逻辑。\n        restore_scope["sui"] = "sui" in plan.before\n        return plan\n\n    def apply(plan):\n        fresh, (system, router, context) = components(plan.candidate)\n        if fresh.fingerprint() != plan.fingerprint():\n            raise RuntimeError("DNS 来源在恢复准备后改变，未执行。")\n        manager.cas(system)\n        if context is not None:\n            router.assert_current(context)\n        # Coordinator 已建立唯一的当前 before 备份与 native context；本\n        # handler 不另外创建历史，不重发失败/未知 S-UI 请求，不恢复整库。\n        result = manager.apply_plan(system, approved=True, operation="restore")\n        if not isinstance(result, dict) or result.get("status") != "active":\n            raise RuntimeError("系统 DNS 恢复尚未核验。")\n        if context is not None:\n            sui_result = router.apply_dns(context)\n            if not isinstance(sui_result, dict) or sui_result.get("status") != "active":\n                raise RuntimeError("S-UI DNS 恢复尚未核验。")\n        applied_context.update(plan_hash=plan.fingerprint(), system=system, router=router, sui=context)\n        return {"status": "active", "system_verified": True, "sui_verified": context is not None}\n\n    def verify(plan, result):\n        if (not isinstance(result, dict) or result.get("status") != "active" or\n                applied_context.get("plan_hash") != plan.fingerprint()):\n            return False\n        manager.verify(applied_context["system"])\n        context, router = applied_context["sui"], applied_context["router"]\n        if context is not None:\n            actual, core = GUARD_MODULE.load_snapshot(context["api"]), GUARD_MODULE.core_status(context["api"])\n            if (actual.config != context["plan"]["config"] or not core["running"] or core["maintenance"] or\n                    core["core_version"] != plan.identity["sui"]["core_version"] or router.existing().get("status") != "active"):\n                return False\n        return True\n\n    @contextmanager\n    def restore_lock():\n        # 顺序与 DNS 普通菜单相同；没有持有 BackupStore 的文件锁跨 API。\n        with manager.lock():\n            if restore_scope["sui"]:\n                with sui_router(deployment, host).shared_lock():\n                    yield\n            else:\n                yield\n\n    registry.register(FEATURE, BACKUP_MODULE.RestoreHandler(prepare, apply, verify, restore_lock))\n'
BACKUP_RESTORE_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""受控操作备份与交互恢复；不运行定时任务，不执行备份中的脚本。\n\n管理器仅在确认执行修改后调用 ``BackupStore.create``，并在真实操作及\n核验结束后调用 ``finish``。本模块管理自己的 ``backup-history`` 目录，\n不凭旧目录名或 mtime 删除历史 ``backups``、账本或永久回退资料。\n\n各功能的恢复由管理器显式注册 RestoreHandler：它重新读取当前实例，\n仅构造该功能的有限候选，并使用原生 API/命令应用和核验。历史备份\n不能选择处理器、指定任意命令或覆盖当前流量账本。\n"""\nfrom __future__ import annotations\n\nfrom contextlib import contextmanager, nullcontext\nimport base64\nimport contextvars\nimport copy\nfrom dataclasses import dataclass\nimport datetime\nimport hashlib\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport shutil\nimport stat\nimport tempfile\nimport threading\nfrom typing import Any, Callable\nimport uuid\n\ntry:\n    import fcntl\nexcept ImportError:  # Windows 只用于临时目录单元测试；正式管理器要求 Linux。\n    fcntl = None\n\nOWNER = "reality-site-setup"\nSCHEMA = 1\nKEEP = 5\nMAX_PAYLOAD = 16 * 1024 * 1024\nMAX_MANIFEST = 2 * 1024 * 1024\nMAX_NATIVE_MEMBERS = 4096\nMAX_NATIVE_BYTES = 1024 * 1024 * 1024\nNATIVE_MARKER = ".reality-site-backup-owner.json"\nNATIVE_NAME_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,199}\\Z")\nTERMINAL_STATUSES = frozenset(("complete", "failed"))\nPROTECTED_STATUSES = frozenset(("pending", "recovery_pending", "rollback-unconfirmed", "unknown"))\nID_PATTERN = re.compile(r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{12}\\Z")\nFEATURE_PATTERN = re.compile(r"[a-z][a-z0-9-]{0,63}\\Z")\n_THREAD_LOCKS: dict[str, threading.RLock] = {}\n_THREAD_LOCKS_GUARD = threading.Lock()\n_NATIVE_OPERATION = contextvars.ContextVar("reality_site_native_operation", default=None)\n\n\nclass BackupError(RuntimeError):\n    """备份身份、当前状态或恢复证据不足；不得猜测后继续修改。"""\n\n\n@dataclass(frozen=True)\nclass Feature:\n    key: str\n    label: str\n    menus: tuple[str, ...]\n    mutable: bool = True\n\n\n# 同一功能的开启和关闭共享五次操作额度。只读菜单也列出来，但不会\n# 为一次状态查询制造“修改前快照”。管理器可传入更新后的菜单编号。\nFEATURES = (\n    Feature("site", "安装或更新伪装站", ("1",)),\n    Feature("acme", "申请或安装证书", ("2",)),\n    Feature("nginx", "Nginx 与 SNI 配置", ("3",)),\n    Feature("status", "查看状态", ("23",), False),\n    Feature("kernel-check", "检查内核更新", ("16",), False),\n    Feature("kernel-upgrade", "升级内核", ("17",)),\n    Feature("kernel-cleanup", "清理旧内核", ("18",)),\n    Feature("sui-cn-route", "S-UI 回国屏蔽安装或取消", ("4", "5")),\n    Feature("sui-panel", "S-UI 公网面板开启或关闭", ("8", "9")),\n    Feature("sui-monthly", "S-UI 自然月计划", ("10",)),\n    Feature("ports", "检查在用端口", ("22",), False),\n    Feature("hostname", "主机名", ("19",)),\n    Feature("timezone-shanghai", "系统时区", ("20",)),\n    Feature("ipv6-address", "分配 IPv6", ("21",)),\n    Feature("network-tune", "网络调优与 Swap", ("15",)),\n    Feature("sui-youtube", "YouTube 与 Music 配置安装或取消", ("6", "7")),\n    Feature("dns", "DNS 解锁开启或关闭", ("11", "12")),\n    Feature("github-ipv6", "GitHub IPv6 解决或取消", ("13", "14")),\n    Feature("legacy", "旧原生备份（仅查看，不自动恢复）", ("旧备份",), False),\n)\n\n\ndef canonical(value: Any) -> bytes:\n    """使用 JSON 可表示的有限状态，不把 Python 对象或命令字符串反序列化执行。"""\n    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),\n                       allow_nan=False) + "\\n").encode("utf-8")\n\n\ndef fingerprint(value: Any) -> str:\n    return hashlib.sha256(canonical(value)).hexdigest()\n\n\ndef clean_label(value: Any, limit: int = 180) -> str:\n    text = str(value)\n    text = "".join(char for char in text if ord(char) >= 32 and not 127 <= ord(char) <= 159)\n    return text[:limit]\n\n\ndef result_value(value: Any) -> Any:\n    """仅处理结构化结果；凭据仍可在私有快照中，但不能进入菜单结果展示。\n\n    调用者应提交固定字段的变更与核验结果，不提交原始终端输出；后者\n    可能混入一次性 bootstrap 或 API 令牌，无法用通用字符串过滤可靠剔除。\n    """\n    hidden = {"password", "token", "api_token", "api_key", "secret", "signature", "nonce",\n              "bootstrap", "session_id", "authorization", "private_key", "raw_output", "stdout", "stderr"}\n    if isinstance(value, dict):\n        return {str(key): "[已隐藏]" if str(key).lower().replace("-", "_") in hidden else result_value(item)\n                for key, item in value.items()}\n    if isinstance(value, (list, tuple)):\n        return [result_value(item) for item in value]\n    if isinstance(value, str):\n        return clean_label(value, 2048)\n    if value is None or isinstance(value, (bool, int, float)):\n        canonical(value)  # 拒绝 NaN/Infinity，不把异常数值写入回执。\n        return value\n    raise BackupError("备份结果必须是可审查的 JSON 状态。")\n\n\n@dataclass(frozen=True)\nclass RecordRef:\n    feature: str\n    identifier: str\n\n\n@dataclass(frozen=True)\nclass Record:\n    ref: RecordRef\n    directory: Path\n    manifest: dict\n    payload: Any\n    version: tuple\n\n\n@dataclass\nclass NativeOperationScope:\n    """仅绑定当前调用上下文；每次认领原生目录后保留最新版清单视图。"""\n\n    store: Any\n    record: Record\n\n\ndef claim_current_artifact(path):\n    """在刚创建的原生空目录处调用；没有修改操作上下文时不接管旧行为。\n\n    管理器和原生功能共享一个 ContextVar，嵌套操作会在退出时还原外层\n    上下文。这里不搜索目录、不推断归属，也不在状态查询时创建备份。\n    """\n    scope = _NATIVE_OPERATION.get()\n    if scope is None:\n        return None\n    scope.record = scope.store.claim_artifact(scope.record, path)\n    return scope.record\n\n\ndef validate_ref(ref: RecordRef) -> RecordRef:\n    if (not isinstance(ref, RecordRef) or not isinstance(ref.feature, str) or\n            not isinstance(ref.identifier, str) or not FEATURE_PATTERN.fullmatch(ref.feature) or\n            not ID_PATTERN.fullmatch(ref.identifier)):\n        raise BackupError("备份功能或编号格式错误。")\n    return ref\n\n\ndef refs_in_documents(documents: Any, root: Path) -> set[RecordRef]:\n    """从受控读取的当前回执/账本中提取对新目录的引用，旧目录始终不轮换。\n\n    不跟随引用读取更多文件，更不执行其中的路径。调用者须先按本机\n    私有文件策略读取当前回执；读取失败应向上传递，暂停轮换。\n    """\n    root = Path(root).absolute()\n    result: set[RecordRef] = set()\n\n    def visit(value):\n        if isinstance(value, dict):\n            if set(value) >= {"feature", "identifier"}:\n                try:\n                    result.add(validate_ref(RecordRef(value["feature"], value["identifier"])))\n                except (TypeError, BackupError):\n                    pass\n            for child in value.values():\n                visit(child)\n        elif isinstance(value, (list, tuple)):\n            for child in value:\n                visit(child)\n        elif isinstance(value, str):\n            try:\n                parts = Path(value).absolute().relative_to(root).parts\n            except (ValueError, OSError):\n                return\n            if len(parts) >= 2:\n                try:\n                    result.add(validate_ref(RecordRef(parts[0], parts[1])))\n                except BackupError:\n                    pass\n\n    visit(documents)\n    return result\n\n\ndef _target_parents(path):\n    """目标由运行时代码固定提供；备份不能自己扩大可写路径集合。"""\n    for parent in path.parents:\n        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):\n            raise BackupError("恢复目标的父路径包含链接或非目录。")\n\n\ndef capture_files(files: dict[str, Path], *, symlink_targets=None, expected_uid=0):\n    """捕获显式白名单中的文件，不把 manifest 中的路径当可执行恢复指令。\n\n    该工具只描述文件原始字节；主机名、时区、Nginx 等功能仍须自己的\n    原生应用/核验处理器。S-UI 账本、数据库或包管理状态不能通用回放。\n    """\n    targets = symlink_targets or {}\n    entries = {}\n    for name, value in files.items():\n        path = Path(value).absolute()\n        _target_parents(path)\n        try:\n            before = path.lstat()\n        except FileNotFoundError:\n            entries[name] = {"kind": "absent"}\n            continue\n        if before.st_uid != expected_uid:\n            raise BackupError("恢复目标不属于预期管理用户。")\n        if stat.S_ISLNK(before.st_mode):\n            link = os.readlink(path)\n            if link not in targets.get(name, ()):\n                raise BackupError("目标符号链接未在本功能的明确白名单中。")\n            entries[name] = {"kind": "symlink", "target": link}\n        elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1:\n            if before.st_size > MAX_PAYLOAD:\n                raise BackupError("恢复目标超过允许的文件大小。")\n            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))\n            try:\n                opened = os.fstat(descriptor)\n                if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):\n                    raise BackupError("目标文件在打开期间改变。")\n                with os.fdopen(descriptor, "rb", closefd=False) as stream:\n                    raw = stream.read(MAX_PAYLOAD + 1)\n                after = path.lstat()\n                identity = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)\n                if len(raw) > MAX_PAYLOAD or identity(before) != identity(after):\n                    raise BackupError("目标文件在读取期间改变。")\n            finally:\n                os.close(descriptor)\n            entries[name] = {"kind": "file", "content_base64": base64.b64encode(raw).decode("ascii"),\n                             "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),\n                             "mode": stat.S_IMODE(before.st_mode), "uid": before.st_uid, "gid": before.st_gid}\n        else:\n            raise BackupError("恢复目标必须是普通文件、缺省文件或白名单链接。")\n    return {"schema": SCHEMA, "kind": "files", "files": entries}\n\n\ndef validate_files(snapshot, files, *, symlink_targets=None, expected_uid=0):\n    """只接受固定白名单的完整描述；不允许历史文件新增路径或执行命令。"""\n    if (not isinstance(snapshot, dict) or set(snapshot) != {"schema", "kind", "files"} or\n            snapshot["schema"] != SCHEMA or snapshot["kind"] != "files" or\n            not isinstance(snapshot["files"], dict) or set(snapshot["files"]) != set(files)):\n        raise BackupError("文件备份结构与本功能白名单不一致。")\n    targets = symlink_targets or {}\n    decoded = {}\n    for name, entry in snapshot["files"].items():\n        if not isinstance(entry, dict):\n            raise BackupError("文件备份条目不是对象。")\n        kind = entry.get("kind")\n        if kind == "absent" and set(entry) == {"kind"}:\n            decoded[name] = None\n        elif kind == "symlink" and set(entry) == {"kind", "target"}:\n            if entry["target"] not in targets.get(name, ()):\n                raise BackupError("备份链接目标不在本功能白名单中。")\n            decoded[name] = entry["target"]\n        elif kind == "file" and set(entry) == {"kind", "content_base64", "bytes", "sha256", "mode", "uid", "gid"}:\n            if (entry["uid"] != expected_uid or isinstance(entry["mode"], bool) or\n                    not isinstance(entry["mode"], int) or not 0 <= entry["mode"] <= 0o777 or\n                    isinstance(entry["gid"], bool) or not isinstance(entry["gid"], int) or entry["gid"] < 0):\n                raise BackupError("备份文件权限或所有者不允许恢复。")\n            try:\n                raw = base64.b64decode(entry["content_base64"], validate=True)\n            except (ValueError, TypeError) as error:\n                raise BackupError("备份原始文件编码无效。") from error\n            if (len(raw) > MAX_PAYLOAD or len(raw) != entry["bytes"] or\n                    hashlib.sha256(raw).hexdigest() != entry["sha256"]):\n                raise BackupError("备份原始文件长度或 SHA256 不一致。")\n            decoded[name] = raw\n        else:\n            raise BackupError("文件备份条目的类型或字段不兼容。")\n    return decoded\n\n\ndef replace_files(snapshot, files, *, expected, symlink_targets=None, expected_uid=0):\n    """仅写白名单文件并做确认期间 CAS；服务应用及语义核验由功能处理器负责。\n\n    调用前必须已有恢复前快照。本工具不自动重放失败写入，也不自行\n    启停服务；部分写入失败时外层保留 recovery_pending 和 before。\n    """\n    decoded = validate_files(snapshot, files, symlink_targets=symlink_targets, expected_uid=expected_uid)\n    if capture_files(files, symlink_targets=symlink_targets, expected_uid=expected_uid) != expected:\n        raise BackupError("恢复前文件已经改变，未覆盖新的配置。")\n\n    def check_member(name, path):\n        # 全体预检不能替代逐个提交前的复核：处理前一个文件时，原生命令\n        # 或管理员仍可能更新后一个文件。只核对尚未提交的当前成员，已\n        # 成功写入的成员不被误判为外部变化；任何后续变化立即停止。\n        actual = capture_files({name: path}, symlink_targets=symlink_targets, expected_uid=expected_uid)\n        if actual["files"][name] != expected["files"][name]:\n            raise BackupError("批次期间的恢复目标已经改变，未覆盖新的配置。")\n\n    for name, value in files.items():\n        path = Path(value).absolute()\n        _target_parents(path)\n        entry = snapshot["files"][name]\n        if entry["kind"] == "absent":\n            check_member(name, path)\n            path.unlink(missing_ok=True)\n            continue\n        path.parent.mkdir(parents=True, exist_ok=True)\n        descriptor, temporary = tempfile.mkstemp(prefix=".reality-restore-", dir=path.parent)\n        temporary = Path(temporary)\n        try:\n            if entry["kind"] == "symlink":\n                os.close(descriptor)\n                temporary.unlink()\n                temporary.symlink_to(decoded[name])\n            else:\n                if hasattr(os, "fchmod"):\n                    os.fchmod(descriptor, entry["mode"])\n                else:\n                    temporary.chmod(entry["mode"])\n                if hasattr(os, "fchown"):\n                    os.fchown(descriptor, expected_uid, entry["gid"])\n                with os.fdopen(descriptor, "wb") as stream:\n                    stream.write(decoded[name])\n                    stream.flush()\n                    os.fsync(stream.fileno())\n            check_member(name, path)\n            os.replace(temporary, path)\n        finally:\n            temporary.unlink(missing_ok=True)\n    if capture_files(files, symlink_targets=symlink_targets, expected_uid=expected_uid) != snapshot:\n        raise BackupError("恢复后的白名单文件原始字节或权限未读回一致。")\n    return {"files_verified": True, "paths": list(files)}\n\n\nclass BackupStore:\n    """每次修改一个记录；先 pending，真实核验完成后才轮换终态记录。"""\n\n    def __init__(self, root, *, features=FEATURES, keep=KEEP, clock=None, protector=None,\n                 expected_uid=0, strict_permissions=None, native_root=None):\n        self.root = Path(root).absolute()\n        # 原生子材料只能位于运行时代码明确给出的根目录。目录名来自已注册\n        # 操作，不能把快照中的任意绝对路径当作删除指令。\n        self.native_root = Path(native_root).absolute() if native_root is not None else self.root.parent / "backups"\n        if self.native_root == self.root or self.root in self.native_root.parents or self.native_root in self.root.parents:\n            raise BackupError("原生回退材料根目录须与操作历史目录分离。")\n        features = tuple(features)\n        self.features = {feature.key: feature for feature in features}\n        if len(self.features) != len(features) or any(\n                not isinstance(key, str) or not FEATURE_PATTERN.fullmatch(key) for key in self.features):\n            raise BackupError("备份功能目录重复或格式错误。")\n        if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:\n            raise BackupError("备份保留数量必须是正整数。")\n        self.keep = keep\n        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))\n        self.protector = protector or (lambda: set())\n        self.expected_uid = expected_uid\n        self.strict = os.name != "nt" if strict_permissions is None else strict_permissions\n        self.lock_path = self.root / ".lock"\n        with _THREAD_LOCKS_GUARD:\n            self.thread_lock = _THREAD_LOCKS.setdefault(str(self.root), threading.RLock())\n\n    def feature(self, key) -> Feature:\n        if key not in self.features:\n            raise BackupError("没有注册该备份功能。")\n        return self.features[key]\n\n    def _now(self):\n        now = self.clock()\n        if not isinstance(now, datetime.datetime) or now.tzinfo is None:\n            raise BackupError("备份时间必须包含时区。")\n        return now.astimezone(datetime.timezone.utc)\n\n    def _parents(self, path):\n        # 不跟随祖先目录的符号链接。无需改变系统原有父目录权限。\n        for candidate in (path, *path.parents):\n            if candidate.is_symlink():\n                raise BackupError("备份路径包含符号链接：" + str(candidate))\n\n    def _directory(self, path, *, create=False):\n        self._parents(path)\n        if not path.exists():\n            if not create:\n                raise BackupError("备份目录不存在。")\n            path.mkdir(parents=True, mode=0o700)\n            path.chmod(0o700)\n        info = path.lstat()\n        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != self.expected_uid or\n                (self.strict and stat.S_IMODE(info.st_mode) != 0o700)):\n            raise BackupError("备份目录必须由受控用户管理并使用 0700。")\n        return info\n\n    def _file_info(self, path):\n        self._parents(path)\n        info = path.lstat()\n        if (not stat.S_ISREG(info.st_mode) or info.st_uid != self.expected_uid or\n                (self.strict and stat.S_IMODE(info.st_mode) != 0o600) or info.st_nlink != 1):\n            raise BackupError("备份文件须为受控用户的 0600 普通文件，且不能是硬链接。")\n        return info\n\n    @contextmanager\n    def lock(self, *, create=False):\n        with self.thread_lock:\n            if not self.root.exists():\n                if not create:\n                    yield\n                    return\n                self._directory(self.root, create=True)\n            else:\n                self._directory(self.root)\n            if not self.lock_path.exists():\n                if not create:\n                    raise BackupError("备份锁文件缺失，未接管未知目录。")\n                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)\n                descriptor = os.open(self.lock_path, flags, 0o600)\n                os.close(descriptor)\n            self._file_info(self.lock_path)\n            descriptor = os.open(self.lock_path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))\n            try:\n                opened = os.fstat(descriptor)\n                named = self._file_info(self.lock_path)\n                if (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino):\n                    raise BackupError("备份锁身份在打开期间改变。")\n                if fcntl is not None:\n                    fcntl.flock(descriptor, fcntl.LOCK_EX)\n                elif os.name != "nt":\n                    raise BackupError("Linux 备份操作需要原生 flock。")\n                yield\n            finally:\n                if fcntl is not None:\n                    fcntl.flock(descriptor, fcntl.LOCK_UN)\n                os.close(descriptor)\n\n    def _read_bytes(self, path, maximum):\n        before = self._file_info(path)\n        if before.st_size > maximum:\n            raise BackupError("备份文件超过允许的大小。")\n        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))\n        try:\n            opened = os.fstat(descriptor)\n            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):\n                raise BackupError("备份文件在打开期间改变。")\n            with os.fdopen(descriptor, "rb", closefd=False) as stream:\n                raw = stream.read(maximum + 1)\n            after = self._file_info(path)\n            version = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)\n            if len(raw) > maximum or version(before) != version(after):\n                raise BackupError("备份文件在读取期间改变。")\n            return raw, version(after)\n        finally:\n            os.close(descriptor)\n\n    def _native_directory(self, name):\n        """只接受原生材料根目录的直属受控目录；不按历史目录名猜测归属。"""\n        if not isinstance(name, str) or not NATIVE_NAME_PATTERN.fullmatch(name):\n            raise BackupError("原生材料目录名格式错误。")\n        self._parents(self.native_root)\n        base = self.native_root.lstat()\n        if (not stat.S_ISDIR(base.st_mode) or base.st_uid != self.expected_uid or\n                (self.strict and stat.S_IMODE(base.st_mode) & 0o022)):\n            raise BackupError("原生材料根目录须由受控用户管理，且不能由其他用户写入。")\n        folder = self.native_root / name\n        self._directory(folder)\n        if folder.is_mount():\n            raise BackupError("原生材料目录是挂载点，未接管或删除。")\n        return folder\n\n    def _native_owner(self, name, ref=None):\n        folder = self._native_directory(name)\n        raw, _ = self._read_bytes(folder / NATIVE_MARKER, MAX_MANIFEST)\n        try:\n            marker = json.loads(raw)\n        except (ValueError, UnicodeError) as error:\n            raise BackupError("原生材料归属标记不是有效 JSON。") from error\n        if (not isinstance(marker, dict) or set(marker) != {\n                "owner", "schema", "kind", "feature", "identifier", "artifact"} or\n                marker.get("owner") != OWNER or type(marker.get("schema")) is not int or\n                marker.get("schema") != SCHEMA or marker.get("kind") != "native-artifact" or\n                marker.get("artifact") != name):\n            raise BackupError("原生材料归属标记异常，未接管或删除。")\n        actual = validate_ref(RecordRef(marker.get("feature"), marker.get("identifier")))\n        self.feature(actual.feature)\n        if ref is not None and actual != ref:\n            raise BackupError("原生材料不属于本次功能操作，未接管或删除。")\n        return actual\n\n    @staticmethod\n    def _native_identity(info):\n        # 排除 atime：只读哈希本身可能更新访问时间；其他身份、权限和修改\n        # 时间必须一致，不能把人工补入或正在写入的材料当作已封存快照。\n        return {"device": info.st_dev, "inode": info.st_ino,\n                "mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid, "gid": info.st_gid,\n                "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns}\n\n    def _native_inventory(self, artifact, ref):\n        """枚举当前真实目录后流式计算哈希；永不按清单中的成员路径读写。"""\n        self._native_owner(artifact["name"], ref)\n        folder = self._native_directory(artifact["name"])\n        named = folder.lstat()\n        if artifact["directory"] != {"device": named.st_dev, "inode": named.st_ino}:\n            raise BackupError("原生材料目录身份已改变，暂停轮换。")\n        entries = {}\n        total = 0\n\n        def capture(path, relative):\n            nonlocal total\n            if len(entries) >= MAX_NATIVE_MEMBERS:\n                raise BackupError("原生材料成员过多，保留材料并暂停轮换。")\n            self._parents(path)\n            before = path.lstat()\n            identity = self._native_identity(before)\n            if (before.st_uid != self.expected_uid or\n                    (self.strict and stat.S_IMODE(before.st_mode) & 0o6022)):\n                raise BackupError("原生材料成员归属或写入权限异常，暂停轮换。")\n            if stat.S_ISDIR(before.st_mode):\n                if path.is_mount():\n                    raise BackupError("原生材料包含挂载点，暂停轮换。")\n                entries[relative] = {"kind": "directory", **identity}\n                children = sorted(path.iterdir(), key=lambda child: child.name)\n                for child in children:\n                    child_relative = child.name if relative == "." else relative + "/" + child.name\n                    capture(child, child_relative)\n                if self._native_identity(path.lstat()) != identity:\n                    raise BackupError("原生材料目录在读取期间改变，暂停轮换。")\n            elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1:\n                if before.st_size < 0 or total + before.st_size > MAX_NATIVE_BYTES:\n                    raise BackupError("原生材料过大，保留材料并暂停轮换。")\n                descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))\n                digest = hashlib.sha256()\n                count = 0\n                try:\n                    opened_identity = self._native_identity(os.fstat(descriptor))\n                    # Windows 的路径 stat 与 CRT fstat 对重命名文件的 ctime\n                    # 含义不同；临时目录测试仅在跨接口比较时排除此项。\n                    # Linux 正式运行仍比较全部字段，后续路径读回也不省略。\n                    comparable = lambda value: {key: item for key, item in value.items()\n                                                if os.name != "nt" or key != "ctime_ns"}\n                    if comparable(opened_identity) != comparable(identity):\n                        raise BackupError("原生材料文件在打开期间改变，暂停轮换。")\n                    with os.fdopen(descriptor, "rb", closefd=False) as stream:\n                        while True:\n                            chunk = stream.read(1024 * 1024)\n                            if not chunk:\n                                break\n                            count += len(chunk)\n                            if total + count > MAX_NATIVE_BYTES:\n                                raise BackupError("原生材料在读取时超出大小上限，暂停轮换。")\n                            digest.update(chunk)\n                    finished = os.fstat(descriptor)\n                    after = path.lstat()\n                    # fd-open/fd-finish 使用同一接口，因此所有平台都必须\n                    # 保留 ctime 等全部字段；只有 Windows 的跨接口比较\n                    # 排除 ctime，不能顺带放宽读取期间自身发生的变化。\n                    if (self._native_identity(finished) != opened_identity or finished.st_nlink != 1 or\n                            finished.st_size != count or self._native_identity(after) != identity or after.st_nlink != 1 or\n                            count != before.st_size):\n                        raise BackupError("原生材料文件在读取期间改变，暂停轮换。")\n                finally:\n                    os.close(descriptor)\n                total += count\n                entries[relative] = {"kind": "file", **identity, "bytes": count,\n                                     "sha256": digest.hexdigest()}\n            else:\n                raise BackupError("原生材料包含链接或特殊文件，暂停轮换。")\n\n        capture(folder, ".")\n        return {"schema": SCHEMA, "entries": entries, "bytes": total}\n\n    def _validate_artifacts(self, manifest):\n        artifacts = manifest.get("native_artifacts", [])\n        if not isinstance(artifacts, list) or len(artifacts) > 64:\n            raise BackupError("原生材料引用格式或数量异常。")\n        names = set()\n        for artifact in artifacts:\n            if (not isinstance(artifact, dict) or set(artifact) != {\n                    "name", "directory", "state", "inventory"} or\n                    not isinstance(artifact["name"], str) or\n                    not NATIVE_NAME_PATTERN.fullmatch(artifact["name"]) or artifact["name"] in names or\n                    not isinstance(artifact["directory"], dict) or\n                    set(artifact["directory"]) != {"device", "inode"} or\n                    any(type(value) is not int or value < 0 for value in artifact["directory"].values()) or\n                    artifact["state"] not in ("claimed", "sealed") or\n                    (artifact["state"] == "claimed" and artifact["inventory"] is not None) or\n                    (artifact["state"] == "sealed" and not isinstance(artifact["inventory"], dict))):\n                raise BackupError("原生材料引用身份、归属或封存状态异常。")\n            names.add(artifact["name"])\n        return artifacts\n\n    def claim_artifact(self, record, path):\n        """只认领修改边界之后刚创建的空目录，返回更新后的 Record。\n\n        一次操作的多个子材料共享同一条历史记录和五份额度。旧目录即使\n        名字恰好相同，只要已有成员也不会补写标记或纳入自动删除范围。\n        """\n        if not isinstance(record, Record):\n            raise BackupError("原生材料需要明确的当前操作记录。")\n        path = Path(path).absolute()\n        try:\n            relative = path.relative_to(self.native_root).parts\n        except ValueError as error:\n            raise BackupError("原生材料不在本功能的受控根目录内。") from error\n        if len(relative) != 1:\n            raise BackupError("原生材料须为受控根目录的直属新目录。")\n        name = relative[0]\n        with self.lock():\n            current = self._record(record.ref)\n            if current.version != record.version or current.manifest["status"] != "pending":\n                raise BackupError("当前操作记录已改变或已完成，未追加原生材料。")\n            artifacts = self._validate_artifacts(current.manifest)\n            if any(artifact["name"] == name for artifact in artifacts):\n                raise BackupError("原生材料已被本次操作认领，未重复追加。")\n            folder = self._native_directory(name)\n            info = folder.lstat()\n            if any(folder.iterdir()):\n                raise BackupError("原生材料目录不是新空目录，未接管已有备份。")\n            marker = {"owner": OWNER, "schema": SCHEMA, "kind": "native-artifact",\n                      "feature": current.ref.feature, "identifier": current.ref.identifier,\n                      "artifact": name}\n            self._atomic_json(folder / NATIVE_MARKER, marker)\n            after = folder.lstat()\n            if (info.st_dev, info.st_ino) != (after.st_dev, after.st_ino):\n                raise BackupError("原生材料目录在认领期间改变，未继续修改。")\n            manifest = copy.deepcopy(current.manifest)\n            manifest["native_artifacts"] = [*artifacts, {\n                "name": name, "directory": {"device": after.st_dev, "inode": after.st_ino},\n                "state": "claimed", "inventory": None}]\n            self._atomic_json(current.directory / "manifest.json", manifest)\n            return self._record(record.ref)\n\n    @contextmanager\n    def native_operation(self, record):\n        """绑定当前原生材料认领上下文；不跨 API 或交互持有备份锁。"""\n        current = self.read(record.ref)\n        if current.version != record.version or current.manifest["status"] != "pending":\n            raise BackupError("原生操作上下文需要当前未完成的操作记录。")\n        scope = NativeOperationScope(self, current)\n        token = _NATIVE_OPERATION.set(scope)\n        try:\n            yield scope\n        finally:\n            _NATIVE_OPERATION.reset(token)\n\n    def references_in_documents(self, documents):\n        """将当前受控回执里的历史或新原生材料引用映射到同一操作记录。\n\n        无标记的旧目录不接管；有标记但身份异常时抛出错误，不能以空\n        集合冒充引用扫描成功。这里只读取本机小标记，不获取业务锁。\n        """\n        result = refs_in_documents(documents, self.root)\n        names = set()\n\n        def visit(value):\n            if isinstance(value, dict):\n                for child in value.values():\n                    visit(child)\n            elif isinstance(value, (list, tuple)):\n                for child in value:\n                    visit(child)\n            elif isinstance(value, str):\n                try:\n                    parts = Path(value).absolute().relative_to(self.native_root).parts\n                except (ValueError, OSError):\n                    return\n                if parts and NATIVE_NAME_PATTERN.fullmatch(parts[0]) and ".." not in parts:\n                    names.add(parts[0])\n\n        visit(documents)\n        for name in names:\n            folder = self.native_root / name\n            marker = folder / NATIVE_MARKER\n            if not marker.exists() and not marker.is_symlink():\n                continue\n            result.add(self._native_owner(name))\n        return result\n\n    def list_legacy(self):\n        """只读列出未关联新历史的原生材料，不推断其功能或执行旧脚本。\n\n        为判断新标记是否已关联，仅读取固定归属标记和新历史清单；不\n        打开旧 manifest、数据库、快照正文或任何旧目录中的其他文件。\n        """\n        if not self.native_root.exists():\n            if self.native_root.is_symlink():\n                raise BackupError("原生材料根目录是链接，不能只读枚举。")\n            return []\n        self._parents(self.native_root)\n        base = self.native_root.lstat()\n        if (not stat.S_ISDIR(base.st_mode) or base.st_uid != self.expected_uid or\n                (self.strict and stat.S_IMODE(base.st_mode) & 0o022)):\n            raise BackupError("原生材料根目录归属或写入权限异常，不能只读枚举。")\n        result = []\n        with self.lock():\n            for path in sorted(self.native_root.iterdir(), key=lambda item: item.name):\n                info = path.lstat()\n                if stat.S_ISDIR(info.st_mode):\n                    reason = "缺少新操作的受控归属标记，不能证明功能及当前恢复条件。"\n                    marker = path / NATIVE_MARKER\n                    if marker.exists() or marker.is_symlink():\n                        try:\n                            ref = self._native_owner(path.name)\n                            history = self.root / ref.feature / ref.identifier\n                            self._directory(history.parent)\n                            self._directory(history)\n                            raw, _ = self._read_bytes(history / "manifest.json", MAX_MANIFEST)\n                            manifest = json.loads(raw)\n                            if (not isinstance(manifest, dict) or manifest.get("owner") != OWNER or\n                                    type(manifest.get("schema")) is not int or manifest.get("schema") != SCHEMA or\n                                    manifest.get("feature") != ref.feature or manifest.get("identifier") != ref.identifier or\n                                    not any(artifact["name"] == path.name and artifact["directory"] == {\n                                        "device": info.st_dev, "inode": info.st_ino}\n                                        for artifact in self._validate_artifacts(manifest))):\n                                raise BackupError("原生材料与新历史清单未关联。")\n                            continue\n                        except (BackupError, OSError, ValueError, TypeError):\n                            reason = "归属标记异常或未关联新操作清单，只能查看原路径。"\n                    kind = "目录"\n                elif stat.S_ISLNK(info.st_mode):\n                    kind = "链接"\n                    reason = "这是链接，未跟随目标，不能自动恢复。"\n                elif stat.S_ISREG(info.st_mode):\n                    kind = "文件"\n                    reason = "缺少功能归属及有限恢复描述，未读取文件正文。"\n                else:\n                    kind = "特殊成员"\n                    reason = "这不是受控普通材料，不能自动恢复。"\n                result.append({"path": str(path), "name": path.name, "kind": kind, "reason": reason})\n        return result\n\n    def _atomic_json(self, path, value):\n        raw = canonical(value)\n        if len(raw) > MAX_MANIFEST:\n            raise BackupError("备份元数据过大。")\n        if path.exists() or path.is_symlink():\n            self._file_info(path)\n        descriptor, temporary = tempfile.mkstemp(prefix=".new-", dir=path.parent)\n        temporary = Path(temporary)\n        try:\n            if hasattr(os, "fchmod"):\n                os.fchmod(descriptor, 0o600)\n            else:\n                temporary.chmod(0o600)\n            with os.fdopen(descriptor, "wb") as stream:\n                stream.write(raw)\n                stream.flush()\n                os.fsync(stream.fileno())\n            os.replace(temporary, path)\n            if os.name != "nt":\n                directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))\n                try:\n                    os.fsync(directory)\n                finally:\n                    os.close(directory)\n        finally:\n            temporary.unlink(missing_ok=True)\n\n    def _record(self, ref, *, with_payload=True):\n        validate_ref(ref)\n        self.feature(ref.feature)\n        folder = self.root / ref.feature / ref.identifier\n        self._directory(folder.parent)\n        self._directory(folder)\n        raw, manifest_version = self._read_bytes(folder / "manifest.json", MAX_MANIFEST)\n        try:\n            manifest = json.loads(raw)\n        except (ValueError, UnicodeError) as error:\n            raise BackupError("备份清单不是有效 JSON。") from error\n        if (not isinstance(manifest, dict) or manifest.get("owner") != OWNER or\n                type(manifest.get("schema")) is not int or manifest.get("schema") != SCHEMA or\n                manifest.get("feature") != ref.feature or manifest.get("identifier") != ref.identifier or\n                not isinstance(manifest.get("status"), str) or\n                manifest.get("status") not in TERMINAL_STATUSES | PROTECTED_STATUSES or\n                not isinstance(manifest.get("restorable"), bool) or\n                not isinstance(manifest.get("summary"), list) or\n                not all(isinstance(value, str) for value in manifest["summary"]) or\n                isinstance(manifest.get("sequence"), bool) or not isinstance(manifest.get("sequence"), int) or\n                manifest["sequence"] < 1):\n            raise BackupError("备份清单归属、功能、状态或顺序异常。")\n        self._validate_artifacts(manifest)\n        payload_raw, payload_version = self._read_bytes(folder / "snapshot.json", MAX_PAYLOAD)\n        if (len(payload_raw) != manifest.get("payload_bytes") or\n                hashlib.sha256(payload_raw).hexdigest() != manifest.get("payload_sha256")):\n            raise BackupError("备份快照长度或 SHA256 不一致。")\n        try:\n            payload = json.loads(payload_raw)\n        except (ValueError, UnicodeError) as error:\n            raise BackupError("备份快照不是有效 JSON。") from error\n        # 菜单与引用扫描不保留所有快照正文，避免小内存 VPS 为列出\n        # 五份较大快照而同时驻留多份 JSON；真正恢复通过 read 加载一份。\n        return Record(ref, folder, manifest, payload if with_payload else None,\n                      (manifest_version, hashlib.sha256(raw).hexdigest(), payload_version,\n                       hashlib.sha256(payload_raw).hexdigest()))\n\n    def _list(self, feature):\n        self.feature(feature)\n        folder = self.root / feature\n        if not folder.exists():\n            return []\n        self._directory(folder)\n        records = []\n        for child in folder.iterdir():\n            # 未知成员不纳入轮换，也不猜测属于某个历史操作。\n            if not ID_PATTERN.fullmatch(child.name):\n                continue\n            records.append(self._record(RecordRef(feature, child.name), with_payload=False))\n        sequences = [record.manifest["sequence"] for record in records]\n        if len(sequences) != len(set(sequences)):\n            raise BackupError("备份顺序编号重复，停止选择和轮换。")\n        return sorted(records, key=lambda row: (row.manifest["sequence"], row.ref.identifier), reverse=True)\n\n    def list(self, feature):\n        with self.lock():\n            return self._list(feature)\n\n    def read(self, ref):\n        with self.lock():\n            return self._record(ref)\n\n    def create(self, feature, payload, *, summary, operation="update", restorable=True, source_backup=None):\n        kind = self.feature(feature)\n        if not kind.mutable:\n            raise BackupError("只读菜单不创建修改前快照。")\n        if not isinstance(restorable, bool) or not isinstance(summary, (str, list, tuple)):\n            raise BackupError("备份恢复标志或描述格式错误。")\n        summary = [clean_label(value) for value in ([summary] if isinstance(summary, str) else summary)]\n        raw = canonical(payload)\n        if len(raw) > MAX_PAYLOAD:\n            raise BackupError("备份快照过大；数据库等永久回退资料应使用受控外部引用。")\n        if source_backup is not None:\n            validate_ref(source_backup)\n        with self.lock(create=True):\n            folder = self.root / feature\n            self._directory(folder, create=True)\n            records = self._list(feature)\n            if source_backup is not None:\n                self._record(source_backup)\n            now = self._now()\n            identifier = now.strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:12]\n            ref = RecordRef(feature, identifier)\n            target = folder / identifier\n            target.mkdir(mode=0o700)\n            target.chmod(0o700)\n            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)\n            descriptor = os.open(target / "snapshot.json", flags, 0o600)\n            with os.fdopen(descriptor, "wb") as stream:\n                stream.write(raw)\n                stream.flush()\n                os.fsync(stream.fileno())\n            manifest = {"owner": OWNER, "schema": SCHEMA, "feature": feature,\n                        "identifier": identifier, "sequence": 1 + max(\n                            (record.manifest["sequence"] for record in records), default=0),\n                        "operation": clean_label(operation), "created_at": now.isoformat(),\n                        "status": "pending", "restorable": restorable, "summary": summary,\n                        "payload_bytes": len(raw), "payload_sha256": hashlib.sha256(raw).hexdigest(),\n                        "source_backup": ({"feature": source_backup.feature, "identifier": source_backup.identifier}\n                                          if source_backup is not None else None)}\n            self._atomic_json(target / "manifest.json", manifest)\n            # 不在 create 时删除任何记录；当前修改和恢复尚未核验。\n            return self._record(ref)\n\n    def _protected(self):\n        values = self.protector()\n        if not isinstance(values, (set, frozenset, list, tuple)):\n            raise BackupError("当前备份引用扫描格式异常，暂停轮换。")\n        protected = {validate_ref(value) for value in values}\n        for feature in self.features:\n            for record in self._list(feature):\n                if any(artifact["state"] != "sealed" for artifact in self._validate_artifacts(record.manifest)):\n                    # 修改可能成功，但原生材料没有封存；保持记录及材料，\n                    # 不凭终态标签将仍在写入或无法核验的目录删除。\n                    protected.add(record.ref)\n                if record.manifest["status"] in PROTECTED_STATUSES:\n                    protected.add(record.ref)\n                    source = record.manifest.get("source_backup")\n                    if source is not None:\n                        if not isinstance(source, dict):\n                            raise BackupError("未决恢复的源备份引用异常，暂停轮换。")\n                        protected.add(validate_ref(RecordRef(source.get("feature"), source.get("identifier"))))\n        return protected\n\n    def _prune(self, feature):\n        records = self._list(feature)\n        protected = self._protected()\n        # 五份是普通终态记录额度；正在使用的回退和未决记录另外保留。\n        eligible = [record for record in records if record.ref not in protected and\n                    record.manifest["status"] in TERMINAL_STATUSES]\n        victims = eligible[self.keep:]\n        for record in victims:\n            current = self._record(record.ref)\n            if current.version != record.version or set(child.name for child in current.directory.iterdir()) != {\n                    "manifest.json", "snapshot.json"}:\n                raise BackupError("待轮换备份已改变或包含未知成员，暂停删除。")\n            if current.directory.is_mount():\n                raise BackupError("待轮换备份是挂载点，暂停删除。")\n            for artifact in self._validate_artifacts(current.manifest):\n                if (artifact["state"] != "sealed" or\n                        self._native_inventory(artifact, current.ref) != artifact["inventory"]):\n                    raise BackupError("待轮换原生材料的成员或哈希改变，暂停删除。")\n        # 删除前已验证全部候选；每个受控目录仍在独立的 root 私有边界内。\n        for record in victims:\n            for artifact in self._validate_artifacts(record.manifest):\n                if self._native_inventory(artifact, record.ref) != artifact["inventory"]:\n                    raise BackupError("原生材料在删除前改变，暂停删除。")\n                shutil.rmtree(self._native_directory(artifact["name"]))\n            shutil.rmtree(record.directory)\n        return [record.ref for record in victims]\n\n    def prune(self, feature):\n        with self.lock():\n            return self._prune(feature)\n\n    def finish(self, record, *, status="complete", result=None):\n        if status not in TERMINAL_STATUSES | PROTECTED_STATUSES:\n            raise BackupError("备份操作终态无效。")\n        with self.lock():\n            current = self._record(record.ref)\n            if current.version != record.version:\n                raise BackupError("操作备份已改变，未覆盖新回执。")\n            if current.manifest["status"] in TERMINAL_STATUSES:\n                raise BackupError("终态备份不能再次修改状态。")\n            manifest = copy.deepcopy(current.manifest)\n            manifest.update(status=status, completed_at=self._now().isoformat(),\n                            result=result_value(result))\n            artifact_error = None\n            if status in TERMINAL_STATUSES:\n                try:\n                    for artifact in self._validate_artifacts(manifest):\n                        artifact["inventory"] = self._native_inventory(artifact, current.ref)\n                        artifact["state"] = "sealed"\n                        if len(canonical(manifest)) > MAX_MANIFEST:\n                            raise BackupError("本次原生材料清单过大，保留材料并暂停轮换。")\n                except Exception as error:\n                    # 原生材料封存失败与真实修改结果分开处理，避免把已\n                    # 成功的 API/系统操作误报失败后重新执行。\n                    artifact_error = "原生材料封存暂缓：" + clean_label(str(error), 500)\n                    # 不将超大或半封存的清单写回；原始 claim 描述仍足够\n                    # 绑定并保护所有本次材料，且不会撑满小内存机器。\n                    if "native_artifacts" in current.manifest:\n                        manifest["native_artifacts"] = copy.deepcopy(current.manifest["native_artifacts"])\n            self._atomic_json(current.directory / "manifest.json", manifest)\n            final = self._record(record.ref)\n            removed = []\n            rotation_error = artifact_error\n            if status in TERMINAL_STATUSES and artifact_error is None:\n                try:\n                    removed = self._prune(record.ref.feature)\n                except Exception as error:\n                    # 修改已成功时，轮换错误不能被写成“修改失败”并诱发重发。\n                    rotation_error = str(error)\n            return {"record": final, "removed": removed, "rotation_error": rotation_error}\n\n\n@dataclass(frozen=True)\nclass RestorePlan:\n    before: Any\n    candidate: Any\n    summary: tuple[str, ...]\n    identity: Any = None\n\n    def fingerprint(self):\n        if not isinstance(self.summary, tuple) or not all(isinstance(value, str) for value in self.summary):\n            raise BackupError("恢复候选的说明必须是固定字符串列表。")\n        return fingerprint({"before": self.before, "candidate": self.candidate,\n                            "summary": self.summary, "identity": self.identity})\n\n\n@dataclass(frozen=True)\nclass RestoreHandler:\n    prepare: Callable[[Any], RestorePlan]\n    apply: Callable[[RestorePlan], Any]\n    verify: Callable[[RestorePlan, Any], bool]\n    lock: Callable[[], Any] = nullcontext\n\n\nclass FeatureRegistry:\n    def __init__(self, features=FEATURES):\n        self.features = tuple(features)\n        self.catalogue = {feature.key: feature for feature in self.features}\n        if len(self.catalogue) != len(self.features):\n            raise BackupError("恢复功能重复。")\n        self.handlers: dict[str, RestoreHandler] = {}\n\n    def register(self, key, handler):\n        if key not in self.catalogue or not self.catalogue[key].mutable or not isinstance(handler, RestoreHandler):\n            raise BackupError("只能为明确的修改功能注册受控恢复处理器。")\n        if key in self.handlers:\n            raise BackupError("恢复处理器不能被重复替换。")\n        self.handlers[key] = handler\n\n\n@dataclass(frozen=True)\nclass PreparedRestore:\n    record: Record\n    plan: RestorePlan\n    plan_hash: str\n\n\nclass RestoreCoordinator:\n    """每个恢复请求只执行一次；结果未知保留 before 快照和受保护源记录。"""\n\n    def __init__(self, store, registry):\n        self.store, self.registry = store, registry\n\n    def prepare(self, ref):\n        record = self.store.read(ref)\n        if (record.manifest["status"] not in TERMINAL_STATUSES or not record.manifest["restorable"] or\n                ref.feature not in self.registry.handlers):\n            raise BackupError("该记录未完成、仅供审计或尚无受控恢复处理器。")\n        plan = self.registry.handlers[ref.feature].prepare(copy.deepcopy(record.payload))\n        if not isinstance(plan, RestorePlan):\n            raise BackupError("恢复处理器未返回有限候选。")\n        return PreparedRestore(record, plan, plan.fingerprint())\n\n    def restore(self, prepared, *, approved=False):\n        # 必须是真正布尔 True；字符串 \'n\' 或旧确认关键字不能被当作真值。\n        if approved is not True:\n            return {"status": "cancelled", "backup": None}\n        if not isinstance(prepared, PreparedRestore):\n            raise BackupError("恢复候选类型错误。")\n        ref = prepared.record.ref\n        handler = self.registry.handlers.get(ref.feature)\n        if handler is None:\n            raise BackupError("该功能没有受控恢复处理器。")\n        with handler.lock():\n            # 先取业务锁，再短时取备份锁；备份锁从不跨 API 或交互等待，\n            # 避免与 S-UI 月度/路由共享锁形成相反锁顺序。\n            current = self.store.read(ref)\n            if current.version != prepared.record.version:\n                raise BackupError("确认期间源备份改变，未恢复旧候选。")\n            fresh = handler.prepare(copy.deepcopy(current.payload))\n            if not isinstance(fresh, RestorePlan) or fresh.fingerprint() != prepared.plan_hash:\n                raise BackupError("确认期间实际配置、实例或恢复候选改变，请重新选择。")\n            if canonical(fresh.before) == canonical(fresh.candidate):\n                return {"status": "unchanged", "backup": None}\n            backup = self.store.create(ref.feature, fresh.before, summary=("恢复前的当前配置",),\n                                       operation="restore", source_backup=ref)\n            try:\n                with self.store.native_operation(backup) as native_scope:\n                    result = handler.apply(fresh)\n                    if handler.verify(fresh, result) is not True:\n                        raise BackupError("恢复结果尚未核验一致；保留恢复前快照，未重发。")\n            except BaseException as error:\n                self.store.finish(self.store.read(backup.ref), status="recovery_pending",\n                                  result={"verified": False, "error_type": type(error).__name__})\n                raise\n            completed = self.store.finish(native_scope.record, status="complete",\n                                          result={"verified": True, "changes": result})\n            return {"status": "restored", "backup": completed["record"].ref,\n                    "rotation_error": completed["rotation_error"]}\n\n\nclass RestoreMenu:\n    """功能 → 备份 → 单序号 → 候选 → y/n；各层 0 返回，不改变主菜单循环。"""\n\n    def __init__(self, store, registry, *, ask, say, confirmer=None):\n        self.store, self.registry = store, registry\n        self.ask, self.say = ask, say\n        self.coordinator = RestoreCoordinator(store, registry)\n        self.confirmer = confirmer\n\n    def _selection(self, prompt, size):\n        # 单选不使用回车全选；空输入留在当前层，不选择第一份或最新备份。\n        value = self.ask(prompt)\n        if value == "0":\n            return None\n        if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]*", value):\n            raise BackupError("请输入一个备份序号；输入 0 返回。")\n        selected = int(value) - 1\n        if selected >= size:\n            raise BackupError("备份序号超出当前列表。")\n        return selected\n\n    def _confirm(self):\n        if self.confirmer is not None:\n            return self.confirmer("确认恢复以上功能配置") is True\n        value = self.ask("确认恢复以上功能配置 [y/n，回车 n]")\n        return isinstance(value, str) and value.strip().lower() == "y"\n\n    def legacy_menu(self):\n        """旧材料仅展示路径和限制；单序号不会调用恢复或创建新备份。"""\n        while True:\n            rows = self.store.list_legacy()\n            self.say("\\n旧原生备份：仅查看，不自动恢复")\n            if not rows:\n                self.say("没有尚未关联新操作历史的原生材料。")\n                return\n            for index, row in enumerate(rows, 1):\n                self.say(f"  {index}: {row[\'kind\']} / " + clean_label(row["path"], 1000))\n            try:\n                index = self._selection("选择一份旧材料查看说明（0 返回）", len(rows))\n                if index is None:\n                    return\n                row = rows[index]\n                self.say("原路径：" + clean_label(row["path"], 1000))\n                self.say(row["reason"])\n                self.say("未读取材料正文、执行旧脚本、修改系统或删除文件。")\n            except BackupError as error:\n                self.say(str(error))\n\n    def feature_menu(self, feature):\n        if feature.key == "legacy":\n            return self.legacy_menu()\n        while True:\n            records = self.store.list(feature.key)\n            self.say("\\n" + feature.label + "的备份：")\n            if not records:\n                self.say("没有该功能的操作备份。" if feature.mutable else "这是只读功能，不创建修改前备份。")\n                return\n            for index, record in enumerate(records, 1):\n                manifest = record.manifest\n                available = manifest["status"] in TERMINAL_STATUSES and manifest["restorable"] and \\\n                            feature.key in self.registry.handlers\n                self.say(f"  {index}: {clean_label(manifest.get(\'created_at\', \'\'))} / "\n                         f"{clean_label(manifest[\'status\'])} / " +\n                         ("可恢复" if available else "仅审计或受保护") + " / " +\n                         "；".join(clean_label(value) for value in manifest.get("summary", [])))\n            try:\n                index = self._selection("选择一份备份（0 返回）", len(records))\n                if index is None:\n                    return\n                prepared = self.coordinator.prepare(records[index].ref)\n                self.say("即将恢复的具体配置：")\n                for message in prepared.plan.summary:\n                    self.say("  " + clean_label(message, 500))\n                outcome = self.coordinator.restore(prepared, approved=self._confirm())\n                self.say({"cancelled": "已取消，未创建新备份或修改配置。",\n                          "unchanged": "当前配置已经一致，未创建重复备份。",\n                          "restored": "恢复已核验；恢复前的当前配置已另行备份。"}[outcome["status"]])\n                if outcome.get("rotation_error"):\n                    self.say("备份轮换暂缓：" + clean_label(outcome["rotation_error"], 500))\n            except BackupError as error:\n                self.say(str(error))\n\n    def run(self):\n        while True:\n            self.say("\\n恢复备份：选择相关功能")\n            for index, feature in enumerate(self.registry.features, 1):\n                self.say(f"  {index}: {\'/\'.join(feature.menus)}. {feature.label}")\n            try:\n                selected = self._selection("选择功能（0 返回主菜单）", len(self.registry.features))\n                if selected is None:\n                    return\n                self.feature_menu(self.registry.features[selected])\n            except BackupError as error:\n                self.say(str(error))\n'
SUI_RESTORE_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""S-UI 四项功能的有限恢复；不回放整库、旧 base 或历史用户账本。\n\n管理器显式注入 GUARD_MODULE / YOUTUBE_MODULE / BACKUP_MODULE。历史载荷\n只能描述本功能的语义；API 地址、令牌和实例状态每次从当前机器重新发现。\nRestoreCoordinator 负责展示、y/n、锁内重读、修改前备份及未知结果保护。\n本模块不自行询问第二次确认、不执行旧脚本，也不在恢复时触发月度清零。\n"""\nfrom __future__ import annotations\n\nfrom contextlib import contextmanager\nimport copy\nfrom dataclasses import asdict\nimport datetime\nimport hashlib\nimport ipaddress\nimport json\nimport os\nfrom pathlib import Path, PurePosixPath\nimport re\nimport stat\nimport tempfile\n\n\nguard = GUARD_MODULE\nyoutube = YOUTUBE_MODULE\nbackup = BACKUP_MODULE\nOWNER = "reality-site-setup"\nSCHEMA = 1\nFEATURES = ("sui-cn-route", "sui-youtube", "sui-panel", "sui-monthly")\nMONTHLY_KEYS = ("client_ids", "first_reset", "anchor_day", "anchor_time", "timezone", "reenable_disabled")\nSEED_ROOT = PurePosixPath("/usr/local/share/reality-site/rule-sets")\nMAX_PAYLOAD = 64 * 1024\n\n\nclass RestoreError(backup.BackupError):\n    """证据不足时停止；异常文本不含 API 响应、令牌或用户协议凭据。"""\n\n\ndef _keys(value, expected, label):\n    if not isinstance(value, dict) or set(value) != set(expected):\n        raise RestoreError(label + "字段不兼容；不采用旧整库或未声明的配置字段。")\n\n\ndef _text(value, label, maximum=4096):\n    if (not isinstance(value, str) or len(value.encode("utf-8")) > maximum or\n            any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value)):\n        raise RestoreError(label + "为空、过长或含不允许的字符。")\n    return value\n\n\ndef instance_identity(service):\n    """只固定运行实例身份；PID 会在合法重建时变化，不能作为历史身份。"""\n    return {"service": str(service.unit), "binary": str(service.binary), "db_folder": str(service.db_folder)}\n\n\ndef _instance(value):\n    _keys(value, ("service", "binary", "db_folder"), "S-UI 实例")\n    for key, item in value.items():\n        if not _text(item, "S-UI 实例", 4096):\n            raise RestoreError("S-UI 实例身份不完整。")\n    if not re.fullmatch(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]*\\.service", value["service"]):\n        raise RestoreError("S-UI 服务名不是单个完整 systemd 服务名。")\n    return copy.deepcopy(value)\n\n\ndef _listen(value):\n    _text(value, "面板监听", 128)\n    if value:\n        try:\n            parsed = ipaddress.ip_address(value)\n        except ValueError:\n            raise RestoreError("面板监听必须是 IP 或原生空值，不能是域名。") from None\n        if parsed.is_multicast or getattr(parsed, "scope_id", None):\n            raise RestoreError("面板监听不能使用组播或含 zone 的地址。")\n    return value\n\n\ndef _loopback(value):\n    if not value:\n        return False\n    parsed = ipaddress.ip_address(value)\n    mapped = getattr(parsed, "ipv4_mapped", None)\n    return parsed.is_loopback or bool(mapped and mapped.is_loopback)\n\n\ndef _seed_path(value):\n    _text(value, "中国规则集种子路径", 512)\n    path = PurePosixPath(value)\n    if (path.parent != SEED_ROOT or str(path) != value or\n            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\\.srs", path.name)):\n        raise RestoreError("规则种子必须是本脚本 share 目录内的单个 SRS 文件；不采用任意备份路径。")\n    return value\n\n\ndef _rule_options(rule):\n    """只接受已定位自有规则的原生标量选项，实际版本兼容性仍由 checker 验证。"""\n    if "sniffer" in rule:\n        sniffers = rule["sniffer"] if isinstance(rule["sniffer"], list) else [rule["sniffer"]]\n        if not sniffers or any(not isinstance(item, str) or not re.fullmatch(r"[a-z0-9_-]{1,32}", item)\n                               for item in sniffers):\n            raise RestoreError("sniffer 参数格式不兼容。")\n    if "timeout" in rule:\n        value = rule["timeout"]\n        if (not isinstance(value, str) or len(value) > 128 or\n                not re.fullmatch(r"0|(?:\\d+(?:\\.\\d+)?(?:ns|us|µs|ms|s|m|h))+", value)):\n            raise RestoreError("规则 timeout 不是有效的有限时长文本。")\n    for key in ("disable_cache", "disable_optimistic_cache", "no_drop"):\n        if key in rule and not isinstance(rule[key], bool):\n            raise RestoreError("规则布尔选项类型不兼容。")\n    if "rewrite_ttl" in rule and (isinstance(rule["rewrite_ttl"], bool) or\n                                  not isinstance(rule["rewrite_ttl"], int) or\n                                  not 0 <= rule["rewrite_ttl"] < 2 ** 32):\n        raise RestoreError("rewrite_ttl 范围不兼容。")\n    for key in ("strategy", "method"):\n        if key in rule and (not isinstance(rule[key], str) or not re.fullmatch(r"[a-z0-9_-]{1,64}", rule[key])):\n            raise RestoreError("规则策略值格式不兼容。")\n    if "server" in rule:\n        guard.valid_tag(rule["server"])\n    if "client_subnet" in rule:\n        if not isinstance(rule["client_subnet"], str):\n            raise RestoreError("client_subnet 必须是 CIDR 字符串。")\n        try:\n            ipaddress.ip_network(rule["client_subnet"], strict=False)\n        except ValueError:\n            raise RestoreError("client_subnet 格式不兼容。") from None\n\n\ndef _route_state(feature, state):\n    if not isinstance(state, dict) or not isinstance(state.get("enabled"), bool):\n        raise RestoreError("路由功能必须明确说明启用或停用。")\n    if not state["enabled"]:\n        _keys(state, ("enabled",), "已停用路由")\n        return {"enabled": False}\n    if feature == "sui-youtube":\n        modern = "rule_sets" in state\n        _keys(state, ("enabled", "rules", "rule_sets") if modern else ("enabled", "rules"), "已启用路由")\n        try:\n            youtube._block_roles({"rules": state["rules"], "rule_sets": state.get("rule_sets", []),\n                                  "layout": youtube.LAYOUT if modern else None, "dns_servers": []})\n        except RuntimeError as error:\n            raise RestoreError(str(error)) from None\n        for rule in state["rules"]:\n            _rule_options(rule)\n        return copy.deepcopy(state)\n    _keys(state, ("enabled", "rules", "seed_paths"), "已启用路由")\n    rules = state["rules"]\n    roles = ("probe", "sniff", "cn-domain", "resolve", "cn-ip")\n    if not isinstance(rules, list) or len(rules) != len(roles) or not all(isinstance(rule, dict) for rule in rules):\n        raise RestoreError("恢复载荷不是本功能的完整有限规则块。")\n    scope = guard._inbound_scope(rules[0])\n    if scope is None:\n        raise RestoreError("恢复规则缺少明确入站范围。")\n    # 允许自定义检测域名；归属仍由私有回执和实时完整块证明。\n    names = rules[0].get("domain", [])\n    names = [names] if isinstance(names, str) else names\n    if not isinstance(names, list):\n        raise RestoreError("恢复的检测域名列表不兼容。")\n    markers = [guard.valid_probe_domain(name) for name in names]\n    for rule, role in zip(rules, roles):\n        if not guard._guard_role(rule, role, scope=scope, probe_markers=markers):\n            raise RestoreError("恢复规则超出本功能声明的域名、动作或入站范围。")\n        _rule_options(rule)\n    result = copy.deepcopy(state)\n    _keys(state["seed_paths"], guard.RULE_URLS, "中国规则集种子")\n    result["seed_paths"] = {tag: _seed_path(path) for tag, path in state["seed_paths"].items()}\n    return result\n\n\ndef _monthly_parameters(values):\n    _keys(values, MONTHLY_KEYS, "月度参数")\n    ids = values["client_ids"]\n    if (not isinstance(ids, list) or not ids or len(ids) > 1000 or len(set(ids)) != len(ids) or\n            any(isinstance(item, bool) or not isinstance(item, int) or not 1 <= item < 2 ** 32 for item in ids)):\n        raise RestoreError("月度用户 ID 列表不兼容。")\n    day = values["anchor_day"]\n    if isinstance(day, bool) or not isinstance(day, int) or not 1 <= day <= 31:\n        raise RestoreError("月度日号须为 1～31。")\n    if not isinstance(values["reenable_disabled"], bool):\n        raise RestoreError("月度重新启用策略必须是布尔值。")\n    for key in ("first_reset", "anchor_time", "timezone"):\n        if not _text(values[key], "月度日期/时区", 128):\n            raise RestoreError("月度日期/时区缺失。")\n    try:\n        datetime.datetime.fromisoformat(values["first_reset"])\n        datetime.datetime.strptime(values["anchor_time"], "%H:%M:%S")\n    except ValueError:\n        raise RestoreError("月度日期或时刻格式错误。") from None\n    return copy.deepcopy(values)\n\n\ndef validate_payload(payload, feature=None):\n    """严格白名单；旧 base、数据库、endpoint、token、state 等字段都不进入恢复。"""\n    try:\n        if len(backup.canonical(payload)) > MAX_PAYLOAD:\n            raise RestoreError("S-UI 功能快照过大。")\n        _keys(payload, ("owner", "schema", "feature", "instance", "state"), "功能快照")\n        if (payload["owner"] != OWNER or type(payload["schema"]) is not int or payload["schema"] != SCHEMA or\n                payload["feature"] not in FEATURES or (feature is not None and payload["feature"] != feature)):\n            raise RestoreError("功能快照所有权、版本或功能不匹配。")\n        result = copy.deepcopy(payload)\n        result["instance"] = _instance(payload["instance"])\n        feature, state = payload["feature"], payload["state"]\n        if feature in FEATURES[:2]:\n            result["state"] = _route_state(feature, state)\n        elif feature == "sui-panel":\n            _keys(state, ("listen", "previous_listen"), "面板监听快照")\n            result["state"] = {key: _listen(value) for key, value in state.items()}\n        else:\n            if not isinstance(state, dict) or not isinstance(state.get("configured"), bool):\n                raise RestoreError("月度快照缺少明确安装状态。")\n            _keys(state, ("configured", "timer_enabled", "parameters") if state["configured"] else\n                  ("configured", "timer_enabled"), "月度快照")\n            if not isinstance(state["timer_enabled"], bool) or (not state["configured"] and state["timer_enabled"]):\n                raise RestoreError("月度调度状态不兼容。")\n            if state["configured"]:\n                result["state"]["parameters"] = _monthly_parameters(state["parameters"])\n        return result\n    except (TypeError, ValueError, KeyError, UnicodeError) as error:\n        if isinstance(error, RestoreError):\n            raise\n        raise RestoreError("S-UI 功能快照类型或原生字段不兼容。") from None\n\n\ndef _route_option_summary(before, candidate):\n    """确认页显示本次恢复的具体选项差异，避免只显示一个笼统的启用标题。"""\n    if not candidate["state"]["enabled"]:\n        return ()\n    old = before["state"].get("rules", [])\n    messages = []\n    for index, rule in enumerate(candidate["state"]["rules"]):\n        previous = old[index] if index < len(old) else {}\n        for key in sorted(set(previous).union(rule)):\n            if previous.get(key) == rule.get(key):\n                continue\n            encode = lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True)[:800]\n            messages.append("第 " + str(index + 1) + " 条 " + key + "：" +\n                            encode(previous.get(key)) + " → " + encode(rule.get(key)))\n    return tuple(messages)\n\n\ndef _receipt_identity(receipt, service, *, feature=None):\n    if receipt is None:\n        return\n    if (not isinstance(receipt, dict) or receipt.get("owner") != OWNER or\n            receipt.get("service") != service.unit or receipt.get("db_folder") != str(service.db_folder) or\n            ("binary" in receipt and receipt["binary"] != str(service.binary))):\n        raise RestoreError("现有功能回执不是当前 S-UI 实例，不能猜测归属。")\n    if feature is not None and (type(receipt.get("schema")) is not int or receipt.get("schema") != SCHEMA or\n                                receipt.get("feature", "cn-route") != feature or\n                                receipt.get("status") not in ("active", "removed")):\n        raise RestoreError("现有路由操作未决或回执不兼容；恢复不会重发原请求。")\n    if receipt.get("restore_status") not in (None, "active", "complete"):\n        raise RestoreError("现有面板恢复未决；请先只读核验原请求，不能再发一次修改。")\n\n\ndef capture_payload(feature, *, service, config=None, receipt=None, panel_settings=None,\n                    monthly_config=None, timer_enabled=None, **unused):\n    """普通菜单修改前调用；只捕获当前已证明归属的有限设置，不创建目录。\n\n    receipt 只是所有权凭据，路由内容来自最新 config；月度参数来自当前完整\n    计划，是否有完整当前账本由调用者在 shared lock 内先验证。这里不接受\n    历史用户对象、不复制令牌或整库；返回值可直接交给 BackupStore.create。\n    """\n    if unused:\n        raise RestoreError("功能快照收到未声明参数。")\n    result = {"owner": OWNER, "schema": SCHEMA, "feature": feature,\n              "instance": instance_identity(service), "state": {}}\n    if feature in FEATURES[:2]:\n        _receipt_identity(receipt, service, feature="cn-route" if feature == "sui-cn-route" else "youtube")\n        if not isinstance(config, dict):\n            raise RestoreError("必须提供本轮实时读取的 base config。")\n        reactivate = guard.reactivated_receipt if feature == "sui-cn-route" else youtube.reactivated_receipt\n        current = reactivate(config, receipt)\n        if current is None or current.get("status") == "removed":\n            if current is not None and feature == "sui-cn-route":\n                guard.removed_dependencies(config, current)\n            result["state"] = {"enabled": False}\n        else:\n            block = guard.live_managed_block(config, current) if feature == "sui-cn-route" else youtube.live_block(config, current)\n            result["state"] = {"enabled": True, "rules": copy.deepcopy(block["rules"])}\n            if feature == "sui-cn-route":\n                result["state"]["seed_paths"] = {item["tag"]: item.get("initial_path") for item in block["rule_sets"]}\n            elif not block["legacy"]:\n                result["state"]["rule_sets"] = copy.deepcopy(block["rule_sets"])\n    elif feature == "sui-panel":\n        _receipt_identity(receipt, service)\n        if not isinstance(panel_settings, dict) or "webListen" not in panel_settings:\n            raise RestoreError("没有读取当前 webListen，不能从旧面板回执猜测。")\n        listen = _listen(panel_settings["webListen"])\n        previous = receipt.get("previous_listen", listen) if receipt and _loopback(listen) else listen\n        result["state"] = {"listen": listen, "previous_listen": _listen(previous)}\n    elif feature == "sui-monthly":\n        if not isinstance(timer_enabled, bool):\n            raise RestoreError("必须读取当前 timer 启用状态。")\n        if monthly_config is None:\n            result["state"] = {"configured": False, "timer_enabled": timer_enabled}\n        else:\n            if monthly_config.get("owner") != OWNER or monthly_config.get("service") != service.unit:\n                raise RestoreError("月度计划不是当前本脚本实例。")\n            result["state"] = {"configured": True, "timer_enabled": timer_enabled,\n                               "parameters": {key: copy.deepcopy(monthly_config.get(key)) for key in MONTHLY_KEYS}}\n    return validate_payload(result, feature)\n\n\nclass ConfirmedHost:\n    """局部代理：Coordinator 已确认的路由提交不再询问或重复创建普通备份。"""\n    SKIP_OPERATION_HISTORY = True\n\n    def __init__(self, host):\n        self.host = host\n\n    def __getattr__(self, name):\n        return getattr(self.host, name)\n\n    @staticmethod\n    def confirm_yes_no(prompt, **kwargs):\n        return True\n\n    @staticmethod\n    def backup_module():\n        # 原生路由子材料必须使用 Coordinator 注入的同一 ContextVar，\n        # 不能因为测试/单文件加载的模块名不同而漏掉本次材料的归属。\n        return backup\n\n\nclass SuiRestorer:\n    def __init__(self, deployment, host, args, *, binder=None, monthly=None, route_factory=None):\n        self.deployment, self.host, self.args = deployment, host, args\n        self.paths = deployment.paths\n        self.binder = binder or host.SuiBinder(deployment)\n        self.monthly = monthly or host.SuiMonthlyManager(deployment, binder=self.binder)\n        self.route_factory = route_factory\n        self.monthly_intent = self.paths.at("/var/lib/reality-site/s-ui-monthly-restore.json")\n\n    @contextmanager\n    def lock(self):\n        # 直接使用共用 flock，不套 guard_existing/shared_lock 的锁外补查。\n        # 恢复不能因释放锁而自行运行到期清零；原 timer 的日历调度仍存在。\n        with self.monthly.lock():\n            yield\n\n    def _same_instance(self, payload, service):\n        if payload["instance"] != instance_identity(service):\n            raise RestoreError("所选备份不是当前服务、二进制和数据库目录；未恢复另一实例。")\n\n    def _private_optional(self, path):\n        if not path.exists() and not path.is_symlink():\n            return None\n        value = guard.private_read(path)\n        if not isinstance(value, dict):\n            raise RestoreError("现有 S-UI 私有回执不是对象。")\n        return value\n\n    def _pending_guard(self, service):\n        panel = self._private_optional(self.paths.sui_panel)\n        if panel is not None:\n            _receipt_identity(panel, service)\n        intent = self._private_optional(self.monthly_intent)\n        if intent is not None:\n            if (intent.get("owner") != OWNER or intent.get("instance") != instance_identity(service) or\n                    intent.get("status") != "complete"):\n                raise RestoreError("已有月度恢复未决或属于其他实例；保留当前账本，未执行新恢复。")\n        for name in ("s-ui-route-guard.json", "s-ui-youtube.json"):\n            value = self._private_optional(self.paths.at("/var/lib/reality-site/" + name))\n            if value is not None:\n                _receipt_identity(value, service, feature="cn-route" if "route-guard" in name else "youtube")\n\n    def _router(self, feature):\n        if self.route_factory is not None:\n            router = self.route_factory(feature, ConfirmedHost(self.host))\n        else:\n            cls = guard.RouteGuard if feature == "sui-cn-route" else youtube.YouTubeRouter\n            router = cls(self.deployment, ConfirmedHost(self.host), binder=self.binder, monthly=self.monthly)\n        # 上游停止核心分支会尝试自动反向保存。本恢复操作只有一次提交：\n        # core stopped 也留下 pending，不能绕过 Coordinator 再写完整 base。\n        router.rollback = lambda *args, **kwargs: self._no_automatic_rollback()\n        return router\n\n    @staticmethod\n    def _no_automatic_rollback():\n        raise RestoreError("恢复后的核心未运行；保留当前快照及 pending 回执，未自动回放整个 base 或重发。")\n\n    def _seeds(self, paths):\n        files, hashes = {}, {}\n        for tag, value in paths.items():\n            file = self.paths.at(_seed_path(value))\n            guard._safe_parents(file)\n            if file.is_symlink() or not file.is_file():\n                raise RestoreError("恢复所需的规则种子缺失；请先通过中国规则菜单校验规则集。")\n            metadata = file.stat()\n            if (metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o022 or metadata.st_nlink != 1 or\n                    not 0 < metadata.st_size <= 4 * 1024 * 1024):\n                raise RestoreError("当前规则种子不是 root 管理的有限普通文件。")\n            files[tag], hashes[tag] = file, hashlib.sha256(file.read_bytes()).hexdigest()\n        return files, hashes\n\n    @staticmethod\n    def _inventory_rules(feature, state, inventory):\n        if not state["enabled"]:\n            return\n        selected = set(guard._inbound_scope(state["rules"][0]))\n        allowed = {row["tag"] for row in inventory["inbounds"]\n                   if row["type"] in guard.PROXY_TYPES and row.get("enable", True)}\n        if not selected <= allowed:\n            raise RestoreError("备份中的入站已删除或停用；未恢复失效范围。")\n        if feature == "sui-youtube":\n            music, video = youtube.actual_outbounds(state["rules"])\n            direct_rows, video_rows = youtube.available_outbounds(inventory)\n            if music not in {row["tag"] for row in direct_rows} or video not in {row["tag"] for row in video_rows}:\n                raise RestoreError("备份引用的出站已删除、停用或类型不兼容；Music 需要无 detour 的 Direct，YouTube 可用 Direct 或代理。")\n            return\n        outbounds = {row["tag"]: row for row in inventory["outbounds"]}\n        for rule in state["rules"]:\n            if "outbound" in rule and rule["outbound"] not in outbounds:\n                raise RestoreError("备份引用的出站已不存在；请先选择当前有效出站。")\n\n    def _route_plan(self, source):\n        feature = source["feature"]\n        router = self._router(feature)\n        previous, service, endpoint, api = router.connect(self.args)\n        self._same_instance(source, service)\n        self._pending_guard(service)\n        router.other_pending(service)\n        snapshot, inventory, core = guard.load_snapshot(api), guard.load_inventory(api), guard.core_status(api)\n        if not core["running"] or core["maintenance"]:\n            raise RestoreError("当前核心未运行或处于维护模式，未提交恢复。")\n        before = capture_payload(feature, service=service, config=snapshot.config, receipt=previous)\n        state = source["state"]\n        self._inventory_rules(feature, state, inventory)\n        reactivate = guard.reactivated_receipt if feature == "sui-cn-route" else youtube.reactivated_receipt\n        ownership = reactivate(snapshot.config, previous)\n        seeds, hashes = self._seeds(state["seed_paths"]) if feature == "sui-cn-route" and state["enabled"] else ({}, {})\n        if not state["enabled"]:\n            if ownership is not None and ownership.get("status") == "active":\n                builder = guard.build_removal_plan if feature == "sui-cn-route" else youtube.build_removal_plan\n                native = builder(snapshot.config, ownership, core["core_version"])\n            else:\n                native = {"config": copy.deepcopy(snapshot.config), "managed": copy.deepcopy(previous["managed"]) if previous else\n                          {"rules": [], "rule_sets": [], "dns_servers": []}, "parameters": {}, "final_status": "removed"}\n        else:\n            rules = copy.deepcopy(state["rules"])\n            tags = list(guard._inbound_scope(rules[0]))\n            if feature == "sui-cn-route":\n                base, lease = snapshot.config, ownership\n                if lease is not None and lease.get("status") == "active":\n                    # 先按实时引用剥离，再用 retained 依赖重建；外来规则借用\n                    # 中国 tag/local DNS 时定义在最终候选中仍保留，不留悬空引用。\n                    removed = guard.build_removal_plan(base, lease, core["core_version"])\n                    base = removed["config"]\n                    lease = dict(copy.deepcopy(lease), status="removed", managed=removed["managed"],\n                                 former_managed=removed["former_managed"])\n                domains = rules[0]["domain"] if isinstance(rules[0]["domain"], list) else [rules[0]["domain"]]\n                native = guard.build_plan(base, tags, rules[0]["outbound"], core["core_version"], previous=lease,\n                                          probe_domains=domains, initial_paths=state["seed_paths"])\n                resolver = rules[3].get("server")\n                if resolver == guard.DNS_TAG or resolver is None:\n                    # 自有 local tag 是环境依赖，不让旧 DNS 选择替换管理员的\n                    # 新 DNS router/final。源未指定外来解析器时跟随实时计划。\n                    rules[3].pop("server", None)\n                    if "server" in native["managed"]["rules"][3]:\n                        rules[3]["server"] = native["managed"]["rules"][3]["server"]\n                elif resolver not in {row.get("tag") for row in native["config"].get("dns", {}).get("servers", [])}:\n                    raise RestoreError("备份引用的外来 DNS server 当前已不存在；未恢复悬空引用。")\n                native["config"]["route"]["rules"][:5] = rules\n                native["managed"]["rules"] = rules\n            else:\n                music, video = youtube.actual_outbounds(rules)\n                native = youtube.build_plan(snapshot.config, youtube._names(rules[0]["inbound"]), music, video,\n                                            core["core_version"], previous=ownership, cn_previous=router.china_receipt(service),\n                                            sniff=rules[0], definitions=state.get("rule_sets"))\n                youtube.validate_download_detours(native["managed"]["rule_sets"], inventory)\n            native["final_status"] = "active"\n        candidate_receipt = dict(previous or {}, owner=OWNER, schema=SCHEMA,\n                                 feature="cn-route" if feature == "sui-cn-route" else "youtube",\n                                 service=service.unit, binary=str(service.binary), db_folder=str(service.db_folder),\n                                 status=native["final_status"], managed=native["managed"], parameters=native["parameters"])\n        if "former_managed" in native:\n            candidate_receipt["former_managed"] = native["former_managed"]\n        candidate = capture_payload(feature, service=service, config=native["config"], receipt=candidate_receipt\n                                    if previous is not None or state["enabled"] else None)\n        identity = {"instance": instance_identity(service), "endpoint": asdict(endpoint), "stamp": snapshot.stamp,\n                    "base_hash": guard.fingerprint(snapshot.config), "target_hash": guard.fingerprint(native["config"]),\n                    "inventory_hash": guard.fingerprint(inventory), "receipt_hash": guard.fingerprint(previous),\n                    "core_version": core["core_version"], "seed_sha256": hashes}\n        action = "启用" if state["enabled"] else "取消"\n        summary = [action + ("中国目的地屏蔽" if feature == "sui-cn-route" else "YouTube/Music 分流")]\n        if state["enabled"]:\n            summary.append("入站：" + ", ".join(guard.clean_label(tag) for tag in guard._inbound_scope(state["rules"][0])))\n            if feature == "sui-cn-route":\n                summary.append("检测出站：" + guard.clean_label(state["rules"][0]["outbound"]))\n                summary.append("检测精确域名：" + ", ".join(state["rules"][0]["domain"] if isinstance(state["rules"][0]["domain"], list)\n                                                     else [state["rules"][0]["domain"]]))\n            else:\n                music, video = youtube.actual_outbounds(candidate["state"]["rules"])\n                summary.append("Music → YouTube，使用 senshinya 两套规则；出站：" +\n                               guard.clean_label(music) + " / " + guard.clean_label(video))\n        summary.append("按当前配置只重建本功能；其他规则、DNS 策略、出站和用户数据保留。")\n        summary.extend(_route_option_summary(before, candidate))\n        return backup.RestorePlan(before, candidate, tuple(summary), identity), (\n            router, service, endpoint, api, snapshot, inventory, core, previous, native, seeds, hashes)\n\n    def prepare_route(self, payload, feature):\n        return self._route_plan(validate_payload(payload, feature))[0]\n\n    def apply_route(self, plan):\n        fresh, context = self._route_plan(validate_payload(plan.candidate))\n        if fresh.fingerprint() != plan.fingerprint():\n            raise RestoreError("写入前的实际配置或规则集再次变化，未提交旧恢复候选。")\n        router = context[0]\n        try:\n            return self._apply_route_once(plan, context)\n        finally:\n            # 新管理器把 checker 候选放在 /run 草稿中，submit_plan 只有\n            # 真正确认/CAS 后才提升为受保护的原生审计材料。任何异常也清草稿。\n            cleanup = getattr(router, "cleanup_drafts", None)\n            if cleanup is not None:\n                cleanup()\n\n    def _apply_route_once(self, plan, context):\n        router, service, endpoint, api, snapshot, inventory, core, previous, native, seeds, hashes = context\n        folder = router.folder()\n        for name, value in (("base-before.json", snapshot.config), ("receipt-before.json", previous or {}),\n                            ("base-candidate.json", native["config"]), ("managed-block.json", native["managed"])):\n            guard.private_json(folder / name, value)\n        if plan.candidate["state"]["enabled"]:\n            with router.matching_checker(self.args, core["core_version"]) as binary:\n                if plan.candidate["feature"] == "sui-cn-route":\n                    checked = copy.deepcopy(native)\n                    for item in checked["managed"]["rule_sets"]:\n                        item["initial_path"] = str(seeds[item["tag"]])\n                    # 允许源明确引用仍存在的外来解析器；片段用无凭据的\n                    # dummy local 只验证 tag 引用，不复制原 HTTPS DNS 凭据。\n                    resolver = checked["managed"]["rules"][3].get("server")\n                    if resolver and resolver not in {item["tag"] for item in checked["managed"]["dns_servers"]}:\n                        checked["managed"]["dns_servers"].append({"type": "local", "tag": resolver})\n                    router.syntax_check(binary, checked, seeds, folder)\n                else:\n                    check_file = folder / "youtube-syntax-fragment.json"\n                    guard.private_json(check_file, youtube.syntax_fragment(native["managed"]))\n                    self.deployment.run([binary, "check", "-c", check_file], quiet=True, timeout=30)\n            if plan.candidate["feature"] == "sui-cn-route" and self._seeds(plan.candidate["state"]["seed_paths"])[1] != hashes:\n                raise RestoreError("checker 核验期间规则种子改变；未保存配置。")\n        result = router.submit_plan(api, snapshot, inventory, core, native, previous, folder, service, endpoint,\n                                    hashes=hashes, prompt="已确认的单次功能恢复")\n        if not isinstance(result, dict) or result.get("status") != native["final_status"]:\n            raise RestoreError("路由恢复尚未获得配置回读与核心重建证据。")\n        return {"feature": plan.candidate["feature"], "verified": True, "target_hash": plan.identity["target_hash"]}\n\n    def verify_route(self, plan, result):\n        if not isinstance(result, dict) or result.get("verified") is not True:\n            return False\n        router = self._router(plan.candidate["feature"])\n        receipt, service, _, api = router.connect(self.args)\n        self._same_instance(plan.candidate, service)\n        snapshot, core = guard.load_snapshot(api), guard.core_status(api)\n        return (guard.fingerprint(snapshot.config) == plan.identity["target_hash"] and core["running"] and\n                not core["maintenance"] and core["core_version"] == plan.identity["core_version"] and\n                capture_payload(plan.candidate["feature"], service=service, config=snapshot.config, receipt=receipt) == plan.candidate)\n\n    def _panel_plan(self, source):\n        service = self.binder.discover_service(getattr(self.args, "sui_service", None))\n        self._same_instance(source, service)\n        self._pending_guard(service)\n        previous = self._private_optional(self.paths.sui_panel)\n        endpoint = self.binder.panel_endpoint(self.args, service)\n        token = self.binder.access_token(self.args, service)\n        options = {"ca_file": getattr(self.args, "sui_ca_file", None), "insecure": getattr(self.args, "sui_api_insecure", False)}\n        api = self.binder.api_factory(endpoint, token, **options)\n        settings = api.settings()\n        if (endpoint.port != self.host.port(settings["webPort"]) or\n                endpoint.path != self.host.sui_path(settings["webPath"])):\n            raise RestoreError("当前地址不是该实例的原生面板端口/路径。")\n        state = source["state"]\n        desired = state["listen"]\n        if desired not in ("", "0.0.0.0", "::") and str(ipaddress.ip_address(desired)) not in self.binder.local_addresses():\n            raise RestoreError("备份中的具体面板监听 IP 当前不属于本机，未恢复失效地址。")\n        before = capture_payload("sui-panel", service=service, panel_settings=settings, receipt=previous)\n        # 公网监听本身即新的恢复基线；来源只有在关闭监听时才携带历史\n        # previous_listen，不覆盖当前端口、路径、证书、订阅或账号设置。\n        candidate = copy.deepcopy(source)\n        if not _loopback(desired):\n            candidate["state"]["previous_listen"] = desired\n        monthly = self.monthly.existing()\n        month_identity = None\n        if monthly is not None:\n            receipt = self.monthly.check_instance(monthly, service)\n            ledger = self.monthly.existing_state(monthly)\n            month_identity = {"config": guard.fingerprint(monthly), "ledger": guard.fingerprint(ledger),\n                              "receipt": guard.fingerprint(receipt), "timer_enabled": self.monthly.timer_enabled()}\n        identity = {"instance": instance_identity(service), "endpoint": asdict(endpoint),\n                    "settings_hash": guard.fingerprint(settings), "receipt_hash": guard.fingerprint(previous),\n                    "monthly": month_identity}\n        label = lambda value: value or "空值（所有本机地址）"\n        summary = ("面板监听：" + label(settings["webListen"]) + " → " + label(desired),\n                   "后续启用时的监听基线：" + label(before["state"]["previous_listen"]) + " → " +\n                   label(candidate["state"]["previous_listen"]),\n                   "仅提交 webListen；原端口、路径、证书、账号、订阅和代理配置保留。",\n                   "官方重建会短暂重建 Web、订阅和核心；未知响应只读核验，不重发。")\n        return backup.RestorePlan(before, candidate, summary, identity), (service, endpoint, token, options, api, settings, previous)\n\n    def prepare_panel(self, payload):\n        return self._panel_plan(validate_payload(payload, "sui-panel"))[0]\n\n    def apply_panel(self, plan):\n        fresh, context = self._panel_plan(validate_payload(plan.candidate, "sui-panel"))\n        if fresh.fingerprint() != plan.fingerprint():\n            raise RestoreError("写入前的面板设置或月度账本改变，未提交旧恢复候选。")\n        service, initial, token, options, api, settings, previous = context\n        desired = plan.candidate["state"]["listen"]\n        record = dict(previous or {}, owner=OWNER, service=service.unit, binary=str(service.binary),\n                      db_folder=str(service.db_folder), previous_listen=plan.candidate["state"]["previous_listen"],\n                      closed=_loopback(desired), endpoint=asdict(initial), restore_status="pending",\n                      restore_before_listen=settings["webListen"], restore_target_listen=desired)\n        # 私有 intent 先于唯一 save。响应丢失不能当作没有提交，核对时也\n        # 不调用旧面板流程的整库恢复、反向 save 或第二次 restart。\n        guard.private_json(self.paths.sui_panel, record)\n        if settings["webListen"] != desired:\n            try:\n                api.save_panel_listen(desired)\n            except guard.NETWORK_ERRORS:\n                pass\n            readback = api.settings()\n            if readback.get("webListen") != desired:\n                raise RestoreError("面板保存结果未知或被并发修改；保留 pending，未重发。")\n            try:\n                api.restart()\n            except guard.NETWORK_ERRORS:\n                pass\n        # 监听生效前优先沿已核对的旧 socket 读取当前其他设置；SIGHUP\n        # 已发生时再用目标设置推导端点，不根据旧备份回放端口或路径。\n        current = dict(settings, webListen=desired)\n        observed = None\n        try:\n            observed = api.settings()\n        except guard.NETWORK_ERRORS:\n            pass\n        if observed is not None:\n            if not isinstance(observed, dict) or observed.get("webListen") != desired:\n                raise RestoreError("面板监听在重建时改变；保留 pending，未覆盖并发设置。")\n            current = observed\n        endpoint = self.binder.recovery_endpoint(current, initial)\n        new_api = self.binder.api_factory(endpoint, token, **options)\n        self.binder.wait_api(new_api, {"webListen": desired}, keys=("webListen",), listener_check=lambda:\n                             self.binder.verify_panel_listener(service, endpoint.port, desired))\n        actual = new_api.settings()\n        endpoint = self.binder.recovery_endpoint(actual, endpoint)\n        self.monthly.sync_endpoint(service, endpoint, token=token, announce=False)\n        record.update(restore_status="active", endpoint=asdict(endpoint),\n                      updated_at=datetime.datetime.now(datetime.timezone.utc).isoformat())\n        guard.private_json(self.paths.sui_panel, record)\n        return {"feature": "sui-panel", "verified": True, "listen": desired}\n\n    def verify_panel(self, plan, result):\n        if not isinstance(result, dict) or result.get("verified") is not True:\n            return False\n        service = self.binder.discover_service(getattr(self.args, "sui_service", None))\n        self._same_instance(plan.candidate, service)\n        endpoint = self.binder.panel_endpoint(self.args, service)\n        token = self.binder.access_token(self.args, service)\n        api = self.binder.api_factory(endpoint, token, ca_file=getattr(self.args, "sui_ca_file", None),\n                                      insecure=getattr(self.args, "sui_api_insecure", False))\n        actual = api.settings()\n        self.binder.verify_panel_listener(service, self.host.port(actual["webPort"]), plan.candidate["state"]["listen"])\n        return capture_payload("sui-panel", service=service, panel_settings=actual,\n                               receipt=self._private_optional(self.paths.sui_panel)) == plan.candidate\n\n    def _timer_text(self, config):\n        """只替换实际受管 timer 的 OnCalendar，保留其他手工 systemd 参数。"""\n        path = self.paths.sui_monthly_timer\n        self.host.guarded(path)\n        if not path.is_file():\n            raise RestoreError("当前月度 timer 文件缺失；不从历史备份重装整个服务。")\n        loaded = self.deployment.run(["systemctl", "show", self.monthly.TIMER,\n                                     "--property=FragmentPath", "--property=DropInPaths", "--property=NeedDaemonReload"],\n                                    quiet=True)\n        values = dict(line.split("=", 1) for line in loaded.stdout.splitlines() if "=" in line)\n        if (values.get("FragmentPath") != str(path) or values.get("DropInPaths") or\n                values.get("NeedDaemonReload") != "no"):\n            raise RestoreError("实际加载的 timer 来源、drop-in 或待重载状态不兼容；未覆盖其他 systemd 配置。")\n        guard._safe_parents(path)\n        metadata = path.stat()\n        if metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o022 or metadata.st_nlink != 1:\n            raise RestoreError("当前 timer 不是 root 管理的普通文件。")\n        text = path.read_text("utf-8")\n        section, calendars, timer_count = "", [], 0\n        for line in text.splitlines():\n            value = line.strip()\n            if value.startswith("[") and value.endswith("]"):\n                section = value\n                timer_count += value == "[Timer]"\n            elif section == "[Timer]" and value.startswith("OnCalendar="):\n                calendars.append(value.partition("=")[2])\n        if timer_count != 1 or calendars != self.host.monthly_calendars(config, self.monthly.module):\n            raise RestoreError("实际 timer 日历与当前计划不一致；保留手工设置，请先在月度菜单核对。")\n        return text\n\n    @staticmethod\n    def _replace_calendars(text, calendars):\n        section, written, result = "", False, []\n        for line in text.splitlines(keepends=True):\n            value = line.strip()\n            if value.startswith("[") and value.endswith("]"):\n                section = value\n            if section == "[Timer]" and value.startswith("OnCalendar="):\n                if not written:\n                    result.extend("OnCalendar=" + item + "\\n" for item in calendars)\n                    written = True\n            else:\n                result.append(line)\n        if not written:\n            raise RestoreError("当前 timer 没有受管日历，未覆盖。")\n        return "".join(result)\n\n    def _activation_guard(self, config, state, enabled):\n        """Persistent/OnBoot 启动可立即补查；恢复不能借此补做未审核清零。\n\n        检查当前以及两分钟内将到的最新边界：所有所选用户必须已有完整\n        完成记录或覆盖该自然月的完成水位。未决意图不借 floor 放行。\n        恢复前和真正 enable 前都执行，边界变化时停止，而不伪造水位。\n        """\n        if not enabled:\n            return None\n        module = self.monthly.module\n        schedule = module.schedule_from_config(config)\n        now = self.monthly.clock()\n        if not isinstance(now, datetime.datetime) or now.tzinfo is None:\n            raise RestoreError("无法核验当前实际账期，未在恢复中启用 timer。")\n        due = schedule.due(now + datetime.timedelta(minutes=2))\n        if due is None:\n            return {"due_epoch": None}\n        boundary = int(due.timestamp())\n        month = f"{due.year:04d}-{due.month:02d}"\n        for client_id in config["client_ids"]:\n            key = str(client_id)\n            entry = state["clients"].get(key)\n            if entry and entry.get("status") != "complete":\n                raise RestoreError("最新账期存在未决请求；恢复不启用可能补查的 timer，请先在月度菜单核验。")\n            done = bool(entry and entry.get("due_epoch", -1) >= boundary)\n            floor = state.get("completion_floor", {}).get(key)\n            if not done and not (floor and floor >= month):\n                raise RestoreError("最新或即将到来的账期尚未完成；恢复不启用 Persistent timer 补清流量，请先在月度菜单核验。")\n        return {"due_epoch": boundary}\n\n    def _monthly_plan(self, source):\n        old = self.monthly.existing()\n        service = self.binder.discover_service(getattr(self.args, "sui_service", None) or (old["service"] if old else None))\n        self._same_instance(source, service)\n        self._pending_guard(service)\n        enabled = self.monthly.timer_enabled()\n        active = self.deployment.run(["systemctl", "is-active", "--quiet", self.monthly.TIMER],\n                                    check=False, quiet=True).returncode == 0\n        if active != enabled:\n            raise RestoreError("当前 timer 启用与运行状态不一致；请先通过月度菜单核对，未恢复旧计划。")\n        before = capture_payload("sui-monthly", service=service, monthly_config=old, timer_enabled=enabled)\n        if old is None:\n            if source["state"]["configured"]:\n                raise RestoreError("当前完整计划/账本已丢失；禁止恢复旧账本或初始化新账本后重置。")\n            return backup.RestorePlan(before, before, ("尚无月度计划；无需修改。",),\n                                      {"instance": instance_identity(service)}), None\n        receipt = self.monthly.check_instance(old, service)\n        original_state = self.monthly.existing_state(old)\n        endpoint = self.monthly.endpoint(self.args, service, old)\n        # 恢复只使用当前独立令牌文件；不把旧载荷或本次临时输入变成新的\n        # 无人值守凭据，也不写令牌、旧 endpoint 或用户对象回 S-UI。\n        token = self.host.read_sui_token_file(self.paths.at(old["token_file"]))\n        target_endpoint = asdict(endpoint)\n        if old["endpoint"].get("ca_file"):\n            target_endpoint["ca_file"] = old["endpoint"]["ca_file"]\n        module = self.monthly.module\n        api = module.API(target_endpoint, token)\n        candidate_config = copy.deepcopy(old)\n        desired_enabled = source["state"]["timer_enabled"]\n        if source["state"]["configured"]:\n            candidate_config.update(copy.deepcopy(source["state"]["parameters"]))\n        else:\n            # 恢复“尚未安装”的源只停止现有调度；计划、令牌、完整账本\n            # 和完成水位保留，不能删除文件后使下一次安装重复清零。\n            desired_enabled = False\n        candidate_config["endpoint"] = target_endpoint\n        state = copy.deepcopy(original_state)\n        candidate_config = module.reconcile_plan(old, state, candidate_config)\n        selected = module.preflight_selected(candidate_config, api)\n        if not self.monthly.calendar_matches(candidate_config, selected):\n            raise RestoreError("当前用户 expiry 与恢复日历不一致；先在月度菜单核对，恢复不写旧到期时间。")\n        if desired_enabled and any(client["autoReset"] or client["delayStart"] for client in selected):\n            raise RestoreError("当前用户开启了原生自动重置/延迟开始；请先通过月度菜单核对，恢复不修改用户开关。")\n        activation = self._activation_guard(candidate_config, state, desired_enabled)\n        text = self._timer_text(old)\n        target_text = self._replace_calendars(text, self.host.monthly_calendars(candidate_config, module))\n        candidate = capture_payload("sui-monthly", service=service, monthly_config=candidate_config,\n                                    timer_enabled=desired_enabled)\n        identity = {"instance": instance_identity(service), "config_hash": guard.fingerprint(old),\n                    "ledger_hash": guard.fingerprint(original_state), "receipt_hash": guard.fingerprint(receipt),\n                    "target_config_hash": guard.fingerprint(candidate_config), "target_ledger_hash": guard.fingerprint(state),\n                    "timer_hash": hashlib.sha256(text.encode()).hexdigest(), "target_timer_hash": hashlib.sha256(target_text.encode()).hexdigest(),\n                    "token_hash": hashlib.sha256(token.encode()).hexdigest(),\n                    "activation_guard": activation,\n                    "clients": [{"id": client["id"], "expiry": client["expiry"], "autoReset": client["autoReset"],\n                                 "delayStart": client["delayStart"]} for client in selected]}\n        params = candidate["state"]["parameters"]\n        summary = ("月度用户 ID：" + ",".join(map(str, params["client_ids"])),\n                   "账单锚点：每月 " + str(params["anchor_day"]) + " 日 " + params["anchor_time"] + " / " + params["timezone"],\n                   "首次账单日：" + params["first_reset"] + "；timer：" + ("启用" if desired_enabled else "停用"),\n                   "账单重置后的停用用户处理：" + ("重新启用" if params["reenable_disabled"] else "保留禁用"),\n                   "沿用当前完整账本与完成水位；不回写流量、expiry、旧用户数据。",\n                   "启用会触发原生检查；当前及临界账期须已完成，否则恢复拒绝启用，交由月度菜单核验。")\n        return backup.RestorePlan(before, candidate, summary, identity), (\n            service, old, original_state, receipt, candidate_config, state, target_text, desired_enabled)\n\n    def prepare_monthly(self, payload):\n        return self._monthly_plan(validate_payload(payload, "sui-monthly"))[0]\n\n    def apply_monthly(self, plan):\n        fresh, context = self._monthly_plan(validate_payload(plan.candidate, "sui-monthly"))\n        if fresh.fingerprint() != plan.fingerprint():\n            raise RestoreError("写入前当前计划、完整账本或实际用户日期改变，未恢复旧候选。")\n        if context is None:\n            return {"feature": "sui-monthly", "verified": True, "timer_enabled": False}\n        service, old, old_state, receipt, config, state, timer_text, enabled = context\n        # 校验目标 calendar 后再写正式文件，不调用 prepare_selected/run_due。\n        for calendar in self.host.monthly_calendars(config, self.monthly.module):\n            self.deployment.run(["systemd-analyze", "calendar", calendar], quiet=True, timeout=10)\n        guard._safe_parents(self.paths.backups / "placeholder")\n        self.paths.backups.mkdir(parents=True, exist_ok=True, mode=0o700)\n        folder = Path(tempfile.mkdtemp(prefix="s-ui-monthly-restore-", dir=self.paths.backups))\n        folder.chmod(0o700)\n        # 只认领本次刚创建的空目录；原生当前账本审计材料与本次恢复\n        # 共用一个五份额度，未知结果及仍被当前回执引用的材料继续保护。\n        backup.claim_current_artifact(folder)\n        for name, value in (("current-plan.json", old), ("current-ledger.json", old_state),\n                            ("candidate-plan.json", config), ("candidate-ledger.json", state)):\n            guard.private_json(folder / name, value)\n        intent = {"owner": OWNER, "schema": SCHEMA, "instance": instance_identity(service), "status": "pending",\n                  "backup": str(folder), "before_hash": plan.identity["config_hash"],\n                  "target_hash": plan.identity["target_config_hash"], "ledger_hash": plan.identity["target_ledger_hash"]}\n        guard.private_json(self.monthly_intent, intent)\n        # 两个独立文件不能共同 rename。任意中断造成 plan_hash 不一致时，\n        # 原助手会拒绝写 API；本次当前账本另存私有证据，不能猜空账本继续。\n        module = self.monthly.module\n        module.write_private_json(self.paths.sui_monthly_config, config)\n        module.write_private_json(self.paths.sui_monthly_state, state)\n        receipt = copy.deepcopy(receipt)\n        receipt.update(endpoint=config["endpoint"], backup=str(folder),\n                       updated_at=datetime.datetime.now(datetime.timezone.utc).isoformat())\n        module.write_private_json(self.paths.sui_monthly_receipt, receipt)\n        self.host.write(self.paths.sui_monthly_timer, timer_text)\n        self.deployment.run(["systemd-analyze", "verify", self.paths.sui_monthly_service, self.paths.sui_monthly_timer],\n                            quiet=True, timeout=20)\n        self.deployment.run(["systemctl", "daemon-reload"], quiet=True)\n        if self._activation_guard(config, state, enabled) != plan.identity["activation_guard"]:\n            raise RestoreError("恢复期间实际账期跨过启用守卫，保留当前材料及 pending，未启用 timer 补清流量。")\n        self.deployment.run(["systemctl", "enable" if enabled else "disable", "--now", self.monthly.TIMER], quiet=True)\n        active = self.deployment.run(["systemctl", "is-active", "--quiet", self.monthly.TIMER], check=False, quiet=True).returncode == 0\n        if (self.monthly.existing() != config or self.monthly.existing_state(config) != state or\n                self.monthly.timer_enabled() != enabled or active != enabled):\n            raise RestoreError("月度文件或调度状态未核验一致；保留当前账本证据和 pending，不重复执行。")\n        intent["status"] = "complete"\n        guard.private_json(self.monthly_intent, intent)\n        return {"feature": "sui-monthly", "verified": True, "timer_enabled": enabled,\n                "ledger_hash": plan.identity["target_ledger_hash"]}\n\n    def verify_monthly(self, plan, result):\n        if not isinstance(result, dict) or result.get("verified") is not True:\n            return False\n        config = self.monthly.existing()\n        if config is None:\n            return not plan.candidate["state"]["configured"] and not self.monthly.timer_enabled()\n        service = self.binder.discover_service(config["service"])\n        self._same_instance(plan.candidate, service)\n        self.monthly.check_instance(config, service)\n        ledger = self.monthly.existing_state(config)\n        return (capture_payload("sui-monthly", service=service, monthly_config=config,\n                                timer_enabled=self.monthly.timer_enabled()) == plan.candidate and\n                guard.fingerprint(config) == plan.identity["target_config_hash"] and\n                guard.fingerprint(ledger) == plan.identity["target_ledger_hash"])\n\n\ndef register_handlers(registry, deployment, host, args):\n    """显式注册固定功能；处理器由运行时选择，备份不能指定可执行代码。"""\n    restorer = SuiRestorer(deployment, host, args)\n    for feature in FEATURES[:2]:\n        registry.register(feature, backup.RestoreHandler(\n            prepare=lambda payload, feature=feature: restorer.prepare_route(payload, feature),\n            apply=restorer.apply_route, verify=restorer.verify_route, lock=restorer.lock))\n    registry.register("sui-panel", backup.RestoreHandler(restorer.prepare_panel, restorer.apply_panel,\n                                                        restorer.verify_panel, restorer.lock))\n    registry.register("sui-monthly", backup.RestoreHandler(restorer.prepare_monthly, restorer.apply_monthly,\n                                                          restorer.verify_monthly, restorer.lock))\n    return restorer\n'
HOST_RESTORE_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""按实际来源恢复本工具的主机设置；不执行备份中的 shell 或整机回放。\n\n管理引擎通过 BACKUP_MODULE 注入备份协议，并把原 manager 模块作为 host\n参数传入。这里不重新 import manager，不取得另一套部署实例，不重建数据库、\n用户数据、ACME 账户、包管理数据库或外部 Nginx 业务文件。\n"""\nfrom __future__ import annotations\n\nimport base64\nfrom contextlib import contextmanager\nimport copy\nfrom dataclasses import asdict\nimport hashlib\nimport ipaddress\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport shlex\nimport socket\nimport ssl\nimport stat\nimport tempfile\nimport threading\n\ntry:\n    import fcntl\nexcept ImportError:  # Windows 仅运行临时 Paths 和假 runner 的隔离测试。\n    fcntl = None\n\nBACKUP_MODULE = globals().get("BACKUP_MODULE")\nSCHEMA = 1\nKIND = "host-restore"\nFEATURES = ("site", "acme", "nginx", "kernel-upgrade", "kernel-cleanup",\n            "hostname", "timezone-shanghai")\nNATIVE_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,62}[A-Za-z0-9])?\\Z")\nZONE = re.compile(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*\\Z")\nRELEASE = re.compile(r"[0-9][A-Za-z0-9.+~\\-]*\\Z")\nGRUB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+\\-]*\\Z")\n_LOCK = threading.RLock()\n\n\nclass HostRestoreError(RuntimeError):\n    """来源、归属或核验不足时停止；错误文本不携带私钥和账户正文。"""\n\n\ndef _backup():\n    if BACKUP_MODULE is None:\n        raise HostRestoreError("主机恢复处理器尚未注入备份协议模块。")\n    return BACKUP_MODULE\n\n\ndef _raw(entry):\n    if not isinstance(entry, dict) or entry.get("kind") != "file":\n        raise HostRestoreError("该恢复材料不是普通文件。")\n    return base64.b64decode(entry["content_base64"], validate=True)\n\n\ndef _entry(raw, previous=None, *, mode=0o644):\n    """从当前元数据构造有限文件候选；不把备份里的新路径加入白名单。"""\n    previous = previous or {}\n    return {"kind": "file", "content_base64": base64.b64encode(raw).decode("ascii"),\n            "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),\n            "mode": previous.get("mode", mode), "uid": previous.get("uid", 0),\n            "gid": previous.get("gid", 0)}\n\n\ndef _json(raw):\n    try:\n        value = json.loads(raw.decode("utf-8"))\n    except (ValueError, UnicodeError):\n        raise HostRestoreError("当前受管 JSON 配置无法安全读取。") from None\n    if not isinstance(value, dict):\n        raise HostRestoreError("受管 JSON 配置必须是对象。")\n    return value\n\n\ndef _json_entry(value, previous=None):\n    return _entry((json.dumps(value, ensure_ascii=False, indent=2) + "\\n").encode("utf-8"),\n                  previous, mode=0o600)\n\n\ndef _subset(snapshot, names):\n    """在固定文件集合中选择本阶段允许写入的条目，不扩大路径白名单。"""\n    return {"schema": snapshot["schema"], "kind": snapshot["kind"],\n            "files": {name: copy.deepcopy(snapshot["files"][name]) for name in names}}\n\n\ndef _file_hash(path):\n    """只捕获身份，不复制二进制或将旧程序作为恢复指令执行。"""\n    path = Path(path)\n    if not path.exists() and not path.is_symlink():\n        return None\n    if path.is_symlink() or not path.is_file():\n        raise HostRestoreError("受管身份文件类型异常。")\n    before = path.stat()\n    if before.st_uid != 0 or before.st_nlink != 1:\n        raise HostRestoreError("受管身份文件归属或硬链接数异常。")\n    digest = hashlib.sha256()\n    with path.open("rb") as stream:\n        for block in iter(lambda: stream.read(1024 * 1024), b""):\n            digest.update(block)\n    after = path.stat()\n    identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns)\n    if identity(before) != identity(after):\n        raise HostRestoreError("身份文件在读取期间改变。")\n    return {"sha256": digest.hexdigest(), "bytes": before.st_size,\n            "mode": stat.S_IMODE(before.st_mode), "uid": before.st_uid, "gid": before.st_gid}\n\n\ndef _native_name(value):\n    # 原生旧名称允许空值和大小写；恢复不能把原 transient 擅自固化成 static。\n    if not isinstance(value, str) or (value and (len(value) > 64 or not NATIVE_NAME.fullmatch(value))):\n        raise HostRestoreError("备份中的原生主机名无法安全表示。")\n    if value and any(not part or part.startswith("-") or part.endswith("-")\n                     for part in value.split(".")):\n        raise HostRestoreError("备份中的原生主机名段不合法。")\n    return value\n\n\nclass HostRestorer:\n    def __init__(self, deployment, host, args=None):\n        self.deployment, self.host, self.args = deployment, host, args\n        self.paths, self.run = deployment.paths, deployment.run\n        self.system = host.SystemSettingsManager(self.paths, runner=self.run)\n\n    def _machine(self):\n        root = self.paths.root.resolve()\n        info = root.stat()\n        machine = self.paths.at("/etc/machine-id")\n        signature = _file_hash(machine)\n        return {"machine_id_sha256": signature["sha256"] if signature else None,\n                "root_dev": info.st_dev, "root_ino": info.st_ino}\n\n    def _identity(self, extra=None):\n        boot = self.paths.at("/proc/sys/kernel/random/boot_id")\n        boot_id = boot.read_text("ascii").strip() if boot.is_file() else None\n        return {"machine": self._machine(), "boot_id": boot_id, "extra": extra}\n\n    @contextmanager\n    def lock(self):\n        """业务锁不跨交互等待；Coordinator 在取得此锁后重新计算完整候选。"""\n        lock = self.paths.at("/run/lock/reality-site-host-restore.lock")\n        lock.parent.mkdir(parents=True, exist_ok=True)\n        for parent in lock.parents:\n            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):\n                raise HostRestoreError("主机恢复锁的父路径不可信。")\n        with _LOCK:\n            descriptor = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)\n            try:\n                info = os.fstat(descriptor)\n                if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1:\n                    raise HostRestoreError("主机恢复锁的文件归属不可信。")\n                if fcntl is not None:\n                    fcntl.flock(descriptor, fcntl.LOCK_EX)\n                yield\n            finally:\n                if fcntl is not None:\n                    fcntl.flock(descriptor, fcntl.LOCK_UN)\n                os.close(descriptor)\n\n    def _paths(self, feature, *, data=None):\n        if feature == "hostname":\n            return {"hosts": self.paths.at("/etc/hosts"), "hostname": self.paths.at("/etc/hostname")}\n        if feature == "timezone-shanghai":\n            return {"localtime": self.paths.at("/etc/localtime"), "timezone": self.paths.at("/etc/timezone")}\n        if feature == "acme":\n            return {"cert": self.paths.cert, "key": self.paths.key}\n        if feature == "nginx":\n            return {"http": self.paths.http, "stream": self.paths.stream,\n                    "patch": self.paths.patch, "state": self.paths.state}\n        if feature == "site" and data:\n            return {"config": self.paths.at(data.rstrip("/") + "/config.json")}\n        raise HostRestoreError("本功能没有可直接回放的固定文件集合。")\n\n    def _source(self, payload, feature):\n        if (not isinstance(payload, dict) or set(payload) != {"schema", "kind", "feature", "machine", "state"}\n                or payload["schema"] != SCHEMA or payload["kind"] != KIND or payload["feature"] != feature\n                or not isinstance(payload["state"], dict)):\n            raise HostRestoreError("主机备份的类型或版本不兼容。")\n        if payload["machine"] != self._machine():\n            raise HostRestoreError("备份属于另一台主机或另一根文件系统，未恢复。")\n        return payload["state"]\n\n    def capture(self, feature):\n        if feature not in FEATURES:\n            raise HostRestoreError("主机功能不在受控恢复范围中。")\n        state = getattr(self, "_capture_" + feature.replace("-", "_"))()\n        return {"schema": SCHEMA, "kind": KIND, "feature": feature,\n                "machine": self._machine(), "state": state}\n\n    def prepare(self, feature, payload):\n        source = self._source(payload, feature)\n        before = self.capture(feature)\n        candidate, summary, extra = getattr(self, "_prepare_" + feature.replace("-", "_"))(source, before)\n        return _backup().RestorePlan(before, candidate, tuple(summary), self._identity(extra))\n\n    def apply(self, feature, plan):\n        # 再核对一次有限实际状态；不能把 prepare 的输出当任意文件写入方案执行。\n        if self.capture(feature) != plan.before:\n            raise HostRestoreError("实际主机配置在应用前改变，请重新选择恢复。")\n        if self._identity(plan.identity["extra"]) != plan.identity:\n            raise HostRestoreError("主机运行实例在应用前改变，未执行旧候选。")\n        return getattr(self, "_apply_" + feature.replace("-", "_"))(plan)\n\n    def verify(self, feature, plan, result):\n        if not isinstance(result, dict) or result.get("verified") is not True:\n            return False\n        if self._identity(plan.identity["extra"]) != plan.identity:\n            return False\n        if feature == "nginx" and self._nginx_native_source() != plan.identity["extra"]["native"]:\n            return False\n        return self.capture(feature) == plan.candidate\n\n    def _service(self, name):\n        active = self.run(["systemctl", "is-active", name], check=False, quiet=True).stdout.strip()\n        enabled = self.run(["systemctl", "is-enabled", name], check=False, quiet=True).stdout.strip()\n        # 不把过渡状态、未知的 alias/static/masked 状态当 disabled 进行重写。\n        if active not in ("active", "inactive", "failed", "unknown"):\n            raise HostRestoreError("服务正在过渡或当前状态无法核实，请稍后重试。")\n        return {"active": active, "enabled": enabled}\n\n    def _capture_hostname(self):\n        names = self.system.hostnames()\n        for value in names.values():\n            _native_name(value)\n        pretty = self.run(["hostnamectl", "--pretty"], quiet=True).stdout.strip()\n        return {"names": names, "pretty": pretty,\n                "files": _backup().capture_files(self._paths("hostname"))}\n\n    def _prepare_hostname(self, source, before):\n        if set(source) != {"names", "pretty", "files"} or set(source["names"]) != {"static", "transient"}:\n            raise HostRestoreError("主机名备份结构不兼容。")\n        names = {kind: _native_name(value) for kind, value in source["names"].items()}\n        files = self._paths("hostname")\n        _backup().validate_files(source["files"], files)\n        saved = source["files"]["files"]["hostname"]\n        if (saved["kind"] == "file" and _raw(saved).decode("utf-8").strip() != names["static"]\n                or saved["kind"] == "absent" and names["static"]):\n            raise HostRestoreError("原生静态主机名与备份文件不一致。")\n        candidate = copy.deepcopy(before)\n        target = candidate["state"]\n        target["names"] = names\n        target["files"]["files"]["hostname"] = copy.deepcopy(saved)\n        current = target["files"]["files"]["hosts"]\n        text = _raw(current).decode("utf-8") if current["kind"] == "file" else ""\n        for name in dict.fromkeys(names.values()):\n            if name:\n                text = self.host.hostname_hosts(text, name)\n        target["files"]["files"]["hosts"] = _entry(text.encode("utf-8"), current)\n        return candidate, ("恢复静态主机名：" + (names["static"] or "未设置"),\n                           "恢复临时主机名：" + (names["transient"] or "未设置"),\n                           "在当前 hosts 中补充回环映射；保留业务映射和 pretty 名称。"), None\n\n    def _apply_hostname(self, plan):\n        files = self._paths("hostname")\n        target = plan.candidate["state"]\n        # hostnamectl 管理真实 native 名称；文件替换只保留原始格式和权限，\n        # 且 hosts 候选由当前正文局部追加生成，不复制历史整份 hosts。\n        _backup().replace_files(_subset(target["files"], ("hosts",)), {"hosts": files["hosts"]},\n                                expected=_subset(plan.before["state"]["files"], ("hosts",)))\n        for kind in ("static", "transient"):\n            self.run(["hostnamectl", "--" + kind, "set-hostname", target["names"][kind]], quiet=True)\n        current = _backup().capture_files(files)\n        if self.system.hostnames() != target["names"]:\n            raise HostRestoreError("原生主机名核验未通过；恢复前快照已保留。")\n        if current["files"]["hosts"] != target["files"]["files"]["hosts"]:\n            raise HostRestoreError("hosts 在原生命令期间改变，保留同期修改并停止。")\n        native = current["files"]["hostname"]\n        if ((native["kind"] == "file" and _raw(native).decode("utf-8").strip() != target["names"]["static"])\n                or (native["kind"] == "absent" and target["names"]["static"])):\n            raise HostRestoreError("静态主机名文件在原生命令期间改变，未覆盖未知状态。")\n        _backup().replace_files(target["files"], files, expected=current)\n        for name in dict.fromkeys(target["names"].values()):\n            if not name:\n                continue\n            records = self.system.resolve(name, None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM, flags=0)\n            if not records or not all(ipaddress.ip_address(row[4][0]).is_loopback for row in records):\n                raise HostRestoreError("恢复名称的 NSS 解析不是回环地址，未声明恢复成功。")\n        return {"verified": True, "static": target["names"]["static"], "transient": target["names"]["transient"]}\n\n    def _zone(self, value):\n        if not isinstance(value, str) or not ZONE.fullmatch(value):\n            raise HostRestoreError("时区必须是安全的 IANA 名称。")\n        root = self.paths.at("/usr/share/zoneinfo").resolve()\n        path = self.paths.at("/usr/share/zoneinfo/" + value)\n        if not path.is_file() or not path.resolve().is_relative_to(root):\n            raise HostRestoreError("系统 tzdata 没有该时区；不会执行备份中的时区文件或安装指令。")\n        raw = path.read_bytes()\n        if not raw.startswith(b"TZif"):\n            raise HostRestoreError("系统时区数据不是 TZif 文件。")\n        return path, raw\n\n    def _zone_links(self, zone):\n        path, _ = self._zone(zone)\n        return {"localtime": ("/usr/share/zoneinfo/" + zone, "../usr/share/zoneinfo/" + zone, str(path))}\n\n    def _tzdata_missing(self):\n        """仅把不存在或真正为空的原生目录认定为无 tzdata，不掩盖部分损坏。\n\n        这里不安装软件包，也不读取链接指向的外部目录；目录或父路径异常\n        仍须拒绝，不能借“缺省”标记绕过正常时区恢复的来源校验。\n        """\n        root = self.paths.at("/usr/share/zoneinfo")\n        for path in (root, *root.parents):\n            try:\n                info = path.lstat()\n            except FileNotFoundError:\n                continue\n            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:\n                raise HostRestoreError("tzdata 目录或父路径的类型、归属异常，不能判定为缺省。")\n        try:\n            before = root.stat()\n        except FileNotFoundError:\n            return True\n        if next(root.iterdir(), None) is not None:\n            return False\n        after = root.stat()\n        identity = lambda info: (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)\n        if identity(before) != identity(after):\n            raise HostRestoreError("tzdata 目录在审计检查期间改变，请重新操作。")\n        return True\n\n    def _clock_policy(self):\n        return {key: self.run(["timedatectl", "show", "--property=" + key, "--value"], quiet=True).stdout.strip()\n                for key in ("NTP", "LocalRTC")}\n\n    def _capture_timezone_shanghai(self):\n        zone = self.run(["timedatectl", "show", "--property=Timezone", "--value"], quiet=True).stdout.strip()\n        if not isinstance(zone, str) or not ZONE.fullmatch(zone):\n            raise HostRestoreError("时区必须是安全的 IANA 名称。")\n        if self._tzdata_missing():\n            # 最小 Debian 可能只有复制的 localtime、缺省文件或指向尚未安装\n            # tzdata 的白名单链接。这些字节只做审计，不能声称可原生恢复。\n            # 链接目标仍只来自已核验的当前时区名，禁止接受任意外部路径。\n            path = self.paths.at("/usr/share/zoneinfo/" + zone)\n            links = {"localtime": ("/usr/share/zoneinfo/" + zone, "../usr/share/zoneinfo/" + zone, str(path))}\n            files = _backup().capture_files(self._paths("timezone-shanghai"), symlink_targets=links)\n            policy = self._clock_policy()\n            if not self._tzdata_missing():\n                raise HostRestoreError("tzdata 在审计捕获期间出现，请按实际状态重新操作。")\n            return {"zone": zone, "clock_policy": policy, "files": files,\n                    "audit_only_reason": "tzdata-missing"}\n        path, raw = self._zone(zone)\n        files = _backup().capture_files(self._paths("timezone-shanghai"), symlink_targets=self._zone_links(zone))\n        localtime = self.paths.at("/etc/localtime")\n        if not localtime.is_file() or localtime.read_bytes() != raw:\n            raise HostRestoreError("系统原生时区与 localtime 不一致，未建立可恢复快照。")\n        return {"zone": zone, "clock_policy": self._clock_policy(), "files": files}\n\n    def _prepare_timezone_shanghai(self, source, before):\n        if source.get("audit_only_reason") == "tzdata-missing":\n            raise HostRestoreError("该时区快照捕获时缺少 tzdata，仅供审计；安装后也不能将其当作可恢复来源。")\n        if before["state"].get("audit_only_reason") == "tzdata-missing":\n            raise HostRestoreError("当前系统缺少 tzdata，请先完成原生安装；恢复助手不会安装软件包。")\n        if set(source) != {"zone", "clock_policy", "files"}:\n            raise HostRestoreError("时区备份结构不兼容。")\n        path, raw = self._zone(source["zone"])\n        files = self._paths("timezone-shanghai")\n        _backup().validate_files(source["files"], files, symlink_targets=self._zone_links(source["zone"]))\n        candidate = copy.deepcopy(before)\n        target = candidate["state"]\n        target["zone"] = source["zone"]\n        saved = source["files"]["files"]["localtime"]\n        if saved["kind"] == "absent":\n            raise HostRestoreError("时区来源缺少 localtime，无法用原生命令一致恢复。")\n        # 使用当前 tzdata 的真实内容，避免把旧数据库字节覆到新的系统时区文件。\n        target["files"]["files"]["localtime"] = ({"kind": "symlink", "target": saved["target"]}\n            if saved["kind"] == "symlink" else _entry(raw, saved))\n        timezone = source["files"]["files"]["timezone"]\n        target["files"]["files"]["timezone"] = (copy.deepcopy(timezone) if timezone["kind"] == "absent"\n            else _entry((source["zone"] + "\\n").encode(), timezone))\n        return candidate, ("恢复系统时区：" + source["zone"],\n                           "使用当前 tzdata；保留 NTP、RTC 和账单计划独立时区。"), {"zone_sha256": hashlib.sha256(raw).hexdigest()}\n\n    def _apply_timezone_shanghai(self, plan):\n        target = plan.candidate["state"]\n        _, zone_raw = self._zone(target["zone"])\n        if hashlib.sha256(zone_raw).hexdigest() != plan.identity["extra"]["zone_sha256"]:\n            raise HostRestoreError("目标 tzdata 在应用前更新，请重新选择恢复。")\n        self.run(["timedatectl", "set-timezone", target["zone"]], quiet=True)\n        files = self._paths("timezone-shanghai")\n        links = self._zone_links(target["zone"])\n        current = _backup().capture_files(files, symlink_targets=links)\n        _, raw = self._zone(target["zone"])\n        if (self.run(["timedatectl", "show", "--property=Timezone", "--value"], quiet=True).stdout.strip() != target["zone"]\n                or not files["localtime"].is_file() or files["localtime"].read_bytes() != raw):\n            raise HostRestoreError("系统时区在原生命令期间改变，未覆盖未知状态。")\n        if current["files"]["timezone"] not in (plan.before["state"]["files"]["files"]["timezone"],\n                                                 target["files"]["files"]["timezone"]):\n            raise HostRestoreError("timezone 文件在原生命令期间改变，保留同期修改。")\n        _backup().replace_files(target["files"], files, expected=current, symlink_targets=links)\n        if self._clock_policy() != plan.before["state"]["clock_policy"]:\n            raise HostRestoreError("NTP 或 RTC 策略在操作期间改变，尚未核验一致。")\n        return {"verified": True, "zone": target["zone"]}\n\n    def _nginx_settings(self, *, scope="nginx"):\n        state = _backup().capture_files({"state": self.paths.state})["files"]["state"]\n        stored = _json(_raw(state)) if state["kind"] == "file" else {}\n        if stored and stored.get("owner") != "reality-site-setup":\n            raise HostRestoreError("当前部署状态不属于本工具。")\n        values = stored.get("settings", {})\n        if not isinstance(values, dict):\n            raise HostRestoreError("部署设置不是对象。")\n        settings = self.host.Settings(**{key: value for key, value in values.items()\n                                       if key in self.host.Settings.__dataclass_fields__})\n        observed = self.deployment._nginx_actual(settings, scope=scope)\n        for key, value in observed.items():\n            setattr(settings, key, value)\n        return settings, stored\n\n    def _graph_identity(self):\n        if not self.paths.main.is_file():\n            return None\n        graph = self.deployment.graph()\n        return {str(path): _file_hash(path) for path in sorted(graph.files, key=str)}\n\n    def _nginx_native_source(self):\n        """证明 systemd 与原生语法检查使用本工具的默认配置来源。\n\n        自定义 -c/-p、启动包装器或其他编译配置路径不自动迁移；否则\n        对默认文件执行 nginx -t，不能证明正在运行的服务采用了这些文件。\n        这里只读取 native 展示值，不执行其中的 argv 或 shell 文本。\n        """\n        start = self.run(["systemctl", "show", "nginx.service", "--property=ExecStart", "--value"], quiet=True).stdout.strip()\n        match = re.fullmatch(r"\\{\\s*path=(.*?)\\s*;\\s*argv\\[\\]=(.*?)\\s*;\\s*ignore_errors=(?:yes|no)\\s*;.*\\}", start)\n        if not match or match.group(1) != "/usr/sbin/nginx" or match.group(2).split(maxsplit=1)[:1] != ["/usr/sbin/nginx"]:\n            raise HostRestoreError("Nginx 不是可验证的 Debian 默认启动方式，未修改默认配置文件。")\n        if re.search(r"(?:^|\\s)-[cp](?:\\s|[^\\s]*)", match.group(2)):\n            raise HostRestoreError("Nginx 正在使用自定义 -c/-p 配置来源，请先明确其实际配置。")\n        build = self.run(["nginx", "-V"], quiet=True)\n        config = re.search(r"(?:^|\\s)--conf-path=([^\\s]+)", build.stdout + build.stderr)\n        if not config or config.group(1).strip("\'\\"") != "/etc/nginx/nginx.conf":\n            raise HostRestoreError("Nginx 编译默认配置路径不同，未恢复到未使用的配置文件。")\n        return {"binary": match.group(1), "argv_sha256": hashlib.sha256(match.group(2).encode("utf-8")).hexdigest(),\n                "config": str(self.paths.main)}\n\n    def _capture_nginx(self):\n        settings, _ = self._nginx_settings()\n        files = _backup().capture_files(self._paths("nginx"))\n        text = _raw(files["files"]["http"]).decode("utf-8") if files["files"]["http"]["kind"] == "file" else ""\n        layout = {"http": bool(text), "tls": "# BEGIN REALITY SITE HTTPS" in text,\n                  "stream": files["files"]["stream"]["kind"] == "file"}\n        uses_managed = False\n        if layout == {"http": True, "tls": True, "stream": True} and self.paths.main.is_file():\n            graph = self.deployment.graph()\n            uses_managed = (any(server.path.resolve() == self.paths.http.resolve() for server, _ in graph.http_servers)\n                            and any(server.path.resolve() == self.paths.stream.resolve() for server, _ in graph.stream_servers))\n        return {"parameters": asdict(settings), "layout": layout, "files": files,\n                "service": self._service("nginx"), "graph": self._graph_identity(), "uses_managed": uses_managed}\n\n    def _validate_nginx_source(self, source):\n        if set(source) != {"parameters", "layout", "files", "service", "graph", "uses_managed"}:\n            raise HostRestoreError("Nginx 备份结构不兼容。")\n        _backup().validate_files(source["files"], self._paths("nginx"))\n        parameters = source["parameters"]\n        if not isinstance(parameters, dict) or set(parameters) != set(self.host.Settings.__dataclass_fields__):\n            raise HostRestoreError("Nginx 备份的参数白名单不匹配。")\n        if (any(type(parameters[key]) is not int for key in ("site_port", "reality_port", "tls_port", "legacy_port", "http_port", "https_port"))\n                or type(parameters["ipv6"]) is not bool or not isinstance(parameters["legacy_hosts"], list)\n                or any(not isinstance(value, str) or self.host.legacy_name(value) != value for value in parameters["legacy_hosts"])):\n            raise HostRestoreError("历史 Nginx 端口、IPv6 开关或 legacy 名称类型不匹配。")\n        settings = self.host.Settings(**copy.deepcopy(parameters)).validate()\n        if source["layout"] != {"http": True, "tls": True, "stream": True}:\n            raise HostRestoreError("初次安装前或仅 HTTP-01 的备份仅供审计；不会撤销当前入口及已迁移业务。")\n        if source["uses_managed"] is not True:\n            raise HostRestoreError("历史配置未在活动配置图中引用，仅供审计。")\n        # 只接受本工具已知完整模板；历史原始正文不作为可执行 nginx 指令回放。\n        files = source["files"]["files"]\n        stream = self.host.parse_file(self.paths.stream, text=_raw(files["stream"]).decode("utf-8"))\n        if self.deployment._nginx_layout(stream) != self.deployment._nginx_layout(\n                self.host.parse_file(self.paths.stream, text=self.host.stream_config(settings))):\n            raise HostRestoreError("历史 stream 与受管参数不一致，未恢复未知指令。")\n        http = self.host.parse_file(self.paths.http, text=_raw(files["http"]).decode("utf-8"))\n        allowed = (self.host.http_config(settings, self.paths, default=default) +\n                   self.host.tls_config(settings, self.paths, version)\n                   for default in (False, True) for version in ((1, 24, 0), (1, 26, 0)))\n        if not any(self.deployment._nginx_layout(http) == self.deployment._nginx_layout(\n                self.host.parse_file(self.paths.http, text=text)) for text in allowed):\n            raise HostRestoreError("历史 HTTP/TLS 不是可完整表示的受管模板。")\n        return settings\n\n    def _prepare_nginx(self, source, before):\n        saved = self._validate_nginx_source(source)\n        current, stored = self._nginx_settings()\n        if before["state"]["layout"] != {"http": True, "tls": True, "stream": True}:\n            raise HostRestoreError("当前完整受管入口缺失；请先修复真实安装，不进行整图回放。")\n        if before["state"]["uses_managed"] is not True:\n            raise HostRestoreError("当前服务配置图未引用本工具的 HTTP/stream 文件，未修改闲置配置。")\n        native_source = self._nginx_native_source()\n        if saved.domain != current.domain:\n            raise HostRestoreError("证书和现有入口域名不同，不能跨站点恢复。")\n        # 当前外部 SNI 映射及迁移后的监听属于现有业务，优先保留当前值。\n        # 恢复只选择自有入口参数；不能把历史 legacy 端口覆到仍在用的业务。\n        values = asdict(current)\n        for key in ("reality_port", "tls_port", "http_port", "https_port", "ipv6"):\n            values[key] = getattr(saved, key)\n        actual_site = self.deployment._openlist_actual()\n        if not actual_site:\n            raise HostRestoreError("实际 OpenList 安装缺失，未恢复指向空后端的 Nginx。")\n        values["site_port"] = actual_site["site_port"]\n        settings = self.host.Settings(**values).validate()\n        self.deployment.validate_certificate(settings)\n        self.deployment.check_site(settings)\n        graph = self.deployment.graph()\n        self.deployment.check_domain_conflicts(graph, settings)\n        self.deployment.check_internal_conflicts(graph, settings)\n        self.deployment.listener_preflight(settings)\n        managed = {self.paths.http.resolve(), self.paths.stream.resolve()}\n        for server, nodes in graph.http_servers + graph.stream_servers:\n            if server.path.resolve() in managed:\n                continue\n            if any(self.host.listen_port(node) == settings.https_port and "udp" not in node.words[2:]\n                   and "quic" not in node.words[2:] for node in nodes):\n                raise HostRestoreError("候选入口端口已由现有 Nginx 业务使用；恢复不会再次迁移该业务。")\n        version = self.run(["nginx", "-v"], quiet=True)\n        match = re.search(r"nginx/(\\d+)\\.(\\d+)\\.(\\d+)", version.stdout + version.stderr)\n        if not match:\n            raise HostRestoreError("无法核实当前 Nginx 版本。")\n        native_version = tuple(int(value) for value in match.groups())\n        default = not any(self.host.listen_port(node) == settings.http_port\n                          for server, nodes in graph.http_servers if server.path.resolve() not in managed for node in nodes)\n        candidate = copy.deepcopy(before)\n        target = candidate["state"]\n        target["parameters"] = asdict(settings)\n        target_files = target["files"]["files"]\n        target_files["http"] = _entry((self.host.http_config(settings, self.paths, default=default) +\n                                     self.host.tls_config(settings, self.paths, native_version)).encode("utf-8"), target_files["http"])\n        target_files["stream"] = _entry(self.host.stream_config(settings).encode("utf-8"), target_files["stream"])\n        patch = _json(_raw(target_files["patch"])) if target_files["patch"]["kind"] == "file" else {}\n        patch.update(listen="127.0.0.1", listen_port=settings.reality_port)\n        tls = patch.setdefault("tls", {})\n        if not isinstance(tls, dict) or not isinstance(tls.get("reality", {}), dict):\n            raise HostRestoreError("当前入站模板的 TLS/reality 类型异常，未覆盖未知设置。")\n        tls.update(enabled=True, server_name=settings.domain)\n        reality = tls.setdefault("reality", {})\n        if not isinstance(reality.get("handshake", {}), dict):\n            raise HostRestoreError("当前入站模板的握手字段类型异常，未覆盖未知设置。")\n        reality["enabled"] = True\n        reality.setdefault("handshake", {}).update(server="127.0.0.1", server_port=settings.tls_port)\n        target_files["patch"] = _json_entry(patch, target_files["patch"])\n        stored = copy.deepcopy(stored)\n        stored["settings"] = dict(stored.get("settings", {}), **asdict(settings))\n        target_files["state"] = _json_entry(stored, target_files["state"])\n        for path, name in ((self.paths.http, "http"), (self.paths.stream, "stream")):\n            if target["graph"] is not None and str(path.resolve()) in target["graph"]:\n                target["graph"][str(path.resolve())] = {key: value for key, value in target_files[name].items()\n                                                        if key in ("sha256", "bytes", "mode", "uid", "gid")}\n        return candidate, ("恢复本工具的 HTTP/TLS、REALITY 与 SNI 入口参数。",\n                           "保留当前外部 SNI、迁移后端、OpenList 实际端口及 Nginx 服务状态。",\n                           f"公网 TCP：{settings.http_port}/{settings.https_port}；REALITY 后端：127.0.0.1:{settings.reality_port}。"), {"graph": before["state"]["graph"], "native": native_source}\n\n    def _apply_nginx(self, plan):\n        files = self._paths("nginx")\n        before, candidate = plan.before["state"], plan.candidate["state"]\n        if self._nginx_native_source() != plan.identity["extra"]["native"]:\n            raise HostRestoreError("Nginx 原生启动来源在应用前改变，未写入旧候选。")\n        _backup().replace_files(candidate["files"], files, expected=before["files"])\n        try:\n            self.run(["nginx", "-t"], quiet=True)\n            settings = self.host.Settings(**candidate["parameters"])\n            self.deployment.check_site(settings)\n            self.deployment.validate_certificate(settings)\n            if before["service"]["active"] == "active":\n                self.run(["systemctl", "reload", "nginx"], quiet=True)\n        except Exception:\n            # 只回滚自己刚写入且仍与 candidate 一致的文件；同期管理员修改\n            # 会导致 CAS 拒绝覆盖，Coordinator 将保留 recovery_pending。\n            _backup().replace_files(before["files"], files, expected=candidate["files"])\n            self.run(["nginx", "-t"], quiet=True)\n            if before["service"]["active"] == "active":\n                self.run(["systemctl", "reload", "nginx"], quiet=True)\n            raise\n        return {"verified": True, "syntax_verified": True,\n                "reload_performed": before["service"]["active"] == "active"}\n\n    def _site_identity(self):\n        marker = self.paths.at("/opt/openlist-lite/.install.json")\n        signature = _file_hash(marker)\n        if signature is None:\n            return None\n        state = _json(marker.read_bytes())\n        if state.get("owner") != "openlist-lite" or state.get("service") != "openlist-lite":\n            raise HostRestoreError("OpenList 安装标记不匹配本方案。")\n        data = state.get("data", "/var/lib/openlist-lite")\n        if (not isinstance(data, str) or not data.startswith("/") or "\\\\" in data or "\\0" in data\n                or ".." in data.split("/") or data.rstrip("/") == ""):\n            raise HostRestoreError("OpenList 实际数据路径不安全。")\n        unit = self.paths.at("/etc/systemd/system/openlist-lite.service")\n        binary = self.paths.at("/opt/openlist-lite/openlist-lite")\n        if _file_hash(unit) is None or _file_hash(binary) is None:\n            raise HostRestoreError("OpenList 可验证的程序或自有服务单元缺失。")\n        return {"data": data, "marker": signature, "unit": _file_hash(unit), "binary": _file_hash(binary)}\n\n    def _capture_site(self):\n        installed = self._site_identity()\n        if installed is None:\n            return {"installed": False}\n        actual = self.deployment._openlist_actual()\n        files = _backup().capture_files(self._paths("site", data=installed["data"]))\n        value = _json(_raw(files["files"]["config"]))\n        if value.get("listen") != "127.0.0.1:" + str(actual["site_port"]):\n            raise HostRestoreError("OpenList 实际配置在捕获期间改变。")\n        return {"installed": True, "identity": installed, "port": actual["site_port"],\n                "files": files, "service": self._service("openlist-lite")}\n\n    def _prepare_site(self, source, before):\n        if source.get("installed") is not True or before["state"].get("installed") is not True:\n            raise HostRestoreError("安装前快照仅供审计；恢复不卸载程序、不删除新账号或用户数据。")\n        if set(source) != {"installed", "identity", "port", "files", "service"}:\n            raise HostRestoreError("OpenList 恢复材料的结构不兼容。")\n        if source["identity"] != before["state"]["identity"]:\n            raise HostRestoreError("OpenList 程序、安装实例或服务单元已改变；不会回放旧程序和服务脚本。")\n        number = self.host.port(source["port"])\n        files = self._paths("site", data=before["state"]["identity"]["data"])\n        _backup().validate_files(source["files"], files)\n        saved = _json(_raw(source["files"]["files"]["config"]))\n        if saved.get("listen") != "127.0.0.1:" + str(number):\n            raise HostRestoreError("OpenList 历史 listen 与端口字段不一致。")\n        service = source["service"]\n        if not isinstance(service, dict) or set(service) != {"active", "enabled"} or service["active"] not in ("active", "inactive"):\n            raise HostRestoreError("历史服务状态不是可原生恢复的稳定状态。")\n        if service["enabled"] not in ("enabled", "disabled"):\n            raise HostRestoreError("历史服务启用状态不支持安全恢复。")\n        if before["state"]["service"]["enabled"] not in ("enabled", "disabled"):\n            raise HostRestoreError("当前服务为 static、masked 或其他状态，未改变其原生管理方式。")\n        if before["state"]["service"]["active"] not in ("active", "inactive"):\n            raise HostRestoreError("当前 OpenList 服务不是稳定运行或停止状态，请先核对实际服务。")\n        if number != before["state"]["port"]:\n            nginx, _ = self._nginx_settings()\n            if self.paths.stream.is_file() or self.paths.http.is_file() and "# BEGIN REALITY SITE HTTPS" in self.paths.http.read_text("utf-8"):\n                raise HostRestoreError("OpenList 端口变化涉及当前 Nginx 依赖；请先明确调整后端，未恢复不一致入口。")\n            self.deployment.listener_preflight(nginx, (number,))\n        candidate = copy.deepcopy(before)\n        target = candidate["state"]\n        target["port"], target["service"] = number, copy.deepcopy(service)\n        config = _json(_raw(target["files"]["files"]["config"]))\n        config["listen"] = "127.0.0.1:" + str(number)\n        if number != before["state"]["port"]:\n            target["files"]["files"]["config"] = _json_entry(config, target["files"]["files"]["config"])\n        return candidate, (f"OpenList 本机监听：127.0.0.1:{number}。",\n                           "仅恢复 listen 和自有服务的启用/运行状态；保留当前账号、用户名和数据。"), None\n\n    def _apply_site(self, plan):\n        before, target = plan.before["state"], plan.candidate["state"]\n        files = self._paths("site", data=before["identity"]["data"])\n        _backup().replace_files(target["files"], files, expected=before["files"])\n        if target["service"]["enabled"] != before["service"]["enabled"]:\n            self.run(["systemctl", "enable" if target["service"]["enabled"] == "enabled" else "disable", "openlist-lite"], quiet=True)\n        active = target["service"]["active"] == "active"\n        if active:\n            command = "restart" if target["port"] != before["port"] else "start"\n            self.run(["systemctl", command, "openlist-lite"], quiet=True)\n            settings = self.host.Settings(site_port=target["port"])\n            self.deployment.check_site(settings)\n        elif before["service"]["active"] == "active":\n            self.run(["systemctl", "stop", "openlist-lite"], quiet=True)\n        return {"verified": True, "port": target["port"], "active": active}\n\n    def _capture_acme(self):\n        files = _backup().capture_files(self._paths("acme"))\n        kinds = {entry["kind"] for entry in files["files"].values()}\n        if kinds == {"absent"}:\n            return {"installed": False, "files": files}\n        if kinds != {"file"}:\n            raise HostRestoreError("证书和私钥应同时存在且是普通文件。")\n        settings, _ = self._nginx_settings(scope="acme")\n        return {"installed": True, "domain": settings.domain, "files": files,\n                "service": self._service("nginx")}\n\n    def _check_certificate(self, files, name):\n        self.host.domain(name)\n        _backup().validate_files(files, self._paths("acme"))\n        if any(entry["kind"] != "file" for entry in files["files"].values()):\n            raise HostRestoreError("证书备份缺少完整证书和私钥。")\n        # 临时目录只用于标准 TLS/openssl 的离线验证，退出时自动销毁。\n        # 不把备份文件当 shell、ACME reloadcmd 或新服务单元执行。\n        with tempfile.TemporaryDirectory(prefix="reality-site-cert-verify-") as folder:\n            root = Path(folder)\n            root.chmod(0o700)\n            cert, key = root / "certificate.pem", root / "private-key.pem"\n            for name_, path in (("cert", cert), ("key", key)):\n                path.write_bytes(_raw(files["files"][name_]))\n                path.chmod(0o600)\n            try:\n                ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)\n                self.run(["openssl", "x509", "-in", cert, "-noout", "-checkend", "0"], quiet=True)\n                self.run(["openssl", "verify", "-partial_chain", "-trusted", cert,\n                          "-verify_hostname", name, cert], quiet=True)\n            except Exception:\n                raise HostRestoreError("旧证书与私钥不匹配、已到期、尚未生效或域名不匹配。") from None\n\n    def _prepare_acme(self, source, before):\n        if source.get("installed") is not True or before["state"].get("installed") is not True:\n            raise HostRestoreError("首次申请前的证书快照仅供审计；不会删除当前证书、ACME 账户或续期任务。")\n        if set(source) != {"installed", "domain", "files", "service"}:\n            raise HostRestoreError("证书备份结构不兼容。")\n        if source["domain"] != before["state"]["domain"]:\n            raise HostRestoreError("当前站点域名与历史证书域名不同。")\n        self._check_certificate(source["files"], source["domain"])\n        candidate = copy.deepcopy(before)\n        candidate["state"]["files"] = copy.deepcopy(source["files"])\n        # 所有私钥都以 0600 恢复；不借历史文件模式重新暴露私钥。\n        candidate["state"]["files"]["files"]["key"]["mode"] = 0o600\n        return candidate, ("恢复当前域名的完整证书与私钥到固定安装路径。",\n                           "保留 ACME 账户、自动续期、HTTP-01 入口和 Nginx 当前服务状态。"), None\n\n    def _apply_acme(self, plan):\n        before, candidate = plan.before["state"], plan.candidate["state"]\n        files = self._paths("acme")\n        _backup().replace_files(candidate["files"], files, expected=before["files"])\n        try:\n            settings = self.host.Settings(domain=candidate["domain"])\n            self.deployment.validate_certificate(settings)\n            if before["service"]["active"] == "active":\n                self.run(["nginx", "-t"], quiet=True)\n                self.run(["systemctl", "reload", "nginx"], quiet=True)\n        except Exception:\n            _backup().replace_files(before["files"], files, expected=candidate["files"])\n            if before["service"]["active"] == "active":\n                self.run(["nginx", "-t"], quiet=True)\n                self.run(["systemctl", "reload", "nginx"], quiet=True)\n            raise\n        return {"verified": True, "certificate_pair_verified": True,\n                "reload_performed": before["service"]["active"] == "active"}\n\n    def _grub_entries(self):\n        """只识别 Debian 生成的、含确定内核镜像的静态 menuentry。\n\n        这是读配置的有限识别器，不是 shell 解释器。菜单 ID 只从已生成的\n        root 管理 grub.cfg 取出；备份提供的标题、命令或 ID 均不会被执行。\n        对复杂自定义菜单、重复目标和恢复模式保持拒绝，不猜测序号。\n        """\n        path = self.paths.at("/boot/grub/grub.cfg")\n        signature = _file_hash(path)\n        if signature is None:\n            return [], None\n        rows = path.read_text("utf-8").splitlines()\n        declarations = []\n        for index, row in enumerate(rows):\n            match = re.match(r"^([ \\t]*)(submenu|menuentry)\\s+(.*?)\\s*\\{\\s*$", row)\n            if not match:\n                continue\n            indentation, kind, text = match.groups()\n            try:\n                words = shlex.split(text)\n            except ValueError:\n                raise HostRestoreError("GRUB 菜单引号不完整。") from None\n            ids = []\n            for number, word in enumerate(words):\n                if word == "$menuentry_id_option" and number + 1 < len(words):\n                    ids.append(words[number + 1])\n                elif word == "--id" and number + 1 < len(words):\n                    ids.append(words[number + 1])\n                elif word.startswith("--id="):\n                    ids.append(word[5:])\n            if len(ids) != 1 or not GRUB_ID.fullmatch(ids[0]) or not ids[0].startswith("gnulinux-"):\n                # 自定义条目留在原处，不把其中的变量值或任意脚本当安全菜单 ID。\n                continue\n            end = next((number for number in range(index + 1, len(rows))\n                        if rows[number] == indentation + "}"), None)\n            if end is None:\n                raise HostRestoreError("GRUB 静态菜单缺少可识别的闭合位置。")\n            declarations.append({"start": index, "end": end, "indent": len(indentation.expandtabs()),\n                                 "kind": kind, "id": ids[0], "title": words[0] if words else ""})\n        entries = []\n        for item in declarations:\n            if item["kind"] != "menuentry":\n                continue\n            images, recovery = [], "recovery" in item["title"].lower()\n            for row in rows[item["start"] + 1:item["end"]]:\n                match = re.match(r"^\\s*(?:linux|linuxefi)\\s+(.*)$", row)\n                if not match:\n                    continue\n                try:\n                    words = shlex.split(match.group(1))\n                except ValueError:\n                    raise HostRestoreError("GRUB 内核镜像路径无法安全读取。") from None\n                if not words:\n                    continue\n                image = re.fullmatch(r"(?:/[^\\s$`]+/|/)?(?:vmlinuz-|vmlinux-)([0-9][A-Za-z0-9.+~\\-]*)", words[0])\n                if image:\n                    images.append(image.group(1))\n                recovery |= any(word in ("single", "recovery") for word in words[1:])\n            if len(images) != 1 or recovery:\n                continue\n            parents = [parent for parent in declarations if parent["kind"] == "submenu"\n                       and parent["start"] < item["start"] < parent["end"] and parent["indent"] < item["indent"]]\n            parents.sort(key=lambda value: value["indent"])\n            entries.append({"release": images[0], "id": ">".join([parent["id"] for parent in parents] + [item["id"]]),\n                            "advanced": bool(parents)})\n        return entries, signature\n\n    def _grub_env(self):\n        path = self.paths.at("/boot/grub/grubenv")\n        signature = _file_hash(path)\n        if signature is None:\n            return None\n        output = self.run(["grub-editenv", path, "list"], quiet=True).stdout\n        value = {}\n        for row in output.splitlines():\n            if "=" not in row:\n                raise HostRestoreError("GRUB 环境块返回无法识别的字段。")\n            key, item = row.split("=", 1)\n            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or key in value:\n                raise HostRestoreError("GRUB 环境块字段重复或不合法。")\n            value[key] = item\n        return value\n\n    def _capture_kernel_upgrade(self):\n        manager = self.host.KernelManager(self.paths, runner=self.run)\n        environment = manager.environment()\n        images = []\n        for package in environment["packages"].values():\n            release = self.host.kernel_release(package.name)\n            if release and package.architecture == environment["architecture"]:\n                ready, reason = manager.image_evidence(release, environment["current"])\n                images.append({"name": package.name, "version": package.version, "architecture": package.architecture,\n                               "release": release, "ready": ready, "reason": reason})\n        images.sort(key=lambda value: value["name"])\n        kernel_packages = [{"name": package.name, "version": package.version, "architecture": package.architecture,\n                            "held": package.name in environment["held"] or package.name + ":" + package.architecture in environment["held"],\n                            "automatic": package.name in environment["automatic"] or package.name + ":" + package.architecture in environment["automatic"]}\n                           for package in environment["packages"].values()\n                           if package.name.startswith(("linux-image-", "linux-headers-", "linux-kbuild-"))]\n        kernel_packages.sort(key=lambda value: (value["name"], value["architecture"]))\n        entries, cfg = self._grub_entries()\n        env = self._grub_env() if cfg else None\n        next_entry = (env or {}).get("next_entry", "")\n        selected = [item["release"] for item in entries if item["id"] == next_entry]\n        selected_release = selected[0] if len(selected) == 1 else environment["current"]\n        return {"codename": environment["codename"], "architecture": environment["architecture"],\n                "running": environment["current"], "target_release": selected_release,\n                "images": images, "kernel_packages": kernel_packages,\n                "grub": {"available": cfg is not None and env is not None and (not next_entry or len(selected) == 1),\n                                           "config": cfg, "environment": env, "entries": entries}}\n\n    def _capture_kernel_cleanup(self):\n        # 同样保留安装前的准确包名、版本和启动证据；这不是 dpkg 数据库备份。\n        return self._capture_kernel_upgrade()\n\n    def _prepare_kernel_upgrade(self, source, before):\n        if set(source) != {"codename", "architecture", "running", "target_release", "images", "kernel_packages", "grub"}:\n            raise HostRestoreError("内核审计备份结构不兼容。")\n        current = before["state"]\n        if source["codename"] != current["codename"] or source["architecture"] != current["architecture"]:\n            raise HostRestoreError("发行版或架构已变化，不能用旧备份安排启动。")\n        release = source["target_release"]\n        if not isinstance(release, str) or not RELEASE.fullmatch(release):\n            raise HostRestoreError("来源的内核版本不合法。")\n        source_grub = source["grub"]\n        if (not isinstance(source["images"], list) or any(not isinstance(image, dict) for image in source["images"])\n                or not isinstance(source_grub, dict) or source_grub.get("available") is not True):\n            raise HostRestoreError("来源缺少完整启动材料或含无法表示的一次性启动计划。")\n        original = [image for image in source["images"] if image.get("release") == release]\n        installed = [image for image in current["images"] if image.get("release") == release and image.get("ready") is True]\n        if len(original) != 1 or len(installed) != 1 or any(original[0].get(key) != installed[0].get(key)\n                for key in ("name", "version", "architecture")):\n            raise HostRestoreError("原内核包已缺失、版本变化或启动材料不完整；元数据不能恢复已 purge 的包。")\n        grub = current["grub"]\n        if not grub["available"]:\n            raise HostRestoreError("没有可验证的 GRUB 环境块；BLS、容器或未知引导器不自动恢复。")\n        entries = [item for item in grub["entries"] if item["release"] == release]\n        advanced = [item for item in entries if item["advanced"]]\n        choices = advanced or entries\n        if len(choices) != 1:\n            raise HostRestoreError("原内核的非 recovery GRUB 条目不唯一，未猜测菜单序号。")\n        entry = choices[0]["id"]\n        next_entry = grub["environment"].get("next_entry", "")\n        if next_entry and next_entry != entry:\n            raise HostRestoreError("已有其他一次性启动计划 next_entry，保留原计划并停止。")\n        # next_entry 必须被当前生成配置显式消费和清除，避免旧模板永久复用。\n        cfg = self.paths.at("/boot/grub/grub.cfg")\n        text = cfg.read_text("utf-8")\n        if not all(part in text for part in (\'set default="${next_entry}"\', "set next_entry=", "save_env next_entry")):\n            raise HostRestoreError("当前 GRUB 配置没有可验证的一次性启动消费逻辑。")\n        env_path = self.paths.at("/boot/grub/grubenv")\n        mount = self.run(["findmnt", "-n", "-o", "FSTYPE,SOURCE", "--target", env_path], quiet=True).stdout.strip().split()\n        if (len(mount) != 2 or mount[0] not in ("ext2", "ext3", "ext4") or not mount[1].startswith("/dev/")\n                or any(part in mount[1] for part in ("/mapper/", "/dm-", "/md"))):\n            raise HostRestoreError("GRUB 环境块的写回介质无法保守证明；不在 RAID/LVM/未知文件系统安排一次性启动。")\n        abstraction = self.run(["grub-probe", "--target=abstraction", env_path], quiet=True).stdout.strip()\n        if abstraction:\n            raise HostRestoreError("GRUB 检测到存储抽象层；保留原引导计划，不安排一次性启动。")\n        self.run(["grub-script-check", cfg], quiet=True)\n        candidate = copy.deepcopy(before)\n        candidate["state"]["target_release"] = release\n        candidate["state"]["grub"]["environment"]["next_entry"] = entry\n        return candidate, ("将下一次手动重启安排到仍安装的原内核：" + release,\n                           "只设置一次性 GRUB next_entry；不卸载新内核、不删除当前内核、不自动重启。",\n                           "此恢复不还原已清理的包；启动是否成功仍需手动重启核验。"), {"mount": mount, "abstraction": abstraction, "grub": grub["config"]}\n\n    def _apply_kernel_upgrade(self, plan):\n        before, candidate = plan.before["state"], plan.candidate["state"]\n        entry = candidate["grub"]["environment"]["next_entry"]\n        env_path = self.paths.at("/boot/grub/grubenv")\n        mount = self.run(["findmnt", "-n", "-o", "FSTYPE,SOURCE", "--target", env_path], quiet=True).stdout.strip().split()\n        abstraction = self.run(["grub-probe", "--target=abstraction", env_path], quiet=True).stdout.strip()\n        if mount != plan.identity["extra"]["mount"] or abstraction != plan.identity["extra"]["abstraction"]:\n            raise HostRestoreError("GRUB 环境块的实际介质在应用前改变，未设置启动计划。")\n        try:\n            self.run(["grub-reboot", "--boot-directory=" + str(self.paths.at("/boot")), entry], quiet=True)\n            current = self._grub_env()\n            if current != candidate["grub"]["environment"]:\n                raise HostRestoreError("GRUB 一次性启动环境与候选不一致，未声明恢复成功。")\n            if self.run(["uname", "-r"], quiet=True).stdout.strip() != before["running"]:\n                raise HostRestoreError("运行内核在操作期间变化，需重新核验。")\n        except Exception:\n            # 仅撤销自己本次设置且仍一致的 next_entry，保留其他环境变量。\n            current = self._grub_env()\n            old = before["grub"]["environment"]\n            if current and current.get("next_entry") == entry and {key: value for key, value in current.items() if key != "next_entry"} == {\n                    key: value for key, value in old.items() if key != "next_entry"}:\n                path = self.paths.at("/boot/grub/grubenv")\n                if "next_entry" in old:\n                    self.run(["grub-editenv", path, "set", "next_entry=" + old["next_entry"]], quiet=True)\n                else:\n                    self.run(["grub-editenv", path, "unset", "next_entry"], quiet=True)\n            raise\n        return {"verified": True, "target_kernel": candidate["target_release"],\n                "running_kernel": before["running"], "reboot_performed": False}\n\n    def _prepare_kernel_cleanup(self, source, before):\n        raise HostRestoreError("内核清理备份仅供审计：不能凭软件包元数据恢复已 purge 的镜像、initramfs 和 modules。")\n\n    def _apply_kernel_cleanup(self, plan):\n        raise HostRestoreError("内核清理没有通用反向包管理处理器。")\n\n\ndef capture_payload(feature, deployment, host, args=None):\n    """普通操作在真正变更前调用；只读和取消路径不应调用 BackupStore.create。"""\n    return HostRestorer(deployment, host, args).capture(feature)\n\n\ndef payload_restorable(feature, payload):\n    """在备份菜单中明确区分可恢复和仅审计材料，不猜测首次卸载的副作用。"""\n    try:\n        if payload.get("schema") != SCHEMA or payload.get("kind") != KIND or payload.get("feature") != feature:\n            return False\n        state = payload["state"]\n        if feature in ("site", "acme"):\n            return state.get("installed") is True and (feature == "acme" or (\n                state.get("service", {}).get("active") in ("active", "inactive") and\n                state.get("service", {}).get("enabled") in ("enabled", "disabled")))\n        if feature == "nginx":\n            return state.get("layout") == {"http": True, "tls": True, "stream": True} and state.get("uses_managed") is True\n        if feature == "kernel-cleanup":\n            return False\n        if feature == "kernel-upgrade":\n            return bool(state.get("grub", {}).get("available")) and len([\n                image for image in state.get("images", []) if isinstance(image, dict)\n                and image.get("release") == state.get("target_release") and image.get("ready") is True]) == 1\n        if feature == "timezone-shanghai":\n            # 正常快照保持原来的三个字段；带审计标记或未知字段的来源不可恢复。\n            return set(state) == {"zone", "clock_policy", "files"}\n        return feature == "hostname"\n    except (AttributeError, KeyError, TypeError):\n        return False\n\n\ndef capture_note(feature, payload):\n    if feature == "kernel-cleanup":\n        return ("内核清理的包清单和启动证据；被 purge 的软件包不能仅凭元数据恢复。",)\n    if (feature == "timezone-shanghai" and isinstance(payload, dict)\n            and isinstance(payload.get("state"), dict)\n            and payload["state"].get("audit_only_reason") == "tzdata-missing"):\n        return ("当前系统缺少 tzdata；快照仅供审计，原状态不可恢复，可继续原生 tzdata 安装。",)\n    if not payload_restorable(feature, payload):\n        return ("安装前、部分安装或缺少启动材料的快照仅供审计；不会回放卸载或系统脚本。",)\n    labels = {"site": "OpenList 实际监听与服务状态", "acme": "固定安装路径的证书与私钥",\n              "nginx": "实际受管 Nginx 模板及参数", "hostname": "原生主机名与当前 hosts",\n              "timezone-shanghai": "原生系统时区", "kernel-upgrade": "原内核及可验证的下次引导选择"}\n    return (labels[feature],)\n\n\ndef register_handlers(registry, deployment, host, args=None):\n    """固定注册表与固定 native 处理函数；备份材料不能选择新的处理器。"""\n    restorer = HostRestorer(deployment, host, args)\n    for feature in FEATURES:\n        registry.register(feature, _backup().RestoreHandler(\n            prepare=lambda payload, selected=feature: restorer.prepare(selected, payload),\n            apply=lambda plan, selected=feature: restorer.apply(selected, plan),\n            verify=lambda plan, result, selected=feature: restorer.verify(selected, plan, result),\n            lock=restorer.lock))\n    return restorer\n'
NETWORK_RESTORE_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""network-tune 的有限原生恢复处理器。\n\n本模块只描述、恢复九个托管 sysctl、固定模块持久文件中的 tcp_bbr 项，\n以及工具自有 Swap 的 fstab 目标。它既不执行历史 rollback.sh，也不回放\n历史命令、测速程序或整份外来配置。恢复协调器在确认及 CAS 后保存 before，\n本处理器才进行一次原生应用；任何部分失败由协调器保留 recovery_pending。\n\n管理器按源码加载本文件后显式注入 BACKUP_MODULE 和 TUNE_MODULE。这里不\n导入 manager，避免循环导入，也避免将备份中的模块名或路径变成执行入口。\n"""\n\nfrom __future__ import annotations\n\nimport base64\nfrom contextlib import contextmanager\nimport copy\nimport ctypes\nimport hashlib\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport stat\nimport sys\nimport threading\n\ntry:\n    import fcntl\nexcept ImportError:  # Windows 仅使用临时目录、假命令和显式假激活器测试。\n    fcntl = None\n\nBACKUP_MODULE = None\nTUNE_MODULE = None\nFEATURE = "network-tune"\nSCHEMA = 1\nKIND = "network-tune-state"\nOWNER = "reality-site-network-tune"\nMARKER = "# Managed by " + OWNER\nSYSCTL_KEYS = (\n    "net.ipv4.tcp_congestion_control", "net.core.default_qdisc",\n    "net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem", "net.core.rmem_max",\n    "net.core.wmem_max", "net.ipv4.tcp_moderate_rcvbuf",\n    "net.ipv4.tcp_slow_start_after_idle", "vm.swappiness",\n)\nFILE_PATHS = {\n    "sysctl": "/etc/sysctl.d/99-bbr-direct.conf",\n    "bbr_module": "/etc/modules-load.d/bbr-direct.conf",\n    "fstab": "/etc/fstab",\n}\nSWAP_DIRECTORY = "/var/lib/reality-site/swap"\nSWAP_NAME = re.compile(r"swap-[0-9a-f]{32}\\.swap\\Z")\nHEX64 = re.compile(r"[0-9a-f]{64}\\Z")\nUUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\\Z")\nMAX_FILE = 512 * 1024\nMAX_JSON = 2 * 1024 * 1024\nMAX_SWAPS = 64\n_LOCKS = {}\n_LOCKS_GUARD = threading.Lock()\n\n\nclass NetworkRestoreError(RuntimeError):\n    """当前证据不足；只允许展示此处固定中文错误，不输出私有快照正文。"""\n\n\ndef _exact(value, keys, name):\n    if not isinstance(value, dict) or set(value) != set(keys):\n        raise NetworkRestoreError(name + " 的字段集合不兼容。")\n\n\ndef _integer(value, minimum=0, maximum=(1 << 63) - 1):\n    if type(value) is not int or not minimum <= value <= maximum:\n        raise NetworkRestoreError("状态中的整数超出允许范围。")\n    return value\n\n\ndef _text(raw):\n    try:\n        return raw.decode("utf-8") if raw is not None else ""\n    except UnicodeError:\n        raise NetworkRestoreError("托管配置不是 UTF-8 文本，停止自动合并。") from None\n\n\ndef _safe_parents(path):\n    # 写入目标和自有 Swap 的每层路径都禁止符号链接。依赖图中的系统\n    # 只读链接另行解析，绝不使用这个例外扩大可写白名单。\n    if any(parent.is_symlink() or (parent.exists() and not parent.is_dir())\n           for parent in Path(path).parents):\n        raise NetworkRestoreError("托管路径的父目录含链接或非目录。")\n\n\ndef _read_regular(path, *, maximum=MAX_JSON, expected_uid=0):\n    path = Path(path)\n    _safe_parents(path)\n    try:\n        before = path.lstat()\n    except FileNotFoundError:\n        return None\n    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or\n            before.st_uid != expected_uid or before.st_size > maximum):\n        raise NetworkRestoreError("状态文件的类型、归属或大小不可核实。")\n    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))\n    try:\n        opened = os.fstat(descriptor)\n        with os.fdopen(descriptor, "rb", closefd=False) as stream:\n            raw = stream.read(maximum + 1)\n        after, held = path.lstat(), os.fstat(descriptor)\n        signature = lambda row: (row.st_dev, row.st_ino, row.st_size, row.st_mtime_ns,\n                                 row.st_uid, row.st_gid, row.st_mode, row.st_nlink)\n        if (len(raw) > maximum or signature(before) != signature(opened) or\n                signature(opened) != signature(held) or signature(held) != signature(after)):\n            raise NetworkRestoreError("状态文件在读取期间改变，未使用旧快照。")\n        return raw\n    finally:\n        os.close(descriptor)\n\n\ndef _json_file(path, expected_uid):\n    raw = _read_regular(path, expected_uid=expected_uid)\n    if raw is None:\n        return None\n    try:\n        value = json.loads(raw)\n    except (ValueError, UnicodeError):\n        raise NetworkRestoreError("网络回执或事务账本不可解析。") from None\n    if not isinstance(value, dict):\n        raise NetworkRestoreError("网络回执或事务账本不是有限对象。")\n    # 再用核心序列化拒绝 NaN/Infinity；正文始终留在内存和私有文件中。\n    BACKUP_MODULE.canonical(value)\n    return value\n\n\ndef protection_documents(deployment, host=None, args=None):\n    """只读当前回执和固定事务目录，供统一轮换器提取受保护 RecordRef。"""\n    del host, args\n    uid = os.getuid() if hasattr(os, "getuid") else 0\n    documents = []\n    latest = _json_file(deployment.paths.at("/var/lib/reality-site/network-tune/latest.json"), uid)\n    if latest is not None:\n        documents.append({"kind": "receipt", "document": latest})\n    folder = deployment.paths.at("/run/reality-site")\n    _safe_parents(folder)\n    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):\n        raise NetworkRestoreError("网络事务目录不能安全扫描，暂停轮换。")\n    if folder.exists():\n        children = sorted(folder.glob("network-tune-*"))\n        if len(children) > MAX_SWAPS:\n            raise NetworkRestoreError("网络事务目录数量过多，暂停自动扫描。")\n        for child in children:\n            if child.is_symlink() or not child.is_dir():\n                raise NetworkRestoreError("网络事务目录存在未知成员，暂停轮换。")\n            value = _json_file(child / "transaction.json", uid)\n            if value is None:\n                raise NetworkRestoreError("网络事务目录缺少可核实的账本。")\n            documents.append({"kind": "transaction", "document": value})\n    return documents\n\n\ndef current_references(deployment, host=None, args=None):\n    """不追随备份路径、不执行文件；读取失败向上传递，不能冒充空引用集。"""\n    if BACKUP_MODULE is None:\n        raise NetworkRestoreError("备份核心尚未注入。")\n    return BACKUP_MODULE.refs_in_documents(protection_documents(deployment, host, args),\n        deployment.paths.at("/var/lib/reality-site/backup-history"))\n\n\nclass NetworkRestore:\n    """显式依赖注入；测试必须提供假 native_guard/activator，不触碰系统 Swap。"""\n\n    def __init__(self, deployment, host=None, args=None, *, native_guard=None,\n                 activator=None, swap_probe=None, expected_uid=None):\n        del host, args\n        if BACKUP_MODULE is None or TUNE_MODULE is None or tuple(TUNE_MODULE.SYSCTL_KEYS) != SYSCTL_KEYS:\n            raise NetworkRestoreError("恢复核心或受管 sysctl 白名单尚未正确注入。")\n        self.backup, self.tune = BACKUP_MODULE, TUNE_MODULE\n        self.deployment, self.paths = deployment, deployment.paths\n        self.files = {key: self.paths.at(path) for key, path in FILE_PATHS.items()}\n        self.uid = (os.getuid() if hasattr(os, "getuid") else 0) if expected_uid is None else expected_uid\n        self.native_guard = self._require_native if native_guard is None else native_guard\n        self.activator = self._native_activate if activator is None else activator\n        self.swap_probe = self._probe_swap_file if swap_probe is None else swap_probe\n        self.locked = False\n        self.lease_identity = None\n\n    def _require_native(self):\n        if (sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0 or\n                self.paths.root != Path("/")):\n            raise NetworkRestoreError("真实恢复仅允许原生 Linux/root /；测试需显式注入假后端。")\n\n    def call(self, command, *, check=True):\n        # command 由本文件固定构造，永远不用 shell=True，不接受历史命令。\n        return self.deployment.run(list(command), check=check, quiet=True, timeout=20)\n\n    def value(self, key, value):\n        if key not in SYSCTL_KEYS or not isinstance(value, str) or len(value) > 128:\n            raise NetworkRestoreError("恢复值包含未知 sysctl 键或类型。")\n        try:\n            result = self.tune.sysctl_value(key, value)\n        except (ValueError, self.tune.TuneError):\n            raise NetworkRestoreError("原生 sysctl 值不能安全恢复。") from None\n        if key in ("net.ipv4.tcp_moderate_rcvbuf", "net.ipv4.tcp_slow_start_after_idle") and result not in ("0", "1"):\n            raise NetworkRestoreError("TCP 布尔参数只能取 0 或 1。")\n        if key == "vm.swappiness" and not 0 <= int(result) <= 200:\n            raise NetworkRestoreError("vm.swappiness 必须在 0–200 之间。")\n        if key in ("net.core.rmem_max", "net.core.wmem_max") and int(result) < 1:\n            raise NetworkRestoreError("socket 缓冲区上限必须为正整数。")\n        if key in ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem"):\n            result = " ".join(map(str, self.tune.parse_triplet(result)))\n        elif key not in ("net.ipv4.tcp_congestion_control", "net.core.default_qdisc"):\n            result = str(int(result))\n        return result\n\n    def sysctl(self):\n        return {key: self.value(key, " ".join(self.call(["sysctl", "-n", key]).stdout.split()))\n                for key in SYSCTL_KEYS}\n\n    def algorithms(self):\n        values = self.call(["sysctl", "-n", "net.ipv4.tcp_available_congestion_control"]).stdout.split()\n        if not values or len(values) > 64 or any(not re.fullmatch(r"[a-z0-9_-]{1,32}", value) for value in values):\n            raise NetworkRestoreError("当前可用拥塞控制算法列表不可核实。")\n        return sorted(set(values))\n\n    def machine(self):\n        info = self.paths.root.stat()\n        raw = _read_regular(self.paths.at("/etc/machine-id"), maximum=128, expected_uid=self.uid)\n        token = None if raw is None else _text(raw).strip()\n        if token is not None and not re.fullmatch(r"[0-9a-f]{32}", token):\n            raise NetworkRestoreError("machine-id 不能用于确认同一 VPS 实例。")\n        return {"machine_id_sha256": None if token is None else hashlib.sha256(token.encode()).hexdigest(),\n                "root_dev": info.st_dev, "root_ino": info.st_ino}\n\n    def boot_identity(self):\n        # boot_id 是运行时依赖，只校验当前候选，不将历史 boot_id 写回。\n        raw = _read_regular(self.paths.at("/proc/sys/kernel/random/boot_id"), maximum=128, expected_uid=self.uid)\n        boot = None if raw is None else _text(raw).strip()\n        if boot is not None and not UUID.fullmatch(boot):\n            raise NetworkRestoreError("当前启动身份不可核实。")\n        kernel = self.call(["uname", "-r"]).stdout.strip()\n        if not re.fullmatch(r"[A-Za-z0-9._+-]{1,128}", kernel):\n            raise NetworkRestoreError("当前内核版本不可核实。")\n        return {"boot_id": boot, "kernel": kernel}\n\n    def qdiscs(self):\n        try:\n            rows = json.loads(self.call(["tc", "-j", "qdisc", "show"]).stdout)\n        except (ValueError, UnicodeError):\n            raise NetworkRestoreError("实际接口队列不能核实，未猜测替换队列。") from None\n        if not isinstance(rows, list) or len(rows) > 4096:\n            raise NetworkRestoreError("实际接口队列列表不兼容。")\n        stable = []\n        for row in rows:\n            if not isinstance(row, dict) or not isinstance(row.get("kind"), str):\n                raise NetworkRestoreError("实际接口队列缺少类型。")\n            # backlog、drop、统计计数会随正常流量变化，不参与确认 CAS。\n            selected = {key: row[key] for key in ("kind", "dev", "handle", "parent", "root") if key in row}\n            if any(not isinstance(value, (str, bool)) for value in selected.values()):\n                raise NetworkRestoreError("实际接口队列的身份字段不可核实。")\n            if "options" in row:\n                if not isinstance(row["options"], dict) or len(self.backup.canonical(row["options"])) > MAX_FILE:\n                    raise NetworkRestoreError("实际接口队列选项不能完整核实。")\n                selected["options"] = row["options"]\n            stable.append(selected)\n        return sorted(stable, key=lambda row: self.backup.canonical(row))\n\n    def _file_bodies(self, snapshot):\n        if not isinstance(snapshot, dict) or type(snapshot.get("schema")) is not int:\n            raise NetworkRestoreError("配置快照版本必须为明确整数。")\n        bodies = self.backup.validate_files(snapshot, self.files, expected_uid=self.uid)\n        for entry in snapshot["files"].values():\n            if entry["kind"] == "file":\n                if type(entry["bytes"]) is not int or type(entry["uid"]) is not int or entry["bytes"] > MAX_FILE:\n                    raise NetworkRestoreError("配置快照的长度或归属类型不兼容。")\n        if any(value is not None and not isinstance(value, bytes) for value in bodies.values()):\n            raise NetworkRestoreError("网络恢复不允许配置符号链接。")\n        return bodies\n\n    def assignments(self, raw):\n        try:\n            result = self.tune.parse_sysctl_assignments(_text(raw), SYSCTL_KEYS)\n            return {key: self.value(key, match[2].strip()) for key, (_, match) in result.items()}\n        except (ValueError, self.tune.TuneError):\n            raise NetworkRestoreError("受管 sysctl 赋值重复或语法复杂，未覆盖原文。") from None\n\n    def module_enabled(self, raw):\n        text = _text(raw)\n        for line in text.splitlines():\n            body = line.strip()\n            if body and not body.startswith(("#", ";")) and body.split()[0] == "tcp_bbr" and body != "tcp_bbr":\n                raise NetworkRestoreError("tcp_bbr 持久项使用复杂语法，未猜测后覆盖。")\n        matches = [line for line in text.splitlines() if line.strip() == "tcp_bbr"]\n        if len(matches) > 1:\n            raise NetworkRestoreError("模块持久文件中 tcp_bbr 重复，不能猜测归属。")\n        # 可以描述原有外来项，但 merge_module 只允许删除带自有标记的项。\n        return bool(matches)\n\n    def _swap_name(self, path):\n        prefix = SWAP_DIRECTORY + "/"\n        if not isinstance(path, str) or not path.startswith(prefix):\n            return None\n        name = path[len(prefix):]\n        if not SWAP_NAME.fullmatch(name):\n            raise NetworkRestoreError("自有 Swap 目录中出现未知目标名称。")\n        return name\n\n    def fstab_entries(self, raw):\n        text, found = _text(raw), {}\n        for number, line in enumerate(text.splitlines(keepends=True)):\n            stripped = line.strip()\n            if not stripped or stripped.startswith("#"):\n                continue\n            fields = stripped.split()\n            name = self._swap_name(fields[0])\n            if name is None:\n                continue\n            if (MARKER not in text or name in found or len(fields) != 6 or\n                    fields[1:] != ["none", "swap", "sw", "0", "0"]):\n                raise NetworkRestoreError("自有 Swap 的 fstab 条目重复、未标记或使用未知选项。")\n            found[name] = number\n        return found\n\n    def active_swaps(self):\n        # /proc 伪文件报告 st_size=0，因此使用有界读取，而不是依据大小猜内容。\n        raw = _read_regular(self.paths.at("/proc/swaps"), maximum=MAX_FILE, expected_uid=self.uid)\n        if raw is None:\n            raise NetworkRestoreError("内核活动 Swap 列表缺失，未修改任何交换区。")\n        lines = _text(raw).splitlines()\n        if not lines or lines[0].split()[:2] != ["Filename", "Type"]:\n            raise NetworkRestoreError("内核活动 Swap 列表的表头不兼容。")\n        rows, seen = [], set()\n        for line in lines[1:]:\n            fields = line.split()\n            if (len(fields) != 5 or fields[1] not in ("file", "partition") or\n                    not fields[2].isdecimal() or not fields[3].isdecimal() or\n                    not re.fullmatch(r"-?[0-9]+", fields[4]) or fields[0] in seen):\n                raise NetworkRestoreError("内核活动 Swap 列表存在未知或重复状态。")\n            if len(rows) >= 4096:\n                raise NetworkRestoreError("活动交换区数量超过扫描上限。")\n            size, used = int(fields[2]) * 1024, int(fields[3]) * 1024\n            _integer(size, 1024)\n            _integer(used, 0, size)\n            priority = _integer(int(fields[4]), -(1 << 31), (1 << 31) - 1)\n            seen.add(fields[0])\n            rows.append({"path": fields[0], "type": fields[1], "size_bytes": size, "priority": priority})\n        # 已用页数不参与目标和 CAS；正常运行的 Swap 不能因页数变化被误判。\n        return sorted(rows, key=lambda row: row["path"])\n\n    def _probe_swap_file(self, name):\n        path = self.paths.at(SWAP_DIRECTORY) / name\n        _safe_parents(path)\n        try:\n            before = path.lstat()\n        except FileNotFoundError:\n            return None\n        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != self.uid or\n                stat.S_IMODE(before.st_mode) & 0o077 or not 1024 * 1024 <= before.st_size <= 2 * 1024 ** 3):\n            raise NetworkRestoreError("自有 Swap 的类型、权限、大小或归属不兼容。")\n        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))\n        try:\n            opened = os.fstat(descriptor)\n            # 交换头使用固定首 4 KiB 摘要。活动数据页不断变化，不能读取整个\n            # Swap 做 fingerprint，也不能把其中用户数据存入备份。\n            header = os.read(descriptor, 4096)\n            after = path.lstat()\n            identity = lambda row: (row.st_dev, row.st_ino, row.st_size, row.st_uid,\n                                    row.st_gid, stat.S_IMODE(row.st_mode), row.st_nlink)\n            if identity(before) != identity(opened) or identity(opened) != identity(after):\n                raise NetworkRestoreError("自有 Swap 在读取期间被替换。")\n            return {"device": after.st_dev, "inode": after.st_ino, "bytes": after.st_size,\n                    "uid": after.st_uid, "gid": after.st_gid, "mode": stat.S_IMODE(after.st_mode),\n                    "header_sha256": hashlib.sha256(header).hexdigest()}\n        finally:\n            os.close(descriptor)\n\n    def swaps(self, fstab):\n        persistent, active, foreign = self.fstab_entries(fstab), {}, []\n        for row in self.active_swaps():\n            name = self._swap_name(row["path"])\n            if name is None:\n                foreign.append(row)\n            elif row["type"] != "file":\n                raise NetworkRestoreError("自有 Swap 目标被用作未知类型交换区。")\n            else:\n                active[name] = row\n        names = sorted(set(persistent) | set(active))\n        if len(names) > MAX_SWAPS:\n            raise NetworkRestoreError("自有 Swap 目标数量过多。")\n        managed = []\n        for name in names:\n            file = self.swap_probe(name)\n            if name in active and file is None:\n                raise NetworkRestoreError("活动 Swap 文件缺失或改名，不能确认同 inode 归属。")\n            managed.append({"name": name, "file": file, "active": name in active,\n                            "size_bytes": active[name]["size_bytes"] if name in active else 0,\n                            "persistent": name in persistent})\n        return {"managed": managed, "foreign": foreign}\n\n    def validate(self, payload):\n        _exact(payload, ("schema", "kind", "owner", "machine", "sysctl", "files", "swap"), "网络备份")\n        if type(payload["schema"]) is not int or payload["schema"] != SCHEMA or payload["kind"] != KIND or payload["owner"] != OWNER:\n            raise NetworkRestoreError("网络备份版本或工具归属不兼容。")\n        _exact(payload["machine"], ("machine_id_sha256", "root_dev", "root_ino"), "实例身份")\n        machine_id = payload["machine"]["machine_id_sha256"]\n        if machine_id is not None and (not isinstance(machine_id, str) or not HEX64.fullmatch(machine_id)):\n            raise NetworkRestoreError("实例 machine-id 指纹不兼容。")\n        _integer(payload["machine"]["root_dev"])\n        _integer(payload["machine"]["root_ino"])\n        _exact(payload["sysctl"], SYSCTL_KEYS, "受管 sysctl")\n        for key, value in payload["sysctl"].items():\n            if self.value(key, value) != value:\n                raise NetworkRestoreError("网络备份的 sysctl 值未规范化。")\n        bodies = self._file_bodies(payload["files"])\n        self.assignments(bodies["sysctl"])\n        self.module_enabled(bodies["bbr_module"])\n        persistent = self.fstab_entries(bodies["fstab"])\n        _exact(payload["swap"], ("managed", "foreign"), "Swap 目标")\n        managed, foreign = payload["swap"]["managed"], payload["swap"]["foreign"]\n        if not isinstance(managed, list) or len(managed) > MAX_SWAPS or not isinstance(foreign, list) or len(foreign) > 4096:\n            raise NetworkRestoreError("Swap 目标列表不兼容。")\n        seen, persisted = set(), set()\n        for row in managed:\n            _exact(row, ("name", "file", "active", "size_bytes", "persistent"), "自有 Swap")\n            name = row["name"]\n            if not isinstance(name, str) or not SWAP_NAME.fullmatch(name) or name in seen:\n                raise NetworkRestoreError("自有 Swap 名称未知、重复或含路径。")\n            if type(row["active"]) is not bool or type(row["persistent"]) is not bool or not (row["active"] or row["persistent"]):\n                raise NetworkRestoreError("自有 Swap 目标缺少明确活动/持久状态。")\n            seen.add(name)\n            if row["persistent"]:\n                persisted.add(name)\n            file = row["file"]\n            if file is not None:\n                _exact(file, ("device", "inode", "bytes", "uid", "gid", "mode", "header_sha256"), "Swap 文件身份")\n                for key in ("device", "inode", "uid", "gid"):\n                    _integer(file[key])\n                _integer(file["bytes"], 1024 * 1024, 2 * 1024 ** 3)\n                _integer(file["mode"], 0, 0o777)\n                if file["uid"] != self.uid or not isinstance(file["header_sha256"], str) or not HEX64.fullmatch(file["header_sha256"]):\n                    raise NetworkRestoreError("Swap 文件归属或交换头指纹不兼容。")\n            _integer(row["size_bytes"], 0, 2 * 1024 ** 3)\n            if (row["active"] and (file is None or not 0 < row["size_bytes"] <= file["bytes"]) or\n                    (not row["active"] and row["size_bytes"] != 0)):\n                raise NetworkRestoreError("Swap 活动容量与文件身份不一致。")\n        if persisted != set(persistent) or [row["name"] for row in managed] != sorted(seen):\n            raise NetworkRestoreError("Swap 目标与受管 fstab 条目不一致或未排序。")\n        foreign_seen = set()\n        for row in foreign:\n            _exact(row, ("path", "type", "size_bytes", "priority"), "外来 Swap 只读状态")\n            path = row["path"]\n            if (not isinstance(path, str) or not path.startswith("/") or len(path) > 4096 or\n                    any(character.isspace() or ord(character) < 32 for character in path) or\n                    path in foreign_seen or self._swap_name(path) is not None or row["type"] not in ("file", "partition")):\n                raise NetworkRestoreError("外来 Swap 只读状态的路径或类型不兼容。")\n            foreign_seen.add(path)\n            _integer(row["size_bytes"], 1024)\n            _integer(row["priority"], -(1 << 31), (1 << 31) - 1)\n        if [row["path"] for row in foreign] != sorted(foreign_seen):\n            raise NetworkRestoreError("外来 Swap 只读列表未排序。")\n        self.backup.canonical(payload)\n        return bodies\n\n    def assert_quiet(self):\n        documents = protection_documents(self.deployment)\n        for envelope in documents:\n            document = envelope["document"]\n            if envelope["kind"] == "transaction":\n                if type(document.get("schema")) is not int or document.get("schema") != 1 or document.get("status") not in ("closed", "recovered", "committed"):\n                    raise NetworkRestoreError("存在在用、未决或未知网络事务；先完成原生恢复，未重放旧账本。")\n            cleanup = document.get("cleanup")\n            if isinstance(cleanup, dict) and (cleanup.get("watchdog_running") or cleanup.get("recovery_pending")):\n                raise NetworkRestoreError("网络看门狗仍在用或原生恢复未决，暂停菜单恢复。")\n        # prepare 在用户确认前只打开已有锁，不创建锁文件或目录。\n        lease = self.paths.at("/run/lock/reality-site-network-tune.lock")\n        _safe_parents(lease)\n        if self.locked:\n            info = lease.lstat()\n            if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != self.lease_identity:\n                raise NetworkRestoreError("持有的网络业务锁被替换，停止应用。")\n        if not self.locked and lease.exists():\n            if lease.is_symlink() or not lease.is_file() or lease.stat().st_uid != self.uid:\n                raise NetworkRestoreError("网络业务锁不能核实。")\n            with lease.open("rb") as handle:\n                if fcntl:\n                    try:\n                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)\n                    except OSError:\n                        raise NetworkRestoreError("本 VPS 正在测绘或恢复，请等待当前业务锁释放。") from None\n        return self.backup.fingerprint(documents)\n\n    def dependencies(self):\n        """只读原生 sysctl 依赖图；快照中的路径永远不参与图枚举或写入。"""\n        effective, graph = {}, []\n        for absolute in ("/etc/sysctl.d", "/run/sysctl.d", "/usr/local/lib/sysctl.d", "/usr/lib/sysctl.d", "/lib/sysctl.d"):\n            folder = self.paths.at(absolute)\n            if folder.is_dir():\n                for path in sorted(folder.glob("*.conf")):\n                    effective.setdefault(path.name, path)\n        suspects = [path for path in effective.values() if path != self.files["sysctl"]]\n        last = self.paths.at("/etc/sysctl.conf")\n        if last.exists() or last.is_symlink():\n            suspects.append(last)\n        if len(suspects) > 4096:\n            raise NetworkRestoreError("sysctl 依赖图过大，无法核实持久配置。")\n        root = self.paths.root.resolve()\n        for path in sorted(set(suspects), key=str):\n            try:\n                resolved = path.resolve(strict=True)\n                resolved.relative_to(root)\n            except (OSError, ValueError, RuntimeError):\n                raise NetworkRestoreError("sysctl 只读依赖链接无法安全解析。") from None\n            # 原生 /dev/null mask 是明确只读例外，不能成为恢复写入目标。\n            if resolved == self.paths.at("/dev/null"):\n                raw = b""\n            else:\n                raw = _read_regular(resolved, maximum=MAX_FILE, expected_uid=self.uid)\n                if raw is None:\n                    raise NetworkRestoreError("sysctl 依赖在读取期间消失。")\n            graph.append({"path": str(path.relative_to(self.paths.root)), "target": str(resolved.relative_to(root)),\n                          "sha256": hashlib.sha256(raw).hexdigest(), "assignments": self.assignments(raw)})\n        return graph\n\n    def capture(self):\n        self.assert_quiet()\n        snapshot = self.backup.capture_files(self.files, expected_uid=self.uid)\n        bodies = self._file_bodies(snapshot)\n        payload = {"schema": SCHEMA, "kind": KIND, "owner": OWNER, "machine": self.machine(),\n                   "sysctl": self.sysctl(), "files": snapshot, "swap": self.swaps(bodies["fstab"])}\n        self.validate(payload)\n        # 多个原生读取不能提供全系统原子快照，因此在返回前再次读回有限范围；\n        # 正常流量的页数和队列计数已经排除，实际配置变化则停止使用混合状态。\n        if (self.backup.capture_files(self.files, expected_uid=self.uid) != snapshot or\n                self.sysctl() != payload["sysctl"] or self.machine() != payload["machine"] or\n                self.swaps(bodies["fstab"]) != payload["swap"]):\n            raise NetworkRestoreError("网络状态在捕获期间改变，未保存混合快照。")\n        return payload\n\n    def identity(self):\n        return {"machine": self.machine(), "boot": self.boot_identity(), "qdiscs": self.qdiscs(),\n                "available_algorithms": self.algorithms(), "dependencies": self.dependencies(),\n                "transactions_sha256": self.assert_quiet()}\n\n    def _entry(self, before, raw):\n        # 当前元数据也属于管理员配置；只合并受管内容，不恢复旧 uid/gid/mode。\n        if raw is None:\n            return {"kind": "absent"}\n        metadata = {"mode": 0o644, "uid": self.uid, "gid": self.uid}\n        if before["kind"] == "file":\n            metadata = {key: before[key] for key in ("mode", "uid", "gid")}\n        return {"kind": "file", "content_base64": base64.b64encode(raw).decode("ascii"),\n                "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), **metadata}\n\n    def merge_sysctl(self, current, source):\n        text, target = _text(current), self.assignments(source)\n        try:\n            assignments = self.tune.parse_sysctl_assignments(text, SYSCTL_KEYS)\n        except self.tune.TuneError:\n            raise NetworkRestoreError("当前 sysctl 不能按受管键合并。") from None\n        lines = text.splitlines(keepends=True)\n        for key, (number, match) in assignments.items():\n            # 来源缺少某个受管项时只移除该赋值行；其余文件和外来行原样保留。\n            if key in target:\n                lines[number] = match[1] + target[key] + match[3] + (match[4] or "")\n            else:\n                comment = match[3].lstrip()\n                lines[number] = comment + (match[4] or "") if comment.startswith(("#", ";")) else ""\n        combined = "".join(lines)\n        missing = [key for key in SYSCTL_KEYS if key in target and key not in assignments]\n        if missing:\n            if combined and not combined.endswith("\\n"):\n                combined += "\\n"\n            if MARKER not in combined:\n                combined += MARKER + "\\n"\n            combined += "".join(key + " = " + target[key] + "\\n" for key in missing)\n        return None if current is None and not combined else combined.encode("utf-8")\n\n    def merge_module(self, current, source):\n        target, text = self.module_enabled(source), _text(current)\n        enabled = self.module_enabled(current)\n        if target == enabled:\n            return current\n        if not target:\n            if MARKER not in text:\n                raise NetworkRestoreError("当前 tcp_bbr 持久项属于外来配置，未删除。")\n            return "".join(line for line in text.splitlines(keepends=True) if line.strip() != "tcp_bbr").encode("utf-8")\n        if any(line.strip() == "tcp_bbr" for line in text.splitlines()):\n            raise NetworkRestoreError("当前 tcp_bbr 持久项属于外来配置，未认领或覆盖。")\n        if text and not text.endswith("\\n"):\n            text += "\\n"\n        if MARKER not in text:\n            text += MARKER + "\\n"\n        return (text + "tcp_bbr\\n").encode("utf-8")\n\n    def merge_fstab(self, current, target):\n        existing, wanted = self.fstab_entries(current), {row["name"] for row in target if row["persistent"]}\n        lines = _text(current).splitlines(keepends=True)\n        for name, number in existing.items():\n            if name not in wanted:\n                lines[number] = ""\n        text = "".join(lines)\n        missing = sorted(wanted - set(existing))\n        if missing:\n            if text and not text.endswith("\\n"):\n                text += "\\n"\n            if MARKER not in text:\n                text += MARKER + "；保留原有全部交换区。\\n"\n            text += "".join(SWAP_DIRECTORY + "/" + name + " none swap sw 0 0\\n" for name in missing)\n        return None if current is None and not text else text.encode("utf-8")\n\n    def swap_preflight(self, source, before):\n        current = {row["name"]: row for row in before["managed"]}\n        target = {row["name"]: row for row in source["managed"]}\n        for name, row in current.items():\n            if row["active"] and (name not in target or not target[name]["active"] or\n                                  target[name]["size_bytes"] != row["size_bytes"]):\n                # 即使 Used=0 或 MemAvailable 较大，也不能证明 swapoff 不影响\n                # 正在运行的业务。当前版本不缩小、不 swapoff，且不假称恢复完成。\n                raise NetworkRestoreError("历史目标需要缩小或停用在用 Swap；本版在任何修改前停止。")\n        result = []\n        for name in sorted(target):\n            row = copy.deepcopy(target[name])\n            file = self.swap_probe(name)\n            if file is None or row["file"] != file:\n                raise NetworkRestoreError("历史 Swap 文件已缺失、换 inode、改权限或交换头，未重建或覆盖。")\n            if name in current and current[name]["file"] != file:\n                raise NetworkRestoreError("当前自有 Swap 身份已经改变。")\n            if row["active"] and not current.get(name, {}).get("active", False):\n                for foreign in before["foreign"]:\n                    try:\n                        alias = self.paths.at(foreign["path"]).stat()\n                    except OSError:\n                        raise NetworkRestoreError("不能核实外来活动 Swap 的 inode，未激活可能重复的目标。") from None\n                    if (alias.st_dev, alias.st_ino) == (file["device"], file["inode"]):\n                        raise NetworkRestoreError("历史自有 Swap inode 已被其他活动路径使用，未重复激活。")\n                with self._held_swap(row):\n                    pass  # 只读交换头预检；确认前不 swapon、不新增文件。\n            result.append(row)\n        return {"managed": result, "foreign": copy.deepcopy(before["foreign"])}\n\n    def _check_persistence(self, snapshot):\n        values = self.assignments(self._file_bodies(snapshot)["sysctl"])\n        try:\n            self.tune.SysctlPersistence(self.deployment).conflicts(values)\n        except (ValueError, self.tune.TuneError):\n            raise NetworkRestoreError("较晚的原生 sysctl 配置与恢复持久目标冲突，未改动外来文件。") from None\n\n    def prepare(self, payload):\n        source = self.validate(payload)\n        before = self.capture()\n        if payload["machine"] != before["machine"]:\n            raise NetworkRestoreError("来源备份不属于当前 VPS 实例，未按主机名或 IP 猜测归属。")\n        candidate = copy.deepcopy(before)\n        candidate["sysctl"] = copy.deepcopy(payload["sysctl"])\n        candidate["swap"] = self.swap_preflight(payload["swap"], before["swap"])\n        current = self._file_bodies(before["files"])\n        merged = {\n            "sysctl": self.merge_sysctl(current["sysctl"], source["sysctl"]),\n            "bbr_module": self.merge_module(current["bbr_module"], source["bbr_module"]),\n            "fstab": self.merge_fstab(current["fstab"], candidate["swap"]["managed"]),\n        }\n        for name, raw in merged.items():\n            candidate["files"]["files"][name] = self._entry(before["files"]["files"][name], raw)\n        self.validate(candidate)\n        identity = self.identity()\n        algorithm = candidate["sysctl"]["net.ipv4.tcp_congestion_control"]\n        if algorithm not in identity["available_algorithms"]:\n            if algorithm != "bbr" or self.call(["modprobe", "-n", "-q", "tcp_bbr"], check=False).returncode != 0:\n                raise NetworkRestoreError("历史拥塞算法不被当前内核提供，未升级内核或安装替代实现。")\n        self._check_persistence(candidate["files"])\n        changes = sum(before["sysctl"][key] != candidate["sysctl"][key] for key in SYSCTL_KEYS)\n        file_changes = [name for name in self.files if before["files"]["files"][name] != candidate["files"]["files"][name]]\n        summary = ("恢复 " + str(changes) + " 个受管运行值及 " + str(len(file_changes)) + " 份配置中的受管项；保留外来内容。",\n                   "默认 TCP 拥塞控制只影响新连接；default_qdisc 不替换现有接口队列。",\n                   "只恢复同 inode 自有 Swap 目标；不缩小、停用或删除任何在用交换区。")\n        return self.backup.RestorePlan(before, candidate, summary, identity)\n\n    @contextmanager\n    def lock(self):\n        # 与 RuntimeTransaction 使用同一业务 lease，先业务锁再 BackupStore\n        # 短时锁。这里不跨用户交互；确认前 prepare 不创建任何锁文件。\n        path = self.paths.at("/run/lock/reality-site-network-tune.lock")\n        _safe_parents(path)\n        key = str(path.absolute())\n        with _LOCKS_GUARD:\n            mutex = _LOCKS.setdefault(key, threading.RLock())\n        with mutex:\n            path.parent.mkdir(parents=True, exist_ok=True)\n            if path.is_symlink() or (path.exists() and not path.is_file()):\n                raise NetworkRestoreError("网络业务锁目标不安全。")\n            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)\n            try:\n                info = os.fstat(descriptor)\n                current = path.lstat()\n                if (info.st_uid != self.uid or info.st_nlink != 1 or not stat.S_ISREG(current.st_mode) or\n                        (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)):\n                    raise NetworkRestoreError("网络业务锁归属不安全。")\n                if fcntl:\n                    try:\n                        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)\n                    except OSError:\n                        raise NetworkRestoreError("已有网络测绘/恢复持有业务锁，未并行修改。") from None\n                self.locked = True\n                self.lease_identity = (info.st_dev, info.st_ino)\n                yield\n            finally:\n                self.locked = False\n                self.lease_identity = None\n                os.close(descriptor)\n\n    def _native_activate(self, descriptor_path):\n        self._require_native()\n        library = ctypes.CDLL(None, use_errno=True)\n        activate = library.swapon\n        activate.argtypes, activate.restype = (ctypes.c_char_p, ctypes.c_int), ctypes.c_int\n        if activate(os.fsencode(descriptor_path), 0) != 0:\n            raise NetworkRestoreError("原生 Swap 激活未成功；未回退命令、重发或删除文件。")\n\n    @contextmanager\n    def _held_swap(self, row):\n        name, expected = row["name"], row["file"]\n        path = self.paths.at(SWAP_DIRECTORY) / name\n        if self.swap_probe(name) != expected:\n            raise NetworkRestoreError("Swap 在激活前被替换。")\n        _safe_parents(path)\n        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))\n        try:\n            held = os.fstat(descriptor)\n            if (held.st_dev, held.st_ino, held.st_size) != (expected["device"], expected["inode"], expected["bytes"]):\n                raise NetworkRestoreError("Swap 打开后不再指向历史同 inode 文件。")\n            descriptor_path = "/proc/" + str(os.getpid()) + "/fd/" + str(descriptor)\n            # blkid 只探测持有 fd 的 TYPE/LABEL，不格式化、不相信历史命令。\n            checked = self.call(["blkid", "-p", "-o", "export", descriptor_path], check=False)\n            fields = {}\n            for line in checked.stdout.splitlines():\n                if "=" in line:\n                    key, value = line.split("=", 1)\n                    if key in fields:\n                        raise NetworkRestoreError("交换头探测结果重复，未激活。")\n                    fields[key] = value\n            if checked.returncode != 0 or fields.get("TYPE") != "swap" or fields.get("LABEL") != "reality-tune":\n                raise NetworkRestoreError("现有文件不是工具标签的有效交换区，未格式化或激活。")\n            if self.swap_probe(name) != expected:\n                raise NetworkRestoreError("交换头探测期间 Swap 路径发生变化。")\n            yield descriptor_path\n        finally:\n            os.close(descriptor)\n\n    def _activate_existing(self, row):\n        name, expected = row["name"], row["file"]\n        with self._held_swap(row) as descriptor_path:\n            # 单次原生调用；异常或超时结果未知时保留文件与 before 快照。\n            self.activator(descriptor_path)\n            if self.swap_probe(name) != expected:\n                raise NetworkRestoreError("Swap 激活后路径身份变化；保留文件等待原生核查。")\n            actual = {entry["path"]: entry for entry in self.active_swaps()}\n            native_path = SWAP_DIRECTORY + "/" + name\n            if native_path not in actual or actual[native_path]["size_bytes"] != row["size_bytes"]:\n                raise NetworkRestoreError("Swap 激活后的活动容量未读回一致；未重发激活。")\n\n    def apply(self, plan):\n        if not isinstance(plan, self.backup.RestorePlan):\n            raise NetworkRestoreError("恢复候选类型错误。")\n        self.validate(plan.before)\n        self.validate(plan.candidate)\n        self.native_guard()\n        if self.capture() != plan.before or self.identity() != plan.identity:\n            raise NetworkRestoreError("恢复应用前状态再次改变，未覆盖新配置。")\n        if plan.candidate["machine"] != plan.before["machine"] or plan.candidate["swap"]["foreign"] != plan.before["swap"]["foreign"]:\n            raise NetworkRestoreError("恢复候选试图改变实例或外来交换区。")\n        self.swap_preflight(plan.candidate["swap"], plan.before["swap"])\n        self._check_persistence(plan.candidate["files"])\n        loaded = False\n        algorithm = plan.candidate["sysctl"]["net.ipv4.tcp_congestion_control"]\n        if algorithm not in self.algorithms():\n            if algorithm != "bbr":\n                raise NetworkRestoreError("历史拥塞控制算法已经不可用。")\n            self.call(["modprobe", "tcp_bbr"])\n            loaded = True\n            if algorithm not in self.algorithms():\n                raise NetworkRestoreError("原生 BBR 模块加载后仍不可用；未重试或卸载其他模块。")\n        file_changes = [name for name in self.files if plan.before["files"]["files"][name] != plan.candidate["files"]["files"][name]]\n        if file_changes:\n            whitelist = {name: self.files[name] for name in file_changes}\n            subset = lambda snapshot: {"schema": 1, "kind": "files", "files": {name: snapshot["files"][name] for name in file_changes}}\n            self.backup.replace_files(subset(plan.candidate["files"]), whitelist,\n                expected=subset(plan.before["files"]), expected_uid=self.uid)\n        changed = []\n        for key in SYSCTL_KEYS:\n            previous, target = plan.before["sysctl"][key], plan.candidate["sysctl"][key]\n            if previous == target:\n                continue\n            if self.value(key, " ".join(self.call(["sysctl", "-n", key]).stdout.split())) != previous:\n                raise NetworkRestoreError("受管运行值在写入前被其他操作更新，未覆盖。")\n            self.call(["sysctl", "-w", key + "=" + target])\n            changed.append(key)\n            if self.value(key, " ".join(self.call(["sysctl", "-n", key]).stdout.split())) != target:\n                raise NetworkRestoreError("原生 sysctl 热加载未读回一致；未重发或回放旧全配置。")\n        current = {row["name"]: row for row in plan.before["swap"]["managed"]}\n        activated = []\n        for row in plan.candidate["swap"]["managed"]:\n            if row["active"] and not current.get(row["name"], {}).get("active", False):\n                self._activate_existing(row)\n                activated.append(row["name"])\n        return {"schema": 1, "kind": "network-tune-restore-result", "sysctl_keys": changed,\n                "files": file_changes, "swap_activated": activated, "loaded_native_bbr": loaded,\n                "default_congestion_control_for_new_connections": True, "existing_qdiscs_replaced": False}\n\n    def verify(self, plan, result):\n        _exact(result, ("schema", "kind", "sysctl_keys", "files", "swap_activated", "loaded_native_bbr",\n                       "default_congestion_control_for_new_connections", "existing_qdiscs_replaced"), "恢复核验结果")\n        if (type(result["schema"]) is not int or result["schema"] != 1 or result["kind"] != "network-tune-restore-result" or\n                result["default_congestion_control_for_new_connections"] is not True or\n                result["existing_qdiscs_replaced"] is not False or type(result["loaded_native_bbr"]) is not bool):\n            return False\n        expected_keys = [key for key in SYSCTL_KEYS if plan.before["sysctl"][key] != plan.candidate["sysctl"][key]]\n        expected_files = [name for name in self.files if plan.before["files"]["files"][name] != plan.candidate["files"]["files"][name]]\n        previous = {row["name"]: row for row in plan.before["swap"]["managed"]}\n        expected_swaps = [row["name"] for row in plan.candidate["swap"]["managed"] if row["active"] and not previous.get(row["name"], {}).get("active", False)]\n        if result["sysctl_keys"] != expected_keys or result["files"] != expected_files or result["swap_activated"] != expected_swaps:\n            return False\n        if self.capture() != plan.candidate:\n            return False\n        actual = self.identity()\n        expected = copy.deepcopy(plan.identity)\n        if result["loaded_native_bbr"]:\n            expected["available_algorithms"] = sorted(set(expected["available_algorithms"]) | {"bbr"})\n        return actual == expected\n\n\ndef register_handlers(registry, deployment, host, args):\n    """统一管理器入口；不允许同功能的重复注册覆盖已审查处理器。"""\n    handler = NetworkRestore(deployment, host, args)\n    registry.register(FEATURE, BACKUP_MODULE.RestoreHandler(handler.prepare, handler.apply, handler.verify, handler.lock))\n    return handler\n\n\ndef capture_payload(feature, deployment, host, args):\n    """供已确认的新网络操作保存修改前状态；纯读取，不启动测速或申请资源。"""\n    if feature != FEATURE:\n        raise NetworkRestoreError("该处理器只能捕获 network-tune 状态。")\n    return NetworkRestore(deployment, host, args).capture()\n'
GITHUB_IPV6_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""在真实配置来源中为三个 GitHub 主机名添加有限 IPv6 映射。\n\n这里不安装代理软件、不改 WARP、不改全局 DNS，也不关闭 HTTPS 校验。\n首选地址是 Danwin 官方发布的 TCP 透传入口与 GitHub 官方资产 IPv6；\nAPI 共享出口限额或连接失败时，仅为 api.github.com 显式查询固定\nDNS64 服务并验证有限 NAT64 候选。任何地址都必须完成 API、官方 raw\n脚本和 SHA256SUMS 的正常 TLS 验证，写入后再经系统 NSS 验证同一链路。\n\n映射备份只包含这三个域名的有限映射和本功能的取消状态；独立的\n候选目录备份只包含本机固定候选文件。恢复重新读取实际来源，保留\n其他域名、主机名、注释及管理员编辑，保留缓存原有到期时间；绝不把\n旧的 /etc/hosts 整文件覆盖回去，也不重新解析或验证候选目录中的地址。\n"""\nfrom __future__ import annotations\n\nfrom contextlib import contextmanager, nullcontext\nimport copy\nfrom dataclasses import dataclass\nimport datetime\nimport hashlib\nimport ipaddress\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport stat\nimport subprocess\nimport tempfile\nimport time\nfrom urllib.parse import urlsplit\n\nBACKUP_MODULE = globals().get("BACKUP_MODULE")\nFEATURE = "github-ipv6"\nOWNER = "reality-site-setup-github-ipv6"\nSCHEMA = 2\nLEGACY_SCHEMA = 1\nMAX_FILE = 1024 * 1024\nDOMAINS = ("api.github.com", "github.com", "release-assets.githubusercontent.com")\nMAPPINGS = (\n    ("api.github.com", "2a01:4f8:c010:d56::3"),\n    ("github.com", "2a01:4f8:c010:d56::2"),\n    ("release-assets.githubusercontent.com", "2606:50c0:8000::133"),\n)\nAPI = "https://api.github.com/repos/alireza0/s-ui/releases/latest"\nRAW = "https://raw.githubusercontent.com/alireza0/s-ui/main/install.sh"\nMARKER = "__REALITY_GITHUB_CURL_RESULT_4ab1893e__"\nPRIVATE_STATUSES = frozenset(("active", "disabled", "pending", "failed"))\nSTAGES = {"api": "S-UI 版本 API", "checksum": "发布校验和下载", "raw": "官方安装脚本"}\nSAFE_HEADERS = frozenset(("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset",\n                          "x-ratelimit-resource", "x-github-request-id", "retry-after",\n                          "cf-ray", "cf-mitigated"))\n# 官方服务清单只保存成候选目录，不把 DNS64 设成系统 DNS，也不把\n# 同一域名的所有地址堆进 hosts。多个解析器可能返回同一 NAT64 网关。\n# 来源：https://nat64.net/public-providers 及其链接的官方技术说明。\nDNS64_SERVERS = ("2a01:4ff:f0:9876::1", "2a00:1098:2c::1", "2a01:4f9:c010:3f02::1",\n                 "2a00:1098:2b::1", "2a01:4f8:c2c:123f::1")\nSTATIC_NAT64_PREFIXES = tuple(ipaddress.IPv6Network(value) for value in (\n    "2a00:1098:2b::/96", "2a00:1098:2c:1::/96",\n    "2a01:4f8:c2c:123f:64::/96", "2a01:4f9:c010:3f02:64::/96"))\n# 保留 1.9.1 已核验并可能存在于回执/备份的 DNS64 动态前缀，再增加\n# 官方提供的静态前缀。只接受其中内嵌公网 IPv4 的 API 地址。\nNAT64_PREFIXES = tuple(ipaddress.IPv6Network(value) for value in (\n    "2a00:1098:2b::1:0:0/96", "2a00:1098:2c::5:0:0/96", "2a01:4f8:c2c:123f:64:5::/96")) + STATIC_NAT64_PREFIXES\n# 每个查询和 HTTPS 请求都有独立时间预算，备用总次数也必须有限，\n# 避免故障服务返回大量地址时把一个菜单动作拖成长时间无反馈的重试。\nMAX_FALLBACK_ATTEMPTS = 6\nPOOL_SCHEMA = 1\nPOOL_BACKUP_KIND = "github-candidate-pool"\nMAX_POOL_CANDIDATES = 32\nMAX_CACHE_TTL = 300\nPOOL_SOURCES = ("https://danwin1210.de/github-ipv6-proxy.php",\n                "https://nat64.net/public-providers", "https://v6tools.kasperd.dk/nat64handoff/service",\n                "https://www.nat64.net", "http://www.trex.fi/2011/dns64.html",\n                "https://level66.services/services/nat64/", "https://www.ztvi.org/posts/nat64-service/",\n                "https://developers.google.com/speed/public-dns/docs/dns64",\n                "https://developers.cloudflare.com/1.1.1.1/ipv6-networks/")\n# 页面上公布的服务目录与当前经过限制的运行入口分开保存。此前只保存\n# nat64.net 自身的五个解析器，遗漏了它在 providers 页面列出的其他服务。\n# 完整目录不等于全部服务都可从本 VPS 使用，更不能将 DNS-only 解析器\n# 返回的 64:ff9b::/96 当成已经存在的公网 NAT64 网关。\nPROVIDER_SERVICES = (\n    {"provider": "nat64.net", "source": "https://nat64.net/public-providers",\n     "dns64_addresses": list(DNS64_SERVERS), "dns64_hostnames": [],\n     "nat64_prefixes": [str(value) for value in STATIC_NAT64_PREFIXES],\n     "nat64_scope": None, "dynamic_prefix": True, "public_nat64": True,\n     "requires_own_nat64": False, "fallback_enabled": True},\n    {"provider": "Trex", "source": "http://www.trex.fi/2011/dns64.html",\n     "dns64_addresses": ["2001:67c:2b0::4", "2001:67c:2b0::6"], "dns64_hostnames": ["dns64.trex.fi"],\n     "nat64_prefixes": [], "nat64_scope": "2001:67c:2b0::/48",\n     "dynamic_prefix": True, "public_nat64": True,\n     "requires_own_nat64": False, "fallback_enabled": False},\n    {"provider": "level66", "source": "https://level66.services/services/nat64/",\n     "dns64_addresses": ["2001:67c:2960::64", "2001:67c:2960::6464"], "dns64_hostnames": [],\n     "nat64_prefixes": ["2001:67c:2960:6464::/96"], "nat64_scope": None,\n     "dynamic_prefix": False, "public_nat64": True,\n     "requires_own_nat64": False, "fallback_enabled": False},\n    {"provider": "ZTVI.org", "source": "https://www.ztvi.org/posts/nat64-service/",\n     "dns64_addresses": [],\n     "dns64_hostnames": ["dns64.fm2.ztvi.org", "dns64.abq.ztvi.org", "dns64.cmi.ztvil.org"],\n     "nat64_prefixes": [], "nat64_scope": None,\n     "dynamic_prefix": True, "public_nat64": True,\n     "requires_own_nat64": False, "fallback_enabled": False},\n    {"provider": "Google", "source": "https://developers.google.com/speed/public-dns/docs/dns64",\n     "dns64_addresses": ["2001:4860:4860::64", "2001:4860:4860::6464"], "dns64_hostnames": [],\n     "nat64_prefixes": ["64:ff9b::/96"], "nat64_scope": None,\n     "dynamic_prefix": False, "public_nat64": False,\n     "requires_own_nat64": True, "fallback_enabled": False},\n    {"provider": "Cloudflare", "source": "https://developers.cloudflare.com/1.1.1.1/ipv6-networks/",\n     "dns64_addresses": ["2606:4700:4700::6400", "2606:4700:4700::64"], "dns64_hostnames": [],\n     "nat64_prefixes": ["64:ff9b::/96"], "nat64_scope": None,\n     "dynamic_prefix": False, "public_nat64": False,\n     "requires_own_nat64": True, "fallback_enabled": False},\n)\n# ZTVI 页面只发布主机名，没有稳定的 IPv6 地址或 NAT64 /96。上面的\n# cmi.ztvil.org 保留原页面拼写，仅作为目录资料；不替作者猜测更正，\n# 不把本机临时解析结果永久硬编码，也不向未核验主机发送备用查询。\n# Danwin 页面公布的所有地址及别名也完整保存，但 hosts 仍只处理\n# DOMAINS 中原先获授权的三个主机，防止目录补齐扩大系统修改范围。\nDANWIN_SERVICE_MAPPINGS = (\n    {"address": "2a01:4f8:c010:d56::2", "hosts": ["github.com"]},\n    {"address": "2a01:4f8:c010:d56::3", "hosts": ["api.github.com"]},\n    {"address": "2a01:4f8:c010:d56::4", "hosts": ["codeload.github.com"]},\n    {"address": "2a01:4f8:c010:d56::6", "hosts": ["ghcr.io"]},\n    {"address": "2a01:4f8:c010:d56::7",\n     "hosts": ["pkg.github.com", "npm.pkg.github.com", "maven.pkg.github.com", "nuget.pkg.github.com",\n               "rubygems.pkg.github.com"]},\n    {"address": "2a01:4f8:c010:d56::8", "hosts": ["uploads.github.com"]},\n    {"address": "2606:50c0:8000::133",\n     "hosts": ["objects.githubusercontent.com", "www.objects.githubusercontent.com",\n               "release-assets.githubusercontent.com", "gist.githubusercontent.com",\n               "repository-images.githubusercontent.com", "camo.githubusercontent.com",\n               "private-user-images.githubusercontent.com", "avatars0.githubusercontent.com",\n               "avatars1.githubusercontent.com", "avatars2.githubusercontent.com", "avatars3.githubusercontent.com",\n               "cloud.githubusercontent.com", "desktop.githubusercontent.com", "support.github.com"]},\n    {"address": "2606:50c0:8000::154",\n     "hosts": ["support-assets.githubassets.com", "opengraph.githubassets.com",\n               "github-registry-files.githubusercontent.com", "github-cloud.githubusercontent.com"]},\n)\nLEGACY_CATALOGUE_KEYS = frozenset(("sources", "dns64_servers", "static_nat64_prefixes",\n                                  "accepted_nat64_prefixes", "danwin_mappings", "domains"))\n\n\ndef candidate_catalogue():\n    """保存全部官方资料；固定运行白名单与资料目录分别明确标注。\n\n    DNS64 地址全部列在 dns64_servers；只有当前受限且已接入验证流程的\n    解析器属于 fallback_dns64_servers。providers 保留 DNS-only、动态\n    服务和原官方主机名，不能因保存这些资料而自动扩大运行查询范围。\n    """\n    providers = copy.deepcopy(list(PROVIDER_SERVICES))\n    all_dns64 = list(dict.fromkeys(address for provider in providers for address in provider["dns64_addresses"]))\n    public_prefixes = list(dict.fromkeys(prefix for provider in providers if provider["public_nat64"]\n                                       for prefix in provider["nat64_prefixes"]))\n    return {"sources": list(POOL_SOURCES), "dns64_servers": all_dns64,\n            "static_nat64_prefixes": public_prefixes,\n            "accepted_nat64_prefixes": [str(value) for value in NAT64_PREFIXES],\n            "danwin_mappings": enabled_entries(), "domains": list(DOMAINS),\n            "fallback_dns64_servers": list(DNS64_SERVERS), "provider_services": providers,\n            "danwin_service_mappings": copy.deepcopy(list(DANWIN_SERVICE_MAPPINGS))}\n\n\ndef validate_pool_catalogue(value):\n    """只迁移官方有限目录的旧子集，未知 DNS、前缀或域名仍拒绝。\n\n    旧目录允许缺少后来增加的已知项；它不能指定额外查询服务，也不能\n    修改三个受管域名或 Danwin 映射。归一只发生在内存，确认前不落盘。\n    """\n    current = candidate_catalogue()\n    if (not isinstance(value, dict) or not LEGACY_CATALOGUE_KEYS <= set(value) or\n            not set(value) <= set(current) or\n            value["domains"] != current["domains"] or\n            value["danwin_mappings"] != current["danwin_mappings"]):\n        raise GitHubIPv6Error("GitHub 候选配置与固定服务目录不兼容。")\n    for key in ("sources", "dns64_servers", "static_nat64_prefixes", "accepted_nat64_prefixes"):\n        rows = value[key]\n        if (not isinstance(rows, list) or not all(isinstance(row, str) for row in rows) or\n                len(rows) > len(current[key]) or len(set(rows)) != len(rows) or\n                any(row not in current[key] for row in rows) or\n                (key in ("sources", "dns64_servers") and not rows)):\n            raise GitHubIPv6Error("GitHub 候选配置与固定服务目录不兼容。")\n    # schema 1 的既有六字段目录/备份继续可读和原样恢复；新增的服务\n    # 能力表若存在则必须与固定目录完全一致，不能用编辑 metadata 的方式\n    # 将 DNS-only 服务伪装成可用 NAT64 或扩张运行白名单。\n    for key in ("fallback_dns64_servers", "provider_services", "danwin_service_mappings"):\n        if key in value and _canonical(value[key]) != _canonical(current[key]):\n            raise GitHubIPv6Error("GitHub 候选配置与固定服务目录不兼容。")\n    return copy.deepcopy(value)\n\n\ndef validate_pool_value(saved, machine):\n    """校验私有目录/缓存和有限恢复 payload，共用相同的域名及地址边界。"""\n    keys = {"owner", "schema", "machine", "catalogue", "candidates", "failures", "last_success"}\n    if (not isinstance(saved, dict) or set(saved) != keys or saved["owner"] != OWNER or\n            type(saved["schema"]) is not int or saved["schema"] != POOL_SCHEMA or\n            saved["machine"] != machine or not isinstance(saved["candidates"], list) or\n            len(saved["candidates"]) > MAX_POOL_CANDIDATES or\n            not isinstance(saved["failures"], dict) or len(saved["failures"]) > MAX_POOL_CANDIDATES + 1):\n        raise GitHubIPv6Error("GitHub 候选配置与本机或固定服务目录不兼容。")\n    validate_pool_catalogue(saved["catalogue"])\n    now = int(time.time())\n    for row in saved["candidates"]:\n        if (not isinstance(row, dict) or set(row) != {"address", "provider", "expires_at"} or\n                not approved_api_address(row.get("address", "")) or row["address"] == MAPPINGS[0][1] or\n                row["provider"] not in DNS64_SERVERS or type(row["expires_at"]) is not int or\n                not 0 <= row["expires_at"] <= now + MAX_CACHE_TTL):\n            raise GitHubIPv6Error("GitHub 候选缓存包含未知地址、解析器或有效期。")\n    if len({row["address"] for row in saved["candidates"]}) != len(saved["candidates"]):\n        raise GitHubIPv6Error("GitHub 候选缓存的地址重复。")\n    for address, row in saved["failures"].items():\n        if (not approved_api_address(address) or not isinstance(row, dict) or\n                set(row) != {"retry_at", "http_status", "curl_status", "ssl_verify_result"} or\n                type(row["retry_at"]) is not int or not 0 <= row["retry_at"] <= now + 3600 or\n                any(value is not None and (type(value) is not int or value < 0 or value > 99999)\n                    for key, value in row.items() if key != "retry_at")):\n            raise GitHubIPv6Error("GitHub 候选失败记录包含未知字段。")\n    if saved["last_success"] is not None and not approved_api_address(saved["last_success"]):\n        raise GitHubIPv6Error("GitHub 候选的上次成功地址无效。")\n    return copy.deepcopy(saved)\n\n\ndef dns64_answer(output):\n    """读取有 TTL 的有限 DNS 答案，缓存不超过实际 TTL 或五分钟。\n\n    不用 +short 猜测过期时间；只沿 api.github.com 的有限 CNAME 链接受\n    AAAA。非公网 IPv4、未知前缀和不属于本查询的记录不能进入候选池。\n    """\n    if not isinstance(output, str) or len(output) > 4096:\n        return []\n    lines = [line.strip() for line in output.splitlines() if line.strip()]\n    if len(lines) > 12:\n        return []\n    known, records, cname_ttl = {"api.github.com"}, [], MAX_CACHE_TTL\n    for line in lines:\n        fields = line.split()\n        if len(fields) != 5 or fields[2] != "IN" or not fields[1].isdigit():\n            return []\n        name, ttl, _, kind, value = fields\n        ttl = min(int(ttl), MAX_CACHE_TTL)\n        name = name.rstrip(".").lower()\n        if name not in known or ttl <= 0:\n            continue\n        if kind == "CNAME":\n            target = value.rstrip(".").lower()\n            if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", target):\n                return []\n            known.add(target)\n            cname_ttl = min(cname_ttl, ttl)\n        elif kind == "AAAA":\n            try:\n                address = str(ipaddress.IPv6Address(value))\n            except ValueError:\n                return []\n            if address == MAPPINGS[0][1] or not approved_api_address(address):\n                return []\n            records.append((address, min(ttl, cname_ttl)))\n    return records\n\n\ndef gateway_group(value):\n    """按转换网关而非 DNS64 地址区分额度；相同 /64 的旧/新前缀归一。\n\n    这只是保守去重，不承诺不同组一定使用不同 GitHub 配额出口。\n    同组的多个目标 IPv4 不会在一次菜单动作中反复试探已耗尽额度。\n    """\n    if value == MAPPINGS[0][1]:\n        return "danwin-api"\n    address = ipaddress.IPv6Address(value)\n    for index, group in enumerate(("nat64-amsterdam", "nat64-london", "nat64-nuremberg")):\n        if address in NAT64_PREFIXES[index] or address in STATIC_NAT64_PREFIXES[index]:\n            return group\n    if address in STATIC_NAT64_PREFIXES[3]:\n        return "nat64-helsinki"\n    return str(ipaddress.IPv6Network((int(address), 64), strict=False))\n\n\nclass GitHubIPv6Error(RuntimeError):\n    """配置身份或连通性未确认；调用方应保留原配置，不猜测成功。"""\n\n    def __init__(self, message, *, diagnostic=None):\n        super().__init__(message)\n        # 仅由下面的固定字段生成器填写；不附原始 body/header/签名 URL。\n        self.diagnostic = diagnostic\n\n\ndef http_parts(output):\n    """解析 curl --include 的有限响应头块，只返回最终响应的允许字段。\n\n    重定向 Location、Set-Cookie、Authorization 及其他头不会进入返回\n    状态。解析仅处理请求结果文本，绝不执行服务器给出的内容。\n    """\n    body = output\n    final_status, selected = None, {}\n    count, header_bytes = 0, 0\n    while body.startswith("HTTP/"):\n        match = re.search(r"\\r?\\n\\r?\\n", body)\n        if match is None:\n            raise GitHubIPv6Error("GitHub 验证的 HTTP 响应头不完整。")\n        block, body = body[:match.start()], body[match.end():]\n        count += 1\n        header_bytes += len(block.encode("utf-8"))\n        if count > 8 or header_bytes > 65536:\n            raise GitHubIPv6Error("GitHub HTTP 响应头超出有限预算。")\n        lines = block.splitlines()\n        status = re.fullmatch(r"HTTP/(?:1\\.[01]|2(?:\\.\\d)?|3(?:\\.\\d)?) ([1-5][0-9]{2})(?: [^\\r\\n]*)?",\n                              lines[0])\n        if status is None:\n            raise GitHubIPv6Error("GitHub HTTP 状态行格式无效。")\n        final_status = int(status[1])\n        values = {}\n        for line in lines[1:]:\n            name, separator, value = line.partition(":")\n            name = name.strip().lower()\n            if separator and name in SAFE_HEADERS:\n                values.setdefault(name, set()).add(value.strip())\n        selected = {}\n        for name, alternatives in values.items():\n            if len(alternatives) != 1:\n                continue\n            value = next(iter(alternatives))\n            if name in ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset", "retry-after"):\n                valid = re.fullmatch(r"[0-9]{1,20}", value)\n            else:\n                valid = re.fullmatch(r"[A-Za-z0-9:._-]{1,120}", value)\n            if valid:\n                selected[name] = value\n    return body, final_status, selected\n\n\ndef failure_diagnostic(stage, code, *, http=None, headers=None, ssl=None):\n    """错误展示只包含有限阶段、状态及公开的 GitHub 限额/请求编号。"""\n    if stage not in STAGES:\n        raise GitHubIPv6Error("未知的 GitHub 验证阶段，未发起请求。")\n    headers = {name: value for name, value in (headers or {}).items() if name in SAFE_HEADERS}\n    diagnostic = {"stage": stage, "curl_status": code, "http_status": http,\n                  "ssl_verify_result": ssl, "headers": headers}\n    parts = ["阶段：" + STAGES[stage]]\n    parts.append("HTTP " + str(http) if http is not None else "未获得完整 HTTP 响应")\n    if code is not None:\n        parts.append("curl 状态 " + str(code))\n    if ssl not in (None, 0):\n        parts.append("TLS 校验状态 " + str(ssl))\n    if stage == "api":\n        labels = (("x-ratelimit-remaining", "API 剩余额度"),\n                  ("x-ratelimit-reset", "API 重置时间（Unix 秒）"),\n                  ("retry-after", "建议等待秒数"),\n                  ("x-github-request-id", "GitHub 请求 ID"))\n        for name, label in labels:\n            if name in headers:\n                parts.append(label + "：" + headers[name])\n        if http in (403, 429) and headers.get("x-ratelimit-remaining") == "0":\n            parts.append("官方 API 额度已耗尽")\n    if headers.get("cf-mitigated") == "challenge":\n        parts.append("响应包含 Cloudflare challenge 标记")\n    return GitHubIPv6Error("官方 GitHub IPv6 HTTPS 验证失败（" + "；".join(parts) +\n                          "），原配置保持。", diagnostic=diagnostic)\n\n\ndef _canonical(value):\n    return (json.dumps(value, ensure_ascii=False, sort_keys=True,\n                       separators=(",", ":"), allow_nan=False) + "\\n").encode("utf-8")\n\n\ndef _hash(value):\n    return hashlib.sha256(_canonical(value)).hexdigest()\n\n\ndef _name(value):\n    return value.lower().rstrip(".") if isinstance(value, str) else ""\n\n\ndef _rows(text):\n    """仅识别 hosts 的地址和域名字段；不解析或执行模板中的其他内容。"""\n    if not isinstance(text, str) or "\\x00" in text:\n        raise GitHubIPv6Error("hosts 来源必须为无 NUL 的 UTF-8 文本。")\n    result = []\n    for line in text.splitlines(keepends=True):\n        body = line.split("#", 1)[0]\n        tokens = list(re.finditer(r"\\S+", body))\n        selected = [token for token in tokens[1:] if _name(token.group()) in DOMAINS]\n        if not selected:\n            result.append((line, tokens, ()))\n            continue\n        try:\n            address = str(ipaddress.ip_address(tokens[0].group()))\n        except (IndexError, ValueError) as error:\n            raise GitHubIPv6Error("GitHub 域名所在 hosts 行的 IP 格式错误，未覆盖。") from error\n        result.append((line, tokens, tuple((token, address) for token in selected)))\n    return result\n\n\ndef projection(text):\n    """保存每行的有限地址/域名关系及顺序，不保存可回放的任意路径。"""\n    entries = []\n    for _, _, selected in _rows(text):\n        if selected:\n            entries.append({"address": selected[0][1],\n                            "hosts": [_name(token.group()) for token, _ in selected]})\n    return entries\n\n\ndef validate_entries(entries):\n    if not isinstance(entries, list) or len(entries) > 128:\n        raise GitHubIPv6Error("GitHub 映射备份结构或数量无效。")\n    for row in entries:\n        if not isinstance(row, dict) or set(row) != {"address", "hosts"}:\n            raise GitHubIPv6Error("GitHub 映射只允许 address/hosts 字段。")\n        try:\n            address = str(ipaddress.ip_address(row["address"]))\n        except (ValueError, TypeError) as error:\n            raise GitHubIPv6Error("备份地址不是有效 IP。") from error\n        if address != row["address"] or (not isinstance(row["hosts"], list) or\n                not 1 <= len(row["hosts"]) <= 16 or\n                any(name not in DOMAINS for name in row["hosts"])):\n            raise GitHubIPv6Error("备份只允许三个明确 GitHub 主机名及规范 IP。")\n    return copy.deepcopy(entries)\n\n\ndef enabled_entries():\n    return [{"address": address, "hosts": [name]} for name, address in MAPPINGS]\n\n\ndef approved_api_address(value):\n    if not isinstance(value, str):\n        return False\n    try:\n        address = ipaddress.ip_address(value)\n    except ValueError:\n        return False\n    if address.version != 6 or str(address) != value:\n        return False\n    if str(address) == MAPPINGS[0][1]:\n        return True\n    return (any(address in prefix for prefix in NAT64_PREFIXES) and\n            ipaddress.IPv4Address(int(address) & 0xffffffff).is_global)\n\n\ndef validate_active(entries):\n    """安装态只允许 API 的受信备用前缀；另两个域名的入口保持固定。"""\n    entries = validate_entries(entries)\n    if (len(entries) != len(DOMAINS) or\n            any(row["hosts"] != [name] for row, name in zip(entries, DOMAINS)) or\n            not approved_api_address(entries[0]["address"]) or\n            entries[1:] != enabled_entries()[1:]):\n        raise GitHubIPv6Error("GitHub 安装态不在有限 API/固定下载入口范围内。")\n    return entries\n\n\ndef patch_projection(text, entries):\n    """从当前文件移走三个受管域名，再追加有限候选，其他别名原位保留。\n\n    同一行若包含主机名或其他别名，只移除目标域名的 token；若一行仅\n    包含目标域名则保留它的注释。取消和恢复不需要原文件仍保持相同\n    格式，也不会把管理员后来添加的普通域名删除。\n    """\n    entries = validate_entries(entries)\n    if projection(text) == entries:\n        return text\n    output = []\n    for line, tokens, selected in _rows(text):\n        if not selected:\n            output.append(line)\n            continue\n        indices = {token.start() for token, _ in selected}\n        other_hosts = [token for token in tokens[1:] if token.start() not in indices]\n        if not other_hosts:\n            comment_at = line.find("#")\n            if comment_at >= 0:\n                output.append(line[:len(line) - len(line.lstrip())] + line[comment_at:])\n            continue\n        # 删除每个目标 token 以及紧随它的空白；倒序编辑不移动前方索引。\n        edits = []\n        body_end = line.find("#")\n        if body_end < 0:\n            body_end = len(line.rstrip("\\r\\n"))\n        for token, _ in selected:\n            end = token.end()\n            while end < body_end and line[end] in " \\t":\n                end += 1\n            start = token.start()\n            if end == token.end() and start > 0 and line[start - 1] in " \\t":\n                start -= 1\n            edits.append((start, end))\n        for start, end in sorted(edits, reverse=True):\n            line = line[:start] + line[end:]\n        output.append(line)\n    base = "".join(output)\n    if entries and base and not base.endswith(("\\n", "\\r")):\n        base += "\\n"\n    base += "".join(row["address"] + " " + " ".join(row["hosts"]) + "\\n" for row in entries)\n    if projection(base) != entries:\n        raise GitHubIPv6Error("有限 hosts 候选的域名关系未读回一致。")\n    return base\n\n\ndef read_source(path, *, optional=False, private=False):\n    """不跟随链接，有限读取；身份含 inode、原始字节 SHA 和权限，供 CAS。"""\n    path = Path(path)\n    for parent in path.parents:\n        if parent.is_symlink():\n            raise GitHubIPv6Error("GitHub 配置来源的父目录包含符号链接。")\n    try:\n        before = path.lstat()\n    except FileNotFoundError:\n        if optional:\n            return None, {"absent": True}\n        raise GitHubIPv6Error("GitHub 配置来源不存在：" + str(path))\n    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != 0 or\n            before.st_size > MAX_FILE or (os.name != "nt" and\n            (stat.S_IMODE(before.st_mode) & 0o022 or\n             (private and stat.S_IMODE(before.st_mode) != 0o600)))):\n        raise GitHubIPv6Error("GitHub 配置来源须为 root 管理的受限普通文件。")\n    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))\n    try:\n        opened = os.fstat(descriptor)\n        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):\n            raise GitHubIPv6Error("GitHub 来源在打开期间改变。")\n        with os.fdopen(descriptor, "rb", closefd=False) as stream:\n            raw = stream.read(MAX_FILE + 1)\n        after = path.lstat()\n        identity = lambda value: (value.st_dev, value.st_ino, value.st_size,\n                                  value.st_mtime_ns, value.st_ctime_ns,\n                                  value.st_uid, value.st_gid, stat.S_IMODE(value.st_mode))\n        if len(raw) > MAX_FILE or identity(before) != identity(after):\n            raise GitHubIPv6Error("GitHub 来源在读取期间改变。")\n    finally:\n        os.close(descriptor)\n    try:\n        text = raw.decode("utf-8")\n    except UnicodeDecodeError as error:\n        raise GitHubIPv6Error("GitHub 配置来源不是 UTF-8。") from error\n    return text, {"device": before.st_dev, "inode": before.st_ino,\n                  "bytes": len(raw), "mtime_ns": before.st_mtime_ns,\n                  "ctime_ns": before.st_ctime_ns, "uid": before.st_uid,\n                  "gid": before.st_gid, "mode": stat.S_IMODE(before.st_mode),\n                  "sha256": hashlib.sha256(raw).hexdigest()}\n\n\ndef _cloud_option(text):\n    """Cloud-init 的根级标量按配置文件顺序合并；复杂表达式明确拒绝。"""\n    if re.search(r"^<<:", text, re.M):\n        raise GitHubIPv6Error("Cloud-init 根级 YAML 合并会隐藏 hosts 来源，未猜测。")\n    pattern = r"""^(?:manage_etc_hosts|\'manage_etc_hosts\'|"manage_etc_hosts")[ \\t]*:[ \\t]*([^#\\r\\n]*)(?:#.*)?$"""\n    matches = re.findall(pattern, text, re.M)\n    if len(matches) > 1:\n        raise GitHubIPv6Error("Cloud-init 的 manage_etc_hosts 根键重复。")\n    if not matches:\n        # YAML 流式根、嵌套或其他不支持表达不能被当作“没有来源”。\n        uncommented = "\\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))\n        if re.search(r"""(?:manage_etc_hosts|\'manage_etc_hosts\'|"manage_etc_hosts")[ \\t]*:""", uncommented):\n            raise GitHubIPv6Error("Cloud-init hosts 键不在明确的根级标量格式，未猜测。")\n        return None\n    value = matches[0].strip().lower()\n    if value in ("\'localhost\'", \'"localhost"\'):\n        return "localhost"\n    if value in ("false", "no", "off", "0"):\n        return False\n    if value in ("true", "yes", "on", "1"):\n        return True\n    if value == "localhost":\n        return "localhost"\n    raise GitHubIPv6Error("Cloud-init hosts 来源不是受支持的明确标量，未猜测。")\n\n\ndef validate_receipt_state(value, roles, *, legacy=False):\n    keys = {"enabled", "before"} if legacy else {"enabled", "before", "active"}\n    if not isinstance(value, dict) or set(value) != keys or type(value["enabled"]) is not bool:\n        raise GitHubIPv6Error("GitHub 取消状态结构不兼容。")\n    if value["enabled"]:\n        if not isinstance(value["before"], dict) or set(value["before"]) != set(roles):\n            raise GitHubIPv6Error("GitHub 取消状态的来源集合不一致。")\n        before = {role: validate_entries(entries) for role, entries in value["before"].items()}\n        # 旧版没有显式安装态，仅能推导当时固定的 Danwin 组，不能把\n        # 当前未知的 hosts 投影误认成旧版已受管的安装结果。\n        active = enabled_entries() if legacy else validate_active(value["active"])\n    elif value["before"] is None:\n        before = None\n        active = None\n        if not legacy and value["active"] is not None:\n            raise GitHubIPv6Error("关闭状态不得带入安装态地址。")\n    else:\n        raise GitHubIPv6Error("关闭状态不得带入旧取消目标。")\n    return {"enabled": value["enabled"], "before": before, "active": active}\n\n\ndef canonical_enabled(payload):\n    return payload["state"]["enabled"] and all(\n        rows == payload["state"]["active"] for rows in payload["mappings"].values())\n\n\n@dataclass\nclass Plan:\n    before: dict\n    candidate: dict\n    sources: dict\n    identity: dict\n    receipt_before: dict | None\n\n    def fingerprint(self):\n        return _hash({"before": self.before, "candidate": self.candidate,\n                      "identity": self.identity, "receipt_before": self.receipt_before})\n\n\n@dataclass(frozen=True)\nclass PoolPlan:\n    before: dict\n    candidate: dict\n    identity: dict\n    original_text: str | None\n\n\nclass GitHubIPv6Manager:\n    def __init__(self, deployment, host, *, backup_store=None):\n        self.deployment, self.host = deployment, host\n        self.paths, self.run = deployment.paths, deployment.run\n        self.store = backup_store\n        self.receipt = self.paths.at("/var/lib/reality-site/github-ipv6.json")\n        self.pool_path = self.paths.at("/var/lib/reality-site/github-ipv6-candidates.json")\n        self.lock_path = self.paths.at("/run/lock/reality-site-github-ipv6.lock")\n        self.dependencies_changed = False\n        self.pool_work = None\n        self.pool_identity = None\n        self.pool_snapshot = None\n\n    def say(self, value):\n        self.host.say(value)\n\n    def candidate_pool(self):\n        """缓存仅影响确认前择址，不参与 apply/verify/restore 的固定目标。\n\n        官方旧目录子集只在内存补齐。明确开启后才能写完整目录；损坏、\n        未知服务或其他 VPS 的配置仍停止，不能借迁移扩大查询范围。\n        """\n        if self.pool_work is not None:\n            return self.pool_work\n        before, identity, text = self.capture_pool()\n        machine = before["machine"]\n        self.pool_snapshot = (before, identity, text)\n        self.pool_identity = identity["pool"]\n        pool = {"owner": OWNER, "schema": POOL_SCHEMA, "machine": machine,\n                "catalogue": candidate_catalogue(), "candidates": [], "failures": {},\n                "last_success": None}\n        if before["pool"] is not None:\n            pool = copy.deepcopy(before["pool"])\n            pool["catalogue"] = candidate_catalogue()\n        self.pool_work = pool\n        return pool\n\n    def capture_pool(self):\n        """固定候选路径与 machine-id 的只读快照，不创建文件或目录。"""\n        machine_text, machine_identity = read_source(self.paths.at("/etc/machine-id"))\n        machine_value = machine_text.strip()\n        if not re.fullmatch(r"[0-9a-f]{32}", machine_value) or machine_value == "0" * 32:\n            raise GitHubIPv6Error("本机 machine-id 缺失或无效，无法绑定候选配置。")\n        machine = hashlib.sha256(machine_value.encode("ascii")).hexdigest()\n        text, pool_identity = read_source(self.pool_path, optional=True, private=True)\n        pool = None\n        if text is not None:\n            try:\n                pool = validate_pool_value(json.loads(text), machine)\n            except ValueError as error:\n                raise GitHubIPv6Error("GitHub 候选配置不是有效 JSON，未使用未知缓存。") from error\n        payload = {"owner": OWNER, "schema": POOL_SCHEMA, "kind": POOL_BACKUP_KIND,\n                   "machine": machine, "pool": pool}\n        return payload, {"machine": machine_identity, "pool": pool_identity}, text\n\n    def needs_pool_catalogue(self):\n        self.candidate_pool()\n        saved = self.pool_snapshot[0]["pool"]\n        return saved is None or saved["catalogue"] != candidate_catalogue()\n\n    def prepare_pool_update(self, active):\n        """hosts 有效时，目录缺失/旧也属于实际配置变更，单独确认及备份。"""\n        active = validate_active(active)\n        pool = copy.deepcopy(self.candidate_pool())\n        pool["last_success"] = active[0]["address"]\n        before, identity, text = self.pool_snapshot\n        candidate = copy.deepcopy(before)\n        candidate["pool"] = validate_pool_value(pool, before["machine"])\n        return PoolPlan(copy.deepcopy(before), candidate, copy.deepcopy(identity), text)\n\n    def validate_pool_payload(self, payload):\n        if (not isinstance(payload, dict) or set(payload) != {"owner", "schema", "kind", "machine", "pool"} or\n                payload["owner"] != OWNER or type(payload["schema"]) is not int or\n                payload["schema"] != POOL_SCHEMA or payload["kind"] != POOL_BACKUP_KIND or\n                not isinstance(payload["machine"], str) or not re.fullmatch(r"[0-9a-f]{64}", payload["machine"])):\n            raise GitHubIPv6Error("GitHub 候选目录备份不在固定配置范围内。")\n        result = copy.deepcopy(payload)\n        if result["pool"] is not None:\n            result["pool"] = validate_pool_value(result["pool"], result["machine"])\n        return result\n\n    def prepare_pool_restore(self, payload):\n        before, identity, text = self.capture_pool()\n        candidate = self.validate_pool_payload(payload)\n        if candidate["machine"] != before["machine"]:\n            raise GitHubIPv6Error("GitHub 候选目录备份属于不同的 VPS。")\n        return PoolPlan(before, candidate, identity, text)\n\n    def assert_pool_current(self, plan=None):\n        """目录事务核对计划；无变化分支也核对本轮初始目录及机器身份。"""\n        if plan is None:\n            self.candidate_pool()\n            expected, expected_identity, _ = self.pool_snapshot\n        else:\n            expected, expected_identity = plan.before, plan.identity\n        before, identity, _ = self.capture_pool()\n        if before != expected or identity != expected_identity:\n            raise GitHubIPv6Error("确认期间候选配置或 machine-id 已改变，未覆盖。")\n\n    def remember_failure(self, address, error):\n        pool, now = self.candidate_pool(), int(time.time())\n        diagnostic = getattr(error, "diagnostic", None) or {}\n        http = diagnostic.get("http_status")\n        # 明确额度重置时间才使用它；不盲信任极远时间或服务器任意文本。\n        retry = now + (60 if http in (403, 429) else 30)\n        reset = diagnostic.get("headers", {}).get("x-ratelimit-reset")\n        if http in (403, 429) and isinstance(reset, str) and reset.isdigit():\n            retry = max(retry, min(int(reset), now + 3600))\n        pool["failures"][address] = {"retry_at": retry, "http_status": http,\n            "curl_status": diagnostic.get("curl_status"), "ssl_verify_result": diagnostic.get("ssl_verify_result")}\n        # 只保留仍在冷却期的有限公开状态，不落盘原始响应、签名 URL 或头。\n        pool["failures"] = {key: value for key, value in pool["failures"].items() if value["retry_at"] > now}\n        while len(pool["failures"]) > MAX_POOL_CANDIDATES + 1:\n            del pool["failures"][next(iter(pool["failures"]))]\n\n    def cooling_down(self, address):\n        now, pool = int(time.time()), self.candidate_pool()\n        group = gateway_group(address)\n        return any(value["retry_at"] > now and gateway_group(key) == group\n                   for key, value in pool["failures"].items())\n\n    def remember_candidates(self, provider, records):\n        pool, now = self.candidate_pool(), int(time.time())\n        pool["candidates"] = [row for row in pool["candidates"] if row["expires_at"] > now]\n        added = []\n        # DNS64 的实时 AAAA 先保留；随后用已验证的内嵌公网 IPv4 生成官网\n        # 全部四个静态 NAT64 前缀候选。生成不是连通验证，不立即写 hosts。\n        expanded = list(records)\n        for address, ttl in records:\n            ipv4 = int(ipaddress.IPv6Address(address)) & 0xffffffff\n            for prefix in STATIC_NAT64_PREFIXES:\n                expanded.append((str(ipaddress.IPv6Address(int(prefix.network_address) | ipv4)), ttl))\n        for address, ttl in expanded:\n            if len(pool["candidates"]) >= MAX_POOL_CANDIDATES:\n                break\n            if not any(row["address"] == address for row in pool["candidates"]):\n                pool["candidates"].append({"address": address, "provider": provider,\n                                           "expires_at": now + min(ttl, MAX_CACHE_TTL)})\n                added.append(address)\n        return added\n\n    def save_candidate_pool(self):\n        """仅成功且确认过的启用操作写一次缓存；取消/失败/无变化不写。\n\n        缓存原子替换前后 CAS；失败不把已验证的 hosts 操作改称失败，\n        而是保留原缓存并报告缓存未保存。它不改变现有备份轮转数量。\n        """\n        if self.pool_work is None:\n            return\n        _, self.pool_identity = self.write_pool_value(self.pool_work, expected=self.pool_identity)\n\n    def write_pool_value(self, value, *, expected, raw_text=None):\n        """候选文件固定为 root/0600，原子提交前后 CAS；恢复不接受任意路径。\n\n        None 只表示恢复到原先没有候选文件的状态。失败回撤可使用本轮\n        已校验的原始 JSON 字节，保留管理员原来的排版，不执行其内容。\n        """\n        current_text, current_identity = read_source(self.pool_path, optional=True, private=True)\n        if current_identity != expected:\n            raise GitHubIPv6Error("候选缓存被其他操作修改，未覆盖。")\n        if value is None:\n            if raw_text is not None:\n                raise GitHubIPv6Error("不存在的候选配置不能携带文件内容。")\n            if current_text is not None:\n                self.pool_path.unlink()\n            result = read_source(self.pool_path, optional=True, private=True)\n            if result[0] is not None:\n                raise GitHubIPv6Error("候选配置删除后出现外部版本，未继续删除。")\n            return result\n        machine = hashlib.sha256(read_source(self.paths.at("/etc/machine-id"))[0].strip().encode("ascii")).hexdigest()\n        value = validate_pool_value(value, machine)\n        text = _canonical(value).decode("utf-8") if raw_text is None else raw_text\n        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_FILE or json.loads(text) != value:\n            raise GitHubIPv6Error("候选配置提交内容与有限目标不一致。")\n        if current_text == text:\n            return current_text, current_identity\n        self.pool_path.parent.mkdir(parents=True, exist_ok=True)\n        descriptor, temporary = tempfile.mkstemp(prefix=".reality-github-pool-", dir=self.pool_path.parent)\n        temporary = Path(temporary)\n        try:\n            if hasattr(os, "fchmod"):\n                os.fchmod(descriptor, 0o600)\n            else:\n                temporary.chmod(0o600)\n            with os.fdopen(descriptor, "wb") as stream:\n                stream.write(text.encode("utf-8"))\n                stream.flush()\n                os.fsync(stream.fileno())\n            if read_source(self.pool_path, optional=True, private=True)[1] != expected:\n                raise GitHubIPv6Error("候选缓存在提交期间改变，未覆盖。")\n            os.replace(temporary, self.pool_path)\n        finally:\n            temporary.unlink(missing_ok=True)\n        actual_text, actual_identity = read_source(self.pool_path, private=True)\n        if actual_text != text:\n            raise GitHubIPv6Error("候选缓存写入后未读回一致。")\n        return actual_text, actual_identity\n\n    def verify_pool(self, plan, *, expected=None):\n        current, identity, _ = self.capture_pool()\n        if (current != plan.candidate or identity["machine"] != plan.identity["machine"] or\n                (expected is not None and identity["pool"] != expected)):\n            raise GitHubIPv6Error("GitHub 候选目录未从实际配置读回一致。")\n        return True\n\n    def apply_pool(self, plan, *, approved=False, operation="enable-catalogue", hosts_plan=None):\n        """目录独立事务：确认、复核、相关备份、写入与读回，不重写 hosts。\n\n        取消和预检失败没有永久写入。提交后的故障只回撤仍属于本轮的\n        候选文件；管理员并发编辑会保留，并用受保护历史记录未决状态。\n        """\n        if approved is not True:\n            return {"status": "cancelled", "unchanged": True}\n        self.assert_pool_current(plan)\n        if plan.before == plan.candidate:\n            return {"status": "unchanged", "unchanged": True}\n        if hosts_plan is not None:\n            self.assert_current(hosts_plan)\n            self.health(direct=False, active=hosts_plan.candidate["state"]["active"])\n            self.assert_current(hosts_plan)\n        self.assert_pool_current(plan)\n        history = self.store.create(FEATURE, plan.before,\n            summary=("GitHub IPv6 候选目录；hosts、模板及取消回执保持。",),\n            operation=operation) if self.store is not None else None\n        context = self.store.native_operation(history) if history else nullcontext()\n        written = None\n        with context as scope:\n            try:\n                self.assert_pool_current(plan)\n                if hosts_plan is not None:\n                    self.assert_current(hosts_plan)\n                written = self.write_pool_value(plan.candidate["pool"], expected=plan.identity["pool"])\n                self.verify_pool(plan, expected=written[1])\n                if hosts_plan is not None:\n                    self.assert_current(hosts_plan)\n            except BaseException as error:\n                try:\n                    current = read_source(self.pool_path, optional=True, private=True)\n                    if written is None:\n                        if current[1] != plan.identity["pool"]:\n                            raise GitHubIPv6Error("候选提交状态不明或出现管理员的新文件。")\n                    else:\n                        if current != written:\n                            raise GitHubIPv6Error("候选文件已被管理员修改，未覆盖。")\n                        self.write_pool_value(plan.before["pool"], expected=written[1], raw_text=plan.original_text)\n                        if self.capture_pool()[0] != plan.before:\n                            raise GitHubIPv6Error("候选配置局部回撤未确认。")\n                except BaseException as rollback_error:\n                    if history:\n                        self.store.finish(scope.record, status="recovery_pending",\n                            result={"verified": False, "error_type": type(error).__name__})\n                    raise GitHubIPv6Error("GitHub 候选目录回撤未确认；保留备份及外部编辑。") from rollback_error\n                if history:\n                    self.store.finish(scope.record, status="failed", result={"rolled_back": written is not None})\n                raise\n            if history:\n                self.store.finish(scope.record, status="complete", result={"candidate_config_verified": True})\n        self.pool_identity = written[1]\n        self.pool_work, self.pool_snapshot = None, None\n        return {"status": "active" if operation == "enable-catalogue" else "restored", "verified": True,\n                "changes": {"candidate_config_verified": True, "hosts_changed": False}}\n\n    @contextmanager\n    def lock(self):\n        if self.host.fcntl is None:\n            raise GitHubIPv6Error("正式 GitHub 配置需要 Linux flock。")\n        self.lock_path.parent.mkdir(parents=True, exist_ok=True)\n        for parent in self.lock_path.parents:\n            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):\n                raise GitHubIPv6Error("GitHub 锁路径经过链接或非目录。")\n        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)\n        descriptor = os.open(self.lock_path, flags, 0o600)\n        try:\n            info = os.fstat(descriptor)\n            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or\n                    info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600):\n                raise GitHubIPv6Error("GitHub 锁须为 root 的 0600 普通单链接文件。")\n            self.host.fcntl.flock(descriptor, self.host.fcntl.LOCK_EX)\n            yield\n        finally:\n            os.close(descriptor)\n\n    def bindings(self):\n        """Cloud-init 重生成 hosts 时同时修改模板，避免只改生成结果。\n\n        默认 Debian 模板属于明确白名单。若用户改用了复杂 Cloud-init\n        模板选择或不支持的发行版，不把任意配置路径当作写入目标。\n        """\n        hosts = self.paths.at("/etc/hosts")\n        text, identity = read_source(hosts)\n        sources = {"hosts": (hosts, text, identity)}\n        evidence = {}\n        machine, machine_info = read_source(self.paths.at("/etc/machine-id"))\n        machine_value = machine.strip()\n        if not re.fullmatch(r"[0-9a-f]{32}", machine_value) or machine_value == "0" * 32:\n            raise GitHubIPv6Error("本机 machine-id 缺失或无效，无法绑定有限备份。")\n        evidence["machine"] = hashlib.sha256(machine_value.encode("ascii")).hexdigest()\n        evidence["machine_source"] = machine_info\n        cloud = self.paths.at("/etc/cloud")\n        paths = [cloud / "cloud.cfg"]\n        folder = cloud / "cloud.cfg.d"\n        if folder.is_symlink():\n            raise GitHubIPv6Error("Cloud-init 配置目录经过符号链接。")\n        if folder.exists():\n            paths += sorted(folder.glob("*.cfg"))\n        value = False\n        known_cloud_source = False\n        distros = []\n        custom_template = False\n        for path in paths:\n            content, info = read_source(path, optional=True)\n            evidence[str(path)] = info\n            if content is not None:\n                known_cloud_source = True\n                result = _cloud_option(content)\n                if result is not None:\n                    value = result\n                if re.search(r"^\\s*hosts_template:\\s*\\S", content, re.M):\n                    custom_template = True\n                distros += re.findall(r"^\\s+distro:[ \\t]*([^#\\r\\n]+)", content, re.M)\n        # 保存来源集合，后续 CAS 还会比较新增或删除的 Cloud-init 配置。\n        evidence["cloud_paths"] = [str(path) for path in paths]\n        evidence["manage_etc_hosts"] = value\n        if value is True and custom_template:\n            raise GitHubIPv6Error("检测到自定义 hosts_template，未向默认模板写入。")\n        if value is True and any(part.strip().strip("\'\\"") != "debian" for part in distros):\n            raise GitHubIPv6Error("Cloud-init distro 与 Debian 模板不一致，未猜测。")\n        nss = self.paths.at("/etc/nsswitch.conf")\n        nss_text, nss_info = read_source(nss)\n        lines = re.findall(r"^\\s*hosts:\\s*([^#\\r\\n]+)", nss_text, re.M)\n        if len(lines) != 1:\n            raise GitHubIPv6Error("NSS hosts 查询顺序不明确，未修改。")\n        first = lines[0].split()[0] if lines[0].split() else ""\n        if first != "files":\n            raise GitHubIPv6Error("NSS hosts 首个来源不是 files，有限 hosts 映射无法保证生效。")\n        evidence["nss"] = nss_info\n        if value is True:\n            release, release_info = read_source(self.paths.at("/etc/os-release"))\n            if not re.search(r\'^ID=(?:"debian"|debian)\\s*$\', release, re.M):\n                raise GitHubIPv6Error("当前 Cloud-init hosts 模板只支持明确的 Debian 来源。")\n            evidence["os_release"] = release_info\n            template = cloud / "templates" / "hosts.debian.tmpl"\n            template_text, template_info = read_source(template)\n            sources["cloud-template"] = (template, template_text, template_info)\n        elif "cloud-init" in text.lower() and value is False and not known_cloud_source:\n            raise GitHubIPv6Error("hosts 标明由 Cloud-init 生成，但缺少实际来源配置。")\n        return sources, evidence\n\n    def current_receipt(self, roles):\n        text, identity = read_source(self.receipt, optional=True, private=True)\n        if text is None:\n            return None, identity\n        try:\n            value = json.loads(text)\n        except ValueError as error:\n            raise GitHubIPv6Error("GitHub 私有回执不是 JSON。") from error\n        if (not isinstance(value, dict) or value.get("owner") != OWNER or\n                type(value.get("schema")) is not int or\n                value.get("schema") not in (SCHEMA, LEGACY_SCHEMA) or\n                value.get("status") not in PRIVATE_STATUSES or set(value) !=\n                {"owner", "schema", "status", "state", "created_at", "machine"}):\n            raise GitHubIPv6Error("GitHub 回执归属、结构或状态异常，未覆盖。")\n        machine = read_source(self.paths.at("/etc/machine-id"))[0].strip()\n        if value["machine"] != hashlib.sha256(machine.encode("ascii")).hexdigest():\n            raise GitHubIPv6Error("GitHub 回执属于不同的 machine-id，未应用旧取消目标。")\n        value["state"] = validate_receipt_state(value["state"], roles, legacy=value["schema"] == LEGACY_SCHEMA)\n        value["schema"] = SCHEMA\n        if value["status"] == "pending":\n            raise GitHubIPv6Error("GitHub 上次操作仍未决；需先手动核对私有回执和来源，暂不自动重发或恢复。")\n        return value, identity\n\n    def capture(self):\n        sources, evidence = self.bindings()\n        roles = tuple(sources)\n        receipt, receipt_identity = self.current_receipt(roles)\n        state = receipt["state"] if receipt else {"enabled": False, "before": None, "active": None}\n        payload = {"owner": OWNER, "schema": SCHEMA, "kind": "github-hosts",\n                   "machine": evidence["machine"], "roles": list(roles),\n                   "mappings": {role: projection(value[1]) for role, value in sources.items()},\n                   "state": copy.deepcopy(state)}\n        identity = {"sources": {role: value[2] for role, value in sources.items()},\n                    "binding": evidence, "receipt": receipt_identity}\n        return payload, sources, identity, receipt\n\n    def validate_payload(self, payload):\n        if (not isinstance(payload, dict) or set(payload) !=\n                {"owner", "schema", "kind", "machine", "roles", "mappings", "state"} or\n                payload["owner"] != OWNER or type(payload["schema"]) is not int or\n                payload["schema"] not in (SCHEMA, LEGACY_SCHEMA) or\n                payload["kind"] != "github-hosts" or\n                payload["roles"] not in (["hosts"], ["hosts", "cloud-template"]) or\n                not isinstance(payload.get("machine"), str) or\n                not re.fullmatch(r"[0-9a-f]{64}", payload["machine"]) or\n                not isinstance(payload["mappings"], dict) or\n                set(payload["mappings"]) != set(payload["roles"])):\n            raise GitHubIPv6Error("GitHub 有限备份的来源或字段不兼容。")\n        result = copy.deepcopy(payload)\n        result["mappings"] = {role: validate_entries(rows) for role, rows in payload["mappings"].items()}\n        result["state"] = validate_receipt_state(payload["state"], payload["roles"],\n                                                 legacy=payload["schema"] == LEGACY_SCHEMA)\n        result["schema"] = SCHEMA\n        # 管理员可能改过已开启实例的映射。历史须能恢复这个真实局部\n        # 状态；它仍不能扩大域名白名单，也不会被称为连通性已经验证。\n        return result\n\n    def prepare(self, *, enable=None, restore=None):\n        before, sources, identity, receipt = self.capture()\n        if restore is not None:\n            candidate = self.validate_payload(restore)\n            if candidate["machine"] != before["machine"]:\n                raise GitHubIPv6Error("GitHub 备份的 machine-id 与当前 VPS 不同，未回放。")\n            if candidate["roles"] != before["roles"]:\n                raise GitHubIPv6Error("hosts 实际来源集合已改变，未恢复到另一配置后端。")\n        elif enable is True:\n            candidate = copy.deepcopy(before)\n            current_is_owned = canonical_enabled(before)\n            active = copy.deepcopy(before["state"]["active"]) if current_is_owned else enabled_entries()\n            candidate["mappings"] = {role: copy.deepcopy(active) for role in before["roles"]}\n            candidate["state"] = (copy.deepcopy(before["state"]) if current_is_owned else\n                {"enabled": True, "before": copy.deepcopy(before["mappings"]), "active": active})\n        elif enable is False:\n            candidate = copy.deepcopy(before)\n            if before["state"]["enabled"]:\n                if not canonical_enabled(before):\n                    raise GitHubIPv6Error("受管 GitHub 映射已被修改，取消不会覆盖管理员的新映射。")\n                candidate["mappings"] = copy.deepcopy(before["state"]["before"])\n                candidate["state"] = {"enabled": False, "before": None, "active": None}\n        else:\n            raise GitHubIPv6Error("需要明确开启、取消或受控恢复。")\n        self.validate_payload(candidate)\n        return Plan(before, candidate, sources, identity, receipt)\n\n    def with_active(self, plan, active):\n        """确认前把已验证地址变成显式候选；before/CAS 身份不随测速结果变。"""\n        active = validate_active(active)\n        candidate = copy.deepcopy(plan.candidate)\n        if not candidate["state"]["enabled"]:\n            raise GitHubIPv6Error("关闭候选不能设置 GitHub 安装态。")\n        candidate["state"]["active"] = active\n        candidate["mappings"] = {role: copy.deepcopy(active) for role in candidate["roles"]}\n        return Plan(plan.before, candidate, plan.sources, plan.identity, plan.receipt_before)\n\n    def assert_current(self, plan):\n        current = self.capture()\n        if (current[0] != plan.before or current[2] != plan.identity or current[3] != plan.receipt_before):\n            raise GitHubIPv6Error("确认期间 hosts 实际来源或回执已经改变，未覆盖新配置。")\n\n    def curl(self, url, *, direct=True, redirects=0, stage=None, active=None):\n        """只请求代码内固定官方 URL；代理、curlrc 和 HTTPS 降级均禁用。"""\n        stage = stage or ("api" if url == API else "raw" if url == RAW else "checksum")\n        if stage not in STAGES:\n            raise GitHubIPv6Error("未知 GitHub 验证阶段，未发起请求。")\n        active = validate_active(active if active is not None else enabled_entries())\n        targets = {row["hosts"][0]: row["address"] for row in active}\n        args = ["curl", "-q", "-6", "--noproxy", "*", "--proxy", "", "--fail", "--include",\n                "--silent", "--show-error", "--connect-timeout", "5", "--max-time", "25",\n                "--max-filesize", str(MAX_FILE), "--proto", "=https", "--proto-redir", "=https",\n                "--max-redirs", str(redirects), "--cacert",\n                str(self.paths.at("/etc/ssl/certs/ca-certificates.crt"))]\n        if redirects:\n            args.append("--location")\n        if direct:\n            for name, address in targets.items():\n                args += ["--resolve", name + ":443:[" + address + "]"]\n        args += ["--write-out", "\\n" + MARKER +\n                 "%{http_code}\\t%{url_effective}\\t%{remote_ip}\\t%{num_redirects}\\t%{ssl_verify_result}", url]\n        try:\n            result = self.run(args, check=False, quiet=True, timeout=30)\n        except subprocess.TimeoutExpired as error:\n            raise failure_diagnostic(stage, None) from error\n        # curl --fail 的状态 22 仍会生成 --write-out。先读取受控 HTTP\n        # 证据，才能区分 API 403、下载 404 和没有 HTTP 回执的连接失败。\n        output = result.stdout\n        if not isinstance(output, str) or len(output.encode("utf-8")) > MAX_FILE + 65536:\n            raise GitHubIPv6Error("GitHub 验证输出缺失或超出有限预算。")\n        body, separator, trailer = output.rpartition("\\n" + MARKER)\n        fields = trailer.split("\\t")\n        if not separator or len(fields) != 5:\n            if result.returncode != 0:\n                raise failure_diagnostic(stage, result.returncode)\n            raise GitHubIPv6Error("GitHub TLS 验证没有完整的 HTTP 回执。")\n        code, effective, remote, count, ssl = fields\n        body, header_status, headers = http_parts(body)\n        http_status = int(code) if re.fullmatch(r"[1-5][0-9]{2}", code) else None\n        ssl_status = int(ssl) if re.fullmatch(r"[0-9]{1,5}", ssl) else None\n        if result.returncode != 0 or code != "200" or ssl != "0":\n            raise failure_diagnostic(stage, result.returncode, http=http_status,\n                                     headers=headers, ssl=ssl_status)\n        try:\n            remote_ip = ipaddress.ip_address(remote)\n            redirect_count = int(count)\n        except ValueError as error:\n            raise GitHubIPv6Error("GitHub TLS 回执中的 IPv6 或重定向计数无效。") from error\n        effective_url = urlsplit(effective)\n        if (header_status != 200 or remote_ip.version != 6 or effective_url.scheme != "https" or\n                effective_url.username or effective_url.password or\n                effective_url.port not in (None, 443) or\n                effective_url.hostname not in (*DOMAINS, "raw.githubusercontent.com") or\n                redirect_count < 0 or redirect_count > redirects):\n            raise GitHubIPv6Error("GitHub HTTPS 未到达允许的官方主机或未返回 HTTP 200。")\n        if effective_url.hostname in targets and str(remote_ip) != targets[effective_url.hostname]:\n            raise GitHubIPv6Error("GitHub 验证的响应地址与计划安装地址不一致；未报告映射生效。")\n        return body, {"http": 200, "host": effective_url.hostname, "ipv6": str(remote_ip),\n                      "redirects": redirect_count}\n\n    @staticmethod\n    def release_metadata(metadata):\n        try:\n            release = json.loads(metadata)\n        except ValueError as error:\n            raise GitHubIPv6Error("官方 S-UI API 未返回发布 JSON，不能把限流提示当版本。") from error\n        tag = release.get("tag_name") if isinstance(release, dict) else None\n        if not isinstance(tag, str) or not re.fullmatch(r"v?[0-9][A-Za-z0-9._-]{0,79}", tag):\n            raise GitHubIPv6Error("S-UI 发布 tag 无效。")\n        expected = "https://github.com/alireza0/s-ui/releases/download/" + tag + "/SHA256SUMS"\n        assets = release.get("assets")\n        if (not isinstance(assets, list) or len(assets) > 128 or\n                not any(isinstance(row, dict) and row.get("name") == "SHA256SUMS" and\n                        row.get("browser_download_url") == expected for row in assets)):\n            raise GitHubIPv6Error("官方发布未包含明确的 SHA256SUMS，未请求未知下载地址。")\n        return tag, expected\n\n    @staticmethod\n    def fallback_allowed(error):\n        diagnostic = getattr(error, "diagnostic", None)\n        if not isinstance(diagnostic, dict) or diagnostic.get("stage") != "api":\n            return False\n        http, code = diagnostic.get("http_status"), diagnostic.get("curl_status")\n        ssl = diagnostic.get("ssl_verify_result")\n        # 连接未获得回执时 TLS 结果可能未知，但明确的非零校验结果\n        # 不得触发择址；尤其不能把证书错误包装成可重试的连接故障。\n        if ssl not in (None, 0):\n            return False\n        if http in (403, 429):\n            return ssl == 0\n        # 证书校验失败（60）不能变成忽略校验或换端点的理由。\n        return http is None and code in (None, 6, 7, 28, 35, 52, 55, 56)\n\n    def dns64_candidates(self):\n        """仅向固定服务实时查询 API AAAA，不修改系统 DNS/hosts。\n\n        缺少 dig 时单独 y/N 确认安装原生依赖；拒绝安装不会改任何\n        GitHub 来源。安装后 setup 会重新捕获来源和 CAS，再确认映射。\n        """\n        installed, seen = False, set()\n        pool, now = self.candidate_pool(), int(time.time())\n        cached = [row for row in pool["candidates"] if row["expires_at"] > now]\n        cached.sort(key=lambda row: row["address"] != pool["last_success"])\n        # 有效缓存先尝试；成功后生成器即停止，不遍历或验证其他解析器。\n        for row in cached:\n            seen.add(row["address"])\n            yield row["provider"], [row["address"]]\n        # 已缓存全部四类网关，且本轮全部仍在冷却时，不再向五个 DNS64\n        # 重问同一批出口；下次冷却/TTL 到期再按需查询。\n        if cached and {gateway_group(row["address"]) for row in cached} >= {\n                "nat64-amsterdam", "nat64-london", "nat64-nuremberg", "nat64-helsinki"}:\n            return\n        for provider in DNS64_SERVERS:\n            command = ["dig", "-6", "@" + provider, "api.github.com", "AAAA",\n                       "+time=2", "+tries=1", "+noall", "+answer"]\n            self.say("正在查询固定 DNS64 服务：" + provider + "（仅 api.github.com AAAA）。")\n            result = None\n            # 缺失依赖最多安装一次。安装后的查询仍经过相同的异常边界，\n            # 因而本 provider 超时不会绕过下一 provider 的受控验证。\n            for _ in range(2):\n                try:\n                    result = self.run(command, check=False, quiet=True, timeout=8)\n                except FileNotFoundError as error:\n                    if installed or not hasattr(self.deployment, "packages"):\n                        raise GitHubIPv6Error("DNS64 查询需要 Debian 原生 dnsutils（dig）；未修改 GitHub 配置。") from error\n                    self.say("本项需要 dig 查询固定 DNS64 服务；当前缺少 Debian 原生 dnsutils。")\n                    if not self.host.confirm_yes_no("确认安装必要依赖 dnsutils"):\n                        raise GitHubIPv6Error("已取消依赖安装；未修改 GitHub 来源、回执或操作备份。") from error\n                    self.deployment.packages(["dnsutils"])\n                    installed = self.dependencies_changed = True\n                    continue\n                except subprocess.TimeoutExpired:\n                    break\n                break\n            if result is None:\n                continue\n            if result.returncode != 0:\n                continue\n            records = dns64_answer(result.stdout)\n            candidates = [address for address in self.remember_candidates(provider, records)\n                          if address not in seen]\n            if candidates:\n                seen.update(candidates)\n                yield provider, candidates\n\n    def health(self, *, direct=True, active=None, allow_fallback=False):\n        active = validate_active(active if active is not None else enabled_entries())\n        if allow_fallback and not direct:\n            raise GitHubIPv6Error("实际来源验证不得重新选择备用 API 地址。")\n        selected_provider, primary_error = None, None\n        try:\n            metadata, api = self.curl(API, direct=direct, stage="api", active=active)\n            tag, expected = self.release_metadata(metadata)\n        except GitHubIPv6Error as error:\n            if not allow_fallback or not self.fallback_allowed(error):\n                raise\n            primary_error = error\n            self.remember_failure(active[0]["address"], error)\n            self.say("GitHub API 当前入口不可用，先复用有效候选缓存，再按需查询 DNS64。")\n            attempts, last_error = 0, error\n            selected = None\n            for provider, candidates in self.dns64_candidates():\n                for address in candidates:\n                    if address == active[0]["address"]:\n                        # 当前安装态已在本次主请求中失败，不重复查询同一\n                        # 出口，也不让它消耗有限的备用次数。\n                        continue\n                    if self.cooling_down(address):\n                        continue\n                    if attempts >= MAX_FALLBACK_ATTEMPTS:\n                        break\n                    attempts += 1\n                    self.say("正在验证 API 备用地址 " + str(attempts) + "/" +\n                             str(MAX_FALLBACK_ATTEMPTS) + "：" + address + "。")\n                    candidate = copy.deepcopy(active)\n                    candidate[0]["address"] = address\n                    try:\n                        metadata, api = self.curl(API, direct=True, stage="api", active=candidate)\n                        tag, expected = self.release_metadata(metadata)\n                    except GitHubIPv6Error as candidate_error:\n                        last_error = candidate_error\n                        self.remember_failure(address, candidate_error)\n                        continue\n                    selected = candidate\n                    selected_provider = provider\n                    break\n                if selected is not None or attempts >= MAX_FALLBACK_ATTEMPTS:\n                    break\n            if selected is None:\n                raise GitHubIPv6Error("API 主入口与 DNS64 备用入口均未通过验证（备用尝试 " +\n                    str(attempts) + " 次）；" + str(last_error),\n                    diagnostic=getattr(last_error, "diagnostic", None)) from primary_error\n            active = selected\n        if api["host"] != "api.github.com":\n            raise GitHubIPv6Error("GitHub API 未返回官方 API 主机。")\n        checksums, download = self.curl(expected, direct=direct, redirects=3, stage="checksum", active=active)\n        if download["host"] != "release-assets.githubusercontent.com":\n            raise GitHubIPv6Error("S-UI 下载未完成 github.com 到官方资产主机的验证。")\n        if not re.search(r"(?m)^[0-9a-fA-F]{64}\\s+\\*?s-ui-linux-amd64\\.tar\\.gz\\s*$", checksums):\n            raise GitHubIPv6Error("SHA256SUMS 缺少正式 Linux amd64 包条目。")\n        script, raw = self.curl(RAW, direct=direct, stage="raw", active=active)\n        if raw["host"] != "raw.githubusercontent.com" or "github.com/alireza0/s-ui/releases/download" not in script:\n            raise GitHubIPv6Error("官方 raw 安装脚本未通过原生 IPv6 验证。")\n        if self.pool_work is not None:\n            self.pool_work["last_success"] = active[0]["address"]\n            self.pool_work["failures"].pop(active[0]["address"], None)\n        return {"tls_verified": True, "release_tag": tag, "api": api,\n                "download": download, "raw": raw, "source_resolution": not direct,\n                "active": copy.deepcopy(active), "dns64_provider": selected_provider}\n\n    def write_source(self, path, text, identity):\n        """准备原子候选后再次 CAS，保留原文件权限和 owner，不改变目录权限。"""\n        if read_source(path)[1] != identity:\n            raise GitHubIPv6Error("GitHub 来源在写入前被修改，未覆盖。")\n        descriptor, temporary = tempfile.mkstemp(prefix=".reality-github-", dir=Path(path).parent)\n        temporary = Path(temporary)\n        try:\n            if hasattr(os, "fchmod"):\n                os.fchmod(descriptor, identity["mode"])\n            if hasattr(os, "fchown"):\n                os.fchown(descriptor, identity["uid"], identity["gid"])\n            with os.fdopen(descriptor, "wb") as stream:\n                stream.write(text.encode("utf-8"))\n                stream.flush()\n                os.fsync(stream.fileno())\n            if read_source(path)[1] != identity:\n                raise GitHubIPv6Error("GitHub 来源在提交期间改变，未覆盖。")\n            os.replace(temporary, path)\n        finally:\n            temporary.unlink(missing_ok=True)\n        actual_text, actual_identity = read_source(path)\n        if (actual_text != text or actual_identity["mode"] != identity["mode"] or\n                actual_identity["uid"] != identity["uid"] or actual_identity["gid"] != identity["gid"]):\n            raise GitHubIPv6Error("GitHub 来源在提交后改变，未把外部版本认作本轮候选。")\n        return actual_text, actual_identity\n\n    def save_receipt(self, state, status, *, expected):\n        value = {"owner": OWNER, "schema": SCHEMA, "status": status,\n                 "state": copy.deepcopy(state),\n                 "machine": hashlib.sha256(\n                     read_source(self.paths.at("/etc/machine-id"))[0].strip().encode("ascii")).hexdigest(),\n                 "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}\n        # 不能借 manager 的通用 write 覆盖确认期间出现的另一份回执。\n        # 新文件和旧文件都以原子替换写入，并在替换前再次核对身份。\n        self.receipt.parent.mkdir(parents=True, exist_ok=True)\n        if read_source(self.receipt, optional=True, private=True)[1] != expected:\n            raise GitHubIPv6Error("GitHub 私有回执在写入前改变，未覆盖。")\n        descriptor, temporary = tempfile.mkstemp(prefix=".reality-github-state-", dir=self.receipt.parent)\n        temporary = Path(temporary)\n        try:\n            if hasattr(os, "fchmod"):\n                os.fchmod(descriptor, 0o600)\n            else:\n                temporary.chmod(0o600)\n            with os.fdopen(descriptor, "wb") as stream:\n                stream.write(_canonical(value))\n                stream.flush()\n                os.fsync(stream.fileno())\n            if read_source(self.receipt, optional=True, private=True)[1] != expected:\n                raise GitHubIPv6Error("GitHub 私有回执在提交期间改变，未覆盖。")\n            os.replace(temporary, self.receipt)\n        finally:\n            temporary.unlink(missing_ok=True)\n        actual_text, actual_identity = read_source(self.receipt, private=True)\n        if actual_text != _canonical(value).decode("utf-8"):\n            raise GitHubIPv6Error("GitHub 回执提交后改变，未把外部版本认作本轮候选。")\n        return actual_identity\n\n    def assert_batch(self, plan, written):\n        """每个文件提交前复核来源集合和已写入成员，防止批次中迁移。"""\n        current_sources, binding = self.bindings()\n        if binding != plan.identity["binding"] or list(current_sources) != plan.before["roles"]:\n            raise GitHubIPv6Error("GitHub 批次期间的实际配置来源已经迁移。")\n        for role, (_, text, identity) in current_sources.items():\n            if role in written:\n                if (text, identity) != written[role]:\n                    raise GitHubIPv6Error("已提交的 GitHub 来源被并发修改，停止后续写入。")\n            elif identity != plan.sources[role][2]:\n                raise GitHubIPv6Error("尚未提交的 GitHub 来源被并发修改，停止写入。")\n        return current_sources\n\n    def verify(self, plan, *, health=True):\n        sources, binding = self.bindings()\n        if binding != plan.identity["binding"] or list(sources) != plan.candidate["roles"]:\n            raise GitHubIPv6Error("GitHub 验证期间实际配置来源已经迁移。")\n        for role, (_, text, _) in sources.items():\n            if projection(text) != plan.candidate["mappings"][role]:\n                raise GitHubIPv6Error("GitHub 映射未从实际配置来源读回一致。")\n        receipt, _ = self.current_receipt(plan.candidate["roles"])\n        if receipt is None or receipt["state"] != plan.candidate["state"]:\n            raise GitHubIPv6Error("GitHub 取消状态未读回一致。")\n        result = self.health(direct=False, active=plan.candidate["state"]["active"]) if health and canonical_enabled(plan.candidate) else {\n            "mappings_verified": True}\n        # HTTPS 验证可能持续几十秒，不能把验证开始时的来源快照当作\n        # 最终状态。重新读取有限映射、来源集合及取消状态再报告成功。\n        final_sources, final_binding = self.bindings()\n        final_receipt, _ = self.current_receipt(plan.candidate["roles"])\n        if (final_binding != plan.identity["binding"] or\n                list(final_sources) != plan.candidate["roles"] or\n                any(projection(text) != plan.candidate["mappings"][role]\n                    for role, (_, text, _) in final_sources.items()) or\n                final_receipt is None or final_receipt["state"] != plan.candidate["state"]):\n            raise GitHubIPv6Error("HTTPS 验证期间 GitHub 来源或取消状态改变，未报告成功。")\n        return result\n\n    def apply(self, plan, *, approved=False, operation="enable"):\n        if approved is not True:\n            return {"status": "cancelled", "unchanged": True}\n        self.assert_current(plan)\n        if plan.before == plan.candidate:\n            return {"status": "unchanged", "unchanged": True}\n        if canonical_enabled(plan.candidate):\n            self.health(direct=True, active=plan.candidate["state"]["active"])\n        self.assert_current(plan)\n        history = None\n        if self.store is not None:\n            history = self.store.create(FEATURE, plan.before,\n                summary=("有限 GitHub hosts 映射；其他主机名/DNS 保留。",), operation=operation)\n        scope_context = self.store.native_operation(history) if history else nullcontext()\n        written = {}\n        receipt_identity = plan.identity["receipt"]\n        receipt_written = False\n        with scope_context as scope:\n            try:\n                self.assert_batch(plan, written)\n                receipt_identity = self.save_receipt(plan.candidate["state"], "pending",\n                                                     expected=receipt_identity)\n                receipt_written = True\n                # 模板先写，runtime hosts 后写。逐个 CAS；已经提交的文件\n                # 不参与后续的旧身份复核，尚未提交的文件始终重新检查。\n                for role in reversed(plan.candidate["roles"]):\n                    self.assert_batch(plan, written)\n                    path, text, identity = plan.sources[role]\n                    candidate_text = patch_projection(text, plan.candidate["mappings"][role])\n                    if candidate_text != text:\n                        written[role] = self.write_source(path, candidate_text, identity)\n                receipt_identity = self.save_receipt(plan.candidate["state"],\n                    "active" if plan.candidate["state"]["enabled"] else "disabled",\n                    expected=receipt_identity)\n                result = self.verify(plan)\n            except BaseException as error:\n                # 失败只回撤本轮仍与写入候选完全一致的文件。若管理员在\n                # 此期间改了任何受影响文件，不覆盖，保留未决状态和备份。\n                try:\n                    current_sources, binding = self.bindings()\n                    if binding != plan.identity["binding"]:\n                        raise GitHubIPv6Error("失败期间配置来源迁移。")\n                    for role in written:\n                        if current_sources[role][1:] != written[role]:\n                            raise GitHubIPv6Error("失败期间管理员编辑了 GitHub 来源。")\n                    for role in written:\n                        path, text, identity = current_sources[role]\n                        reverted = patch_projection(text, plan.before["mappings"][role])\n                        self.write_source(path, reverted, identity)\n                    if receipt_written:\n                        receipt_identity = self.save_receipt(plan.before["state"],\n                            "active" if plan.before["state"]["enabled"] else "disabled",\n                            expected=receipt_identity)\n                    if self.capture()[0] != plan.before:\n                        raise GitHubIPv6Error("GitHub 局部回撤未读回一致。")\n                except BaseException as rollback_error:\n                    if history:\n                        self.store.finish(scope.record, status="recovery_pending",\n                            result={"verified": False, "error_type": type(error).__name__})\n                    if receipt_written:\n                        try:\n                            self.save_receipt(plan.candidate["state"], "pending", expected=receipt_identity)\n                        except GitHubIPv6Error:\n                            # 管理员已编辑的回执同样不能覆盖；历史中的\n                            # recovery_pending 仍保护当前 before 和原材料。\n                            pass\n                    raise GitHubIPv6Error("GitHub 失败回撤尚未确认；保留备份，未覆盖新来源。") from rollback_error\n                if history:\n                    self.store.finish(scope.record, status="failed", result={"rolled_back": True})\n                raise\n            if history:\n                self.store.finish(scope.record, status="complete",\n                    result={"mappings_verified": True, "tls_verified": bool(result.get("tls_verified"))})\n        if plan.candidate["state"]["enabled"] and operation == "enable":\n            try:\n                # 即使首选入口可用，也保存完整的服务目录供后续择址；未\n                # 查询的 API 地址不伪装成已经解析/验证的缓存。\n                pool = self.candidate_pool()\n                pool["last_success"] = plan.candidate["state"]["active"][0]["address"]\n                self.save_candidate_pool()\n            except (GitHubIPv6Error, OSError) as error:\n                self.say("GitHub 映射已验证；候选缓存未保存：" + str(error))\n        return {"status": "active" if plan.candidate["state"]["enabled"] else "disabled",\n                "verified": True, "changes": result}\n\n    def setup(self, args=None, *, enable):\n        with self.lock():\n            self.dependencies_changed = False\n            # 每次菜单重新读实际候选文件，不沿用上次对象的旧缓存/身份。\n            self.pool_work, self.pool_identity, self.pool_snapshot = None, None, None\n            plan = self.prepare(enable=enable)\n            self.say("实际 GitHub hosts 来源：" + ", ".join(plan.before["roles"]))\n            if enable:\n                # 即使首选入口已可用，也先只读核对目录是否缺失/旧；不得\n                # 等到 hosts 修改后才发现未知目录或另一台 VPS 的缓存。\n                self.candidate_pool()\n                result = self.health(direct=True, active=plan.candidate["state"]["active"], allow_fallback=True)\n                if self.dependencies_changed:\n                    # 原生依赖安装经单独确认后，原预检来源快照不再复用；\n                    # 重新读取权威来源/取消状态，最终写入仍需独立 y 和 CAS。\n                    plan = self.prepare(enable=True)\n                plan = self.with_active(plan, result.get("active", plan.candidate["state"]["active"]))\n            if plan.before == plan.candidate:\n                if enable:\n                    self.health(direct=False, active=plan.candidate["state"]["active"])\n                    self.assert_current(plan)\n                    # HTTPS 验证会耗时；即使初始目录完整，也不能根据旧内存\n                    # 快照把期间删除/替换过的实际候选文件报告为 unchanged。\n                    self.assert_pool_current()\n                    if self.needs_pool_catalogue():\n                        pool_plan = self.prepare_pool_update(plan.candidate["state"]["active"])\n                        self.say("现有 GitHub 映射有效；候选目录缺失或较旧，本次仅保存完整官方候选目录。")\n                        if self.host.confirm_yes_no("确认保存 GitHub IPv6 候选目录") is not True:\n                            self.say("已取消；未修改候选配置，未创建操作备份。")\n                            return {"status": "cancelled", "unchanged": True}\n                        return self.apply_pool(pool_plan, approved=True, hosts_plan=plan)\n                    self.assert_pool_current()\n                self.say("当前映射与本次目标一致；未修改配置，未创建备份。")\n                return {"status": "unchanged", "unchanged": True}\n            self.say("仅处理 api.github.com、github.com、release-assets.githubusercontent.com；保留 HTTPS 校验。")\n            if enable and plan.candidate["state"]["active"][0]["address"] != MAPPINGS[0][1]:\n                self.say("已验证 API 备用地址：" + plan.candidate["state"]["active"][0]["address"] +\n                         "；其他 GitHub 入口和全局 DNS 保留。")\n            if self.host.confirm_yes_no("确认" + ("解决 GitHub IPv6 连通" if enable else "取消本功能的 GitHub IPv6 映射")) is not True:\n                self.say("已取消；未修改 hosts、模板或普通 DNS，未创建操作备份。")\n                return {"status": "cancelled", "unchanged": True}\n            return self.apply(plan, approved=True, operation="enable" if enable else "disable")\n\n\ndef register_handlers(registry, deployment, host, args=None):\n    """同一功能区分有限 hosts 与候选目录快照，恢复不扩大固定范围。"""\n    if BACKUP_MODULE is None:\n        raise GitHubIPv6Error("GitHub 恢复缺少备份协议模块。")\n    manager = GitHubIPv6Manager(deployment, host)\n    applied = {}\n\n    def prepare(payload):\n        if isinstance(payload, dict) and payload.get("kind") == POOL_BACKUP_KIND:\n            current = manager.prepare_pool_restore(payload)\n            return BACKUP_MODULE.RestorePlan(current.before, current.candidate,\n                ("仅恢复本机 GitHub IPv6 候选文件，保留原缓存到期时间。",\n                 "hosts、模板、取消回执及普通 DNS 保持。"), current.identity)\n        current = manager.prepare(restore=payload)\n        if canonical_enabled(current.candidate) and current.before != current.candidate:\n            manager.health(direct=True, active=current.candidate["state"]["active"])\n        return BACKUP_MODULE.RestorePlan(current.before, current.candidate,\n            ("仅恢复三个 GitHub 主机名映射与本功能取消状态。",\n             "其他 hosts 别名、主机名、DNS、WARP 和用户数据保留。"), current.identity)\n\n    def apply(plan):\n        is_pool = isinstance(plan.candidate, dict) and plan.candidate.get("kind") == POOL_BACKUP_KIND\n        current = (manager.prepare_pool_restore(plan.candidate) if is_pool else\n                   manager.prepare(restore=plan.candidate))\n        fresh = BACKUP_MODULE.RestorePlan(current.before, current.candidate, plan.summary, current.identity)\n        if fresh.fingerprint() != plan.fingerprint():\n            raise GitHubIPv6Error("GitHub 恢复前的来源或回执已改变。")\n        # RestoreCoordinator 已保存恢复前快照；此 manager.store=None，\n        # 不重复创建备份。目录恢复只校验本机受限文件，不发 DNS/HTTPS。\n        result = (manager.apply_pool(current, approved=True, operation="restore") if is_pool else\n                  manager.apply(current, approved=True, operation="restore"))\n        applied.update(plan_hash=plan.fingerprint(), current=current, is_pool=is_pool,\n                       pool_identity=manager.pool_identity)\n        return result\n\n    def verify(plan, result):\n        if (not isinstance(result, dict) or result.get("verified") is not True or\n                applied.get("plan_hash") != plan.fingerprint()):\n            return False\n        if applied.get("is_pool"):\n            manager.verify_pool(applied["current"], expected=applied["pool_identity"])\n        else:\n            manager.verify(applied["current"], health=False)\n        return True\n\n    registry.register(FEATURE, BACKUP_MODULE.RestoreHandler(prepare, apply, verify, manager.lock))\n'
IPV6_ADDRESS_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""Debian 附加 IPv6 地址：实时来源、少量 /128、原生 DAD 与有限恢复。\n\n本助手不把网卡上的 /64 当成服务商已分配整段的证明。唯一的真实接口和\n前缀自动读取；有多个候选才选择，无法读取时才要求手工填写。最终 y/n\n确认同时要求用户已确认服务商允许使用这段地址，不使用额外确认关键词。\n\n首版确认当前 ifupdown 配置图的实际 iface 来源，但持久地址统一写入原生\nif-up.d 受管 hook；cloud-init 的生成文件保持只读。networkd、Netplan 和\nNetworkManager 不猜测持久配置。所有原生网络命令只使用固定 argv，不\n执行备份内的命令。单元测试显式注入假后端；改变网络命名空间不是无痕\n测速，本功能的正式应用确实修改宿主配置和附加地址。\n"""\nfrom __future__ import annotations\n\nfrom contextlib import contextmanager, nullcontext\nimport copy\nfrom dataclasses import dataclass\nimport hashlib\nimport ipaddress\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport secrets\nimport stat\nimport tempfile\nimport time\n\ntry:\n    import fcntl\nexcept ImportError:  # Windows 仅运行 mock 测试，正式操作要求 Linux/root。\n    fcntl = None\n\nFEATURE = "ipv6-address"\nOWNER = "reality-site-ipv6-address"\nKIND = "ipv6-address-state"\nSCHEMA = 1\nMAX_BATCH = 32\nMAX_MANAGED = 256\nMAX_FILE = 512 * 1024\nMAX_GRAPH_FILES = 64\nMAX_GRAPH_BYTES = 2 * 1024 * 1024\nRECEIPT = "/var/lib/reality-site/ipv6-addresses.json"\nHOOK = "/etc/network/if-up.d/reality-ipv6"\nLOCK = "/run/reality-site/ipv6-address.lock"\nBACKUP_MODULE = None\nPROBES = (("cloudflare-dns.com", "https://cloudflare-dns.com/dns-query"),\n          ("www.google.com", "https://www.google.com/generate_204"))\nIFACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,31}\\Z")\nSOURCE = re.compile(r"/etc/network/(?:interfaces|interfaces\\.d/[A-Za-z0-9_.-]+)\\Z")\nGLOBAL_SPACE = ipaddress.IPv6Network("2000::/3")\nEUI64_ANYCAST_START = 0xfdffffffffffff80\nEUI64_ANYCAST_END = 0xfdffffffffffffff\n\n\nclass IPv6AddressError(RuntimeError):\n    """来源、归属或运行状态不足时停止，不追赶旧配置。"""\n\n\ndef canonical(value):\n    return (json.dumps(value, ensure_ascii=False, sort_keys=True,\n                       separators=(",", ":"), allow_nan=False) + "\\n").encode("utf-8")\n\n\ndef fingerprint(value):\n    return hashlib.sha256(canonical(value)).hexdigest()\n\n\ndef interface_name(value):\n    if not isinstance(value, str) or not IFACE.fullmatch(value) or value == "lo":\n        raise IPv6AddressError("网卡名称不合法，不能分配到回环接口。")\n    return value\n\n\ndef prefix_value(value):\n    """只接受完整的公网 /64；不从一个 /128 自动推断整段归属。"""\n    try:\n        result = ipaddress.IPv6Network(value, strict=True)\n    except (ValueError, TypeError) as error:\n        raise IPv6AddressError("请输入完整且对齐的 IPv6 /64 前缀，例如 2001:db8:1234:5678::/64。") from error\n    if result.prefixlen != 64 or not result.subnet_of(GLOBAL_SPACE):\n        raise IPv6AddressError("本功能仅接受服务商分配的公网单播 /64 前缀。")\n    # 文档地址只用于测试和示例。生产调用另核实接口/路由，不在菜单自动\n    # 给真实主机分配 documentation 前缀；mock 可以使用它避免泄露真实 IP。\n    return result\n\n\ndef address_value(value, prefix, *, allow_documentation=True):\n    """接受完整地址或 ::100 这样的主机后缀，拒绝子网 anycast/保留尾段。"""\n    network = prefix_value(str(prefix))\n    if not isinstance(value, str) or not value.strip() or any(char in value for char in "%/[]"):\n        raise IPv6AddressError("地址请输入完整 IPv6 或 ::100 形式后缀，不附端口、/128 或接口范围。")\n    text = value.strip()\n    try:\n        parsed = ipaddress.IPv6Address(text)\n    except ValueError as error:\n        raise IPv6AddressError("IPv6 地址或后缀格式错误。") from error\n    if text.startswith("::") and int(parsed) < 1 << 64:\n        parsed = ipaddress.IPv6Address(int(network.network_address) + int(parsed))\n    if parsed not in network:\n        raise IPv6AddressError("新增地址必须位于所选 /64 内。")\n    host = int(parsed) - int(network.network_address)\n    if host == 0 or host >= (1 << 64) - 128 or EUI64_ANYCAST_START <= host <= EUI64_ANYCAST_END:\n        raise IPv6AddressError("不能使用子网路由器 anycast、RFC 2526 保留接口标识或预留尾段。")\n    if not allow_documentation and parsed in ipaddress.IPv6Network("2001:db8::/32"):\n        raise IPv6AddressError("2001:db8::/32 是说明用地址，不能用于真实 VPS。")\n    return str(parsed)\n\n\ndef requested_addresses(prefix, first, count, occupied, *, random_bits=None):\n    """只生成本次数量的候选，不枚举 /64、不逐一扫描远端邻居。"""\n    network = prefix_value(str(prefix))\n    if type(count) is not int or not 1 <= count <= MAX_BATCH:\n        raise IPv6AddressError("一次分配数量应为 1–" + str(MAX_BATCH) + "；可分批操作。")\n    occupied = {str(ipaddress.IPv6Address(item)) for item in occupied}\n    random_bits = random_bits or secrets.randbits\n    result = []\n    start = int(ipaddress.IPv6Address(address_value(first, network))) if first else None\n    attempts = 0\n    while len(result) < count:\n        attempts += 1\n        if attempts > MAX_BATCH * 128:\n            raise IPv6AddressError("未能生成不冲突的少量候选，请手工指定起始后缀。")\n        if start is None:\n            host = random_bits(64)\n            if host == 0 or host >= (1 << 64) - 128 or EUI64_ANYCAST_START <= host <= EUI64_ANYCAST_END:\n                continue\n            address = str(ipaddress.IPv6Address(int(network.network_address) + host))\n        else:\n            address = address_value(str(ipaddress.IPv6Address(start)), network)\n            start += 1\n        if address in occupied or address in result:\n            if first and count == 1:\n                raise IPv6AddressError("该地址已经在本机或网关中使用，未修改。")\n            continue\n        result.append(address)\n    return result\n\n\ndef xattrs(path):\n    """逐项读取扩展属性；Linux ACL/安全标签读取失败时不丢弃元数据继续。"""\n    if not hasattr(os, "listxattr"):\n        return {}\n    return {name: os.getxattr(path, name) for name in sorted(os.listxattr(path))}\n\n\ndef file_identity(row, raw, attributes):\n    return {"device": row.st_dev, "inode": row.st_ino, "bytes": len(raw),\n            "mtime_ns": row.st_mtime_ns, "ctime_ns": row.st_ctime_ns,\n            "uid": row.st_uid, "gid": row.st_gid, "mode": stat.S_IMODE(row.st_mode),\n            "sha256": hashlib.sha256(raw).hexdigest(),\n            "xattrs": {name: hashlib.sha256(value).hexdigest() for name, value in attributes.items()}}\n\n\ndef read_file(path, *, optional=False, private=False, executable=False):\n    """不跟随符号链接/硬链接；身份包含原字节 SHA、owner、mode 和 inode。"""\n    path = Path(path)\n    for parent in path.parents:\n        if parent.is_symlink():\n            raise IPv6AddressError("IPv6 配置来源父目录包含符号链接。")\n    try:\n        before = path.lstat()\n    except FileNotFoundError:\n        if optional:\n            return None, {"absent": True}\n        raise IPv6AddressError("IPv6 实际配置来源不存在：" + str(path))\n    mode = stat.S_IMODE(before.st_mode)\n    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != 0 or\n            before.st_size > MAX_FILE or (os.name != "nt" and (mode & 0o022 or\n            (private and mode != 0o600) or (executable and mode != 0o700)))):\n        raise IPv6AddressError("IPv6 来源须为 root 管理的受限普通文件。")\n    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))\n    try:\n        opened = os.fstat(descriptor)\n        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):\n            raise IPv6AddressError("IPv6 来源在打开期间改变。")\n        raw = os.read(descriptor, MAX_FILE + 1)\n        attributes = xattrs(descriptor)\n        after = path.lstat()\n    finally:\n        os.close(descriptor)\n    fields = lambda row: (row.st_dev, row.st_ino, row.st_size, row.st_mtime_ns,\n                          row.st_ctime_ns, row.st_uid, row.st_gid, stat.S_IMODE(row.st_mode), row.st_nlink)\n    if len(raw) > MAX_FILE or len(raw) != before.st_size or fields(before) != fields(after):\n        raise IPv6AddressError("IPv6 来源在读取期间改变。")\n    try:\n        text = raw.decode("utf-8")\n    except UnicodeDecodeError as error:\n        raise IPv6AddressError("IPv6 来源不是 UTF-8，未尝试重编码整个文件。") from error\n    return text, file_identity(before, raw, attributes)\n\n\ndef stanza_rows(text):\n    rows = []\n    lines = text.splitlines(keepends=True)\n    offsets, cursor = [], 0\n    for line in lines:\n        offsets.append(cursor)\n        cursor += len(line)\n    for index, line in enumerate(lines):\n        clean = line.split("#", 1)[0].strip()\n        if not clean.startswith("iface "):\n            continue\n        values = clean.split()\n        if len(values) != 4:\n            raise IPv6AddressError("iface 行存在未知参数，不能证明局部写入范围。")\n        name, family, method = values[1:]\n        end = len(text)\n        for later in range(index + 1, len(lines)):\n            candidate = lines[later].split("#", 1)[0].strip()\n            if candidate and candidate.split()[0] in ("iface", "auto", "allow-auto", "allow-hotplug", "mapping", "source", "source-directory"):\n                end = offsets[later]\n                break\n        rows.append({"interface": name, "family": family, "method": method,\n                     "start": offsets[index], "header_end": offsets[index] + len(line), "end": end})\n    return rows\n\n\ndef native_lines(text):\n    """原生 ifupdown 支持续行但不支持行尾注释；不把禁脚本行误拆丢弃。"""\n    pending = ""\n    for line in text.splitlines():\n        stripped = line.rstrip()\n        if not pending and line.lstrip().startswith("#"):\n            if stripped.endswith("\\\\"):\n                raise IPv6AddressError("ifupdown 整行注释以续行符结尾，原生解释存在歧义，未继续推断 hook。")\n            continue\n        if stripped.endswith("\\\\"):\n            pending += stripped[:-1] + " "\n            continue\n        value = pending + line\n        pending = ""\n        if value.lstrip().startswith("#"):\n            continue\n        if "#" in value:\n            raise IPv6AddressError("ifupdown 原生配置含不支持的行尾注释，无法可靠证明 hook/来源图。")\n        if value.strip():\n            yield value.strip()\n    if pending:\n        raise IPv6AddressError("ifupdown 配置续行未完成，未猜测实际来源。")\n\n\ndef block_text(interface, addresses, newline="\\n"):\n    name = interface_name(interface)\n    if not addresses:\n        return ""\n    lines = ["    # BEGIN " + OWNER + " " + name]\n    for address in sorted(addresses, key=lambda value: int(ipaddress.IPv6Address(value))):\n        # 后续原生 ifup 只在全机没有同值地址时 add；已有地址须恰好是\n        # 本接口的健康 global /128，才允许幂等通过。所有值均先验证，\n        # 以下是本工具生成的固定命令模板，不执行备份中的任意 shell。\n        # 不用 replace 改写管理员地址，不加 pre-down 自动删除；显式撤销\n        # 由受控恢复负责，原生 ifdown 的地址清理行为仍完整保留。\n        check = ("{split($4,a,\\"/\\"); if($3==\\"inet6\\" && a[1]==\\"" + address +\n                 "\\") {n++; if($2==\\"" + name + "\\" && a[2]==\\"128\\" && $5==\\"scope\\" && "\n                 "$6==\\"global\\" && $0 !~ /(^|[[:space:]])(tentative|dadfailed|deprecated|dynamic|temporary)([[:space:]]|$)/ "\n                 "&& $0 !~ /preferred_lft 0sec/) good++}} END{if(n==0)exit 2; exit(n==1 && good==1 ? 0 : 1)}")\n        lines.append("    post-up rows=$(/usr/sbin/ip -o -6 address show) || exit 1; "\n                     "printf \'%s\\\\n\' \\"$rows\\" | /usr/bin/awk \'" + check + "\'; state=$?; "\n                     "case \\"$state\\" in 0) : ;; 2) /usr/sbin/ip -6 address add " +\n                     address + "/128 dev " + name + " ;; *) exit 1 ;; esac")\n    lines.append("    # END " + OWNER + " " + name)\n    return newline.join(lines) + newline\n\n\ndef managed_block(text, stanza):\n    segment = text[stanza["header_end"]:stanza["end"]]\n    marker = "# BEGIN " + OWNER + " " + stanza["interface"]\n    end_marker = "# END " + OWNER + " " + stanza["interface"]\n    lines = segment.splitlines(keepends=True)\n    starts = [index for index, line in enumerate(lines) if marker in line]\n    ends = [index for index, line in enumerate(lines) if end_marker in line]\n    if not starts and not ends:\n        if OWNER in segment:\n            raise IPv6AddressError("iface 中存在未知的 IPv6 受管标记。")\n        return [], None\n    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:\n        raise IPv6AddressError("IPv6 受管块重复或不完整。")\n    actual = "".join(lines[starts[0]:ends[0] + 1])\n    addresses = []\n    for line in lines[starts[0] + 1:ends[0]]:\n        match = re.search(r";; 2\\) /usr/sbin/ip -6 address add ([0-9a-f:]+)/128 dev " + re.escape(stanza["interface"]) + r" ;; \\*\\) exit 1 ;; esac\\r?\\n?\\Z", line)\n        if match:\n            address = str(ipaddress.IPv6Address(match.group(1)))\n            if address != match.group(1) or address in addresses:\n                raise IPv6AddressError("IPv6 受管地址重复或不是规范形式。")\n            addresses.append(address)\n    newline = "\\r\\n" if "\\r\\n" in actual else "\\n"\n    if not addresses or actual != block_text(stanza["interface"], addresses, newline):\n        raise IPv6AddressError("IPv6 受管块包含外来编辑，未执行其中的命令或覆盖。")\n    start = stanza["header_end"] + sum(len(line) for line in lines[:starts[0]])\n    return addresses, (start, start + len(actual))\n\n\ndef patch_block(text, stanza, addresses):\n    """仅替换目标 iface 的本工具块，保留所有非目标原字节。"""\n    _, span = managed_block(text, stanza)\n    newline = "\\r\\n" if "\\r\\n" in text else "\\n"\n    replacement = block_text(stanza["interface"], addresses, newline)\n    if span:\n        candidate = text[:span[0]] + replacement + text[span[1]:]\n    else:\n        insert = stanza["header_end"]\n        if insert and not text[:insert].endswith(("\\n", "\\r")):\n            replacement = newline + replacement\n        candidate = text[:insert] + replacement + text[insert:]\n    rows = [row for row in stanza_rows(candidate) if row["interface"] == stanza["interface"] and row["family"] == stanza["family"]]\n    if len(rows) != 1 or set(managed_block(candidate, rows[0])[0]) != set(addresses):\n        raise IPv6AddressError("IPv6 局部候选未读回一致。")\n    return candidate\n\n\ndef native_hook(interfaces):\n    """只渲染本工具拥有的有限 /128；原生 ifupdown 调用，不修改 cloud-init。\n\n    原生 hook 可以被 IPv4/IPv6 各调用一次，也有 --all/meta 事件。未知\n    接口和 stop/meta 事件不操作，受管接口在固定私有运行锁下仅 add。\n    自身失败只打印标准错误，原生主接口仍按原规则完成启动。\n    """\n    if not interfaces:\n        return None\n    names = sorted(interface_name(name) for name in interfaces)\n    lines = ["#!/bin/sh", "# " + OWNER + ": canonical native ifupdown hook",\n             "# 只附加受管 IPv6；不替换主地址，不修改 RA/网关/MTU，不在 ifdown 删除。",\n             "# meta、未知接口和停止事件跳过；重复调用只接受健康且唯一的 exact /128。",\n             "umask 077", \'[ "${MODE-}" = "start" ] || exit 0\',\n             \'[ "${PHASE-}" = "post-up" ] || exit 0\',\n             \'case "${ADDRFAM-}" in inet|inet6) ;; *) exit 0 ;; esac\',\n             \'case "${IFACE-}" in \' + "|".join(names) + \') ;; *) exit 0 ;; esac\',\n             "# 私有 /run 目录防止锁符号链接；最多等 10 秒，不无限阻塞原生网络启动。",\n             \'[ ! -L /run/reality-site ] || exit 0\',\n             \'/usr/bin/mkdir -p /run/reality-site || exit 0\',\n             \'[ "$(/usr/bin/stat -c \\\'%u:%a\\\' /run/reality-site)" = "0:700" ] || exit 0\',\n             \'[ ! -L \' + LOCK + \' ] || exit 0\',\n             \'if [ -e \' + LOCK + \' ]; then\',\n             \'    [ -f \' + LOCK + \' ] || exit 0\',\n             \'    [ "$(/usr/bin/stat -c \\\'%u:%a:%h\\\' \' + LOCK + \')" = "0:600:1" ] || exit 0\',\n             \'fi\', \'exec 9>\' + LOCK + \' || exit 0\',\n             \'/usr/bin/flock -w 10 9 || exit 0\',\n             \'ensure_address() {\',\n             \'    iface="$1"; address="$2"\',\n             \'    rows=$(/usr/sbin/ip -o -6 address show) || return 1\',\n             \'    printf \\\'%s\\\\n\\\' "$rows" | /usr/bin/awk -v interface="$iface" -v address="$address" \\\'\',\n             \'        {split($4,a,"/"); if($3=="inet6" && a[1]==address) {n++;\',\n             \'          if($2==interface && a[2]=="128" && $5=="scope" && $6=="global" &&\',\n             \'             $0 !~ /(^|[[:space:]])(tentative|dadfailed|deprecated|dynamic|temporary)([[:space:]]|$)/ &&\',\n             \'             $0 !~ /preferred_lft 0sec/) good++}}\',\n             \'        END{if(n==0)exit 2; exit(n==1 && good==1 ? 0 : 1)}\\\'\',\n             \'    state=$?\',\n             \'    case "$state" in\',\n             \'        0) return 0 ;;\',\n             \'        2) /usr/sbin/ip -6 address add "$address/128" dev "$iface" ;;\',\n             \'        *) return 1 ;;\',\n             \'    esac\', \'}\', \'case "$IFACE" in\']\n    for name in names:\n        lines.append(\'    \' + name + \')\')\n        for address in sorted(interfaces[name]["addresses"], key=lambda value: int(ipaddress.IPv6Address(value))):\n            network = ipaddress.IPv6Network(address + "/64", strict=False)\n            if address_value(address, network) != address:\n                raise IPv6AddressError("原生 hook 候选地址不是规范的有限公网 /128。")\n            lines.append(\'        ensure_address \' + name + \' \' + address +\n                         \' || printf \\\'reality-ipv6: conflict or add failure for %s\\\\n\\\' \' + address + \' >&2\')\n        lines.append(\'        ;;\')\n    lines.extend([\'esac\', \'exit 0\'])\n    return "\\n".join(lines) + "\\n"\n\n\ndef validate_payload(payload):\n    if (not isinstance(payload, dict) or set(payload) != {"schema", "kind", "owner", "machine", "scope", "managed", "active"} or\n            payload["schema"] != SCHEMA or type(payload["schema"]) is not int or payload["kind"] != KIND or payload["owner"] != OWNER):\n        raise IPv6AddressError("IPv6 备份格式不兼容。")\n    machine, scope = payload["machine"], payload["scope"]\n    if (not isinstance(machine, dict) or set(machine) != {"machine_id_sha256", "root_device", "root_inode"} or\n            not re.fullmatch(r"[0-9a-f]{64}", str(machine["machine_id_sha256"])) or\n            any(type(machine[key]) is not int or machine[key] < 0 for key in ("root_device", "root_inode"))):\n        raise IPv6AddressError("IPv6 备份实例身份不兼容。")\n    if (not isinstance(scope, dict) or set(scope) != {"interface", "prefix", "source", "iface_source", "family"} or\n            scope["source"] != HOOK or not SOURCE.fullmatch(str(scope["iface_source"])) or scope["family"] not in ("inet", "inet6")):\n        raise IPv6AddressError("IPv6 备份来源不是本功能的有限 ifupdown 范围。")\n    interface_name(scope["interface"])\n    prefix = prefix_value(scope["prefix"])\n    if str(prefix) != scope["prefix"]:\n        raise IPv6AddressError("IPv6 备份前缀不规范。")\n    for key in ("managed", "active"):\n        rows = payload[key]\n        if (not isinstance(rows, list) or len(rows) > MAX_MANAGED or not all(isinstance(row, str) for row in rows) or len(set(rows)) != len(rows) or\n                any(address_value(row, prefix) != row for row in rows)):\n            raise IPv6AddressError("IPv6 备份地址列表不规范。")\n    if not set(payload["active"]) <= set(payload["managed"]):\n        raise IPv6AddressError("IPv6 备份不能恢复外来运行地址。")\n    return copy.deepcopy(payload)\n\n\n@dataclass(frozen=True)\nclass Plan:\n    before: dict\n    candidate: dict\n    identity: dict\n    sources: dict\n    receipt_text: str | None\n\n    def fingerprint(self):\n        return fingerprint({"before": self.before, "candidate": self.candidate, "identity": self.identity})\n\n\nclass IPv6AddressManager:\n    def __init__(self, deployment, host, *, backup_store=None, native_guard=None,\n                 monotonic=None, sleep=None, random_bits=None):\n        self.deployment, self.host, self.paths = deployment, host, deployment.paths\n        self.run, self.say, self.store = deployment.run, host.say, backup_store\n        self.native_guard = native_guard or self.require_native\n        self.monotonic, self.sleep = monotonic or time.monotonic, sleep or time.sleep\n        self.random_bits = random_bits or secrets.randbits\n        self.receipt = self.paths.at(RECEIPT)\n        self.hook = self.paths.at(HOOK)\n\n    def require_native(self):\n        if os.name != "posix" or os.geteuid() != 0 or self.paths.root.resolve() != Path("/"):\n            raise IPv6AddressError("IPv6 应用要求真实 Debian/Linux root；测试 root 只能使用显式假后端。")\n\n    def command(self, argv, *, timeout=15, check=True):\n        try:\n            result = self.run(argv, check=False, quiet=True, timeout=timeout)\n        except FileNotFoundError as error:\n            raise IPv6AddressError("缺少本项必要的 Debian 原生命令：" + argv[0]) from error\n        if check and result.returncode != 0:\n            raise IPv6AddressError("原生命令未成功：" + " ".join(argv[:4]) + "（状态 " + str(result.returncode) + "）。")\n        return result\n\n    def json_command(self, argv):\n        try:\n            value = json.loads(self.command(argv).stdout)\n        except (ValueError, TypeError) as error:\n            raise IPv6AddressError("原生 ip 未返回兼容 JSON，未猜测网络状态。") from error\n        if not isinstance(value, list):\n            raise IPv6AddressError("原生 ip JSON 不是列表。")\n        return value\n\n    def machine(self):\n        text, _ = read_file(self.paths.at("/etc/machine-id"))\n        value = text.strip()\n        if not re.fullmatch(r"[0-9a-f]{32}", value):\n            raise IPv6AddressError("无法验证当前机器身份。")\n        root = self.paths.root.stat()\n        return {"machine_id_sha256": hashlib.sha256(value.encode("ascii")).hexdigest(),\n                "root_device": root.st_dev, "root_inode": root.st_ino}\n\n    def boot_id(self):\n        """固定 proc 路径有界读取；proc 虚拟文件的 st_size=0 不代表空内容。"""\n        path = self.paths.at("/proc/sys/kernel/random/boot_id")\n        if any(parent.is_symlink() for parent in path.parents):\n            raise IPv6AddressError("boot_id 固定读取路径含链接。")\n        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))\n        try:\n            row = os.fstat(descriptor)\n            if not stat.S_ISREG(row.st_mode) or row.st_uid != 0:\n                raise IPv6AddressError("boot_id 原生读取对象不兼容。")\n            raw = os.read(descriptor, 128)\n        finally:\n            os.close(descriptor)\n        try:\n            value = raw.decode("ascii").strip()\n        except UnicodeDecodeError as error:\n            raise IPv6AddressError("boot_id 不是 ASCII UUID。") from error\n        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value):\n            raise IPv6AddressError("boot_id 原生 UUID 不兼容。")\n        return value\n\n    def runtime(self, interface=None):\n        argv = ["ip", "-j", "-6", "address", "show"] + (["dev", interface] if interface else [])\n        rows = self.json_command(argv)\n        result = []\n        for row in rows:\n            name = row.get("ifname")\n            if not isinstance(name, str) or not IFACE.fullmatch(name):\n                raise IPv6AddressError("原生 ip 网卡名称不兼容。")\n            info = []\n            for item in row.get("addr_info", []):\n                if item.get("family") != "inet6":\n                    continue\n                try:\n                    address = str(ipaddress.IPv6Address(item["local"]))\n                except (KeyError, ValueError) as error:\n                    raise IPv6AddressError("原生 IPv6 地址行不兼容。") from error\n                flags = set(item.get("flags", []))\n                flags.update(key for key in ("tentative", "dadfailed", "deprecated", "dynamic", "temporary") if item.get(key) is True)\n                preferred = ("tentative" not in flags and "dadfailed" not in flags and "deprecated" not in flags and item.get("preferred_life_time", 1) != 0)\n                info.append({"address": address, "prefixlen": item.get("prefixlen"), "scope": item.get("scope"),\n                             "flags": sorted(flags), "protocol": item.get("protocol"), "preferred": preferred})\n            result.append({"interface": name, "ifindex": row.get("ifindex"), "mtu": row.get("mtu"),\n                           "operstate": row.get("operstate"), "link_address": row.get("address"),\n                           "addresses": sorted(info, key=lambda item: int(ipaddress.IPv6Address(item["address"])))})\n        if interface and (len(result) != 1 or result[0]["interface"] != interface):\n            raise IPv6AddressError("所选网卡不存在或原生返回不唯一。")\n        if len({row["interface"] for row in result}) != len(result):\n            raise IPv6AddressError("原生 ip 返回重复接口，未继续推断全机地址占用。")\n        return sorted(result, key=lambda row: row["interface"])\n\n    def routes(self):\n        rows = self.json_command(["ip", "-j", "-6", "route", "show", "table", "main"])\n        # RA 剩余寿命自然减少，不作为 CAS 的状态变化；网关、接口、规则、\n        # metric 和协议仍参与确认。没有修改或关闭 RA。\n        return sorted([{key: copy.deepcopy(value) for key, value in row.items() if key not in ("expires", "cache")}\n                       for row in rows], key=fingerprint)\n\n    def graph(self):\n        """遵循实际 source/source-directory 图，不把闲置 .d 文件当有效来源。"""\n        if self.command(["systemctl", "is-active", "networking.service"], check=False).stdout.strip() != "active":\n            raise IPv6AddressError("未确认 ifupdown networking 为实际管理器；本版不猜持久来源。")\n        for service in ("systemd-networkd.service", "NetworkManager.service"):\n            if self.command(["systemctl", "is-active", service], check=False).stdout.strip() == "active":\n                raise IPv6AddressError("检测到 networkd/NetworkManager；本版暂不自动写该管理器的 IPv6 来源。")\n        for binary in ("ifup", "ifquery"):\n            result = self.command([binary, "--version"])\n            if not re.search(r"(?m)^" + binary + r" version [0-9]+(?:\\.[0-9]+){1,2}(?:[-+][^\\s]+)?\\s*$", result.stdout + "\\n" + result.stderr):\n                raise IPv6AddressError("未确认传统 ifupdown 实现；ifupdown2/未知实现不套用本机 hook 模板。")\n        startup = self.command(["systemctl", "show", "networking.service", "--property=ExecStart", "--value"]).stdout.strip()\n        starts = re.findall(r"\\{\\s*path=(\\S+)\\s*;\\s*argv\\[\\]=(.*?)\\s*;", startup)\n        if (len(starts) != 1 or starts[0][0] not in ("/sbin/ifup", "/usr/sbin/ifup") or\n                starts[0][1].split() != [starts[0][0], "-a", "--read-environment"]):\n            raise IPv6AddressError("networking 实际 ExecStart 不是受支持的原生 ifup 模板；不接受禁脚本、替代 -i 或包装器。")\n        if list(self.paths.at("/etc/netplan").glob("*.yaml")):\n            raise IPv6AddressError("检测到 Netplan YAML；本版不修改其生成的 ifupdown/networkd 结果。")\n        sources, stack = {}, set()\n\n        def visit(logical):\n            if not SOURCE.fullmatch(logical):\n                raise IPv6AddressError("ifupdown 包含本版无法可靠写入的来源路径。")\n            if logical in stack:\n                raise IPv6AddressError("ifupdown source 图存在循环。")\n            if logical in sources:\n                raise IPv6AddressError("ifupdown 同一来源被重复引用。")\n            text, identity = read_file(self.paths.at(logical))\n            # cloud-init 生成的 ifupdown 文件只作为权威 iface 依赖读取/CAS；\n            # 附加地址写原生 if-up.d hook，不关闭或改写 cloud-init 数据源。\n            sources[logical] = (text, identity)\n            if len(sources) > MAX_GRAPH_FILES or sum(len(value[0].encode("utf-8")) for value in sources.values()) > MAX_GRAPH_BYTES:\n                raise IPv6AddressError("ifupdown 来源图过大，未继续自动修改。")\n            stack.add(logical)\n            for clean in native_lines(text):\n                parts = clean.split()\n                if parts[0] not in ("source", "source-directory"):\n                    continue\n                if len(parts) != 2 or not parts[1].startswith("/etc/network/") or any(char in parts[1] for char in "$`\\\\;|{}"):\n                    raise IPv6AddressError("ifupdown source 不是可证明的单个普通路径/glob。")\n                local = self.paths.at(parts[1])\n                if parts[0] == "source-directory":\n                    if local.is_symlink() or not local.is_dir():\n                        raise IPv6AddressError("ifupdown source-directory 不存在或为链接。")\n                    files = sorted((path for path in local.iterdir() if re.fullmatch(r"[A-Za-z0-9_-]+", path.name)), key=str)\n                else:\n                    import glob\n                    files = [Path(value) for value in sorted(glob.glob(str(local)))]\n                for file in files:\n                    visit("/" + file.relative_to(self.paths.root).as_posix())\n            stack.remove(logical)\n\n        visit("/etc/network/interfaces")\n        names = self.command(["ifquery", "--list"]).stdout.split()\n        if not names:\n            raise IPv6AddressError("ifquery 未确认有效 iface，未写持久配置。")\n        automatic = self.command(["ifquery", "--list", "--allow=auto"]).stdout.split()\n        return sources, set(names) & set(automatic)\n\n    def source_for(self, interface, sources, active_names):\n        if interface not in active_names:\n            raise IPv6AddressError("所选网卡不在原生 ifquery auto 启动列表中，无法证明重启时 ifup -a 会执行持久 hook。")\n        rows = []\n        for path, (text, _) in sources.items():\n            import fnmatch\n            for line in native_lines(text):\n                values = line.split()\n                if not values:\n                    continue\n                if values[0] in ("no-scripts", "mapping"):\n                    if len(values) < 2 or any(fnmatch.fnmatchcase(interface, value) for value in values[1:]):\n                        raise IPv6AddressError("实际 ifupdown 来源禁用脚本或映射所选接口，无法证明原生 hook 会按该物理接口执行。")\n                if values[0] == "rename":\n                    if any("=" not in value or any(fnmatch.fnmatchcase(interface, side) for side in value.split("=", 1)) for value in values[1:]):\n                        raise IPv6AddressError("实际 ifupdown 来源会重命名所选接口，未猜测原生 hook 的物理接口。")\n            rows.extend(dict(row, path=path) for row in stanza_rows(text) if row["interface"] == interface)\n        if any(row["family"] not in ("inet", "inet6") for row in rows):\n            raise IPv6AddressError("iface 包含未知地址族，不能证明附加钩子范围。")\n        preferred = [row for row in rows if row["family"] == "inet6"] or [row for row in rows if row["family"] == "inet"]\n        if len(preferred) != 1:\n            raise IPv6AddressError("实际 iface 来源不唯一；未任选闲置配置覆盖。")\n        # 同一接口/地址族的多 iface 语义复杂，保留原功能并要求先人工整理。\n        for family in ("inet", "inet6"):\n            if sum(row["family"] == family for row in rows) > 1:\n                raise IPv6AddressError("同一网卡地址族有多个 iface 定义，未自动改写。")\n        return preferred[0]\n\n    def receipt_value(self, sources, machine):\n        text, identity = read_file(self.receipt, optional=True, private=True)\n        hook_text, hook_identity = read_file(self.hook, optional=True, executable=True)\n        if text is None:\n            if hook_text is not None:\n                raise IPv6AddressError("固定 if-up.d 路径已有脚本但缺少本机归属回执，未认领或覆盖。")\n            return {"schema": SCHEMA, "owner": OWNER, "machine": machine, "status": "active", "interfaces": {}}, text, identity, hook_text, hook_identity\n        try:\n            value = json.loads(text)\n        except ValueError as error:\n            raise IPv6AddressError("IPv6 归属回执不是有效 JSON。") from error\n        if (not isinstance(value, dict) or set(value) != {"schema", "owner", "machine", "status", "interfaces"} or\n                value["schema"] != SCHEMA or type(value["schema"]) is not int or value["owner"] != OWNER or\n                value["machine"] != machine or value["status"] != "active" or not isinstance(value["interfaces"], dict)):\n            raise IPv6AddressError("IPv6 实际来源与本机回执不一致或存在未决修改，未沿用旧数据。")\n        count = 0\n        for name, row in value["interfaces"].items():\n            interface_name(name)\n            if (not isinstance(row, dict) or set(row) != {"iface_source", "family", "addresses"} or\n                    not SOURCE.fullmatch(str(row["iface_source"])) or row["family"] not in ("inet", "inet6") or\n                    not isinstance(row["addresses"], list) or not row["addresses"] or\n                    not all(isinstance(address, str) for address in row["addresses"])):\n                raise IPv6AddressError("IPv6 回执接口或有限地址范围不兼容。")\n            actual_sources = [dict(stanza, path=path) for path, (source_text, _) in sources.items()\n                              for stanza in stanza_rows(source_text) if stanza["interface"] == name and stanza["family"] == row["family"]]\n            if len(actual_sources) != 1 or actual_sources[0]["path"] != row["iface_source"]:\n                raise IPv6AddressError("IPv6 受管接口的实际 ifupdown 来源已迁移，未复用旧归属。")\n            try:\n                canonical_addresses = sorted(set(row["addresses"]), key=lambda address: int(ipaddress.IPv6Address(address)))\n                for address in row["addresses"]:\n                    prefix = ipaddress.IPv6Network(address + "/64", strict=False)\n                    if address_value(address, prefix) != address:\n                        raise IPv6AddressError("IPv6 回执地址不规范。")\n            except ValueError as error:\n                raise IPv6AddressError("IPv6 回执地址不兼容。") from error\n            if row["addresses"] != canonical_addresses:\n                raise IPv6AddressError("IPv6 回执地址有重复或顺序不规范。")\n            count += len(row["addresses"])\n        if count > MAX_MANAGED or hook_text != native_hook(value["interfaces"]):\n            raise IPv6AddressError("实际 if-up.d hook 与回执不是逐字一致的本机模板，未执行未知脚本或覆盖。")\n        return value, text, identity, hook_text, hook_identity\n\n    def choose_scope(self, args=None):\n        runtime, routes = self.runtime(), self.routes()\n        candidates = []\n        defaults = [row for row in routes if row.get("dst") == "default" and row.get("dev")]\n        preferred_interfaces = {row["dev"] for row in defaults if row.get("metric", 0) == min((value.get("metric", 0) for value in defaults), default=0)}\n        for row in runtime:\n            if row["interface"] == "lo" or row["operstate"] not in (None, "UP", "UNKNOWN"):\n                continue\n            prefixes = set()\n            for item in row["addresses"]:\n                address = ipaddress.IPv6Address(item["address"])\n                if item["preferred"] and item["scope"] == "global" and item["prefixlen"] == 64 and address in GLOBAL_SPACE:\n                    prefixes.add(str(ipaddress.IPv6Network(item["address"] + "/64", strict=False)))\n            candidates.extend((row["interface"], prefix) for prefix in sorted(prefixes))\n        if preferred_interfaces:\n            preferred = [row for row in candidates if row[0] in preferred_interfaces]\n            candidates = preferred or candidates\n        requested_interface = getattr(args, "ipv6_interface", None) if args is not None else None\n        requested_prefix = getattr(args, "ipv6_prefix", None) if args is not None else None\n        if requested_interface:\n            interface_name(requested_interface)\n            if not any(row["interface"] == requested_interface for row in runtime):\n                raise IPv6AddressError("手工指定的网卡在本机不存在。")\n            candidates = [row for row in candidates if row[0] == requested_interface]\n        if requested_prefix:\n            prefix = str(prefix_value(requested_prefix))\n            candidates = [row for row in candidates if row[1] == prefix]\n        if len(candidates) == 1:\n            interface, prefix = candidates[0]\n            self.say("自动读取：网卡 " + interface + "；IPv6 前缀 " + prefix + "。")\n            return interface, prefix\n        if candidates:\n            self.say("检测到多个实际出口/前缀：")\n            for index, (interface, prefix) in enumerate(candidates, 1):\n                self.say("  " + str(index) + ": " + interface + " / " + prefix)\n            choice = self.host.ask("选择一个序号", "1")\n            if not str(choice).isdigit() or not 1 <= int(choice) <= len(candidates):\n                raise IPv6AddressError("IPv6 接口/前缀序号无效。")\n            return candidates[int(choice) - 1]\n        interface = requested_interface\n        if not interface:\n            names = sorted({row["interface"] for row in runtime if row["interface"] != "lo"})\n            if len(names) == 1:\n                interface = names[0]\n                self.say("自动读取网卡：" + interface + "；未检测到可用的全局 /64。")\n            else:\n                interface = self.host.ask("未读取到唯一 IPv6 出口网卡，请输入实际网卡名", "")\n        interface_name(interface)\n        if not any(row["interface"] == interface for row in runtime):\n            raise IPv6AddressError("输入网卡在本机不存在。")\n        prefix = requested_prefix or self.host.ask("未读取到 /64，请输入服务商明确分配的完整 /64 前缀", "")\n        return interface, str(prefix_value(prefix))\n\n    def capture(self, interface, prefix):\n        interface_name(interface)\n        prefix = prefix_value(prefix)\n        machine = self.machine()\n        sources, names = self.graph()\n        source = self.source_for(interface, sources, names)\n        receipt, receipt_text, receipt_identity, hook_text, hook_identity = self.receipt_value(sources, machine)\n        owned = receipt["interfaces"].get(interface, {}).get("addresses", [])\n        managed = sorted((value for value in owned if ipaddress.IPv6Address(value) in prefix), key=lambda value: int(ipaddress.IPv6Address(value)))\n        all_runtime = self.runtime()\n        selected = [row for row in all_runtime if row["interface"] == interface]\n        if len(selected) != 1:\n            raise IPv6AddressError("所选网卡不存在或原生返回不唯一。")\n        runtime = selected[0]\n        active = []\n        for row in runtime["addresses"]:\n            if row["address"] in managed:\n                if row["prefixlen"] != 128 or {"dynamic", "temporary"} & set(row["flags"]) or row["scope"] != "global" or not row["preferred"]:\n                    raise IPv6AddressError("受管地址的运行归属/状态已改变，未删除或覆盖。")\n                active.append(row["address"])\n        payload = {"schema": SCHEMA, "kind": KIND, "owner": OWNER, "machine": machine,\n                   "scope": {"interface": interface, "prefix": str(prefix), "source": HOOK,\n                             "iface_source": source["path"], "family": source["family"]},\n                   "managed": managed, "active": sorted(active, key=lambda value: int(ipaddress.IPv6Address(value)))}\n        validate_payload(payload)\n        identity = {"machine": machine, "boot_id": self.boot_id(), "sources": {key: value[1] for key, value in sources.items()},\n                    "receipt": receipt_identity, "runtime": runtime, "all_runtime": all_runtime,\n                    "routes": self.routes(), "source": source, "hook": hook_identity,\n                    "hook_text": hook_text, "managed_interfaces": receipt["interfaces"]}\n        return payload, sources, receipt_text, identity\n\n    def prepare(self, interface, prefix, *, additions=None, restore=None):\n        before, sources, receipt_text, identity = self.capture(interface, prefix)\n        candidate = copy.deepcopy(before)\n        if restore is not None:\n            old = validate_payload(restore)\n            if old["machine"] != before["machine"] or old["scope"] != before["scope"]:\n                raise IPv6AddressError("IPv6 备份属于其他实例或实际 iface 来源已迁移，未套用旧来源。")\n            candidate["managed"], candidate["active"] = old["managed"], old["active"]\n        else:\n            additions = additions or []\n            if not 1 <= len(additions) <= MAX_BATCH:\n                raise IPv6AddressError("本次新增地址数量不合法。")\n            for value in additions:\n                if address_value(value, prefix) != value:\n                    raise IPv6AddressError("新增 IPv6 地址不是规范形式。")\n            candidate["managed"] = sorted(set(before["managed"]) | set(additions), key=lambda value: int(ipaddress.IPv6Address(value)))\n            candidate["active"] = sorted(set(before["active"]) | set(additions), key=lambda value: int(ipaddress.IPv6Address(value)))\n        validate_payload(candidate)\n        total_managed = sum(len(row["addresses"]) for row in identity["managed_interfaces"].values())\n        if len(candidate["managed"]) + total_managed - len(before["managed"]) > MAX_MANAGED:\n            raise IPv6AddressError("本工具附加地址总量超过 " + str(MAX_MANAGED) + "，请先整理已有配置。")\n        occupied = {row["address"] for device in identity["all_runtime"] for row in device["addresses"]}\n        for value in set(candidate["active"]) - set(before["active"]):\n            if value in occupied:\n                raise IPv6AddressError("候选与管理员已有地址冲突，未认领该地址。")\n        fresh = self.capture(interface, prefix)\n        if fresh[0] != before or fresh[3] != identity:\n            raise IPv6AddressError("IPv6 预检读取期间来源或运行态改变。")\n        return Plan(before, candidate, identity, sources, receipt_text)\n\n    def assert_current(self, plan):\n        scope = plan.before["scope"]\n        payload, _, _, identity = self.capture(scope["interface"], scope["prefix"])\n        if payload != plan.before or identity != plan.identity:\n            raise IPv6AddressError("确认期间 IPv6 实际来源/运行态改变，请重新进入本菜单。")\n\n    def runtime_guard(self, plan, own_changed):\n        """仅所选接口的自身 DAD/附加 /128 可以变化，全机其他地址继续 CAS。"""\n        interface = plan.before["scope"]["interface"]\n        current = self.runtime()\n        before = copy.deepcopy(plan.identity["all_runtime"])\n        for devices in (current, before):\n            for device in devices:\n                if device["interface"] == interface:\n                    device["addresses"] = [row for row in device["addresses"] if row["address"] not in own_changed]\n        if current != before:\n            raise IPv6AddressError("原有地址/网卡状态在本项操作期间改变，未覆盖。")\n        routes = self.routes()\n        def without_own(rows):\n            return [row for row in rows if not (row.get("protocol") == "kernel" and row.get("dst", "").removesuffix("/128") in own_changed)]\n        if without_own(routes) != without_own(plan.identity["routes"]):\n            raise IPv6AddressError("IPv6 原有路由在本项操作期间改变，未修改网关。")\n\n    def wait_dad(self, interface, values):\n        deadline = self.monotonic() + 12\n        remaining = set(values)\n        while remaining:\n            rows = {row["address"]: row for row in self.runtime(interface)[0]["addresses"]}\n            for value in list(remaining):\n                row = rows.get(value)\n                if row is None or row["prefixlen"] != 128 or "dadfailed" in row["flags"]:\n                    raise IPv6AddressError("新增地址缺失、前缀改变或重复地址检测失败：" + value)\n                if row["preferred"]:\n                    remaining.remove(value)\n            if remaining:\n                if self.monotonic() >= deadline:\n                    raise IPv6AddressError("新增地址 DAD 超时，未禁用 DAD：" + ", ".join(sorted(remaining)))\n                self.sleep(0.2)\n\n    def probe_address(self, interface, address):\n        for host, url in PROBES:\n            result = self.command(["curl", "-q", "-6", "--noproxy", "*", "--interface", address,\n                "--connect-timeout", "5", "--max-time", "12", "--output", os.devnull,\n                "--write-out", "%{http_code}\\t%{local_ip}\\t%{remote_ip}\\t%{ssl_verify_result}", url], timeout=15, check=False)\n            values = result.stdout.strip().split("\\t")\n            if result.returncode != 0 or len(values) != 4:\n                continue\n            code, local, remote, tls = values\n            try:\n                target = ipaddress.IPv6Address(remote)\n                if ipaddress.IPv6Address(local) != ipaddress.IPv6Address(address):\n                    continue\n            except ValueError:\n                continue\n            if not code.isdigit() or not 200 <= int(code) <= 499 or tls != "0" or target not in GLOBAL_SPACE:\n                continue\n            routes = self.json_command(["ip", "-j", "-6", "route", "get", str(target), "from", address])\n            if len(routes) != 1 or routes[0].get("dev") != interface or routes[0].get("type") in ("unreachable", "blackhole", "prohibit"):\n                continue\n            return {"address": address, "probe_host": host, "source_verified": True, "tls_verified": True}\n        raise IPv6AddressError("新增 IPv6 的指定源 HTTPS/路由均未通过，未宣称该地址可用：" + address)\n\n    def write_file(self, path, text, expected, *, private=False, executable=False, on_commit=None):\n        """原子替换并记录提交身份，再进行可失败的读回核验。\n\n        os.replace 已完成而读回临时失败时，调用方仍知道自己的新 inode、\n        已知字节 SHA 和扩展属性，可以进行完整 CAS 后的有限回撤。若文件\n        被他人同期修改，实际身份不匹配便保留现场，不覆盖管理员内容。\n        """\n        if read_file(path, optional=True, private=private, executable=executable)[1] != expected:\n            raise IPv6AddressError("IPv6 来源在写入前已改变。")\n        for parent in Path(path).parents:\n            if parent.is_symlink():\n                raise IPv6AddressError("IPv6 写入父路径含链接。")\n        if text is None:\n            # 最后一项受管地址移除时才删除本工具完整规范 hook/回执。\n            # absence 同样作为提交身份记录；管理员随后新建的文件不会被回撤覆盖。\n            if not expected.get("absent"):\n                Path(path).unlink()\n                if on_commit is not None:\n                    on_commit({"absent": True})\n            if read_file(path, optional=True, private=private, executable=executable)[1] != {"absent": True}:\n                raise IPv6AddressError("IPv6 自有文件删除后被并发创建，未认领外来内容。")\n            return {"absent": True}\n        Path(path).parent.mkdir(parents=True, exist_ok=True)\n        descriptor, name = tempfile.mkstemp(prefix=".reality-ipv6-", dir=Path(path).parent)\n        temporary = Path(name)\n        try:\n            mode = 0o600 if private else 0o700 if executable else expected.get("mode", 0o644)\n            raw = text.encode("utf-8")\n            with os.fdopen(descriptor, "wb") as stream:\n                if hasattr(os, "fchmod"):\n                    os.fchmod(stream.fileno(), mode)\n                else:\n                    temporary.chmod(mode)\n                if hasattr(os, "fchown"):\n                    os.fchown(stream.fileno(), expected.get("uid", 0), expected.get("gid", 0))\n                if not expected.get("absent") and hasattr(os, "listxattr"):\n                    original_attributes = xattrs(path)\n                    for attribute in set(xattrs(temporary)) - set(original_attributes):\n                        os.removexattr(temporary, attribute)\n                    for attribute, value in original_attributes.items():\n                        os.setxattr(temporary, attribute, value)\n                    if xattrs(temporary) != original_attributes:\n                        raise IPv6AddressError("IPv6 原生来源扩展属性未完整保留，未提交。")\n                stream.write(raw)\n                stream.flush()\n                os.fsync(stream.fileno())\n                temporary_identity = os.fstat(stream.fileno())\n                committed_attributes = xattrs(temporary)\n                if os.name != "nt" and (stat.S_IMODE(temporary_identity.st_mode) != mode or\n                        temporary_identity.st_uid != expected.get("uid", 0) or temporary_identity.st_gid != expected.get("gid", 0)):\n                    raise IPv6AddressError("IPv6 原生来源 owner/mode 未完整保留，未提交。")\n            if read_file(path, optional=True, private=private, executable=executable)[1] != expected:\n                raise IPv6AddressError("IPv6 来源在原子提交前改变。")\n            os.replace(temporary, path)\n            committed = Path(path).lstat()\n            if (committed.st_dev, committed.st_ino) != (temporary_identity.st_dev, temporary_identity.st_ino):\n                raise IPv6AddressError("IPv6 原子提交后目标被并发替换，未认领新的外来文件。")\n            committed_identity = file_identity(committed, raw, committed_attributes)\n            if on_commit is not None:\n                on_commit(committed_identity)\n        finally:\n            temporary.unlink(missing_ok=True)\n        actual_text, identity = read_file(path, private=private, executable=executable)\n        if (actual_text != text or identity != committed_identity or (os.name != "nt" and\n                (identity["mode"] != mode or identity["uid"] != expected.get("uid", 0) or identity["gid"] != expected.get("gid", 0)))):\n            raise IPv6AddressError("IPv6 来源提交后未读回候选。")\n        return identity\n\n    def verify(self, plan):\n        scope = plan.candidate["scope"]\n        current, _, _, identity = self.capture(scope["interface"], scope["prefix"])\n        if current != plan.candidate:\n            raise IPv6AddressError("IPv6 运行态与持久受管地址未读回一致。")\n        if identity["sources"] != plan.identity["sources"]:\n            raise IPv6AddressError("IPv6 只读原生 iface 来源在提交后改变，未覆盖。")\n        return True\n\n    def apply(self, plan, *, approved=False, operation="allocate"):\n        if approved is not True:\n            return {"status": "cancelled", "unchanged": True}\n        self.native_guard()\n        self.assert_current(plan)\n        if plan.before == plan.candidate:\n            return {"status": "unchanged", "unchanged": True, "verified": True}\n        scope = plan.before["scope"]\n        interface, path = scope["interface"], self.paths.at(scope["source"])\n        # 配置写入不是 namespace 沙箱。备份在第一条 ip add/del 之前保存，\n        # 未决/运行态未知也留证据；外部 RestoreCoordinator 已备份时 store=None。\n        history = self.store.create(FEATURE, plan.before,\n            summary=("附加 IPv6 /128；保留原主地址、RA、网关和非受管配置。",), operation=operation) if self.store is not None else None\n        context = self.store.native_operation(history) if history else nullcontext()\n        added, removed, attempted_add, attempted_del, written, probes = [], [], [], [], {}, []\n        before_text = plan.identity["hook_text"]\n        original_receipt = plan.receipt_text\n        new_values = sorted(set(plan.candidate["active"]) - set(plan.before["active"]))\n        del_values = sorted(set(plan.before["active"]) - set(plan.candidate["active"]))\n        own_changed = set(new_values) | set(del_values)\n        with context as history_scope:\n            try:\n                for address in new_values:\n                    self.runtime_guard(plan, set(added))\n                    self.say("正在添加并验证 IPv6：" + address + "/128。")\n                    attempted_add.append(address)\n                    self.command(["ip", "-6", "address", "add", address + "/128", "dev", interface])\n                    added.append(address)\n                self.wait_dad(interface, added)\n                for address in added:\n                    probes.append(self.probe_address(interface, address))\n                self.runtime_guard(plan, set(added))\n                # 来源 graph/回执仍使用确认前的 identities，不能在新增后\n                # capture 并认领管理员的并发编辑。只原样核对权威来源文件。\n                sources, names = self.graph()\n                if {key: value[1] for key, value in sources.items()} != plan.identity["sources"]:\n                    raise IPv6AddressError("IPv6 源文件在验证期间被编辑。")\n                receipt, _, receipt_identity, _, hook_identity = self.receipt_value(sources, plan.before["machine"])\n                if receipt_identity != plan.identity["receipt"]:\n                    raise IPv6AddressError("IPv6 回执在验证期间被编辑。")\n                if hook_identity != plan.identity["hook"]:\n                    raise IPv6AddressError("IPv6 原生 hook 在验证期间被编辑。")\n                stanza = self.source_for(interface, sources, names)\n                if stanza["path"] != scope["iface_source"] or stanza["family"] != scope["family"]:\n                    raise IPv6AddressError("IPv6 原生 iface 来源在验证期间迁移。")\n                all_owned = receipt["interfaces"].get(interface, {}).get("addresses", [])\n                other = [value for value in all_owned if ipaddress.IPv6Address(value) not in prefix_value(scope["prefix"])]\n                all_candidate = sorted(set(other) | set(plan.candidate["managed"]), key=lambda value: int(ipaddress.IPv6Address(value)))\n                if all_candidate:\n                    receipt["interfaces"][interface] = {"iface_source": scope["iface_source"], "family": scope["family"], "addresses": all_candidate}\n                else:\n                    receipt["interfaces"].pop(interface, None)\n                candidate_text = native_hook(receipt["interfaces"])\n                if candidate_text != before_text:\n                    written["source"] = self.write_file(path, candidate_text, plan.identity["hook"], executable=True,\n                        on_commit=lambda value: written.update(source=value))\n                receipt_candidate = canonical(receipt).decode("utf-8") if receipt["interfaces"] else None\n                if receipt_candidate != original_receipt:\n                    written["receipt"] = self.write_file(self.receipt, receipt_candidate, plan.identity["receipt"], private=True,\n                        on_commit=lambda value: written.update(receipt=value))\n                self.command(["ifquery", "--list"])\n                if candidate_text is not None:\n                    listed = self.command(["run-parts", "--test", "/etc/network/if-up.d"]).stdout.splitlines()\n                    if HOOK not in listed:\n                        raise IPv6AddressError("原生 run-parts 未列出可执行的固定 IPv6 hook，未宣称持久配置可用。")\n                for address in del_values:\n                    self.runtime_guard(plan, set(added) | set(removed))\n                    rows = {row["address"]: row for row in self.runtime(interface)[0]["addresses"]}\n                    if address not in rows or rows[address]["prefixlen"] != 128 or not rows[address]["preferred"]:\n                        raise IPv6AddressError("恢复要撤销的附加地址已被他人修改，未执行删除。")\n                    attempted_del.append(address)\n                    self.command(["ip", "-6", "address", "del", address + "/128", "dev", interface])\n                    removed.append(address)\n                self.runtime_guard(plan, own_changed)\n                self.verify(plan)\n            except BaseException as error:\n                try:\n                    self.runtime_guard(plan, own_changed)\n                    runtime_now = {row["address"]: row for row in self.runtime(interface)[0]["addresses"]}\n                    # 命令异常/非零退出之后出现的未确认地址也可能是并发\n                    # 管理员写入，不能凭“曾尝试 add”就认领并删除。反之，\n                    # del 的结果未知且地址消失也不自动重发；保留未决备份。\n                    if any(value in runtime_now for value in set(attempted_add) - set(added)) or any(\n                            value not in runtime_now for value in set(attempted_del) - set(removed)):\n                        raise IPv6AddressError("原生地址命令结果未知，保留当前状态，未把并发地址当作自有回撤。")\n                    # 只回撤仍等于本轮候选的自有文件；未写来源也要保持原\n                    # 身份，管理员的同期修改不会被旧整份文件覆盖。\n                    for logical, (_, expected) in plan.sources.items():\n                        current_identity = read_file(self.paths.at(logical))[1]\n                        if current_identity != expected:\n                            raise IPv6AddressError("IPv6 失败期间来源被他人修改。")\n                    if read_file(self.hook, optional=True, executable=True)[1] != written.get("source", plan.identity["hook"]):\n                        raise IPv6AddressError("IPv6 失败期间原生 hook 被他人修改。")\n                    if read_file(self.receipt, optional=True, private=True)[1] != written.get("receipt", plan.identity["receipt"]):\n                        raise IPv6AddressError("IPv6 失败期间回执被他人修改。")\n                    for address in removed:\n                        self.command(["ip", "-6", "address", "add", address + "/128", "dev", interface])\n                    self.wait_dad(interface, removed)\n                    for address in added:\n                        rows = {row["address"]: row for row in self.runtime(interface)[0]["addresses"]}\n                        if address in rows:\n                            if rows[address]["prefixlen"] != 128 or {"dynamic", "temporary"} & set(rows[address]["flags"]):\n                                raise IPv6AddressError("新增地址的运行归属已改变。")\n                            self.command(["ip", "-6", "address", "del", address + "/128", "dev", interface])\n                    if "source" in written:\n                        self.write_file(path, before_text, written["source"], executable=True)\n                    if "receipt" in written:\n                        self.write_file(self.receipt, original_receipt, written["receipt"], private=True)\n                    final = self.capture(interface, scope["prefix"])[0]\n                    if final != plan.before:\n                        raise IPv6AddressError("IPv6 有限回撤未读回原状态。")\n                    self.runtime_guard(plan, set())\n                except BaseException as rollback_error:\n                    if history:\n                        self.store.finish(history_scope.record, status="recovery_pending", result={"verified": False, "error_type": type(error).__name__})\n                    raise IPv6AddressError("IPv6 回撤尚未确认；保留相关备份与当前来源。") from rollback_error\n                if history:\n                    self.store.finish(history_scope.record, status="failed", result={"rolled_back": True, "error_type": type(error).__name__})\n                raise\n            if history:\n                self.store.finish(history_scope.record, status="complete", result={"verified": True, "added": added, "removed": removed})\n        if added:\n            self.say("新增 IPv6 已通过 DAD、指定源 IPv6 路由与 HTTPS 出站检查；已保存原生 hook。")\n        else:\n            self.say("受管 IPv6 恢复已核对地址与实际原生 hook。")\n        self.say("重启后持久性与外部 TCP/UDP 入站需另行验收。")\n        return {"status": "active", "verified": True, "added": added, "removed": removed,\n                "source": scope["source"], "probes": probes, "reboot_verified": False,\n                "external_inbound_verified": False}\n\n    @contextmanager\n    def lock(self):\n        """只在最终确认后取得功能锁；prepare 不创建锁/备份/临时地址。"""\n        if fcntl is None:\n            raise IPv6AddressError("正式 IPv6 功能锁需要 Linux flock。")\n        path = self.paths.at(LOCK)\n        for parent in path.parents:\n            if parent.is_symlink():\n                raise IPv6AddressError("IPv6 锁父路径含链接。")\n        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)\n        parent_stat = path.parent.stat()\n        if parent_stat.st_uid != 0 or stat.S_IMODE(parent_stat.st_mode) != 0o700:\n            raise IPv6AddressError("IPv6 私有运行锁目录身份异常。")\n        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)\n        try:\n            row = os.fstat(descriptor)\n            if not stat.S_ISREG(row.st_mode) or row.st_nlink != 1 or row.st_uid != 0 or stat.S_IMODE(row.st_mode) != 0o600:\n                raise IPv6AddressError("IPv6 锁文件身份异常。")\n            try:\n                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)\n            except BlockingIOError as error:\n                raise IPv6AddressError("IPv6 地址菜单当前有另一项操作。") from error\n            if path.stat().st_ino != row.st_ino:\n                raise IPv6AddressError("IPv6 锁在取得期间被替换。")\n            yield\n        finally:\n            os.close(descriptor)\n\n    def setup(self, args=None):\n        self.native_guard()\n        interface, prefix = self.choose_scope(args)\n        before, _, _, identity = self.capture(interface, prefix)\n        count_value = getattr(args, "ipv6_count", None) if args is not None else None\n        if count_value is None:\n            count_value = self.host.ask("本次新增数量（每次 1–" + str(MAX_BATCH) + "）", "1")\n        if not str(count_value).isdigit():\n            raise IPv6AddressError("新增数量需为整数。")\n        count = int(count_value)\n        first = getattr(args, "ipv6_address", None) if args is not None else None\n        if first is None:\n            first = self.host.ask("起始完整 IPv6 或 ::100 后缀（回车自动随机生成）", "")\n        occupied = {row["address"] for device in identity["all_runtime"] for row in device["addresses"]}\n        occupied.update(row["gateway"] for row in identity["routes"] if row.get("gateway"))\n        additions = requested_addresses(prefix, first, count, occupied, random_bits=self.random_bits)\n        if self.paths.root.resolve() == Path("/"):\n            for value in additions:\n                address_value(value, prefix, allow_documentation=False)\n        plan = self.prepare(interface, prefix, additions=additions)\n        self.say("将新增 " + str(len(additions)) + " 个 /128；实际持久 hook：" + plan.before["scope"]["source"] + "。")\n        self.say("已核实的原生 iface 来源（只读保留）：" + plan.before["scope"]["iface_source"] + "。")\n        for value in additions:\n            self.say("  " + value + "/128")\n        self.say("接口显示 /64 不证明整段归属；确认前请已核实服务商允许使用所选整段。")\n        if self.host.confirm_yes_no("确认已获整段地址分配并执行 IPv6 新增与持久配置") is not True:\n            self.say("已取消；未增加地址、未写配置、未创建相关备份。")\n            return {"status": "cancelled", "unchanged": True}\n        if self.store is None or BACKUP_MODULE is None:\n            raise IPv6AddressError("IPv6 配置缺少统一操作备份，未执行地址修改。")\n        with self.lock():\n            self.assert_current(plan)\n            if self.store is not None:\n                for record in self.store.list(FEATURE):\n                    if record.manifest["status"] in BACKUP_MODULE.PROTECTED_STATUSES:\n                        raise IPv6AddressError("IPv6 功能存在未决操作，须先核实相关运行状态。")\n            return self.apply(plan, approved=True)\n\n\ndef register_handlers(registry, deployment, host, args=None):\n    """统一恢复菜单调用；只合并本功能块和归属 /128，不执行历史 hooks。"""\n    if BACKUP_MODULE is None:\n        raise IPv6AddressError("IPv6 恢复缺少统一备份协议。")\n    manager = IPv6AddressManager(deployment, host)\n    applied = {}\n\n    def prepare(payload):\n        value = validate_payload(payload)\n        scope = value["scope"]\n        current = manager.prepare(scope["interface"], scope["prefix"], restore=value)\n        return BACKUP_MODULE.RestorePlan(current.before, current.candidate,\n            ("仅恢复本机所选前缀的受管附加 /128 与原生 if-up.d 钩子中的对应条目；原 iface 来源保持只读。",\n             "保留当前其他前缀、外来地址、原主 IPv6、RA、默认网关和原生网络功能。"), current.identity)\n\n    def apply(plan):\n        scope = plan.candidate["scope"]\n        current = manager.prepare(scope["interface"], scope["prefix"], restore=plan.candidate)\n        fresh = BACKUP_MODULE.RestorePlan(current.before, current.candidate, plan.summary, current.identity)\n        if fresh.fingerprint() != plan.fingerprint():\n            raise IPv6AddressError("IPv6 恢复前来源或地址已改变。")\n        result = manager.apply(current, approved=True, operation="restore")\n        applied.update(fingerprint=plan.fingerprint(), current=current)\n        return result\n\n    def verify(plan, result):\n        return (isinstance(result, dict) and result.get("verified") is True and\n                applied.get("fingerprint") == plan.fingerprint() and manager.verify(applied["current"]))\n\n    registry.register(FEATURE, BACKUP_MODULE.RestoreHandler(prepare, apply, verify, manager.lock))\n'
ACTIVE_OPERATION_HISTORY = contextvars.ContextVar("reality_site_operation_history", default=None)
# IPv6 分配只在自己的入口传播网卡、前缀、起始地址和数量；所有值仍由
# 助手根据本轮原生网络来源校验，手工参数不能绕过服务商权限或地址冲突。
IPV6_ADDRESS_ARGUMENTS = ("ipv6_interface", "ipv6_prefix", "ipv6_address", "ipv6_count")
# SOCKS 凭据不放在命令行；这里只传播与本项有关的监听、名称和私有文件路径。
SOCKS_ARGUMENTS = ("socks_listen", "socks_port", "socks_tag", "socks_username", "socks_server", "socks_password_file")
# 数值参数以 None 表示未显式提供，由网络助手在独立流程内选择默认值。
# 这样即使手工填入默认秒数，也能阻止调优参数误传到其他业务动作。
TUNE_VALUE_ARGUMENTS = ("tune_vps_mbps", "tune_down_mbps", "tune_up_mbps", "tune_devices",
                        "tune_address4", "tune_address6", "tune_seconds", "tune_join_timeout")
TUNE_FLAG_ARGUMENTS = ("tune_no_swap", "tune_skip_compare", "tune_dry_run", "tune_no_fallback")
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


class TerminalInputError(ValueError):
    """终端已关闭或不存在：与可重新选择的普通菜单输入错误分开。"""


class OperationInterrupted(RuntimeError):
    """交互动作收到 SIGINT，按普通异常进入该动作已有的恢复分支。"""


@contextmanager
def menu_interrupts():
    """仅在菜单执行动作期间把 Ctrl+C 交给已有事务恢复逻辑。

    原事务捕获 Exception；默认 KeyboardInterrupt 属于 BaseException，直接
    返回菜单会跳过恢复。首次 SIGINT 改为普通异常，并暂时忽略重复 SIGINT，
    让恢复过程执行完；离开动作后恢复原信号处理器。命令行动作保持原语义。
    """
    previous = signal.getsignal(signal.SIGINT)

    def interrupt(signum, frame):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise OperationInterrupted("操作收到 Ctrl+C")

    try:
        signal.signal(signal.SIGINT, interrupt)
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def ask(prompt, default=""):
    suffix = " [" + str(default) + "]" if default != "" else ""
    try:
        if sys.stdin.isatty():
            result = input(prompt + suffix + "：").strip()
        else:
            with open("/dev/tty", "r+", encoding="utf-8") as terminal:
                terminal.write(prompt + suffix + "：")
                terminal.flush()
                raw = terminal.readline()
                if raw == "":
                    raise EOFError("控制终端已关闭")
                result = raw.strip()
    except (EOFError, OSError) as error:
        raise TerminalInputError("终端输入已结束；非交互运行请提供具体动作和参数，使用 --help 查看。") from error
    return result or str(default)


def confirm_yes_no(prompt, *, asker=None):
    """仅解析操作确认；普通域名、日期、密码、列表选择仍由 ask 处理。

    用户明确要求所有确认只使用 y/n，直接回车为 n。保持 EOF 和控制
    终端异常向上传递，不能把失效终端当成拒绝后反复刷菜单。非 y/n
    输入明确拒绝本次操作，也不能把旧版 APPLY 等关键字视作同意。
    asker 用于已有内核管理器的测试注入，不改变该边界的调用方式。
    """
    response = (asker or ask)(prompt + "（y/n，回车默认 n）")
    value = str(response).strip().lower()
    if value in ("", "n"):
        return False
    if value == "y":
        return True
    raise ValueError("操作确认只接受 y 或 n；本次未执行，请重新选择。")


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


def public_certificate_address(value):
    """公共 HTTP-01 目标须为单播地址；is_global 本身不排除组播。"""
    address = ipaddress.ip_address(value)
    return address.is_global and not address.is_multicast and "%" not in str(address)


class ACMEDNSHTTPSRedirect(urllib.request.HTTPRedirectHandler):
    """公网 DNS 查询始终验证 HTTPS，拒绝被重定向到明文 HTTP。"""
    def redirect_request(self, request, fp, code, message, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise RuntimeError("ACME 公网 DNS 查询被重定向到非 HTTPS 地址。")
        return super().redirect_request(request, fp, code, message, headers, newurl)


def public_certificate_addresses(name):
    """通过公开 HTTPS DNS 核对 A/AAAA，不修改任何系统解析配置。

    主机名常在 /etc/hosts 中映射到回环，glibc NSS 和某些本地 DNS stub 都
    可以返回这个合法映射。证书由 CA 从公网验证，所以本机映射异常时直接
    查询 Google DNS，网络/协议失败再用 Cloudflare DNS 备用。两个服务均有
    IPv6 HTTPS 入口；连接沿用系统 TLS CA 验证，不依赖 IPv4 字面地址，
    也不读取 HTTP_PROXY/HTTPS_PROXY。这里的结果仍不证明公网 80 已可达。
    """
    name = domain(name)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), ACMEDNSHTTPSRedirect())
    failures = []
    for label, base in (("Google DNS", "https://dns.google/resolve"),
                        ("Cloudflare DNS", "https://cloudflare-dns.com/dns-query")):
        addresses = set()
        try:
            # 即使服务器仅有 IPv6，也检查 A 与 AAAA；没有 A 是正常结果，
            # 不能补造 127.0.0.1 或把 IPv6-only 判为证书申请条件不满足。
            for kind, number in (("A", 1), ("AAAA", 28)):
                url = base + "?" + urllib.parse.urlencode({"name": name, "type": kind})
                request = urllib.request.Request(url, headers={"Accept": "application/dns-json",
                    "User-Agent": "Reality-Site-Setup/" + VERSION})
                with opener.open(request, timeout=10) as response:
                    if response.status != 200:
                        raise ValueError("DNS HTTPS 状态码不是 200。")
                    data = response.read(65537)
                if len(data) > 65536:
                    raise ValueError("DNS 响应超过允许长度。")
                result = json.loads(data)
                if (not isinstance(result, dict) or type(result.get("Status")) is not int or
                        result["Status"] != 0 or not isinstance(result.get("Answer", []), list)):
                    raise ValueError("DNS 返回错误状态或不兼容的数据。")
                for record in result.get("Answer", []):
                    if not isinstance(record, dict) or type(record.get("type")) is not int:
                        raise ValueError("DNS Answer 不是记录列表。")
                    if record.get("type") == number:
                        value = record.get("data", "")
                        if not isinstance(value, str):
                            raise ValueError("DNS 地址不是字符串。")
                        address = ipaddress.ip_address(value)
                        if address.version != (4 if number == 1 else 6):
                            raise ValueError("DNS 地址与 A/AAAA 记录类型不一致。")
                        addresses.add(str(address))
        except (OSError, ValueError, http.client.HTTPException) as error:
            failures.append(label + "：" + str(error))
            continue
        if not addresses:
            failures.append(label + "：没有可用的 A/AAAA 记录。")
            continue
        invalid = [value for value in sorted(addresses) if not public_certificate_address(value)]
        if invalid:
            raise RuntimeError("公网 DNS 的 A/AAAA 包含非公网地址：" + ", ".join(invalid) +
                               "；尚未修改服务或申请证书。")
        say(label + " 核对的公网 A/AAAA：" + ", ".join(sorted(addresses)))
        return sorted(addresses)
    raise RuntimeError("无法核对公网 A/AAAA；保留 hosts 与系统 DNS，尚未申请证书。\n" +
                       "\n".join(failures))


def certificate_addresses(name, *, public_resolver=None):
    """先读取 NSS；本地映射异常时用公网结果，不删除合法主机名映射。

    IPv6-only 可以只有 AAAA。本机 getaddrinfo 遵循 hosts/NSS 配置；调用者
    提供 public_resolver 时，非公网、空结果或解析失败会触发只读公网查询。
    公网查询也失败时才停止。无 resolver 的纯检查保持 fail-closed，方便
    离线测试；任何分支都不修改 hosts、系统 DNS、路由或防火墙。
    """
    def query_public():
        # 调用边界再次验证完整结果，不能让空结果或混合私网记录绕过检查。
        values = public_resolver(name)
        if not isinstance(values, list) or not values or not all(isinstance(value, str) for value in values):
            raise RuntimeError("公网 DNS 未返回完整地址列表，尚未申请证书。")
        try:
            result = sorted({str(ipaddress.ip_address(value)) for value in values})
        except ValueError as error:
            raise RuntimeError("公网 DNS 地址格式错误，尚未申请证书。") from error
        if any(not public_certificate_address(value) for value in result):
            raise RuntimeError("公网 DNS 结果包含非公网地址，尚未申请证书。")
        return result

    try:
        records = socket.getaddrinfo(name, 80, family=socket.AF_UNSPEC,
                                     type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        if public_resolver is not None:
            say("系统域名解析失败，正在只读核对公网 A/AAAA；系统解析配置保留。")
            return query_public()
        raise RuntimeError("域名尚未解析，请先设置 A 或 AAAA 记录再申请证书。") from error
    addresses = sorted({record[4][0] for record in records})
    if not addresses:
        if public_resolver is not None:
            say("系统没有返回域名地址，正在只读核对公网 A/AAAA。")
            return query_public()
        raise RuntimeError("系统没有返回域名的 IPv4/IPv6 地址，尚未开始申请证书。")
    invalid = [value for value in addresses if not public_certificate_address(value)]
    if invalid:
        if public_resolver is not None:
            say("系统解析包含本地主机名映射或非公网地址：" + ", ".join(invalid) +
                "；保留 hosts，正在核对公网 A/AAAA。")
            return query_public()
        raise RuntimeError("域名的系统解析包含非公网地址：" + ", ".join(invalid) +
                           "。请核对 /etc/hosts、/etc/nsswitch.conf 和 DNS 的 A/AAAA 记录；" +
                           "这不是本机 HTTP 验证使用的 127.0.0.1，尚未修改服务或申请证书。")
    return addresses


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
        # 普通菜单在真实修改边界才创建有限状态历史。恢复 Coordinator 已
        # 建立当前 before 操作时，沿用它的 context，不另建重复历史。
        current_history = ACTIVE_OPERATION_HISTORY.get()
        if current_history is not None:
            current_history.ensure(paths)
        backup_module().claim_current_artifact(self.folder)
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


def system_hostname(value):
    """按 Linux/systemd 的 64 字节限制验证静态主机名，不套用 DNS 的 253 字节上限。"""
    # 先检查原始输入，不能让 Unicode 大小写折叠把非 ASCII 字符变成合法名称。
    # 交互 ask 已整理首尾空白；命令行显式参数则严格按用户提供的名称验证。
    if not isinstance(value, str) or not value.isascii():
        raise ValueError("主机名只能使用 ASCII 字母、数字、横杠和点。")
    value = value.lower()
    labels = value.split(".")
    if (not value or len(value) > 64 or not value.isascii() or
            any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in labels)):
        raise ValueError("主机名需为 1–64 个 ASCII 字符；各段使用字母、数字或横杠，不能以横杠开头或结尾。")
    return value


def hostname_hosts(content, name):
    """只补新名称的回环映射；保留旧主机名、业务域名、注释和 IPv6 原生条目。"""
    name = system_hostname(name)
    found = False
    for line in content.splitlines():
        words = line.partition("#")[0].split()
        if len(words) < 2 or name not in [word.lower() for word in words[1:]]:
            continue
        try:
            address = ipaddress.ip_address(words[0])
        except ValueError as error:
            raise ValueError("新主机名已有无法识别的 hosts 映射，请先核对：" + name) from error
        if not address.is_loopback:
            raise ValueError("新主机名已有非回环 hosts 映射，保留原映射并停止修改：" + name)
        found = True
    if found:
        return content
    separator = "" if not content or content.endswith("\n") else "\n"
    return content + separator + "127.0.1.1\t" + name + "\n"


class SystemSettingsManager:
    """使用 Debian 原生命令管理主机名和时区，不读取站点域名或 S-UI 账单状态。"""
    SHANGHAI = "Asia/Shanghai"

    def __init__(self, paths=None, runner=run, resolver=None):
        self.paths = paths or Paths()
        self.run = runner
        self.resolve = resolver or socket.getaddrinfo

    def hostnames(self):
        # 显式读取两种名称，恢复时分别还原；不修改用户设置的 pretty 名称。
        return {kind: self.run(["hostnamectl", "--" + kind], quiet=True).stdout.strip()
                for kind in ("static", "transient")}

    def hostname(self, value=None):
        previous = self.hostnames()
        if value is None:
            say("当前静态主机名：" + (previous["static"] or "未设置"))
            while True:
                # 不把当前名称作为 ask 默认值；空输入应真正保留全部原状态，
                # 不能意外把 transient 固化为 static 或归一化旧名称的大小写。
                entered = ask("新主机名（回车保留，输入 0 取消）")
                if entered in ("", "0"):
                    say("已保留当前主机名。" if entered == "" else "已取消主机名修改。")
                    return False
                try:
                    value = system_hostname(entered)
                    break
                except ValueError as error:
                    say(str(error))
        value = system_hostname(value)
        hosts = self.paths.at("/etc/hosts")
        static = self.paths.at("/etc/hostname")
        for path in (hosts, static):
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise RuntimeError("主机名配置需为普通文件，请先核对：" + str(path))
        # 按原始字节解码，追加新映射时保留旧文件的 LF/CRLF 换行和注释。
        original = hosts.read_bytes().decode("utf-8") if hosts.exists() else ""
        candidate = hostname_hosts(original, value)
        if previous == {"static": value, "transient": value} and candidate == original:
            say("主机名已是 " + value + "，本机映射已存在。")
            return True
        # 输入主机名期间可能经过较长时间，应用前再次核对，避免覆盖同期更名。
        if self.hostnames() != previous:
            raise RuntimeError("输入期间主机名已被其他程序修改，请重新选择本项。")
        snapshot = Snapshot(self.paths, "hostname")
        snapshot.capture(static)
        snapshot.capture(hosts)
        attempted = False
        try:
            if candidate != original:
                mode = stat.S_IMODE(hosts.stat().st_mode) if hosts.exists() else 0o644
                snapshot.replace(hosts, candidate, mode)
            attempted = True
            self.run(["hostnamectl", "--static", "--transient", "set-hostname", value], quiet=True)
            if self.hostnames() != {"static": value, "transient": value}:
                raise RuntimeError("主机名修改后的原生状态核验失败。")
            if not static.is_file() or static.read_text("utf-8").strip() != value:
                raise RuntimeError("/etc/hostname 未持久保存新名称。")
            # getent hosts 会优先单独查询 IPv6，可能绕过 hosts 中的 IPv4
            # 回环映射而返回公网 AAAA。使用 AF_UNSPEC 的 NSS 联合查询；
            # 不带 AI_ADDRCONFIG，以兼容仅启用 IPv6 回环地址的最小环境。
            records = self.resolve(value, None, family=socket.AF_UNSPEC,
                                   type=socket.SOCK_STREAM, flags=0)
            addresses = [record[4][0] for record in records]
            if not addresses or not all(ipaddress.ip_address(a).is_loopback for a in addresses):
                raise RuntimeError("新主机名的本机解析未返回回环地址，请核对 NSS 配置。")
        except (Exception, KeyboardInterrupt) as error:
            failures = []
            if attempted:
                for kind in ("static", "transient"):
                    try:
                        self.run(["hostnamectl", "--" + kind, "set-hostname", previous[kind]], quiet=True)
                    except Exception as restore_error:
                        failures.append(str(restore_error))
            try:
                snapshot.restore()
            except Exception as restore_error:
                failures.append(str(restore_error))
            if failures:
                raise RuntimeError("主机名修改失败且恢复未完成；备份：" + str(snapshot.folder) +
                                   "\n" + "\n".join(failures)) from error
            raise
        say("主机名已修改为：" + value + "；备份：" + str(snapshot.folder))
        say("现有 SSH 会话继续使用；命令提示符中的新名称通常在重新登录后显示。")
        return True

    def timezone_shanghai(self):
        previous = self.run(["timedatectl", "show", "--property=Timezone", "--value"], quiet=True).stdout.strip()
        if not previous:
            raise RuntimeError("无法读取当前系统时区，尚未修改配置。")
        zone = self.paths.at("/usr/share/zoneinfo/" + self.SHANGHAI)
        if not zone.is_file():
            # 最小化 Debian 镜像可能没有 tzdata，仅在缺失时安装原生时区数据库。
            begin_host_operation(self.paths)
            self.run(["apt-get", "update"], timeout=600)
            self.run(["apt-get", "install", "-y", "--no-install-recommends", "tzdata"], timeout=600)
        if not zone.is_file():
            raise RuntimeError("tzdata 未提供 Asia/Shanghai，尚未修改时区。")
        localtime = self.paths.at("/etc/localtime")
        timezone = self.paths.at("/etc/timezone")
        if timezone.is_symlink() or (timezone.exists() and not timezone.is_file()):
            raise RuntimeError("/etc/timezone 类型异常，请先核对。")
        if (previous == self.SHANGHAI and localtime.is_file() and localtime.read_bytes() == zone.read_bytes() and
                (not timezone.exists() or timezone.read_text("utf-8").strip() == self.SHANGHAI)):
            say("当前已经是 Asia/Shanghai（UTC+8），原生配置一致；无需修改或创建备份。")
            return False
        snapshot = Snapshot(self.paths, "timezone-shanghai")
        snapshot.capture(localtime)
        snapshot.capture(timezone)
        try:
            # set-timezone 不设系统时钟、不切换 NTP/RTC 模式。若原系统
            # LocalRTC=yes，systemd 会按原模式同步 RTC，这是原生命令行为。
            self.run(["timedatectl", "set-timezone", self.SHANGHAI], quiet=True)
            # 兼容仍保留 /etc/timezone 的 Debian；新系统未创建该文件时保持缺省。
            if timezone.exists():
                snapshot.replace(timezone, self.SHANGHAI + "\n", stat.S_IMODE(timezone.stat().st_mode))
            current = self.run(["timedatectl", "show", "--property=Timezone", "--value"], quiet=True).stdout.strip()
            if current != self.SHANGHAI or not localtime.is_file() or localtime.read_bytes() != zone.read_bytes():
                raise RuntimeError("上海时区的原生状态或 /etc/localtime 核验失败。")
        except (Exception, KeyboardInterrupt) as error:
            failures = []
            try:
                self.run(["timedatectl", "set-timezone", previous], quiet=True)
            except Exception as restore_error:
                failures.append(str(restore_error))
            try:
                snapshot.restore()
            except Exception as restore_error:
                failures.append(str(restore_error))
            if failures:
                raise RuntimeError("时区修改失败且恢复未完成；备份：" + str(snapshot.folder) +
                                   "\n" + "\n".join(failures)) from error
            raise
        # 显式 TZ 只用于展示已核验的目标时区，避免调用环境的 TZ 覆盖显示。
        display = self.run(["date", "+%Y-%m-%d %H:%M:%S %Z %z"], quiet=True,
                           env_overrides={"TZ": self.SHANGHAI}).stdout.strip()
        say("时区已设置为 Asia/Shanghai（UTC+8）；当前时间：" + display)
        say("备份：" + str(snapshot.folder))
        return True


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


def parse_file(path, *, text=None):
    # 模板核对在内存中复用同一个语法解析器；普通调用继续读取实际文件。
    # 不用临时配置文件、正则压平或执行 nginx 指令来识别管理员修改。
    text = Path(path).read_text("utf-8") if text is None else text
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
    # HTTP-01 申请和日后自动续期都依赖公网 TCP 80；部署 HTTPS 后仍保留
    # 此 HTTP 入口及验证路径。启用 AAAA 时，IPv6 的 80 端口同样必须可达。
    # 普通请求与验证请求分开处理，不能因为只使用 HTTPS 就删除此监听。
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


def parse_listening_ports(text):
    """解析 ss -H -lntup 的 TCP/UDP 端口快照，不推断服务是否可以停用。

    UDP 表示已绑定的 socket，可能属于动态业务；没有监听记录也不能排除
    NAT、容器端口映射或后续才启用的服务，所以此函数不生成自动关闭清单。
    """
    rows = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[0] not in ("tcp", "udp"):
            continue
        endpoint = fields[4]
        match = re.fullmatch(r"(.+):(\d+)", endpoint)
        if not match or not 1 <= int(match.group(2)) <= 65535:
            continue
        address = match.group(1).strip("[]")
        try:
            parsed = ipaddress.ip_address(address.split("%", 1)[0])
            mapped = getattr(parsed, "ipv4_mapped", None)
            loopback = parsed.is_loopback or bool(mapped and mapped.is_loopback)
        except ValueError:
            loopback = False
        # 进程名称仅用于展示归属，不依赖名称决定是否修改系统或放行防火墙。
        detail = " ".join(fields[6:])
        processes = re.findall(r'\("([^"\r\n]+)",pid=(\d+)', detail)
        owner = ", ".join(name + "(PID " + pid + ")" for name, pid in processes) or "未提供进程信息"
        rows.append({"protocol": fields[0], "address": address, "port": int(match.group(2)),
                     "loopback": loopback, "owner": owner})
    return sorted(rows, key=lambda item: (item["port"], item["protocol"], item["address"]))


class Deployment:
    def __init__(self, paths=None, runner=run):
        self.paths = paths or Paths()
        self.run = runner
        self.nginx_version = (1, 26, 0)

    @staticmethod
    def _nginx_layout(nodes):
        """比较本工具模板的指令结构，忽略注释和已知独立指令的排列顺序。

        每个块仍单独比较，重复指令也保留计数；额外 location/include 或
        修改安全指令不会被当作普通端口变更而在下一次部署中悄悄删除。
        """
        return tuple(sorted((tuple(node.words), node.close != -1,
                             Deployment._nginx_layout(node.children)) for node in nodes))

    @staticmethod
    def _one_directive(nodes, words):
        matches = [node for node in nodes if node.words[:len(words)] == list(words)]
        if len(matches) != 1:
            raise ValueError("托管 Nginx 实际配置需要唯一指令：" + " ".join(words))
        return matches[0]

    @classmethod
    def _server_port(cls, server):
        listeners = [node for node in server.children if node.words[0] == "listen"]
        numbers = {listen_port(node) for node in listeners}
        if not listeners or len(numbers) != 1 or None in numbers:
            raise ValueError("托管 Nginx 虚拟主机的监听端口不唯一，无法自动复用。")
        return port(numbers.pop())

    @staticmethod
    def _local_backend_port(value):
        match = re.fullmatch(r"127\.0\.0\.1:(\d+)", value)
        if not match:
            raise ValueError("托管 Nginx 网站/REALITY 后端必须使用 127.0.0.1:端口。")
        return port(match.group(1))

    def _nginx_actual(self, previous, *, scope="nginx"):
        """从实际托管文件识别当前域名、端口和完整 SNI 映射。

        缓存只帮助区分历史迁移网站和手工后端，不补回实际 map 已删除的
        条目。只接受能完整表示的本工具模板；未知结构保持原文件并报错。
        HTTP-01 首次申请只有 HTTP 文件时也可以正常观察。
        """
        files = {}
        # 证书动作只重建 HTTP 验证区段、原样保留已有 HTTPS 区段；stream
        # 不在该动作写入范围内，不能因其自定义布局阻止证书菜单。
        sources = (self.paths.http,) if scope == "acme" else (self.paths.http, self.paths.stream)
        for path in sources:
            if not path.exists() and not path.is_symlink():
                continue
            guarded(path)
            text = path.read_text("utf-8")
            files[path] = (text, parse_file(path, text=text))
        if not files:
            return {}
        if self.paths.http not in files:
            raise ValueError("已有托管 stream 配置但 HTTP 配置缺失，请先核对实际 Nginx 文件。")
        text, nodes = files[self.paths.http]
        servers = [node for node in nodes if node.words == ["server"] and node.close != -1]
        plain, tls = [], []
        for server in servers:
            name = self._one_directive(server.children, ("server_name",))
            if len(name.words) != 2:
                raise ValueError("托管网站必须只有一个明确的 server_name。")
            if name.words[1] == "_":
                continue
            listeners = [node for node in server.children if node.words[0] == "listen"]
            target = tls if any("ssl" in node.words[2:] for node in listeners) else plain
            target.append((server, domain(name.words[1])))
        if len(plain) != 1 or len(tls) > 1:
            raise ValueError("实际托管网站的 HTTP/HTTPS 虚拟主机数量不兼容。")
        server, name = plain[0]
        values = {"domain": name, "http_port": self._server_port(server),
                  "ipv6": any(node.words[0] == "listen" and node.words[1].startswith("[::]:")
                              for node in server.children)}
        if scope != "acme":
            values.update(legacy_hosts=[], sni_backends={})
        location = self._one_directive(server.children, ("location", "/"))
        redirect = self._one_directive(location.children, ("return", "301"))
        match = (re.fullmatch(r"https://" + re.escape(name) + r"(?::(\d+))?\$request_uri", redirect.words[2])
                 if len(redirect.words) == 3 else None)
        if not match:
            raise ValueError("托管 HTTP 网站的 HTTPS 跳转目标与实际域名不一致。")
        values["https_port"] = port(match.group(1) or 443)
        if tls:
            tls_server, tls_name = tls[0]
            if tls_name != name or "# BEGIN REALITY SITE HTTPS" not in text:
                raise ValueError("托管 HTTPS 域名/区段标记与 HTTP 不一致，未更新配置。")
            if scope != "acme":
                values["tls_port"] = self._server_port(tls_server)
                proxy = self._one_directive(self._one_directive(tls_server.children,
                    ("location", "/")).children, ("proxy_pass",))
                if len(proxy.words) != 2 or not proxy.words[1].startswith("http://"):
                    raise ValueError("实际 OpenList 反代目标无法表示为本机端口。")
                values["site_port"] = self._local_backend_port(proxy.words[1][7:])
        if self.paths.stream in files:
            _, stream_nodes = files[self.paths.stream]
            upstream = self._one_directive(stream_nodes, ("upstream", "rs_reality_or_site"))
            primary = [node for node in upstream.children if node.words[0] == "server" and "backup" not in node.words]
            backup = [node for node in upstream.children if node.words[0] == "server" and "backup" in node.words]
            if (len(primary) != 1 or len(backup) != 1 or
                    len(primary[0].words) < 2 or len(backup[0].words) < 2):
                raise ValueError("托管 REALITY upstream 需要唯一主后端和备用网站后端。")
            values["reality_port"] = self._local_backend_port(primary[0].words[1])
            backup_port = self._local_backend_port(backup[0].words[1])
            if not tls or values["tls_port"] != backup_port:
                raise ValueError("REALITY 备用后端与实际 HTTPS 网站端口不一致。")
            mapping = self._one_directive(stream_nodes, ("map", "$ssl_preread_server_name", "$rs_tcp_backend"))
            default = self._one_directive(mapping.children, ("default",))
            if len(default.words) != 2 or self._local_backend_port(default.words[1]) != backup_port:
                raise ValueError("实际默认 SNI 后端与 HTTPS 网站端口不一致。")
            targets, site_hosts = {}, []
            for entry in mapping.children:
                if entry.words[0] in ("default", "hostnames"):
                    continue
                if len(entry.words) != 2:
                    raise ValueError("实际 SNI 映射不是域名与后端的唯一配对。")
                host, target = entry.words
                if target == "rs_reality_or_site":
                    site_hosts.append(domain(host))
                    continue
                host = legacy_name(host)
                if not host or host in targets:
                    raise ValueError("实际 SNI 映射包含未知或重复的域名。")
                if host.startswith(("*.", ".")):
                    self._local_backend_port(target)
                else:
                    host, target = sni_backend(host + "=" + target)
                targets[host] = target
            if site_hosts != [name]:
                raise ValueError("实际 SNI 网站映射与 HTTP/HTTPS 域名不一致。")
            known_legacy = {legacy_name(host) for host in previous.legacy_hosts}
            legacy = {host: target for host, target in targets.items()
                      if host in known_legacy or host.startswith(("*.", "."))}
            if legacy:
                numbers = {self._local_backend_port(target) for target in legacy.values()}
                if len(numbers) != 1:
                    raise ValueError("实际迁移网站使用多个后端端口，需先手工合并，脚本未覆盖。")
                values["legacy_port"] = numbers.pop()
            values["legacy_hosts"] = sorted(legacy)
            values["sni_backends"] = {host: target for host, target in targets.items() if host not in legacy}
            stream_server = self._one_directive(stream_nodes, ("server",))
            if self._server_port(stream_server) != values["https_port"]:
                raise ValueError("实际公网 HTTPS 监听与网站跳转端口不一致。")
            v6 = any(node.words[0] == "listen" and node.words[1].startswith("[::]:")
                     for node in stream_server.children)
            if v6 != values["ipv6"]:
                raise ValueError("托管 HTTP 与 stream 的 IPv6 监听配置不一致。")
        candidate = Settings(**dict(asdict(previous), **values))
        default = any(self._one_directive(server.children, ("server_name",)).words == ["server_name", "_"]
                      and not any(node.words[0] == "listen" and "ssl" in node.words[2:]
                                  for node in server.children) for server in servers)
        layout = self._nginx_layout(parse_file(self.paths.http,
            text=text.split("# BEGIN REALITY SITE HTTPS", 1)[0])) if scope == "acme" else self._nginx_layout(nodes)
        templates = [http_config(candidate, self.paths, default=default) +
                     (tls_config(candidate, self.paths, version) if tls and scope != "acme" else "")
                     for version in ((1, 24, 0), (1, 26, 0))]
        if not any(layout == self._nginx_layout(parse_file(self.paths.http, text=template))
                   for template in templates):
            raise ValueError("托管 HTTP/HTTPS 文件存在模板之外的修改，无法无损重建；已保留实际文件。")
        if self.paths.stream in files and self._nginx_layout(files[self.paths.stream][1]) != self._nginx_layout(
                parse_file(self.paths.stream, text=stream_config(candidate))):
            raise ValueError("托管 stream 文件存在模板之外的修改，无法无损重建；已保留实际文件。")
        return values

    def _openlist_actual(self):
        """只读实际账号数据目录的 listen，不用安装时的 port 缓存。

        运行中的实例还要核对 PID、程序、数据路径和实际 socket，避免把
        另一个进程的监听当作当前 OpenList；服务停止时仅观察已安装配置。
        账号字段不打印、不持久复制，也不在这里修改。
        """
        marker = self.paths.at("/opt/openlist-lite/.install.json")
        if not marker.exists() and not marker.is_symlink():
            return {}
        if marker.is_symlink() or not marker.is_file():
            raise ValueError("OpenList 安装标记必须为普通文件。")
        installed = read_json(marker, {})
        if (not isinstance(installed, dict) or installed.get("owner") != "openlist-lite" or
                installed.get("service") != "openlist-lite"):
            raise ValueError("已有 OpenList 安装标记不匹配。")
        data = installed.get("data", "/var/lib/openlist-lite")
        if (not isinstance(data, str) or not data.startswith("/") or "\x00" in data or
                "\\" in data or ".." in data.split("/") or data.rstrip("/") == ""):
            raise ValueError("实际 OpenList 数据目录不是安全的绝对 Linux 路径。")
        config = self.paths.at(data.rstrip("/") + "/config.json")
        if (config.is_symlink() or not config.is_file() or
                not config.resolve().is_relative_to(self.paths.root.resolve())):
            raise ValueError("实际 OpenList 配置路径缺失或类型异常，请先核对安装实例。")
        actual = read_json(config, {})
        listen = actual.get("listen") if isinstance(actual, dict) else None
        match = re.fullmatch(r"127\.0\.0\.1:(\d+)", listen) if isinstance(listen, str) else None
        if not match:
            raise ValueError("本方案 OpenList 实际 listen 必须为 127.0.0.1:端口。")
        number = port(match.group(1))
        process = self.run(["systemctl", "show", "openlist-lite.service", "--property=MainPID", "--value"],
                           check=False, quiet=True)
        raw_pid = process.stdout.strip()
        if process.returncode or (raw_pid and not raw_pid.isdigit()):
            raise RuntimeError("无法读取实际 OpenList systemd 实例，请先核对服务。")
        if raw_pid and int(raw_pid) > 0:
            pid = int(raw_pid)
            binary = self.paths.at("/opt/openlist-lite/openlist-lite")
            executable = self.paths.at("/proc/" + str(pid) + "/exe")
            cmdline = self.paths.at("/proc/" + str(pid) + "/cmdline")
            if not executable.is_symlink() or executable.resolve() != binary.resolve() or not cmdline.is_file():
                raise RuntimeError("正在运行的 OpenList 程序与安装标记不一致，未采用其他实例端口。")
            arguments = cmdline.read_bytes().decode("utf-8").rstrip("\0").split("\0")
            if arguments[1:] != ["serve", "--data", data]:
                raise RuntimeError("正在运行的 OpenList 数据路径与安装标记不一致。")
            listeners = self.run(["ss", "-H", "-lntp"], quiet=True).stdout
            owned = [line for line in listeners.splitlines() if re.search(r"\bpid=" + str(pid) + r"\b", line)]
            endpoints = [line.split()[3] for line in owned if len(line.split()) >= 5]
            if not endpoints or set(endpoints) != {"127.0.0.1:" + str(number)}:
                raise RuntimeError("OpenList 配置的 listen 与运行中的 socket 不一致，请先重启或核对实例。")
        return {"site_port": number}

    @staticmethod
    def _acme_assignment(path, key):
        """只读官方 acme.sh 保存的简单赋值，绝不 source/eval 账户配置。

        私有账户文件可能含 DNS API 凭据；只返回要求的一个键，遇到重复、
        动态 shell 表达式或损坏值时明确停止，不打印配置正文。
        """
        if not path.exists() and not path.is_symlink():
            return None
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise ValueError("acme.sh 账户配置不是可读取的普通文件，请先核对。")
        matches = [line for line in path.read_text("utf-8").splitlines()
                   if re.match(r"^\s*(?:export\s+)?" + re.escape(key) + r"\s*=", line)]
        if not matches:
            return None
        if len(matches) != 1 or "$" in matches[0] or "`" in matches[0]:
            raise ValueError("acme.sh 的 " + key + " 不是唯一的简单赋值，请显式指定邮箱或核对账户配置。")
        try:
            words = shlex.split(matches[0], comments=True, posix=True)
        except ValueError:
            raise ValueError("acme.sh 的 " + key + " 引号不完整，请先核对账户配置。") from None
        if words[:1] == ["export"]:
            words = words[1:]
        if len(words) != 1 or not words[0].startswith(key + "="):
            raise ValueError("acme.sh 的 " + key + " 赋值结构不兼容，请先核对账户配置。")
        value = words[0][len(key) + 1:]
        start, end = "__ACME_BASE64__START_", "__ACME_BASE64__END_"
        if value.startswith(start) and value.endswith(end):
            try:
                value = base64.b64decode(value[len(start):-len(end)], validate=True).decode("utf-8")
            except (ValueError, UnicodeError):
                raise ValueError("acme.sh 的 " + key + " 编码不兼容，请先核对账户配置。") from None
        return value

    def _acme_email_actual(self):
        """本脚本固定使用 Let's Encrypt；当前 CA 邮箱优先于全局账户邮箱。

        这是 acme.sh _getAccountEmail 的已保存默认值顺序。显式 --email
        在调用者中优先，不会为读取无关旧默认而阻止用户修复账户设置。
        """
        account = self.paths.acme_home / "account.conf"
        custom = self._acme_assignment(account, "ACCOUNT_CONF_PATH")
        if custom:
            if (not custom.startswith("/") or "\\" in custom or "\x00" in custom or
                    ".." in custom.split("/")):
                raise ValueError("acme.sh 的实际账户路径不是安全的绝对 Linux 路径。")
            account = self.paths.at(custom)
            if not account.exists() and not account.is_symlink():
                raise ValueError("acme.sh 保存的实际账户文件不存在，请显式指定邮箱或先核对账户路径。")
        ca_home = self._acme_assignment(account, "CA_HOME")
        if ca_home:
            if (not ca_home.startswith("/") or "\\" in ca_home or "\x00" in ca_home or
                    ".." in ca_home.split("/")):
                raise ValueError("acme.sh 的实际 CA 目录不是安全的绝对 Linux 路径。")
            ca_home = self.paths.at(ca_home)
        else:
            ca_home = self.paths.acme_home / "ca"
        ca = ca_home / "acme-v02.api.letsencrypt.org" / "directory" / "ca.conf"
        ca_email = self._acme_assignment(ca, "CA_EMAIL")
        account_email = self._acme_assignment(account, "ACCOUNT_EMAIL") if not ca_email else None
        if not account.exists() and not ca.exists():
            return {}
        actual = ca_email or account_email or ""
        return {"email": email(actual) if actual else ""}

    def settings(self, args, *, interactive=False, announce=True):
        # S-UI 各项从正在运行的实例读取实际配置，不借用网站的历史域名或端口。
        # 该对象只满足既有助手接口；保存 S-UI 结果时也必须保留站点原有设置。
        if args.action.startswith("sui-"):
            return Settings()
        if self.paths.state.is_symlink() or (self.paths.state.exists() and not self.paths.state.is_file()):
            raise RuntimeError("部署状态必须为普通文件，拒绝读取或覆盖其他路径。")
        stored = read_json(self.paths.state, {})
        if not isinstance(stored, dict) or (stored and stored.get("owner") != "reality-site-setup"):
            raise RuntimeError("已有状态文件不属于本工具，拒绝覆盖。")
        values = stored.get("settings", {})
        if not isinstance(values, dict):
            raise ValueError("已保存设置的结构不兼容，请先核对状态文件。")
        settings = Settings(**{k: v for k, v in values.items() if k in Settings.__dataclass_fields__})
        # 每次进入本项重新读取相关实际配置；S-UI/账单菜单不因无关站点
        # 的文件或监听问题失败，也不显示其他菜单的配置提示。
        observed = {}
        if args.action in ("acme", "nginx", "status", "ports"):
            observed.update(self._nginx_actual(settings, scope=args.action))
        if args.action == "acme" and getattr(args, "email", None) is None:
            observed.update(self._acme_email_actual())
        if args.action in ("site", "nginx", "status", "ports"):
            actual_site = self._openlist_actual()
            if (announce and actual_site and "site_port" in observed and
                    actual_site["site_port"] != observed["site_port"]):
                say("实际 OpenList 监听与 Nginx 反代端口不同；本项采用 OpenList 端口 " +
                    str(actual_site["site_port"]) + "，配置 Nginx 时会核对并修正反代目标。")
            observed.update(actual_site)
        changed = [key for key, value in observed.items() if getattr(settings, key) != value]
        for key, value in observed.items():
            setattr(settings, key, value)
        protected_domain = observed.get("domain") or values.get("domain")
        if announce and changed and args.action not in ("status", "ports"):
            labels = {"domain": "网站域名", "email": "ACME 账户邮箱", "site_port": "OpenList 端口", "reality_port": "REALITY 端口",
                      "tls_port": "内部 TLS 端口", "legacy_port": "原网站后端端口", "http_port": "HTTP 端口",
                      "https_port": "HTTPS 端口", "ipv6": "IPv6 监听", "legacy_hosts": "原网站 SNI 映射",
                      "sni_backends": "其他 SNI 映射"}
            say("已按本项实际配置更新默认值：" + "、".join(labels[key] for key in changed) + "。")
        # 显式命令行参数/本轮交互最后应用，不能被实际观察或旧缓存覆盖。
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
        settings.ipv6 = observed.get("ipv6", socket.has_ipv6 and interfaces.is_file() and
                                     bool(interfaces.read_text().strip()))
        needs_domain = args.action not in ("site", "status", "ports", "sui-route", "sui-route-remove",
                "sui-youtube", "sui-youtube-remove", "sui-panel-off", "sui-panel-on",
                "sui-monthly-menu", "sui-monthly-setup", "sui-monthly-status",
                "sui-monthly-stop", "sui-monthly-acknowledge", "sui-socks")
        if needs_domain and args.action == "acme" and interactive and getattr(args, "domain", None) is None:
            # 每次菜单申请都展示保存的域名并重新确认；不能因上次失败已保存
            # bootstrap 状态，就跳过本次输入。命令行显式 --domain 继续可复用。
            settings.domain = ask("本次申请/续期使用的域名", settings.domain)
        elif needs_domain and not settings.domain:
            settings.domain = ask("网站域名，例如 files.example.com")
        if settings.domain:
            settings.domain = domain(settings.domain)
        if protected_domain and settings.domain != protected_domain:
            raise ValueError("已有站点的域名不同。为保护原证书与网站，请在另一台服务器部署或先手工迁移。")
        return settings.validate()

    def persist(self, settings, stage):
        for path in (self.paths.manager, self.paths.wrapper):
            guarded(path)
        sui_stage = stage.startswith("s-ui")
        try:
            state = self.paths.state
            unreadable_site = sui_stage and (state.is_symlink() or state.exists() and not state.is_file())
            old = None if unreadable_site else read_json(state, {})
        except (OSError, ValueError):
            if not sui_stage:
                raise
            old = None
        # 站点缓存损坏时，S-UI 已核验的变更仍可完成。保留原始缓存，
        # 仅升级自有入口，不用空站点默认值覆盖损坏数据。
        stages = old.get("stages", []) if isinstance(old, dict) else None
        if not isinstance(stages, list) or not all(isinstance(item, str) for item in stages):
            if not sui_stage:
                raise ValueError("部署状态的阶段列表不兼容。")
            old = None
        text = Path(__file__).read_text("utf-8")
        if MARKER not in text:
            text = MARKER + "\n" + text
        wrapper = "#!/bin/sh\n" + MARKER + "\nexec python3 " + shlex.quote(str(self.paths.manager)) + ' "$@"\n'
        # S-UI 的默认 Settings 不代表网站当前配置。只升级管理入口与本项阶段，
        # 原样保留站点字段（包括未知扩展），避免把已有 SNI 映射或端口重置为默认。
        files = {self.paths.manager: (text, 0o755), self.paths.wrapper: (wrapper, 0o755)}
        changes = {path: (content, mode) for path, (content, mode) in files.items()
                   if not path.is_file() or path.read_text("utf-8") != content or
                   stat.S_IMODE(path.stat().st_mode) != mode}
        if old is not None:
            state = dict(old, owner="reality-site-setup", version=VERSION,
                         stages=stages if stage in stages else stages + [stage])
            if not sui_stage:
                state["settings"] = asdict(settings)
            if state != old:
                state["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                changes[self.paths.state] = (json.dumps(state, ensure_ascii=False, indent=2) + "\n", 0o600)
        if not changes:
            return False
        # 当前实例辅助文件需要实际升级时才备份；时间戳不用于制造无变化写入。
        # 其来源仍由本轮动作捕获，保留旧 state 中管理员附加的未知元数据。
        begin_host_operation(self.paths)
        snapshot = Snapshot(self.paths, "manager-state")
        try:
            if self.paths.state in changes:
                self.paths.state.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                self.paths.state.parent.chmod(0o700)
            for path, (content, mode) in changes.items():
                snapshot.replace(path, content, mode)
        except Exception:
            snapshot.restore()
            raise
        return True

    def active(self):
        return self.run(["systemctl", "is-active", "--quiet", "nginx"],
                        check=False, quiet=True).returncode == 0

    def audit_ports(self, settings, *, scope=None):
        """自动显示在用端口，并单独核对本方案内部后端是否暴露。

        本步骤是只读快照；部署事务仍在真正写配置前重新检测冲突。
        对未知监听、SSH、FRP、EasyTier 等业务保留原状，不能仅凭端口号
        或进程名称停止服务、修改绑定地址，或建立一份不完整的防火墙白名单。
        菜单进入具体动作时，只显示该动作涉及的端口；独立端口检查继续
        显示完整快照。筛选只影响终端提示，不影响后续事务的实际占用复核。
        """
        if scope not in (None, "site", "acme", "nginx"):
            raise ValueError("端口提示范围必须为 site、acme、nginx 或完整检查。")
        result = self.run(["ss", "-H", "-lntup"], quiet=True)
        rows = parse_listening_ports(result.stdout)
        relevant = None
        if scope == "site":
            relevant = {settings.site_port}
        elif scope == "acme":
            relevant = {settings.http_port}
        elif scope == "nginx":
            relevant = {settings.http_port, settings.https_port, settings.reality_port,
                        settings.tls_port, settings.legacy_port}
            relevant.update(int(target.rsplit(":", 1)[1]) for target in settings.sni_backends.values())
        visible = [row for row in rows if relevant is None or row["port"] in relevant]
        # 网站和 HTTP-01 只使用 TCP；Nginx 复用同时展示同端口 UDP，便于核对
        # TUIC 等服务共存。这里不把 UDP 绑定误当成 TCP 冲突。
        if scope in ("site", "acme"):
            visible = [row for row in visible if row["protocol"] == "tcp"]
        labels = {"site": "OpenList", "acme": "HTTP-01 验证", "nginx": "Nginx 与端口复用"}
        say("\n" + (labels[scope] + "相关在用端口：" if scope else
                        "自动识别在用端口（TCP 监听 / UDP 已绑定）："))
        if not visible:
            say("未读取到" + ("相关" if scope else "") + "监听记录；仍需核对 NAT、容器和动态端口映射。")
        for row in visible:
            binding = "仅回环" if row["loopback"] else "非回环绑定"
            say(f"  {row['protocol'].upper():3} {row['address']}:{row['port']}  {binding}  {row['owner']}")
        internal = {settings.site_port: "OpenList", settings.tls_port: "网站 TLS",
                    settings.legacy_port: "原网站复用后端", settings.reality_port: "REALITY 后端"}
        exposed = [row for row in visible if row["protocol"] == "tcp" and
                   row["port"] in internal and not row["loopback"]]
        for row in exposed:
            say(f"  需核对：{internal[row['port']]} 端口 {row['port']} 当前不是回环绑定；" +
                "确认服务归属后将本方案后端设为 127.0.0.1 或 ::1。")
        if scope is None or any(not row["loopback"] for row in visible):
            say("非回环绑定是否可从公网到达还取决于防火墙与端口映射。")
        if scope in (None, "acme", "nginx"):
            say("请持续放行公网 TCP 80 用于 HTTP-01 自动续期；有 AAAA 时同时保留 IPv6 可达性。")
        return rows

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
            begin_host_operation(self.paths)
            self.packages(["nginx", "libnginx-mod-stream", "openssl", "curl", "ca-certificates"])
        else:
            version = self.run(["nginx", "-V"], quiet=True)
            build = version.stdout + version.stderr
            if "--with-stream" not in build:
                raise RuntimeError("当前自编译 Nginx 没有 stream 功能；请先安装支持 stream 的版本。")
            if "--with-stream=dynamic" in build and not self.paths.at("/usr/lib/nginx/modules/ngx_stream_module.so").exists():
                begin_host_operation(self.paths)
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
        challenge = self.paths.webroot / ".well-known/acme-challenge"
        config = http_config(settings, self.paths, default=not other_http)
        if self.paths.http.is_file():
            previous = self.paths.http.read_text("utf-8")
            if "# BEGIN REALITY SITE HTTPS" in previous:
                config += "\n# BEGIN REALITY SITE HTTPS" + previous.split("# BEGIN REALITY SITE HTTPS", 1)[1]
        was_active = self.active()
        edits = {path: text for path, text in self.include_changes(graph, False).items()
                 if path.read_text("utf-8") != text}
        needs_http = not self.paths.http.is_file() or self.paths.http.read_text("utf-8") != config
        needs_directories = any(not path.is_dir() or stat.S_IMODE(path.stat().st_mode) != 0o755
                                for path in (self.paths.webroot, challenge))
        enabled = self.run(["systemctl", "is-enabled", "--quiet", "nginx"], quiet=True, check=False).returncode == 0
        snapshot = None
        if needs_http or edits or not was_active or not enabled or needs_directories:
            begin_host_operation(self.paths)
            snapshot = Snapshot(self.paths, "acme-http")
            for path in (self.paths.state, self.paths.manager, self.paths.wrapper):
                snapshot.capture(path)
        try:
            if needs_directories:
                for path in (self.paths.webroot, challenge):
                    path.mkdir(parents=True, exist_ok=True)
                    path.chmod(0o755)
            if needs_http:
                snapshot.replace(self.paths.http, config)
            for path, text in edits.items():
                snapshot.replace(path, text, path.stat().st_mode & 0o777)
            if needs_http or edits or not was_active:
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
            if not enabled:
                self.run(["systemctl", "enable", "nginx"], quiet=True)
        except Exception:
            if snapshot is not None:
                self.restore_nginx(snapshot, was_active)
            raise
        say("HTTP-01 本机验证路径已就绪" + ("；备份：" + str(snapshot.folder) if snapshot else "；现有配置已核验，无需重写。"))

    def install_site(self, settings):
        marker = self.paths.at("/opt/openlist-lite/.install.json")
        if marker.exists() or marker.is_symlink():
            # 安装标记的 port 是安装时快照；管理员修改实际 config.listen
            # 后必须采用新值，不能在 settings 已识别新端口后又误报旧端口。
            actual_port = self._openlist_actual()["site_port"]
            if actual_port != settings.site_port:
                raise RuntimeError("已有 OpenList Lite 实际端口为 " + str(actual_port) +
                                   "，请使用 --site-port 指定它，脚本不替换原账号配置。")
            # 已安装且正在运行时只核对实际监听，不把无变化重复记为备份。
            # 真正由停止态启动时，先捕获这一动作的有限服务状态。
            active = self.run(["systemctl", "is-active", "openlist-lite"],
                              quiet=True, check=False).returncode == 0
            if not active:
                begin_host_operation(self.paths)
                self.run(["systemctl", "start", "openlist-lite"], quiet=True)
            say("已使用现有 OpenList Lite 安装。")
        else:
            with tempfile.TemporaryDirectory(prefix="reality-site-openlist-") as folder:
                installer = Path(folder) / "v4.sh"
                fetch(OPENLIST_INSTALLER, installer)
                begin_host_operation(self.paths)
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

    def acme_cron_installed(self):
        """只读核验当前 home 的官方续期行，不执行 crontab 中的内容。

        官方安装器会按 acme.sh 关键字判断已有任务；其他 home 或无法
        证明身份的自定义命令不能被当作本实例已配置，也不能被我们覆盖。
        """
        current = self.run(["crontab", "-l"], check=False, quiet=True)
        if current.returncode:
            if "no crontab" in (current.stderr + current.stdout).lower():
                return False
            raise RuntimeError("无法只读核验 root 的续期任务，尚未修改 crontab。")
        matches, ambiguous = 0, False
        for line in current.stdout.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            fields = stripped.split(None, 1 if stripped.startswith("@") else 5)
            if len(fields) != (2 if stripped.startswith("@") else 6):
                continue
            try:
                words = shlex.split(fields[-1])
            except ValueError:
                words = []
            if "acme.sh" not in fields[-1] or "--cron" not in fields[-1]:
                continue
            executable = words[1:] if words[:1] == ["sh"] else words
            home_positions = [index for index, word in enumerate(words) if word == "--home"]
            if (executable[:2] == [str(self.paths.acme), "--cron"] and len(home_positions) == 1 and
                    home_positions[0] + 1 < len(words) and
                    words[home_positions[0] + 1] == str(self.paths.acme_home)):
                matches += 1
            else:
                ambiguous = True
        if matches > 1 or (not matches and ambiguous):
            raise RuntimeError("已有 ACME 续期行与本实例不一致或重复，请先核对 root crontab；未覆盖管理员任务。")
        return matches == 1

    def install_acme(self, settings):
        guarded(self.paths.reload)
        hook = ("#!/bin/sh\n" + MARKER + "\nset -eu\n/usr/sbin/nginx -t\n"
                "if /usr/bin/systemctl is-active --quiet nginx; then\n"
                "    /usr/bin/systemctl reload nginx\nfi\n")
        if not shutil.which("crontab"):
            begin_host_operation(self.paths)
            self.packages(["cron"])
        cron_active = self.run(["systemctl", "is-active", "--quiet", "cron"],
                               quiet=True, check=False).returncode == 0
        cron_enabled = self.run(["systemctl", "is-enabled", "--quiet", "cron"],
                                quiet=True, check=False).returncode == 0
        if not cron_active or not cron_enabled:
            begin_host_operation(self.paths)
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
                begin_host_operation(self.paths)
                self.run(["sh", scripts[0], "--install", *home_options, "--no-profile",
                          "--accountemail", settings.email], quiet=True, cwd=scripts[0].parent)
        if not self.acme_cron_installed():
            begin_host_operation(self.paths)
            self.run(["sh", self.paths.acme, "--install-cronjob", *home_options], quiet=True)
            if not self.acme_cron_installed():
                raise RuntimeError("官方 acme.sh 续期任务未通过只读核验，请核对 root crontab。")
        if (not self.paths.reload.is_file() or self.paths.reload.read_text("utf-8") != hook or
                stat.S_IMODE(self.paths.reload.stat().st_mode) != 0o755):
            begin_host_operation(self.paths)
            write(self.paths.reload, hook, 0o755)

    def certificate(self, settings):
        if settings.http_port != 80:
            raise ValueError("公开 HTTP-01 验证必须使用 TCP 80。")
        settings.email = email(settings.email or ask("ACME 账户邮箱"))
        resolved = certificate_addresses(settings.domain, public_resolver=public_certificate_addresses)
        say("HTTP-01 检查使用的域名地址：" + ", ".join(resolved))
        say("请确保这些地址的公网 TCP 80 持续可达，申请成功后也不要关闭；错误的 AAAA 或 CDN 代理可能导致验证失败。")
        self.bootstrap(settings)
        self.install_acme(settings)
        # 不硬编码 --keylength，交由官方 acme.sh 使用自身默认值。新版默认
        # 使用 ECC，已不再接受普通 ec-256 申请；安装仍用 --ecc 和固定路径。
        # 日后续期由 acme.sh 管理，不添加 --force 去绕过官方检查。
        # issue 可能更新 ACME 账户与签发状态，必须先捕获原安装证书；
        # 即使 HTTP 和 cron 已一致，也不能等 install-cert 写入后才备份。
        begin_host_operation(self.paths)
        issued = self.run(["sh", self.paths.acme, "--issue", "--server", "letsencrypt",
                           "-d", settings.domain, "--webroot", self.paths.webroot,
                           "--home", self.paths.acme_home,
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
        say("自动续期继续使用 HTTP-01：保留 Nginx 的 TCP 80 和验证路径，以及所有 A/AAAA 地址的公网可达性。")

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
        changes = {path: content for path, content in apply_edits(edits).items()
                   if path.read_text("utf-8") != content}
        other_http = [node for server, children in graph.http_servers if server.path.resolve() not in managed
                      for node in children if listen_port(node) == settings.http_port]
        was_active = self.active()
        enabled = self.run(["systemctl", "is-enabled", "--quiet", "nginx"], quiet=True, check=False).returncode == 0
        http_text = http_config(settings, self.paths, default=not other_http) + tls_config(settings, self.paths, self.nginx_version)
        stream_text = stream_config(settings)
        patch = {"listen": "127.0.0.1", "listen_port": settings.reality_port,
                 "tls": {"enabled": True, "server_name": settings.domain,
                         "reality": {"enabled": True, "handshake": {
                             "server": "127.0.0.1", "server_port": settings.tls_port}}}}
        needs_http = not self.paths.http.is_file() or self.paths.http.read_text("utf-8") != http_text
        needs_stream = not self.paths.stream.is_file() or self.paths.stream.read_text("utf-8") != stream_text
        needs_patch = read_json(self.paths.patch) != patch
        if not needs_http and not needs_stream and not needs_patch and not changes and was_active and enabled:
            self.persist(settings, "nginx")
            say("Nginx 实际配置、复用映射与服务状态已符合目标，无需写入配置或重载。")
            return False
        snapshot = Snapshot(self.paths, "nginx")
        for path in (self.paths.state, self.paths.manager, self.paths.wrapper, self.paths.patch):
            snapshot.capture(path)
        try:
            if needs_http:
                snapshot.replace(self.paths.http, http_text)
            if needs_stream:
                snapshot.replace(self.paths.stream, stream_text)
            for path, content in changes.items():
                snapshot.replace(path, content, path.stat().st_mode & 0o777)
            if needs_http or needs_stream or changes or not was_active:
                self.reload_nginx()
            self.persist(settings, "nginx")
            if needs_patch:
                save_json(self.paths.patch, patch)
            if not enabled:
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
        actual = self.settings(types.SimpleNamespace(action="status"), announce=False)
        say("当前本机配置（实际托管文件优先）：")
        say(json.dumps(asdict(actual), ensure_ascii=False, indent=2))
        say("保存的部署记录：")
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


def read_sui_token_file(path):
    """有界读取既有私有令牌，不跟随软链接，也不创建、复制或替换凭据。

    打开前与打开后分别核对文件身份，O_NONBLOCK 避免误把 FIFO 当文件时
    阻塞终端。生产 Linux 使用 O_NOFOLLOW；Windows 仅用于隔离回归测试。
    所有错误只说明文件安全条件，不包含令牌内容或解码失败的原始字节。
    """
    path = Path(path).absolute()
    try:
        for parent in path.parents:
            if parent.is_symlink():
                raise ValueError("S-UI 令牌文件路径不能经过符号链接。")
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or
                stat.S_IMODE(before.st_mode) & 0o077 or before.st_nlink != 1):
            raise ValueError("S-UI 令牌需为 root 所有、0600 或更严格的单链接普通文件。")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        descriptor = os.open(path, flags)
        try:
            metadata = os.fstat(descriptor)
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or
                    stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1 or
                    (metadata.st_dev, metadata.st_ino) != (before.st_dev, before.st_ino)):
                raise ValueError("S-UI 令牌文件身份、权限或类型在读取时异常。")
            with os.fdopen(descriptor, "rb", closefd=False) as source:
                raw = source.read(8193)
            if len(raw) > 8192:
                raise ValueError("S-UI 令牌文件超出允许长度。")
            token = raw.decode("ascii").strip()
        finally:
            os.close(descriptor)
    except (OSError, UnicodeError):
        raise ValueError("不能安全读取 S-UI 私有令牌文件。") from None
    if not token or len(token) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValueError("S-UI API 令牌为空或含有不允许的字符。")
    return token


def sui_token(args, default_file=None):
    """显式文件、环境、本实例已保存文件、隐藏输入依次选择，不额外落盘。"""
    token_file = getattr(args, "sui_token_file", None)
    new_token = getattr(args, "sui_new_token", False)
    if new_token and token_file:
        raise ValueError("--sui-new-token 与 --sui-token-file 不能同时使用。")
    if token_file:
        return read_sui_token_file(token_file)
    token = "" if new_token else os.environ.get("SUI_API_TOKEN", "").strip()
    if not new_token and not token and default_file is not None:
        path = Path(default_file)
        if path.exists() or path.is_symlink():
            token = read_sui_token_file(path)
            say("复用本实例已保存的 S-UI API 令牌。")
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

    @staticmethod
    def _api_msg(obj):
        """官方失败响应携带的 msg 是真实拒绝原因；截断并去控制字符后回显。"""
        value = obj.get("msg") if isinstance(obj, dict) else None
        if not isinstance(value, str):
            return ""
        value = "".join(ch for ch in value if ord(ch) >= 32 and ord(ch) != 127).strip()
        return value[:300]

    def request(self, name, form=None, timeout=5):
        endpoint = self.endpoint
        connection = http.client.HTTPConnection(endpoint.connect, endpoint.port, timeout=timeout)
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
                detail = self._api_msg(obj)
                if detail:
                    raise RuntimeError("S-UI API 未确认操作成功。官方错误：" + detail)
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

    def getdb(self, exclude=None):
        """apiv2/getdb 返回原生 SQLite 字节流，不是 JSON 封装；与备份 CLI
        共用同一份 database.GetDb。官方失败响应仍是 HTTP 200 加
        {"success":false,"msg":...}，此时抛出带官方错误文本的异常。
        exclude 原样透传给 GetDb（如 "stats"），用于表行数超过单条语句
        变量上限时跳过该表。"""
        endpoint = self.endpoint
        connection = http.client.HTTPConnection(endpoint.connect, endpoint.port, timeout=30)
        try:
            connection.connect()
            if endpoint.scheme == "https":
                context = (ssl._create_unverified_context() if self.insecure else
                           ssl.create_default_context(cafile=self.ca_file))
                connection.sock = context.wrap_socket(connection.sock, server_hostname=endpoint.host)
            headers = {"Host": endpoint.authority, "Token": self.token}
            name = endpoint.path + "apiv2/getdb"
            if exclude:
                name += "?exclude=" + urllib.parse.quote(str(exclude))
            connection.request("GET", name, None, headers)
            response = connection.getresponse()
            chunks = []
            total = 0
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > 512 * 1024 * 1024:
                    raise RuntimeError("S-UI getdb 响应超过 512 MiB 上限；未保留部分内容。")
                chunks.append(chunk)
            data = b"".join(chunks)
            if response.status != 200:
                raise RuntimeError("S-UI getdb 返回状态码 %s；请核对令牌、Host 和完整路径。" % response.status)
            if data.startswith(b"SQLite format 3\0"):
                return data
            try:
                obj = json.loads(data)
                msg = obj.get("msg") if isinstance(obj, dict) else None
            except ValueError:
                msg = None
            raise RuntimeError("S-UI getdb 未返回 SQLite 数据库。" +
                               (("官方错误：" + str(msg)[:200]) if msg else ""))
        finally:
            connection.close()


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

    def discover_service(self, requested=None, *, optional=False):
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
        if optional and not services:
            return None
        if len(services) > 1 and sys.stdin.isatty():
            say("当前已运行的兼容 S-UI 实例：")
            for index, service in enumerate(services, 1):
                say(f"  {index}: {service.unit}")
            # 仅在真正读到多个实例时补充交互；后台任务不猜测第一项。
            chosen = ask("选择一个 S-UI 实例序号或服务名（0 取消）").strip()
            if chosen == "0":
                raise OperationInterrupted()
            if chosen.isdigit() and 1 <= int(chosen) <= len(services):
                return services[int(chosen) - 1]
            matches = [service for service in services if service.unit == chosen]
            if len(matches) == 1:
                return matches[0]
            raise ValueError("请明确选择本轮列出的一个 S-UI 实例序号或服务名。")
        if len(services) != 1:
            raise RuntimeError("未找到唯一的兼容 S-UI 服务；请用 --sui-service 指定已运行的服务名。")
        return services[0]

    def native_panel_settings(self, service):
        """只读当前进程的数据库白名单，不调用会初始化/迁移 DB 的 setting CLI。

        mode=ro 与 query_only 同时使用；不设置 immutable，避免忽略运行中的
        WAL 新配置。缺字段不冒充读取到了默认端口/路径，后续只询问缺项。
        原生 key 没有唯一约束，重复键或异常类型不能静默选其中一条。
        """
        keys = ("webListen", "webDomain", "webPort", "webPath", "webCertFile", "webKeyFile", "webURI")
        try:
            if service.database.is_symlink() or not service.database.is_file():
                return {}
            with closing(sqlite3.connect(service.database.resolve().as_uri() + "?mode=ro",
                                         uri=True, timeout=2)) as source:
                source.execute("PRAGMA query_only=ON")
                rows = source.execute("SELECT key, CASE WHEN length(value) <= 4096 THEN value ELSE NULL END "
                                      "FROM settings WHERE key IN (" +
                                      ",".join("?" for _ in keys) + ") LIMIT 15", keys).fetchall()
            values = {}
            for key, value in rows:
                if (key not in keys or key in values or not isinstance(value, str) or
                        len(value) > 4096):
                    return {}
                values[key] = value
            return values
        except (OSError, sqlite3.Error, ValueError):
            # 不输出数据库正文或 SQL 错误中的值；手工 URL 仍可覆盖未知格式。
            return {}

    @staticmethod
    def _private_record(path):
        """仅借用本脚本的私有回执；读取失败不接管、不修复、不另建缓存。"""
        try:
            SuiMonthlyManager.private(path)
            if Path(path).stat().st_size > 1024 * 1024:
                return None
            value = read_json(path)
            return value if isinstance(value, dict) else None
        except (OSError, ValueError, RuntimeError):
            return None

    @staticmethod
    def _record_matches(record, service):
        return (isinstance(record, dict) and record.get("owner") == "reality-site-setup" and
                record.get("service") == service.unit and record.get("binary") == str(service.binary) and
                record.get("db_folder") == str(service.db_folder))

    def _monthly_access_record(self, service):
        """令牌和旧 Host 都必须由月度配置与安装回执共同证明属于当前实例。"""
        config = self._private_record(self.paths.sui_monthly_config)
        receipt = self._private_record(self.paths.sui_monthly_receipt)
        if (not config or config.get("owner") != "reality-site-setup" or config.get("schema") != 1 or
                config.get("service") != service.unit or not self._record_matches(receipt, service) or
                receipt.get("endpoint") != config.get("endpoint")):
            return None
        try:
            return monthly_module().validate_config(config)
        except (KeyError, TypeError, ValueError, RuntimeError):
            return None

    @staticmethod
    def _saved_endpoint(values):
        """旧回执只提供经过同一 URL 校验的入口，不直接信任 JSON 中的数据类型。"""
        if not isinstance(values, dict):
            return None
        try:
            endpoint = SuiEndpoint(**{key: values[key] for key in SuiEndpoint.__dataclass_fields__})
            checked = sui_url(endpoint.url, endpoint.connect)
            return checked if asdict(checked) == asdict(endpoint) else None
        except (KeyError, TypeError, ValueError, AttributeError):
            return None

    def saved_web_endpoint(self, service):
        """只使用同实例私有记录；月度 Host 优先，防止本机入口覆盖公网 Host。"""
        config = self._monthly_access_record(service)
        if config:
            endpoint = self._saved_endpoint(config.get("endpoint"))
            if endpoint:
                return endpoint
        for path, key in ((self.paths.sui_panel, "endpoint"), (self.paths.sui_binding, "web")):
            record = self._private_record(path)
            if self._record_matches(record, service):
                endpoint = self._saved_endpoint(record.get(key))
                if endpoint:
                    return endpoint
        for name in ("s-ui-route-guard.json", "s-ui-youtube.json", "s-ui-dns-unlock.json"):
            record = self._private_record(self.paths.at("/var/lib/reality-site/" + name))
            if (self._record_matches(record, service) and record.get("schema") == 1 and
                    record.get("status") in ("active", "removed", "pending", "rollback-unconfirmed")):
                endpoint = self._saved_endpoint(record.get("endpoint"))
                if endpoint:
                    return endpoint
        return None

    def panel_endpoint(self, args, service, fallback=None):
        """共享发现入口：当前 DB 优先，可信旧记录补缺项，最后才逐项交互。

        URL 的主机名继续负责 HTTP Host/TLS SNI，connect 始终是本机 IP。
        反代 webURI 仅作为主机名线索，不能覆盖原生端口、路径或协议。
        首个携带 Token 的请求之前核验实际监听 PID，避免把凭据发给别的服务。
        """
        address = getattr(args, "sui_url", None)
        requested_connect = getattr(args, "sui_connect", None)
        if address:
            endpoint = sui_url(address, requested_connect or "127.0.0.1")
        else:
            values = self.native_panel_settings(service)
            fallback = self._saved_endpoint(asdict(fallback)) if fallback else self.saved_web_endpoint(service)
            host = values.get("webDomain") or (fallback.host if fallback else "")
            if not host and values.get("webURI"):
                try:
                    host = sui_url(values["webURI"]).host
                except ValueError:
                    pass
            host = host or ask("S-UI 面板的实际公网域名或 IP（用于 Host/SNI）")
            # 官方 webDomain 允许 [IPv6]，端点内部统一存放裸 IPv6，authority
            # 输出 URL 时再加一层方括号。畸形括号和 [IPv4] 不按域名猜测。
            if host.startswith("[") and host.endswith("]"):
                try:
                    host = str(ipaddress.IPv6Address(host[1:-1]))
                except ValueError:
                    raise ValueError("S-UI 面板 IPv6 主机地址格式错误。") from None
            number = port(values["webPort"] if "webPort" in values else
                          (fallback.port if fallback else ask("S-UI 原生面板端口")))
            path = sui_path(values["webPath"] if "webPath" in values else
                            (fallback.path if fallback else ask("S-UI 原生面板路径，例如 /8888/")))
            if (bool(values.get("webCertFile")) != bool(values.get("webKeyFile"))):
                raise ValueError("S-UI 面板证书与密钥只有一项配置；请先核对，未降级 HTTP。")
            if "webCertFile" in values and "webKeyFile" in values:
                scheme = "https" if values["webCertFile"] else "http"
            else:
                scheme = fallback.scheme if fallback else ask("S-UI 原生面板协议（http/https）")
            if requested_connect:
                connect = requested_connect
            elif "webListen" in values:
                listen = values["webListen"].strip("[]")
                connect = "127.0.0.1" if listen in ("", "0.0.0.0") else ("::1" if listen == "::" else listen)
            else:
                connect = fallback.connect if fallback else ask("S-UI 实际连接的本机 IP", "127.0.0.1")
            endpoint = sui_url(SuiEndpoint(scheme, host, number, path, connect).url, connect)
        if endpoint.connect not in self.local_addresses():
            raise ValueError("S-UI API 实际连接 IP 必须属于本机；未连接远程面板。")
        self.listeners(service, [endpoint])
        say("S-UI 原生面板：" + endpoint.url + "；本机连接：" + endpoint.connect)
        return endpoint

    def access_token(self, args, service):
        """显式凭据不读取旧缓存；自动复用必须先核对当前实例的月度回执。"""
        if (getattr(args, "sui_token_file", None) or getattr(args, "sui_new_token", False) or
                os.environ.get("SUI_API_TOKEN", "").strip()):
            return sui_token(args)
        config = self._monthly_access_record(service)
        return sui_token(args, default_file=config["token_file"] if config else None)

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

    @staticmethod
    def listener_record(line, family):
        """解析明确家族的 ss 监听行；进程名称不参与 PID/套接字选项匹配。"""
        # ss -n 提供数字地址。去掉带引号的进程名，避免名称中的 pid= 或
        # v6only: 文本被误当成真正的进程/内核字段。
        details = re.sub(r'"(?:[^"\\]|\\.)*"', '""', line)
        fields = details.split()
        if len(fields) < 5 or fields[0] != "LISTEN":
            return None
        try:
            address, number = fields[3].rsplit(":", 1)
            if not number.isdecimal() or not 0 < int(number) <= 65535:
                return None
            address = address.strip("[]")
            if address == "*":
                address = "0.0.0.0" if family == 4 else "::"
            address = ipaddress.ip_address(address)
            if family == 4 and address.version != 4:
                return None
            if family == 6 and address.version == 4:
                # 部分 ss 版本把 IPv4-mapped IPv6 地址显示成 IPv4。
                # 地址家族来自独立的 ss -6 查询，而不是从显示格式猜测。
                address = ipaddress.IPv6Address("::ffff:" + str(address))
        except ValueError:
            return None
        options = re.findall(r"(?:^|\s)v6only:([01])(?=\s|$)", details)
        v6only = int(options[0]) if len(options) == 1 else None
        pids = {int(value) for value in re.findall(r"\bpid=(\d+)(?=[,)])", details)}
        return {"address": address, "port": int(number), "family": family,
                "pids": pids, "v6only": v6only}

    @staticmethod
    def listener_reaches(record, target):
        """True 是已证实可达；None 仅表示 IPv6 通配的双栈状态未知。"""
        address = record["address"]
        if target.version == 4:
            if record["family"] == 4:
                return address.is_unspecified or address == target
            mapped = address.ipv4_mapped
            if mapped is not None:
                # 显式绑定 mapped 地址本身是 IPv4 目标的证据；v6only:1
                # 与此矛盾时仍拒绝，不把显示相似当成可以连接。
                return record["v6only"] != 1 and mapped == target
            if address.is_unspecified:
                if record["v6only"] is None:
                    return None
                return record["v6only"] == 0
            return False
        if record["family"] != 6 or address.ipv4_mapped is not None:
            return False
        return address.is_unspecified or address == target

    def listeners(self, service, endpoints):
        # 两个家族分别查询，才能区分 ss 显示成 * 的 IPv4/IPv6 通配地址。
        # -e 请求内核的 v6only 信息；旧内核/旧 ss 不提供时保留未知状态。
        records = []
        for family in (4, 6):
            result = self.run(["ss", "-H", "-lntp", "-" + str(family), "-e"], quiet=True)
            for line in result.stdout.splitlines():
                record = self.listener_record(line, family)
                if record is not None:
                    records.append(record)
        for endpoint in endpoints:
            target = ipaddress.ip_address(endpoint.connect)
            if target.version == 6 and target.ipv4_mapped is not None:
                target = target.ipv4_mapped
            matches = [(record, self.listener_reaches(record, target)) for record in records
                       if record["port"] == endpoint.port]
            owned = [record for record, reaches in matches
                     if reaches is True and service.pid in record["pids"]]
            if not owned:
                if any(reaches is None and service.pid in record["pids"]
                       for record, reaches in matches):
                    raise RuntimeError("所选 S-UI 只有 IPv6 通配监听，但 ss 未提供 v6only 状态；"
                                       "请用 --sui-connect ::1 或实际本机 IPv6 地址，未假设它接受 IPv4。")
                raise RuntimeError("面板/订阅 TCP " + str(endpoint.connect) + ":" + str(endpoint.port) +
                                   " 未由所选 S-UI 进程监听，已停止配置。")
            # 同地址/端口被其他进程覆盖，或存在无法排除的双栈重叠时，
            # 不能只凭某一行含有选定 PID 就把请求发给可能的另一实例。
            if any(reaches is not False and record["pids"] != {service.pid}
                   for record, reaches in matches):
                raise RuntimeError("面板/订阅 TCP " + str(endpoint.connect) + ":" + str(endpoint.port) +
                                   " 存在其他进程或归属不明的重叠监听，未确认 API 属于所选 S-UI。")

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

    @staticmethod
    def _backup_header_ok(path):
        try:
            with path.open("rb") as source:
                return source.read(16) == b"SQLite format 3\0"
        except OSError:
            return False

    def official_backup(self, service, folder, api=None):
        destination = folder / "s-ui-before.db"

        def cli_backup(extra=()):
            return self.run([service.binary, "backup", "-output", destination, *extra],
                            quiet=True, timeout=60, cwd=service.binary.parent,
                            env_overrides={"SUI_DB_FOLDER": str(service.db_folder),
                                           "SUI_API_TOKEN": ""})

        def output_of(result):
            return " ".join(((result.stdout or "") + " " + (result.stderr or "")).split())

        result = cli_backup()
        detail = ""
        exclude = None
        if not self._backup_header_ok(destination):
            # CLI 的 stdout/stderr 一直被 quiet 吞掉；失败时附进报错，
            # 不再只留下"未生成有效数据库"这一句无法行动的信息。
            detail = " CLI 退出码 %s，输出：%s" % (result.returncode, output_of(result)[:300] or "无")
            if "too many SQL variables" in detail:
                # stats 等表逐行复制超过 SQLite 单条语句变量上限；用 CLI 官方
                # -exclude 重试。该表不进入备份，应急恢复后流量统计从零累计，
                # 其余设置、账号与入站保持完整。
                exclude = "stats"
                result = cli_backup(("-exclude", exclude))
                detail += " | 重试(-exclude %s) 退出码 %s，输出：%s" % (
                    exclude, result.returncode, output_of(result)[:300] or "无")
        if not self._backup_header_ok(destination):
            getter = getattr(api, "getdb", None) if api is not None else None
            if not callable(getter):
                raise RuntimeError("S-UI 官方备份未生成有效数据库；尚未绑定证书。" + detail)
            # 兜底走同一实例 Token API 的 apiv2/getdb；它与备份 CLI 共用
            # 原生 database.GetDb，但不经过 CLI 进程的 InitDB/WriteFile；
            # 已判定变量超限时同样透传 exclude。
            try:
                data = getter(exclude) if exclude else getter()
            except Exception as fallback_error:
                raise RuntimeError("S-UI 官方备份未生成有效数据库；API 兜底失败。" + detail +
                                   " 兜底错误：" + str(fallback_error)[:200]) from None
            write(destination, data, 0o600)
            if not self._backup_header_ok(destination):
                raise RuntimeError("S-UI 官方备份未生成有效数据库；API 兜底内容同样无效。" + detail)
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
        with SuiMonthlyManager(self.deployment).guard_existing(announce=False):
            return self._panel(settings, args, enabled=enabled)

    def _panel(self, settings, args, *, enabled):
        """仅修改 Web 的监听地址；订阅监听、账号与核心设置保持原值。"""
        saved = read_json(self.paths.sui_panel, {})
        if saved and saved.get("owner") != "reality-site-setup":
            raise RuntimeError("已有面板开关状态不属于本脚本，拒绝覆盖。")
        if enabled and not saved:
            raise RuntimeError("没有本脚本保存的原 Web 监听，无法猜测恢复地址；请先执行关闭公网面板。")
        service = self.discover_service(getattr(args, "sui_service", None) or saved.get("service"))
        if saved and not self._record_matches(saved, service):
            raise RuntimeError("面板开关记录与当前 S-UI 实例不一致，未修改监听。")
        check_pending_sui_restores(self.paths, service)
        old_endpoint = SuiEndpoint(**saved["endpoint"]) if saved else None
        initial = self.panel_endpoint(args, service, fallback=old_endpoint)
        preferred = initial.connect
        addresses = self.local_addresses()
        token = self.access_token(args, service)
        client_options = {"ca_file": getattr(args, "sui_ca_file", None),
                          "insecure": getattr(args, "sui_api_insecure", False)}
        old_api = self.api_factory(initial, token, **client_options)
        before = old_api.settings()
        number = port(before["webPort"])
        if initial.port != number or initial.path != sui_path(before["webPath"]):
            raise RuntimeError("提供的地址不是 S-UI 原生面板端口/路径。")
        # 实际已公网监听说明管理员在上次关闭后改过地址，新的实际值应成为
        # 下一次恢复基线；实际仍是回环时保留历史基线，重复关闭不能丢掉它。
        # 恢复菜单遇到已开放的实际监听保持该值，不把旧回执强行写回。
        live_listen = before["webListen"]
        live_address = ipaddress.ip_address(live_listen) if live_listen else None
        mapped = getattr(live_address, "ipv4_mapped", None)
        live_loopback = bool(live_address and (live_address.is_loopback or (mapped and mapped.is_loopback)))
        previous = (saved["previous_listen"] if saved and live_loopback
                    else live_listen)
        desired = (previous if live_loopback else live_listen) if enabled else "127.0.0.1"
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
        if before["webListen"] == desired:
            self.verify_values(old_api.settings(), before)
            self.wait_api(new_api, expected, listener_check=lambda:
                          self.verify_panel_listener(service, number, desired))
            metadata = dict(saved) if saved else {}
            metadata.update(owner="reality-site-setup", version=VERSION, service=service.unit,
                binary=str(service.binary), db_folder=str(service.db_folder), previous_listen=previous,
                closed=not enabled, endpoint=asdict(endpoint),
                updated_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
            save_json(self.paths.sui_panel, metadata)
            SuiMonthlyManager(self.deployment).sync_endpoint(service, endpoint, token=token, announce=False)
            say("当前面板监听已符合本次目标；同步入口元数据，未创建备份或重建核心。")
            return
        begin_sui_operation(self.paths, "sui-panel", service, panel_settings=before, receipt=saved or None)
        snapshot = Snapshot(self.paths, "s-ui-panel-on" if enabled else "s-ui-panel-off")
        for path in (self.paths.state, self.paths.manager, self.paths.wrapper, self.paths.sui_panel,
                     self.paths.sui_monthly_config, self.paths.sui_monthly_state,
                     self.paths.sui_monthly_receipt):
            snapshot.capture(path)
        save_json(snapshot.folder / "s-ui-settings-before.json", before)
        metadata = service.database.stat()
        backup = self.official_backup(service, snapshot.folder, old_api)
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
            SuiMonthlyManager(self.deployment).sync_endpoint(service, endpoint, token=token, announce=False)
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
        with SuiMonthlyManager(self.deployment).guard_existing(announce=False):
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
        initial = self.panel_endpoint(args, service)
        preferred = initial.connect
        token = self.access_token(args, service)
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
        backup = self.official_backup(service, snapshot.folder, old_api)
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
                                                             replace_ca=True, announce=False)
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

    def post_lock_check(self, allowed, *, announce=True):
        """释放锁后安排一次补查，避免 Persistent/OnBoot 事件在持锁时被消费。

        start --no-block 不停止、重启正在写 API 的 oneshot。助手拿锁后重读
        配置，并依据日期和完整账本决定跳过/回读/重置；不能把补查理解成
        立即清零。既有停用计划及恢复同步失败的计划均不能被此兜底恢复。
        announce 只决定终端提示：非账单动作仍补查，正常信息留在账单菜单。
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
            if announce:
                say("已安排一次锁外账本补查：首日前跳过，逾期仅检查最近账期，未决请求不重新清零。")
        except Exception:
            # 这是附属调度；失败不能回滚已成功的证书/监听或覆盖管理员并发更新。
            if announce:
                say("锁外月度补查未能安排；请保留原账本，使用菜单 10 核对 timer 与连接。")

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
    def guard_existing(self, *, announce=True):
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
            self.post_lock_check(allowed, announce=announce)

    def check_instance(self, config, service):
        self.private(self.paths.sui_monthly_receipt)
        receipt = read_json(self.paths.sui_monthly_receipt)
        if (receipt.get("owner") != "reality-site-setup" or config["service"] != service.unit or
                receipt.get("service") != service.unit or receipt.get("binary") != str(service.binary) or
                receipt.get("db_folder") != str(service.db_folder)):
            raise RuntimeError("月度计划与当前 S-UI 实例不一致，未重绑定或清空账本。")
        return receipt

    def sync_endpoint(self, service, endpoint, *, token, ca_file=None, replace_ca=False, verify=True, announce=True):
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
        if announce:
            say("已同步月度任务的本机 API 入口，首次账单日和已有完成/未决账本保持原样。")

    def sync_after_recovery(self, service, endpoint, *, token):
        """S-UI 已完成 API 局部恢复；附属计划失败不能触发整库恢复覆盖并发设置。"""
        if not self.paths.sui_monthly_config.exists():
            return
        try:
            # 恢复入口已经通过 API/socket 验收；月度写前仍有自身的 links/Host 检查。
            self.sync_endpoint(service, endpoint, token=token, verify=False, announce=False)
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
                "请通过菜单 10 核对连接计划与原账本，不能删除账本后重试清零。")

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
        fallback = None
        if config is not None:
            self.check_instance(config, service)
            values = {key: config["endpoint"][key] for key in SuiEndpoint.__dataclass_fields__}
            fallback = SuiEndpoint(**values)
        endpoint = self.binder.panel_endpoint(args, service, fallback=fallback)
        self.public_host(endpoint)
        return endpoint

    def selected(self, api, ids):
        result = []
        for client_id in ids:
            rows = api.clients(client_id)
            if not isinstance(rows, list) or len(rows) != 1:
                raise RuntimeError(f"当前 S-UI 中找不到或不能唯一读取用户 ID {client_id}；请重新选择实际用户，未发送修改请求。")
            result.append(self.module.validate_client(rows[0], client_id))
        return result

    def show_plan(self, config, selected):
        schedule = self.module.schedule_from_config(config)
        say("\n所选 S-UI 用户的实际设置：")
        for client in selected:
            value = client["expiry"]
            expiry = (datetime.datetime.fromtimestamp(value, schedule.zone).isoformat()
                      if value else "未设置（0）")
            name = "".join(char for char in client["name"] if ord(char) >= 32 and ord(char) != 127)
            reset = (datetime.datetime.fromtimestamp(client["nextReset"], schedule.zone).isoformat()
                     if client["nextReset"] else "未设置（0）")
            say(f"  ID {client['id']} / {name} / 当前到期 {expiry} / 启用 {client['enable']}")
            say(f"    额度 {client['volume'] / 2**30:g} GiB / 当前已用 {(client['up'] + client['down']) / 2**30:g} GiB"
                f" / 原生自动重置 {client['autoReset']} / 延迟启动 {client['delayStart']} / 原生下次重置 {reset}")
        say("计划历史首次边界：" + schedule.first.isoformat())
        now = self.clock().astimezone(schedule.zone)
        boundary = schedule.at(now.year, now.month)
        if boundary <= now:
            boundary = schedule.next_after(boundary)
        if boundary < schedule.first:
            boundary = schedule.first
        say("当前下一账单边界：" + boundary.isoformat())
        due = schedule.due(now)
        if due is not None:
            say("配置安装本身不清零、不延期；启用的任务将按原账本核对最近到期边界 " +
                due.isoformat() + "，仅未完成且符合实际日期的请求可执行，完成后延至 " +
                schedule.next_after(due).isoformat() + "。")
        else:
            say("配置安装本身不清零、不延期；到首次边界后才按自然月执行。")
        say(f"原始账单日号 {schedule.day}，时区 {config['timezone']}；短月取月底，之后恢复原日号。")
        say("到期重置后重新启用所选停用用户：" +
            ("是（包括手动停用账号，仅选择自己的用户）" if config["reenable_disabled"] else "否（保留禁用）"))
        say("完整令牌将仅写入独立 root/0600 文件：" + str(self.paths.sui_monthly_token))

    def current_selection(self, args, api, old_config=None):
        """每次进入菜单读取实时库存；回车全选本次显示的用户，不沿用旧子集。"""
        rows = api.clients()
        if not isinstance(rows, list):
            raise RuntimeError("S-UI 用户列表不兼容。")
        if not rows:
            raise RuntimeError("当前 S-UI 没有可选用户；请先在用户管理中添加，未更新旧计划。")
        available = set()
        say("当前 S-UI 可选用户（实时读取 ID 与名称）：")
        for row in rows:
            if (not isinstance(row, dict) or isinstance(row.get("id"), bool) or
                    not isinstance(row.get("id"), int) or row["id"] < 1 or
                    not isinstance(row.get("name"), str) or row["id"] in available):
                raise RuntimeError("S-UI 实时用户库存含非法或重复 ID，未更新旧计划。")
            available.add(row["id"])
            name = "".join(char for char in row["name"] if ord(char) >= 32 and ord(char) != 127)
            say(f"  {row['id']}: {name}")
        previous_ids = old_config["client_ids"] if old_config else []
        missing = [value for value in previous_ids if value not in available]
        if missing:
            say("旧计划用户已不在当前面板中：" + ",".join(map(str, missing)) + "；请按上面的实时库存重新选择。")
        default = ",".join(str(row["id"]) for row in rows)
        entered = getattr(args, "sui_client_ids", None)
        if entered is None:
            entered = ask("选择用户 ID，多个用逗号分隔（回车全选上面实时列出的用户）", default)
            # ask 正常会应用默认；显式补足空输入，使调用边界与直接回车
            # 一致，也不让旧回执中已经消失的 ID 重新进入候选。
            if not str(entered).strip():
                entered = default
        ids = monthly_ids(entered)
        if set(ids) - available:
            raise RuntimeError("选择包含当前不存在的用户 ID；未更新旧计划或发送修改请求。")
        selected = self.selected(api, ids)
        return ids, selected

    def calendar_matches(self, config, selected):
        """正常自然月延期和短月月底不算漂移；不限期不能推导账单。"""
        schedule = self.module.schedule_from_config(config)
        for client in selected:
            if not client["expiry"]:
                return False
            local = datetime.datetime.fromtimestamp(client["expiry"], schedule.zone)
            if int(schedule.at(local.year, local.month).timestamp()) != client["expiry"]:
                return False
        return True

    def fresh_config(self, args, api, service, endpoint, *, ca_file=None, old_config=None):
        ids, selected = self.current_selection(args, api, old_config)
        target = asdict(endpoint)
        if getattr(args, "sui_ca_file", None):
            target["ca_file"] = str(Path(args.sui_ca_file).resolve())
        elif ca_file:
            target["ca_file"] = str(ca_file)
        date_input = any(getattr(args, key, None) is not None for key in
                         ("sui_first_reset", "sui_timezone", "sui_anchor_day"))
        if (old_config and ids == old_config["client_ids"] and not date_input and
                not getattr(args, "sui_new_plan", False) and self.calendar_matches(old_config, selected)):
            # 面板正常延期后保留原始 29/30/31 日号与历史 first，而不是把
            # 2 月 28 日误认成新账单日；名称、额度及凭据始终采用 API 当前对象。
            candidate = copy.deepcopy(old_config)
            candidate["endpoint"] = target
            choice = getattr(args, "sui_reenable", None)
            if choice is not None:
                if choice not in ("yes", "no"):
                    raise ValueError("重新启用策略只接受 yes 或 no。")
                candidate["reenable_disabled"] = choice == "yes"
            config = self.module.validate_config(candidate)
            selected = self.module.preflight_selected(config, api)
            if not self.calendar_matches(config, selected):
                raise RuntimeError("用户日期在核对期间改变，请重新进入菜单同步实际设置；未更新旧计划。")
            self.show_plan(config, selected)
            return config, selected
        if old_config:
            say("检测到用户选择或实际日期变化：下面以当前用户设置生成同步候选，保留已有账本。")
        zone = getattr(args, "sui_timezone", None) or ask(
            "IANA 账单时区", old_config["timezone"] if old_config else "Asia/Shanghai")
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
            "本期账单/重置时间 YYYY-MM-DDTHH:MM:SS（当前用户已付截至日）", default)
        try:
            entered = datetime.datetime.fromisoformat(first)
            local = entered.replace(tzinfo=tz) if entered.tzinfo is None else entered.astimezone(tz)
        except ValueError as error:
            raise ValueError("首次账单时间格式错误。") from error
        default_day = local.day
        if old_config and zone == old_config["timezone"] and self.calendar_matches(old_config, selected):
            default_day = old_config["anchor_day"]
        day = getattr(args, "sui_anchor_day", None) or int(ask("原始账单日号（1–31）", str(default_day)))
        choice = getattr(args, "sui_reenable", None)
        if choice is None:
            say("重新启用策略：y 会连同手动停用账号一起重新启用；n 保留禁用。")
            choice = "yes" if confirm_yes_no("账单重置后是否重新启用所选停用用户") else "no"
        if choice not in ("yes", "no"):
            raise ValueError("重新启用策略只接受 yes 或 no。")
        config = self.module.validate_config({
            "owner": "reality-site-setup", "schema": 1, "service": service.unit,
            "endpoint": target, "token_file": "/etc/reality-site/s-ui-monthly.token",
            "state_file": "/var/lib/reality-site/s-ui-monthly-state.json",
            "lock_file": "/run/lock/reality-site-s-ui-monthly.lock", "client_ids": ids,
            "first_reset": first, "anchor_day": day, "anchor_time": local.strftime("%H:%M:%S"),
            "timezone": zone, "reenable_disabled": choice == "yes"})
        selected = self.module.preflight_selected(config, api)
        self.show_plan(config, selected)
        due = int(self.module.schedule_from_config(config).first.timestamp())
        if any(client["expiry"] != due for client in selected):
            raise RuntimeError("所选用户当前 expiry 与首次账单边界不一致；请先在 S-UI 填写本期已付截至日。"
                               "未清零或修改任何有效期，也不会缩短已有更长有效期。")
        if old_config is None and self.module.schedule_from_config(config).first <= self.clock():
            raise RuntimeError("首次账单边界必须尚未来到；不能在配置时追溯清流量。")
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
            # 只有本次真实状态核验、确认和保存全部完成后才允许锁外补查。
            # API 失败、旧 ID 删除、用户取消均不能调度未核验的旧计划。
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
            check_pending_sui_restores(self.paths, service)
            endpoint = self.endpoint(args, service, old_config)
            token = self.binder.access_token(args, service)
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
                raise RuntimeError("原月度账本仍有未决/未知请求；请先核查并通过菜单 10 确认，"
                                   "不能建立新计划抹去这些记录。")
            config, selected = self.fresh_config(args, api, service, endpoint, ca_file=ca_file,
                                                  old_config=old_config)
            if old_config:
                state = copy.deepcopy(old_state)
                config = self.module.reconcile_plan(old_config, state, config)
                if (any(entry["status"] != "complete" for entry in state["clients"].values()) and
                        any(client["autoReset"] or client["delayStart"] for client in selected)):
                    raise RuntimeError("未决请求存在且原生开关已改变；请先核查原请求，未重发或覆盖旧意图。")
            else:
                state = self.module.initial_state(config)
            was_enabled = self.timer_enabled()
            should_enable = old_config is None or was_enabled
            say("安装后 timer 状态：" + ("启用。" if should_enable else "保留停用，不自动恢复。"))
            if old_config and replace:
                say("这是明确更新月度计划；已完成记录及周期水位保留，旧配置和完整账本另存 root 私有备份。")
                if not confirm_yes_no("确认替换为以上新计划"):
                    say("已取消，原计划保持原样。")
                    return
            elif not confirm_yes_no("确认以上所选用户和账单计划"):
                say("已取消，没有发送用户修改请求。")
                return
            for path in (self.paths.sui_monthly_helper, self.paths.sui_monthly_service,
                         self.paths.sui_monthly_timer):
                guarded(path)
            # 确认期间若操作者停用了旧 timer，也保留最新停用状态。
            was_enabled = self.timer_enabled()
            should_enable = old_config is None or was_enabled
            units = self.units(config)
            same_files = all(path.is_file() and path.read_text("utf-8") == content for path, content in
                ((self.paths.sui_monthly_helper, MARKER + "\n" + monthly_source()),
                 (self.paths.sui_monthly_service, units[0]), (self.paths.sui_monthly_timer, units[1])))
            same_token = self.paths.sui_monthly_token.is_file() and self.paths.sui_monthly_token.read_text("utf-8").strip() == token
            if (old_config is not None and config == old_config and same_files and same_token and
                    not any(client["autoReset"] or client["delayStart"] for client in selected)):
                # 即使受管文件无需重写，也必须在确认之后再核对实际日期和
                # 原生开关。管理员在交互期间修改用户时，不能调度旧候选。
                current_selected = self.module.preflight_selected(config, api)
                if (not self.calendar_matches(config, current_selected) or
                        any(current["expiry"] != before["expiry"] for current, before in
                            zip(current_selected, selected)) or
                        any(client["autoReset"] or client["delayStart"] for client in current_selected)):
                    raise RuntimeError("确认期间用户实际到期或原生开关改变，请重新同步；未保存计划或安排补查。")
                # 本锁可能消耗 Persistent/OnBoot 事件；已核验的无变化计划也
                # 应在释放锁后补查一次。补查仍由完整账本决定跳过/回读，不能
                # 重复清零；这里不重写文件、不建备份、不重新启用停用 timer。
                self._setup_catchup = should_enable
                say("月度计划、原生开关、令牌及受管文件已与实际一致；未创建重复备份。")
                return
            begin_sui_operation(self.paths, "sui-monthly", service,
                                monthly_config=old_config, timer_enabled=was_enabled)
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
                # 提交原生开关之前再核对当前日期，避免操作者在确认期间修改
                # 面板有效期后，本次仍保存旧日历。仅修复已有计划允许已到期边界。
                current_selected = self.module.preflight_selected(config, api)
                if old_config is None and self.module.schedule_from_config(config).first <= self.clock():
                    raise RuntimeError("确认期间首次账单边界已到达，首次安装仍须尚未来到；未发送修改请求。")
                if (not self.calendar_matches(config, current_selected) or
                        any(current["expiry"] != before["expiry"] for current, before in
                            zip(current_selected, selected))):
                    raise RuntimeError("确认期间用户实际到期时间改变，请重新同步；未发送修改请求。")
                if (any(entry["status"] != "complete" for entry in state["clients"].values()) and
                        any(client["autoReset"] or client["delayStart"] for client in current_selected)):
                    raise RuntimeError("确认期间原生开关改变且存在未决请求；未重发或覆盖旧意图。")
                selected = current_selected
                if any(client["autoReset"] or client["delayStart"] for client in selected):
                    flags_may_have_changed = True  # 包括服务端提交后成功响应丢失的情形。
                    self.module.prepare_selected(config, api, now=self.clock(), allow_elapsed=bool(old_config))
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
                # 首次确认安装时启用；更新连接/Token 或更换计划均保留原停用状态。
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

    def status(self, args=None):
        config = self.existing()
        if config is None:
            say("尚未安装本脚本的月度计划。")
            return
        say("已保存的月度计划与账本（历史记录，下面另行核对当前面板）：")
        self.run(["python3", self.paths.sui_monthly_helper, "--config",
                  self.paths.sui_monthly_config, "--status"])
        self.run(["systemctl", "list-timers", self.TIMER, "--no-pager"], check=False)
        # 状态动作也发现当前原生端口/路径，但不修改计划、用户或账本。
        # 旧 Host 仅用于补全域名；实际连接仍先核实本机 S-UI 监听所属。
        args = args or parser().parse_args(["sui-monthly-status"])
        service = self.binder.discover_service(getattr(args, "sui_service", None) or config["service"])
        endpoint = self.endpoint(args, service, config)
        if (not getattr(args, "sui_token_file", None) and not getattr(args, "sui_new_token", False) and
                not os.environ.get("SUI_API_TOKEN", "").strip()):
            self.private(self.paths.sui_monthly_token)
        token = self.binder.access_token(args, service)
        api = self.module.API(asdict(endpoint), token, ca_file=getattr(args, "sui_ca_file", None) or
                              config["endpoint"].get("ca_file"))
        actual = api.settings()
        if endpoint.port != port(actual["webPort"]) or endpoint.path != sui_path(actual["webPath"]):
            raise RuntimeError("状态查询地址与实际 S-UI 原生端口/路径不一致；未改动计划。")
        rows = api.clients()
        if not isinstance(rows, list):
            raise RuntimeError("当前 S-UI 用户库存格式不兼容；未改动计划。")
        available = set()
        say("当前 S-UI 用户库存（只读）：")
        for row in rows:
            if (not isinstance(row, dict) or isinstance(row.get("id"), bool) or
                    not isinstance(row.get("id"), int) or row["id"] < 1 or
                    not isinstance(row.get("name"), str) or row["id"] in available):
                raise RuntimeError("当前用户库存含非法或重复 ID；未改动计划。")
            available.add(row["id"])
            name = "".join(char for char in row["name"] if ord(char) >= 32 and ord(char) != 127)
            say(f"  {row['id']}: {name}")
        missing = sorted(set(config["client_ids"]) - available)
        if missing:
            say("旧计划所选用户已不存在：" + ",".join(map(str, missing)) + "；请在配置菜单按实际库存重新选择。")
        selected = self.selected(api, [value for value in config["client_ids"] if value in available])
        if selected:
            self.show_plan(config, selected)
            if not self.calendar_matches(config, selected):
                say("实际到期日期已偏离保存的账单日历；请进入月度配置菜单同步，旧任务将拒绝覆盖。")
        if asdict(endpoint) != {key: config["endpoint"][key] for key in SuiEndpoint.__dataclass_fields__}:
            say("实际 API 入口已变化；本次仅展示，进入月度配置菜单后可同步保存。")

    def stop(self):
        config = self.existing()
        if config is None:
            raise RuntimeError("没有本脚本保存的月度配置，未改动任何定时任务。")
        guarded(self.paths.sui_monthly_timer)
        if self.timer_enabled():
            service = self.binder.discover_service(config["service"])
            begin_sui_operation(self.paths, "sui-monthly", service,
                                monthly_config=config, timer_enabled=True)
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
            if not confirm_yes_no("确认已完成上述人工核查"):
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
            if not confirm_yes_no("确认执行以上完整内核升级计划", asker=self.confirm):
                say("已取消内核升级。")
                return False
            # 确认后再次获取 dpkg 状态；若别的包管理进程改变了状态，重新审阅而非追赶执行。
            if self.environment() != environment:
                raise RuntimeError("确认期间系统包状态已改变，请重新运行并审阅升级计划。")
            begin_host_operation(self.paths)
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
        if not confirm_yes_no("确认清理以上完整旧内核包列表", asker=self.confirm):
            say("已取消旧内核清理。")
            return False
        refreshed = self.environment()
        if refreshed != environment or self.cleanup_plan(refreshed) != plan:
            raise RuntimeError("确认期间系统包或启动材料已改变，请重新运行并审阅清理计划。")
        begin_host_operation(self.paths)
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
    result = argparse.ArgumentParser(description="精简 OpenList + acme.sh + Nginx + S-UI 管理 + 系统设置与独立网络测试调优")
    result.add_argument("action", nargs="?", default="menu", choices=[
        "menu", "site", "acme", "nginx", "status", "ports", "hostname", "timezone-shanghai",
        "kernel-check", "kernel-upgrade", "kernel-cleanup",
        "sui-route", "sui-route-remove", "sui-youtube", "sui-youtube-remove",
        "sui-panel-off", "sui-panel-on", "sui-monthly-menu", "sui-monthly-setup",
        "sui-monthly-status", "sui-monthly-stop", "sui-monthly-acknowledge", "sui-socks", "network-tune",
        "dns-unlock", "dns-normal", "github-ipv6-enable", "github-ipv6-disable", "ipv6-allocate", "backup-restore"])
    result.add_argument("--domain", help="网站域名与 REALITY SNI")
    result.add_argument("--email", help="ACME 账户邮箱")
    result.add_argument("--hostname", type=system_hostname, help="新静态/瞬态主机名；仅用于 hostname 动作，未提供时交互输入")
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
    result.add_argument("--sui-connect", help="覆盖实际连接的本机 IP；自动发现跟随原生 webListen，只接受本机接口地址")
    result.add_argument("--sui-token-file", help="root 所有且权限 0600 的完整 API 令牌文件；也可用 SUI_API_TOKEN")
    result.add_argument("--sui-new-token", action="store_true", help="跳过已保存令牌和环境令牌，重新隐藏输入；不与 --sui-token-file 混用")
    result.add_argument("--sui-ca-file", help="仅用于验证现有 S-UI API HTTPS 的 CA 文件；新证书始终验证系统 CA")
    result.add_argument("--sui-api-insecure", action="store_true", help="明确允许本机旧 API 自签名/过期证书；不用于新 HTTPS 验收")
    result.add_argument("--sui-client-ids", help="月度计划所选用户 ID，例如 1,3；未提供时交互，回车全选实时列表")
    result.add_argument("--sui-first-reset", help="本期已付截至日/首次重置时间，例如 2026-12-20T00:00:00")
    result.add_argument("--sui-timezone", help="自然月账单的 IANA 时区，交互默认 Asia/Shanghai")
    result.add_argument("--sui-anchor-day", type=int, help="原始账单日号 1–31，短月取月底但保持原号")
    result.add_argument("--sui-reenable", choices=["yes", "no"], help="到期后是否重新启用所选停用用户；yes 包括手动停用")
    result.add_argument("--sui-new-plan", action="store_true", help="明确重新审核月度日历，保留并备份旧账本，最后使用 y/n 确认")
    result.add_argument("--sui-ack-client", type=int, help="人工核查后确认一个已观察到提交的月度未决用户 ID")
    result.add_argument("--sui-confirm-core-applied", action="store_true", help="明确表示已人工核实本次月度请求及核心状态")
    result.add_argument("--sui-inbound-tags", help="回国屏蔽或 YouTube 路由的代理入站 tag；未提供时交互，回车全选实时列表")
    result.add_argument("--sui-probe-outbound", help="连通性检测使用的现有 direct 出站 tag")
    result.add_argument("--sui-probe-domains", help="额外允许的精确检测域名，多个用逗号分隔；不接受整个域名后缀")
    result.add_argument("--sui-route-checker", help="可选已安装的同版本 sing-box 绝对路径，用于新增规则片段语法检查")
    result.add_argument("--sui-music-outbound", help="YouTube 配置中 Music 使用的现有无 detour direct 出站 tag")
    result.add_argument("--sui-youtube-outbound", help="YouTube 使用的现有 Direct 或代理出站 tag；代理出口位置需自行确认")
    result.add_argument("--sui-youtube-app", choices=["youtube", "music"],
                        help="仅配置所选应用的出站；缺少时直接 CLI 保留同时配置两者的行为")
    result.add_argument("--dns-servers", help="DNS 动作的完整新 IPv4/IPv6 上游列表，逗号分隔；缺少时交互输入")
    result.add_argument("--dns-interface", help="DNS 动作要修改的当前默认路由接口；多默认路由时须明确选择")
    result.add_argument("--dns-sui", action="store_true", help="明确同时修改 S-UI 核心 DNS；默认 DNS 菜单只修改系统 DNS")
    result.add_argument("--dns-sui-tags", help="启用 --dns-sui 时修改的现有核心 DNS server tag；缺少时回车全选实时列表")
    result.add_argument("--ipv6-interface", help="IPv6 分配的实际网卡；缺少时读取出口与 Preferred 地址，多个候选才询问")
    result.add_argument("--ipv6-prefix", help="服务商允许使用的完整公网 /64；缺少时从原生接口检测，仍需最终确认权限")
    result.add_argument("--ipv6-address", help="IPv6 分配起始地址；缺少时交互输入，回车选择当前前缀内的空闲地址")
    result.add_argument("--ipv6-count", type=int, help="本次连续分配数量 1–32；缺少时交互，默认 1，累计最多管理 256 个")
    result.add_argument("--socks-listen", help="SOCKS5 本机监听 IP；未提供时交互，默认 127.0.0.1")
    result.add_argument("--socks-port", type=port, help="SOCKS5 独立 TCP 端口；未提供时交互，默认 1080")
    result.add_argument("--socks-tag", help="新 SOCKS5 入站唯一标签；未提供时交互")
    result.add_argument("--socks-username", help="新专用 S-UI 用户名，同时作为 SOCKS5 认证用户名")
    result.add_argument("--socks-server", help="SOCKS5 客户端连接地址，填写域名或 IP；未提供时交互")
    result.add_argument("--socks-password-file", help="新 SOCKS5 密码的 root/0600 普通私有文件；未提供时隐藏输入两次")
    result.add_argument("--tune-vps-mbps", type=float, help="VPS 带宽上限，单位 Mbps；仅用于 network-tune")
    result.add_argument("--tune-down-mbps", type=float, help="本地宽带下行上限，单位 Mbps；仅用于 network-tune")
    result.add_argument("--tune-up-mbps", type=float, help="本地宽带上行上限，单位 Mbps；仅用于 network-tune")
    result.add_argument("--tune-devices", type=int, help="预计同时使用的设备数；仅用于 network-tune")
    result.add_argument("--tune-address4", help="供配套客户端连接的本机公网 IPv4；仅用于 network-tune")
    result.add_argument("--tune-address6", help="供配套客户端连接的本机公网 IPv6；仅用于 network-tune")
    result.add_argument("--tune-seconds", type=int, help="单项测试秒数 5–30，未提供时为 10；仅用于 network-tune")
    result.add_argument("--tune-join-timeout", type=int, help="等待配套客户端加入的秒数 30–900，未提供时为 300；仅用于 network-tune")
    result.add_argument("--tune-no-swap", action="store_true", help="不新增 Swap；仅用于 network-tune")
    result.add_argument("--tune-skip-compare", action="store_true", help="跳过候选算法比较；仅用于 network-tune")
    result.add_argument("--tune-dry-run", action="store_true", help="只测试并生成报告，不应用持久调优；仅用于 network-tune")
    result.add_argument("--tune-no-fallback", action="store_true", help="不复测参考脚本的缓冲备选；仅用于 network-tune")
    result.add_argument("--version", action="version", version=VERSION)
    return result


def route_guard_module():
    """从单文件中的完整源码加载路由助手，维护源码运行时读取同目录文件。"""
    name = "reality_site_route_guard"
    if name in sys.modules:
        return sys.modules[name]
    source = ROUTE_GUARD_SOURCE or Path(__file__).with_name("sui-route-guard.py").read_text("utf-8")
    module = types.ModuleType(name)
    module.__file__ = str(Path(__file__).with_name("sui-route-guard.py"))
    # dataclass 等标准库需要先能找到模块身份；失败时移除未完整初始化的模块。
    sys.modules[name] = module
    try:
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def install_sui_route_guard(deployment, settings, args):
    """交给独立助手管理所选代理入站规则；不对全机防火墙或账号进行修改。"""
    return route_guard_module().RouteGuard(deployment, sys.modules[__name__]).setup(settings, args)


def youtube_module():
    """完整加载媒体路由助手，并显式注入同版本的事务/回执实现。"""
    source = YOUTUBE_SOURCE or Path(__file__).with_name("sui-youtube.py").read_text("utf-8")
    if not source.strip():
        raise RuntimeError("YouTube 路由助手源码为空，未修改配置。")
    name = "reality_site_youtube_" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__file__ = str(Path(__file__).with_name("sui-youtube.py"))
        module.__dict__["GUARD_MODULE"] = route_guard_module()
        sys.modules[name] = module
        try:
            exec(compile(source, module.__file__, "exec"), module.__dict__)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def bundled_helper(constant, filename, dependencies=None):
    """只加载完整内嵌的固定模块；按源码和依赖指纹缓存，拒绝空助手。"""
    source = globals()[constant] or Path(__file__).with_name(filename).read_text("utf-8")
    if not source.strip():
        raise RuntimeError(filename + " 助手源码为空，未执行操作。")
    dependencies = dependencies or {}
    material = source + "".join(name + getattr(module, "__name__", "") for name, module in dependencies.items())
    name = "reality_site_helper_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__file__ = str(Path(__file__).with_name(filename))
        module.__dict__.update(dependencies)
        sys.modules[name] = module
        try:
            exec(compile(source, module.__file__, "exec"), module.__dict__)
            module.__dict__.update(dependencies)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def backup_module():
    return bundled_helper("BACKUP_RESTORE_SOURCE", "backup-restore.py")


def dns_module():
    return bundled_helper("DNS_UNLOCK_SOURCE", "dns-unlock.py",
                          {"BACKUP_MODULE": backup_module(), "GUARD_MODULE": route_guard_module()})


def sui_restore_module():
    return bundled_helper("SUI_RESTORE_SOURCE", "sui-restore.py",
                          {"BACKUP_MODULE": backup_module(), "GUARD_MODULE": route_guard_module(),
                           "YOUTUBE_MODULE": youtube_module()})


def host_restore_module():
    return bundled_helper("HOST_RESTORE_SOURCE", "host-restore.py",
                          {"BACKUP_MODULE": backup_module()})


def network_restore_module():
    return bundled_helper("NETWORK_RESTORE_SOURCE", "network-restore.py",
                          {"BACKUP_MODULE": backup_module(), "TUNE_MODULE": network_tune_module()})


def github_ipv6_module():
    return bundled_helper("GITHUB_IPV6_SOURCE", "github-ipv6.py", {"BACKUP_MODULE": backup_module()})


def ipv6_address_module():
    """从单文件加载完整 IPv6 助手，使用同版本受控备份及恢复实现。"""
    return bundled_helper("IPV6_ADDRESS_SOURCE", "ipv6-address.py", {"BACKUP_MODULE": backup_module()})


def operation_backup_store(paths):
    """只读本机当前回执和账本引用；读取不明时暂停轮换，不跨 API 或调度任务。"""
    module = backup_module()
    root = paths.at("/var/lib/reality-site/backup-history")

    def protected():
        records = []
        for path in paths.at("/var/lib/reality-site").glob("*.json"):
            if path.is_symlink():
                raise RuntimeError("回执引用经过符号链接，暂停备份轮换：" + str(path))
            try:
                if path.stat().st_size > 16 * 1024 * 1024:
                    raise RuntimeError("回执过大，暂停备份轮换。")
                records.append(read_json(path))
            except (OSError, ValueError) as error:
                raise RuntimeError("无法核验当前回执引用，暂停备份轮换：" + str(path)) from error
        # 网络助手的 latest/未决事务不在根目录；它们引用的在用回退材料
        # 也必须参与保护。来源无法只读核验时向上传递，不能当作没有引用。
        records.extend(network_restore_module().protection_documents(types.SimpleNamespace(paths=paths)))
        return store.references_in_documents(records)

    store = module.BackupStore(root, protector=protected, native_root=paths.backups)
    return store


class OperationHistory:
    """当前动作的惰性备份；无修改/取消不建历史，失败保留未决材料。"""
    def __init__(self, feature, args):
        self.feature, self.args = feature, args
        self.store = self.scope = self.scope_context = None
        self.prepared_payload = None

    def ensure(self, paths, *, payload=None, restorable=None, summary=None):
        if self.scope is not None:
            return self.scope.record
        if payload is None and self.prepared_payload is not None:
            payload = copy.deepcopy(self.prepared_payload)
        if payload is None:
            deployment = Deployment(paths)
            if self.feature == "network-tune":
                helper = network_restore_module()
            elif self.feature.startswith("sui-"):
                raise RuntimeError("S-UI 备份缺少本轮实时状态，未使用缓存或整库替代。")
            else:
                helper = host_restore_module()
            payload = helper.capture_payload(self.feature, deployment, sys.modules[__name__], self.args)
            if restorable is None:
                restorable = (helper.payload_restorable(self.feature, payload)
                              if hasattr(helper, "payload_restorable") else True)
            if summary is None:
                summary = (helper.capture_note(self.feature, payload)
                           if hasattr(helper, "capture_note") else (self.feature + " 修改前配置",))
        self.store = operation_backup_store(paths)
        record = self.store.create(self.feature, payload, summary=summary or (self.feature + " 修改前配置",),
                                   operation=self.args.action, restorable=restorable is not False)
        self.scope_context = self.store.native_operation(record)
        self.scope = self.scope_context.__enter__()
        return self.scope.record

    def finish(self, status, *, result=None):
        if self.scope is None:
            return
        try:
            outcome = self.store.finish(self.scope.record, status=status, result=result or {})
            if outcome.get("rotation_error"):
                say("本功能备份轮换暂缓：" + str(outcome["rotation_error"]))
        finally:
            self.scope_context.__exit__(None, None, None)
            self.scope = None


def begin_sui_operation(paths, feature, service, **state):
    """S-UI 在 y+实时 CAS 后传入有限实时状态；不会缓存用户密码或整库。"""
    current = ACTIVE_OPERATION_HISTORY.get()
    if current is None:
        return None
    key = {"cn-route": "sui-cn-route", "youtube": "sui-youtube"}.get(feature, feature)
    if key != current.feature:
        raise RuntimeError("备份功能与本次 S-UI 动作不一致。")
    payload = sui_restore_module().capture_payload(key, service=service, **state)
    helper = sui_restore_module()
    restorable = (helper.payload_restorable(key, payload) if hasattr(helper, "payload_restorable") else True)
    return current.ensure(paths, payload=payload, restorable=restorable, summary=(key + " 修改前配置",))


def begin_host_operation(paths):
    current = ACTIVE_OPERATION_HISTORY.get()
    return current.ensure(paths) if current is not None else None


def prepare_network_operation(deployment):
    """临时试验前只在内存捕获原状态，候选通过并持久修改时才落备份。"""
    current = ACTIVE_OPERATION_HISTORY.get()
    if current is not None and current.feature == "network-tune":
        current.prepared_payload = network_restore_module().capture_payload(
            "network-tune", deployment, sys.modules[__name__], current.args)


def check_pending_sui_restores(paths, service):
    """恢复也可能失去确认；其未决状态不能被其他菜单的新配置覆盖。"""
    for filename, field, states in (("s-ui-panel.json", "restore_status", ("pending",)),
                                   ("s-ui-monthly-restore.json", "status", ("pending", "recovery_pending"))):
        path = paths.at("/var/lib/reality-site/" + filename)
        if not path.exists() and not path.is_symlink():
            continue
        record = route_guard_module().private_read(path)
        if not isinstance(record, dict) or record.get("owner") != "reality-site-setup":
            raise RuntimeError("S-UI 恢复回执归属异常，未覆盖：" + str(path))
        if record.get(field) in states:
            if record.get("service") != service.unit or record.get("db_folder") != str(service.db_folder):
                raise RuntimeError("S-UI 未决恢复回执与当前实例不一致，未猜测处理。")
            raise RuntimeError("S-UI 仍有未决恢复，请先只读核验原操作；未提交新配置：" + str(path))


def restore_backups(deployment, args):
    """主菜单入口只列本机备份，选定功能才实时读取其原生来源。"""
    module = backup_module()
    store = operation_backup_store(deployment.paths)
    registry = module.FeatureRegistry()
    for helper in (dns_module(), github_ipv6_module(), ipv6_address_module(), sui_restore_module(),
                   host_restore_module(), network_restore_module()):
        helper.register_handlers(registry, deployment, sys.modules[__name__], args)
    return module.RestoreMenu(store, registry, ask=ask, say=say, confirmer=confirm_yes_no).run()


def network_tune_module():
    """加载完整网络助手定义，不执行独立 CLI；按源码指纹缓存维护更新。"""
    source = NETWORK_TUNE_SOURCE or Path(__file__).with_name("network-tune.py").read_text("utf-8")
    if not source.strip():
        raise RuntimeError("网络测试与调优助手源码为空，未执行测试或修改。")
    name = "reality_site_network_tune_" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__file__ = str(Path(__file__).with_name("network-tune.py"))
        # dataclass 等定义需要先登记模块身份；失败必须移除未初始化的模块，
        # 不能让下一次菜单操作误用部分加载的助手或跳过原始加载异常。
        sys.modules[name] = module
        try:
            exec(compile(source, module.__file__, "exec"), module.__dict__)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def tuning_arguments_supplied(args):
    """显式的零值、空地址和默认秒数也算调优参数，不能按真值过滤。"""
    return (any(getattr(args, key, None) is not None for key in TUNE_VALUE_ARGUMENTS) or
            any(getattr(args, key, False) for key in TUNE_FLAG_ARGUMENTS))


def socks_module():
    """从单文件内嵌源码加载 SOCKS 管理助手，维护运行时才读取同目录源码。"""
    name = "reality_site_socks"
    if name in sys.modules:
        return sys.modules[name]
    source = SOCKS_SOURCE or Path(__file__).with_name("sui-socks.py").read_text("utf-8")
    module = types.ModuleType(name)
    module.__file__ = str(Path(__file__).with_name("sui-socks.py"))
    sys.modules[name] = module
    try:
        exec(compile(source, module.__file__, "exec"), module.__dict__)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def _execute_action(args, *, interactive=False):
    """只执行一项动作；其事务、回滚与 finally 完成后才把控制权交回菜单。"""
    if args.action != "network-tune" and tuning_arguments_supplied(args):
        raise ValueError("--tune-* 参数只用于独立 network-tune 动作。")
    if args.action != "ipv6-allocate" and any(getattr(args, key, None) is not None for key in IPV6_ADDRESS_ARGUMENTS):
        raise ValueError("--ipv6-* 参数只用于独立 ipv6-allocate 动作。")
    if getattr(args, "hostname", None) is not None and args.action != "hostname":
        raise ValueError("--hostname 只用于 hostname 动作。")
    if args.action != "sui-socks" and any(getattr(args, key, None) is not None for key in SOCKS_ARGUMENTS):
        raise ValueError("--socks-* 参数只用于独立 sui-socks 动作。")
    sui_actions = ("sui-route", "sui-route-remove", "sui-youtube", "sui-youtube-remove",
                   "sui-panel-off", "sui-panel-on", "sui-monthly-setup",
                   "sui-monthly-status", "sui-monthly-stop", "sui-monthly-acknowledge", "sui-socks",
                   "dns-unlock", "dns-normal", "backup-restore")
    sui_keys = ("sui_service", "sui_url", "sui_connect", "sui_token_file", "sui_new_token", "sui_ca_file", "sui_api_insecure",
                "sui_client_ids", "sui_first_reset", "sui_timezone", "sui_anchor_day", "sui_reenable",
                "sui_new_plan", "sui_ack_client", "sui_confirm_core_applied", "sui_inbound_tags",
                "sui_probe_outbound", "sui_probe_domains", "sui_route_checker",
                "sui_music_outbound", "sui_youtube_outbound", "sui_youtube_app")
    if args.action not in sui_actions and any(getattr(args, key) for key in sui_keys):
        raise ValueError("--sui-* 参数只用于独立 S-UI 路由、面板开关、自然月或 SOCKS5 动作。")
    if args.sui_new_token and args.sui_token_file:
        raise ValueError("--sui-new-token 与 --sui-token-file 不能同时使用。")
    if args.action != "sui-monthly-setup" and any(getattr(args, key) is not None for key in
            ("sui_client_ids", "sui_first_reset", "sui_timezone", "sui_anchor_day", "sui_reenable")):
        raise ValueError("月度用户/日期参数只用于 sui-monthly-setup。")
    if args.action != "sui-monthly-setup" and args.sui_new_plan:
        raise ValueError("--sui-new-plan 只用于 sui-monthly-setup。")
    if args.action != "sui-monthly-acknowledge" and (args.sui_ack_client is not None or args.sui_confirm_core_applied):
        raise ValueError("月度人工确认参数只用于 sui-monthly-acknowledge。")
    if args.action not in ("sui-route", "sui-youtube") and args.sui_inbound_tags is not None:
        raise ValueError("入站选择参数只用于 sui-route / sui-youtube 安装动作。")
    if args.action not in ("sui-route", "sui-youtube", "dns-unlock", "dns-normal", "backup-restore") and args.sui_route_checker is not None:
        raise ValueError("规则检查参数只用于 S-UI 路由、DNS 或备份恢复动作。")
    if args.action != "sui-route" and any(getattr(args, key) is not None for key in
            ("sui_probe_outbound", "sui_probe_domains")):
        raise ValueError("连通性检测参数只用于 sui-route。")
    if args.action != "sui-youtube" and any(getattr(args, key) is not None for key in
            ("sui_music_outbound", "sui_youtube_outbound", "sui_youtube_app")):
        raise ValueError("Music/YouTube 出站参数只用于 sui-youtube 安装动作。")
    if args.action not in ("dns-unlock", "dns-normal") and any(getattr(args, key, None) is not None
            for key in ("dns_servers", "dns_interface", "dns_sui_tags")):
        raise ValueError("--dns-* 参数只用于独立 DNS 开启/关闭动作。")
    if args.dns_sui and args.action not in ("dns-unlock", "dns-normal", "backup-restore"):
        raise ValueError("--dns-sui 只用于 DNS 开启/关闭或明确恢复旧复合 DNS 备份。")
    if args.action in ("dns-unlock", "dns-normal") and not args.dns_sui:
        # 不能因主机安装了 S-UI 或曾保存令牌就扩大系统 DNS 菜单的修改范围。
        # 命令行混入核心参数时先报错，交互菜单则只传播本项系统参数。
        if args.dns_sui_tags is not None or any(getattr(args, key) for key in
                ("sui_service", "sui_url", "sui_connect", "sui_token_file", "sui_new_token",
                 "sui_ca_file", "sui_api_insecure", "sui_route_checker")):
            raise ValueError("系统 DNS 动作不使用 S-UI 参数；确需联动请显式添加 --dns-sui。")
    if args.action == "ipv6-allocate":
        if args.apply or args.kernel_package:
            raise ValueError("--apply / --kernel-package 只用于独立内核维护动作。")
        # 只读取当前网卡、路由及原生 ifupdown 来源；不加载网站、S-UI 或账本。
        # helper 在确认、锁和实时 CAS 后自行备份，不再套一层 OperationHistory。
        deployment = Deployment()
        ipv6_address_module().IPv6AddressManager(deployment, sys.modules[__name__],
            backup_store=operation_backup_store(deployment.paths)).setup(args)
        return 0
    if args.action in ("github-ipv6-enable", "github-ipv6-disable"):
        # 只进入本项的受限 hosts/TLS 检测，不加载网站、S-UI 凭据或账本。
        # helper 自身在确认与实时 CAS 后建立有限备份，不能套用 host history。
        deployment = Deployment()
        github_ipv6_module().GitHubIPv6Manager(deployment, sys.modules[__name__],
            backup_store=operation_backup_store(deployment.paths)).setup(
                args, enable=args.action == "github-ipv6-enable")
        return 0
    if args.action in ("dns-unlock", "dns-normal", "backup-restore"):
        deployment = Deployment()
        if args.action == "backup-restore":
            restore_backups(deployment, args)
        else:
            dns_module().DNSManager(deployment, sys.modules[__name__],
                backup_store=operation_backup_store(deployment.paths)).setup(args, unlock=args.action == "dns-unlock")
        return 0
    if args.action == "network-tune":
        if args.apply or args.kernel_package:
            raise ValueError("--apply / --kernel-package 只用于独立内核维护动作。")
        # 仅借用 Deployment 的路径和执行器，不读站点/证书/S-UI 状态，
        # 也不进入账单锁；坏网站配置不能阻止从头测绘当前 VPS 的网络。
        deployment = Deployment()
        deployment.history_host = sys.modules[__name__]
        network_tune_module().NetworkTuner(deployment, sys.modules[__name__]).setup(Settings(), args)
        say("本项操作已结束。")
        return 0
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
    if args.action in ("hostname", "timezone-shanghai"):
        # 基础系统设置直接走原生命令，不要求输入网站域名或加载站点/S-UI 状态。
        manager = SystemSettingsManager()
        if args.action == "hostname":
            manager.hostname(getattr(args, "hostname", None))
        else:
            manager.timezone_shanghai()
        say("本项操作已结束。")
        return 0
    if args.action == "sui-socks":
        # 独立 SOCKS 管理直接定位已运行的面板；不读取无关网站/证书的旧状态，
        # 不因为 Nginx 或 OpenList 配置问题要求填写网站域名。
        deployment = Deployment()
        socks_module().SocksInstaller(deployment, sys.modules[__name__]).install(args)
        say("本项操作已结束。")
        return 0
    if args.action in ("sui-route-remove", "sui-youtube", "sui-youtube-remove"):
        # 这些菜单只操作已运行 S-UI 的原生 base config；不能被无关网站
        # 域名、证书或 Nginx 的历史状态阻断，也不加载未使用的站点设置。
        deployment = Deployment()
        if args.action == "sui-route-remove":
            route_guard_module().RouteGuard(deployment, sys.modules[__name__]).remove(Settings(), args)
        else:
            youtube_module().YouTubeRouter(deployment, sys.modules[__name__]).setup(
                Settings(), args, remove=args.action == "sui-youtube-remove")
        say("本项操作已结束。")
        return 0
    deployment = Deployment()
    # S-UI 菜单只从对应实例/API读取配置，不读取或校验无关站点缓存。
    settings = Settings() if args.action.startswith("sui-") else (
        deployment.settings(args, interactive=True) if interactive and args.action == "acme" else deployment.settings(args))
    if args.action in ("site", "acme", "nginx"):
        # 快照只用于显示与发现冲突；真正变更前仍执行各动作原有的占用复核。
        # ss 无监听不等于不存在 DNAT、Docker 或未来动态端口，不能据此停用其他服务。
        deployment.audit_ports(settings, scope=args.action)
    if interactive and args.action == "nginx":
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
    elif args.action == "ports":
        deployment.audit_ports(settings)
    elif args.action == "sui-route":
        install_sui_route_guard(deployment, settings, args)
    elif args.action in ("sui-panel-off", "sui-panel-on"):
        SuiBinder(deployment).panel(settings, args, enabled=args.action == "sui-panel-on")
    elif args.action == "sui-monthly-setup":
        SuiMonthlyManager(deployment).setup(settings, args)
    elif args.action == "sui-monthly-status":
        SuiMonthlyManager(deployment).status(args)
    elif args.action == "sui-monthly-stop":
        SuiMonthlyManager(deployment).stop()
    elif args.action == "sui-monthly-acknowledge":
        SuiMonthlyManager(deployment).acknowledge(args)
    say("本项操作已结束。")
    return 0


def execute_action(args, *, interactive=False):
    """只在有关修改动作建立惰性上下文；状态查询与菜单展示不备份。"""
    features = {"site": "site", "acme": "acme", "nginx": "nginx", "hostname": "hostname",
                "timezone-shanghai": "timezone-shanghai", "kernel-upgrade": "kernel-upgrade",
                "kernel-cleanup": "kernel-cleanup", "network-tune": "network-tune",
                "sui-route": "sui-cn-route", "sui-route-remove": "sui-cn-route",
                "sui-youtube": "sui-youtube", "sui-youtube-remove": "sui-youtube",
                "sui-panel-off": "sui-panel", "sui-panel-on": "sui-panel",
                "sui-monthly-setup": "sui-monthly", "sui-monthly-stop": "sui-monthly"}
    feature = features.get(args.action)
    if feature is None:
        return _execute_action(args, interactive=interactive)
    context = OperationHistory(feature, args)
    token = ACTIVE_OPERATION_HISTORY.set(context)
    try:
        result = _execute_action(args, interactive=interactive)
    except BaseException as error:
        context.finish("recovery_pending", result={"verified": False, "error_type": type(error).__name__})
        raise
    else:
        context.finish("complete", result={"verified": True})
        return result
    finally:
        ACTIVE_OPERATION_HISTORY.reset(token)


def menu_arguments(base, action):
    """每次从解析器默认值重建参数，只传递当前动作相关的显式输入。"""
    args = parser().parse_args([action])
    common = ("domain", "email", "site_port", "reality_port", "tls_port", "legacy_port",
              "sni_backend", "remove_sni_backend")
    sui = ("sui_service", "sui_url", "sui_connect", "sui_token_file", "sui_new_token", "sui_ca_file", "sui_api_insecure")
    keys = [] if action.startswith("sui-") or action in ("network-tune", "sui-socks", "sui-route-remove",
                            "sui-youtube", "sui-youtube-remove", "dns-unlock", "dns-normal",
                            "backup-restore", "github-ipv6-enable", "github-ipv6-disable", "ipv6-allocate") else list(common)
    if action == "ipv6-allocate":
        keys.extend(IPV6_ADDRESS_ARGUMENTS)
    if action == "network-tune":
        keys.extend(TUNE_VALUE_ARGUMENTS + TUNE_FLAG_ARGUMENTS)
    if action.startswith("sui-") or action == "backup-restore" or (
            action in ("dns-unlock", "dns-normal") and base.dns_sui):
        keys.extend(sui)
    if action in ("kernel-check", "kernel-upgrade"):
        keys.append("kernel_package")
    if action == "hostname":
        keys.append("hostname")
    if action == "sui-monthly-setup":
        keys.extend(("sui_client_ids", "sui_first_reset", "sui_timezone", "sui_anchor_day",
                     "sui_reenable", "sui_new_plan"))
    if action == "sui-monthly-acknowledge":
        keys.extend(("sui_ack_client", "sui_confirm_core_applied"))
    if action == "sui-route":
        keys.extend(("sui_inbound_tags", "sui_probe_outbound", "sui_probe_domains", "sui_route_checker"))
    if action == "sui-youtube":
        keys.extend(("sui_inbound_tags", "sui_music_outbound", "sui_youtube_outbound",
                     "sui_youtube_app", "sui_route_checker"))
    if action == "sui-socks":
        keys.extend(SOCKS_ARGUMENTS)
    if action in ("dns-unlock", "dns-normal"):
        keys.extend(("dns_servers", "dns_interface", "dns_sui"))
        if base.dns_sui:
            keys.extend(("dns_sui_tags", "sui_route_checker"))
    if action == "backup-restore":
        keys.extend(("sui_route_checker", "dns_sui"))
    for key in keys:
        setattr(args, key, copy.deepcopy(getattr(base, key)))
    # 交互内核动作仍先预演并由原生确认流程决定是否修改；不向后续动作传播 apply。
    args.apply = action in ("kernel-upgrade", "kernel-cleanup")
    return args


def run_menu_action(base, action):
    """一般操作错误回菜单；终端已失效则退出，避免无输入时无限刷屏。"""
    try:
        with menu_interrupts():
            return execute_action(menu_arguments(base, action), interactive=True)
    except TerminalInputError:
        raise
    except OperationInterrupted:
        say("当前操作已中止，返回菜单；请按本项输出核对操作状态。")
    except KeyboardInterrupt:
        say("当前操作已中止，返回菜单。")
    except Exception as error:
        print("本项操作失败：" + str(error), file=sys.stderr, flush=True)
    return 1


def monthly_menu(base):
    """月度子菜单持续运行，0 只返回调用它的上一层。"""
    choices = {"1": "sui-monthly-setup", "2": "sui-monthly-status",
               "3": "sui-monthly-stop", "4": "sui-monthly-acknowledge"}
    while True:
        say("\nS-UI 自然月计划\n1. 配置/更新计划\n2. 查看日期、账本与 timer\n3. 停用自动任务\n4. 人工确认未决请求\n0. 返回上一层\n")
        try:
            selected = ask("请选择")
        except KeyboardInterrupt:
            say("输入 0 返回上一层。")
            continue
        if selected == "0":
            return 0
        if selected not in choices:
            say("无效选择，请输入菜单中的编号。")
            continue
        run_menu_action(base, choices[selected])


def youtube_menu(base):
    """仅 YouTube 项有应用选择；每次操作仍重新读取实际配置，0 返回主菜单。"""
    while True:
        say("\nYouTube 配置\n1. YouTube\n2. YouTube Music\n0. 返回上一层\n")
        try:
            selected = ask("请选择")
        except KeyboardInterrupt:
            say("输入 0 返回上一层。")
            continue
        if selected == "0":
            return 0
        if selected not in ("1", "2"):
            say("无效选择，请输入菜单中的编号。")
            continue
        current = copy.deepcopy(base)
        current.sui_youtube_app = "youtube" if selected == "1" else "music"
        run_menu_action(current, "sui-youtube")


def main():
    base = parser().parse_args()
    # 主菜单可以携带选项供第 15 项使用；其他直接入口（含月度子菜单）
    # 必须在请求输入或实例化业务管理器之前拒绝不属于当前动作的调优选项。
    if base.action not in ("menu", "network-tune") and tuning_arguments_supplied(base):
        raise ValueError("--tune-* 参数只用于独立 network-tune 动作。")
    if base.action not in ("menu", "ipv6-allocate") and any(
            getattr(base, key, None) is not None for key in IPV6_ADDRESS_ARGUMENTS):
        raise ValueError("--ipv6-* 参数只用于独立 ipv6-allocate 动作。")
    if base.action != "sui-socks" and any(getattr(base, key, None) is not None for key in SOCKS_ARGUMENTS):
        raise ValueError("--socks-* 参数只用于独立 sui-socks 动作。")
    require_system()
    if base.action == "sui-monthly-menu":
        return monthly_menu(base)
    if base.action != "menu":
        # 自动化调用明确动作时保持单次执行及原错误退出码，不进入交互循环。
        return execute_action(base)
    choices = {"1": "site", "2": "acme", "3": "nginx", "4": "sui-route", "5": "sui-route-remove",
               "6": "sui-youtube", "7": "sui-youtube-remove", "8": "sui-panel-off", "9": "sui-panel-on",
               "11": "dns-unlock", "12": "dns-normal", "13": "github-ipv6-enable", "14": "github-ipv6-disable",
               "15": "network-tune", "16": "kernel-check", "17": "kernel-upgrade", "18": "kernel-cleanup",
               "19": "hostname", "20": "timezone-shanghai", "21": "ipv6-allocate",
               "22": "ports", "23": "status", "24": "backup-restore"}
    while True:
        say("\nReality Site 管理\n"
            "1. 安装伪装站\n2. 申请/安装证书\n3. 配置 Nginx\n"
            "4. 屏蔽回国流量\n5. 取消回国屏蔽\n6. 配置 YouTube / Music\n7. 取消整组 YouTube / Music 配置\n"
            "8. 关闭公网面板\n9. 恢复公网面板\n10. 自然月计划\n"
            "11. 开启 DNS 解锁\n12. 关闭解锁（普通 DNS）\n"
            "13. 开启 GitHub IPv6 访问\n14. 取消 GitHub IPv6 访问\n"
            "15. 测试与调优\n16. 检查内核更新\n17. 升级内核\n18. 清理旧内核\n"
            "19. 修改主机名\n20. 设置上海时区\n"
            "21. 分配 IPv6\n22. 检查在用端口\n23. 查看状态\n24. 恢复功能备份\n0. 退出\n")
        try:
            selected = ask("请选择")
        except KeyboardInterrupt:
            say("输入 0 退出脚本。")
            continue
        if selected == "0":
            return 0
        if selected == "10":
            monthly_menu(base)
        elif selected == "6":
            youtube_menu(base)
        elif selected in choices:
            run_menu_action(base, choices[selected])
        else:
            say("无效选择，请输入菜单中的编号。")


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
