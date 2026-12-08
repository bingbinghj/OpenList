#!/usr/bin/env bash
# 精简 OpenList / acme.sh / Nginx / S-UI 中国与 YouTube 路由、自然月账单 / Debian 内核及基础设置；MIT 许可证。
# Python 引擎维护在 manager.py 中，generate.py 将其完整嵌入此启动模板。
[ -n "${BASH_VERSION:-}" ] || exec /bin/bash "$0" "$@"
set -Eeuo pipefail
if [[ "${1:-}" == --version ]]; then
    printf '%s\n' '1.8.0'
    exit 0
fi
if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
    if ! command -v python3 >/dev/null; then
        printf '%s\n' '支持 systemd Debian/Ubuntu；以 root 执行。无参数进入持续菜单，输入 0 退出。动作：site/acme/nginx/status/ports/sui-route/sui-route-remove/sui-youtube/sui-youtube-remove/sui-panel-off/sui-panel-on/sui-socks；系统设置：hostname（可用 --hostname）/timezone-shanghai；自然月：sui-monthly-menu/setup/status/stop/acknowledge（各项使用 sui-monthly- 前缀）；Debian 内核：kernel-check/kernel-upgrade/kernel-cleanup；双栈测绘与调优：network-tune（需 Win11 配套程序）。确认仅 y/n，回车 n；多选列表回车全选当前列表。'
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

VERSION = "1.8.0"
# 维护源码保持可直接解析；生成器把独立助手完整注入各自的字符串常量。
# 正式单文件 .sh 不需要从网络下载第二个 Python 文件。
MONTHLY_RESET_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""S-UI 自然月账单重置助手（仅使用 Python 标准库）。\n\n本文件独立于安装器：安装器负责交互、systemd 和用户授权，本文件负责日期、\n官方 API 和持久化账本。它不调用 resetTraffic（该接口会重置全部用户），也\n不改订阅名称、额度、UUID、密码或面板的 subShowInfo 设置。\n\n官方 API 没有幂等键或比较后写入接口。因此不能保证网络故障下的 exactly-once。\n本助手在每次清零请求前先持久化 intent；出现超时、断线或崩溃时只回读核实，\n没有足够证据时停止该用户的自动写入，避免为了重试而再次清掉新周期流量。\n\n完整读取后保存也没有服务端 CAS：请勿与本任务同时手工编辑同一用户。助手\n保留读取时的无关字段，不能保证覆盖期间另一管理员刚提交的变更不会被覆盖。\n"""\n\nfrom __future__ import annotations\n\nimport argparse\nimport base64\nimport calendar\nimport copy\nimport hashlib\nimport http.client\nimport ipaddress\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport ssl\nimport stat\nimport subprocess\nimport sys\nimport tempfile\nimport time\nfrom dataclasses import dataclass\nfrom datetime import datetime, timezone\nfrom urllib.parse import urlencode, urlsplit\nfrom zoneinfo import ZoneInfo, ZoneInfoNotFoundError\n\ntry:\n    import fcntl\nexcept ImportError:  # Windows 只用于运行纯函数单元测试；正式执行仅支持 Linux。\n    fcntl = None\n\n\nVERSION = "1.0.0"\nSCHEMA = 1\nDEFAULT_CONFIG = "/etc/reality-site/s-ui-monthly.json"\nDEFAULT_TOKEN = "/etc/reality-site/s-ui-monthly.token"\nDEFAULT_STATE = "/var/lib/reality-site/s-ui-monthly-state.json"\nDEFAULT_LOCK = "/run/lock/reality-site-s-ui-monthly.lock"\nUTC = timezone.utc\nMAX_RESPONSE = 8 * 1024 * 1024\nMAX_COUNTER = (1 << 63) - 1\n\n# 按 id 查询才包含这些完整字段；无 id 的列表虽然也可能返回同名零值，\n# 但 config/links/inbounds 会缺失，绝不能把列表回写为完整用户。\nCLIENT_FIELDS = frozenset((\n    "id", "enable", "name", "config", "inbounds", "links", "volume", "expiry",\n    "up", "down", "desc", "group", "remark", "createdAt", "onlineAt",\n    "delayStart", "autoReset", "resetDays", "nextReset", "totalUp", "totalDown",\n))\nMANAGED_FIELDS = frozenset((\n    "enable", "expiry", "up", "down", "totalUp", "totalDown", "onlineAt",\n    "autoReset", "delayStart",\n))\nJSON_FIELDS = ("config", "inbounds", "links")\nLINK_TYPES = frozenset(("socks", "http", "mixed", "shadowsocks", "naive", "hysteria",\n                        "hysteria2", "anytls", "tuic", "vless", "trojan", "vmess"))\n\n\nclass MonthlyError(RuntimeError):\n    """可安全显示的错误；不包含 API 正文、Token 或完整用户配置。"""\n\n\nclass APIError(MonthlyError):\n    pass\n\n\nclass ScheduleDrift(MonthlyError):\n    """实际用户到期时间已偏离当前账单锚点，需要菜单核对后迁移计划。"""\n\n\ndef normalize_api_rows(result, key, *, requested_id=None, single_fields=frozenset()):\n    """规范成功响应里的集合，绝不用旧缓存或虚构字段补齐用户。\n\n    原生 LoadPartialData 的 obj 是 {clients:[...]} / {inbounds:[...]}；\n    Go 查询空结果时的 nil slice 会变成 {clients:null}，它应当是空列表。\n    已知兼容外壳也可直接给 obj 数组或完整单对象，但不猜测 data/items 等\n    未知嵌套结构。尤其 success=true 却没有 obj，不能被误认成空集合。\n\n    按 ID 查询最多返回一个相同 ID 的对象；读取全部用户的摘要列表只用于\n    交互选择。完整用户校验仍由 clients() / _get_client() 执行，摘要绝不能\n    因为通过集合规范化而进入回写路径。\n    """\n    wrapped = isinstance(result, dict) and key in result\n    rows = result[key] if wrapped else result\n    if wrapped and rows is None:\n        return []\n    if isinstance(rows, dict):\n        # 只有可识别的完整单对象才转换成列表，不能把未知响应 map 当用户。\n        if not single_fields or not single_fields <= rows.keys():\n            raise APIError(f"S-UI {key} 单对象字段不完整；未使用旧缓存。")\n        rows = [rows]\n    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):\n        raise APIError(f"S-UI {key} 响应格式不兼容；需要数组或完整单对象。")\n    seen = set()\n    for row in rows:\n        identifier = row.get("id")\n        if (isinstance(identifier, bool) or not isinstance(identifier, int) or\n                not 1 <= identifier <= (1 << 32) - 1):\n            raise APIError(f"S-UI {key} 响应包含无效 ID；未使用旧缓存。")\n        if identifier in seen:\n            raise APIError(f"S-UI {key} 响应包含重复 ID；未使用旧缓存。")\n        seen.add(identifier)\n    if requested_id is not None and (len(rows) > 1 or any(row["id"] != requested_id for row in rows)):\n        raise APIError(f"S-UI {key} 按 ID 响应不唯一或 ID 不一致；未使用旧缓存。")\n    return copy.deepcopy(rows)\n\n\ndef _integer(value, name, low=0, high=MAX_COUNTER):\n    # bool 是 int 的子类，必须显式排除，防止把 true 当作用户 ID 或时间戳。\n    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:\n        raise MonthlyError(f"{name} 必须是 {low}～{high} 之间的整数。")\n    return value\n\n\ndef _clock(value):\n    if not isinstance(value, str) or not re.fullmatch(r"\\d{2}:\\d{2}(?::\\d{2})?", value):\n        raise MonthlyError("账单时刻必须填写 HH:MM 或 HH:MM:SS。")\n    try:\n        return datetime.strptime(value, "%H:%M:%S" if len(value) == 8 else "%H:%M").time()\n    except ValueError:\n        raise MonthlyError("账单时刻超出有效范围。") from None\n\n\ndef _month(year, month, offset):\n    number = year * 12 + month - 1 + offset\n    shifted_year, shifted_month = divmod(number, 12)\n    if not 1 <= shifted_year <= 9999:\n        raise MonthlyError("账单日期超出 datetime 支持的年份范围。")\n    return shifted_year, shifted_month + 1\n\n\n@dataclass(frozen=True)\nclass Schedule:\n    """保留原始日号，而不是从上次的月底日期继续加 30 天或一个月。"""\n\n    first: datetime\n    day: int\n    clock: object\n    zone: ZoneInfo\n\n    def at(self, year, month):\n        day = min(self.day, calendar.monthrange(year, month)[1])\n        wall = datetime(year, month, day, self.clock.hour, self.clock.minute, self.clock.second)\n        local = wall.replace(tzinfo=self.zone, fold=0)\n        # ZoneInfo 不会主动报错：例如夏令时跳时中的 02:30 会被直接附上旧偏移。\n        # 用 UTC 往返检查拒绝不存在的本地时刻；重复时刻固定选 fold=0（首次）。\n        returned = local.astimezone(UTC).astimezone(self.zone)\n        if returned.replace(tzinfo=None) != wall:\n            raise MonthlyError("账单时刻落在夏令时不存在的时间中，请改用其他时刻或 UTC。")\n        return local\n\n    def next_after(self, boundary):\n        return self.at(*_month(boundary.year, boundary.month, 1))\n\n    def due(self, now):\n        if not isinstance(now, datetime) or now.tzinfo is None:\n            raise MonthlyError("now 必须是带时区的 datetime。")\n        instant = now.astimezone(UTC)\n        if instant < self.first.astimezone(UTC):\n            return None\n        local = instant.astimezone(self.zone)\n        candidate = self.at(local.year, local.month)\n        if candidate.astimezone(UTC) > instant:\n            candidate = self.at(*_month(local.year, local.month, -1))\n        # 停机跨过数个月时只处理最近边界一次，不连续清零每个错过的月份。\n        return candidate if candidate.astimezone(UTC) >= self.first.astimezone(UTC) else None\n\n\ndef schedule_from_config(config):\n    try:\n        zone = ZoneInfo(config["timezone"])\n    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError):\n        raise MonthlyError("请填写有效的 IANA 时区，例如 Asia/Shanghai；系统需安装 tzdata。") from None\n    day = _integer(config.get("anchor_day"), "anchor_day", 1, 31)\n    clock = _clock(config.get("anchor_time"))\n    text = config.get("first_reset")\n    if not isinstance(text, str) or not re.fullmatch(\n            r"\\d{4}-\\d{2}-\\d{2}[T ]\\d{2}:\\d{2}(?::\\d{2})?(?:Z|[+-]\\d{2}:\\d{2})?", text):\n        raise MonthlyError("首次重置日期必须填写 YYYY-MM-DDTHH:MM:SS（可带时区偏移）。")\n    try:\n        entered = datetime.fromisoformat(text)\n    except ValueError:\n        raise MonthlyError("首次重置日期无效。") from None\n    local = entered.replace(tzinfo=zone) if entered.tzinfo is None else entered.astimezone(zone)\n    schedule = Schedule(local, day, clock, zone)\n    expected = schedule.at(local.year, local.month)\n    if (local.replace(tzinfo=None) != expected.replace(tzinfo=None) or\n            local.astimezone(UTC) != expected.astimezone(UTC)):\n        raise MonthlyError("首次重置日期必须与原始账单日号、时刻和时区一致；短月采用月底。")\n    schedule = Schedule(expected, day, clock, zone)\n    # 在交互阶段就发现近期夏令时缺口，不等定时器到期后才报错。\n    for offset in range(1, 25):\n        schedule.at(*_month(local.year, local.month, offset))\n    return schedule\n\n\ndef _absolute(value, name):\n    if (not isinstance(value, str) or not value.startswith("/") or "\\x00" in value or\n            any(piece in (".", "..") for piece in value.split("/"))):\n        raise MonthlyError(f"{name} 必须是没有 . 或 .. 的 Linux 绝对路径。")\n    return value\n\n\ndef validate_endpoint(endpoint):\n    if not isinstance(endpoint, dict) or not {"scheme", "host", "port", "path", "connect"} <= endpoint.keys():\n        raise MonthlyError("endpoint 需要 scheme、host、port、path、connect 五个字段。")\n    result = copy.deepcopy(endpoint)\n    if result["scheme"] not in ("http", "https"):\n        raise MonthlyError("API 地址只支持 http 和 https。")\n    host = result["host"]\n    if (not isinstance(host, str) or not host or len(host) > 253 or\n            any(ord(c) < 33 or ord(c) > 126 for c in host) or any(c in host for c in "/\\\\?#@")):\n        raise MonthlyError("API Host 必须是有效域名或没有方括号的 IP。")\n    try:\n        result["host"] = str(ipaddress.ip_address(host))\n    except ValueError:\n        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", host):\n            raise MonthlyError("API Host 格式无效。") from None\n        if any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-")\n               for label in host.split(".")):\n            raise MonthlyError("API Host 的域名标签无效。")\n        result["host"] = host.lower()\n    result["port"] = _integer(result["port"], "API 端口", 1, 65535)\n    path = result["path"]\n    if (not isinstance(path, str) or not path.startswith("/") or not path.endswith("/") or\n            any(ord(c) < 33 or ord(c) > 126 for c in path) or any(c in path for c in "\\\\?#")):\n        raise MonthlyError("API 面板路径需要保留两端斜杠，且不能包含空格、查询或片段。")\n    try:\n        connect = ipaddress.ip_address(result["connect"])\n    except (ValueError, TypeError):\n        raise MonthlyError("API 实际连接地址必须是本机 IP，不能用 DNS 主机名。") from None\n    if connect.is_unspecified or connect.is_multicast or "%" in str(connect):\n        raise MonthlyError("API 实际连接地址不能是通配、组播或带 scope 的地址。")\n    result["connect"] = str(connect)\n    if result.get("ca_file"):\n        result["ca_file"] = _absolute(result["ca_file"], "CA 文件")\n    if result.get("insecure"):\n        raise MonthlyError("无人值守月度任务不支持关闭 HTTPS 证书验证。")\n    return result\n\n\ndef validate_config(config):\n    """返回新字典，不修改调用者的输入；配置只记录令牌文件路径。"""\n    if not isinstance(config, dict):\n        raise MonthlyError("月度配置必须是 JSON 对象。")\n    result = copy.deepcopy(config)\n    if any(key in result for key in ("token", "api_token", "password")):\n        raise MonthlyError("不要把 API 令牌写入 JSON；请使用独立的 root 0600 令牌文件。")\n    if result.get("schema", SCHEMA) != SCHEMA:\n        raise MonthlyError("月度配置版本不兼容。")\n    result["schema"] = SCHEMA\n    result["endpoint"] = validate_endpoint(result.get("endpoint"))\n    service = result.get("service", "s-ui.service")\n    if not isinstance(service, str) or not re.fullmatch(r"[A-Za-z0-9_@][A-Za-z0-9_.:@-]*\\.service", service):\n        raise MonthlyError("service 需要填写单个完整 systemd 服务名。")\n    result["service"] = service\n    ids = result.get("client_ids")\n    if not isinstance(ids, list) or not ids or len(ids) > 1000:\n        raise MonthlyError("client_ids 需要包含 1～1000 个明确选中的用户 ID。")\n    checked = [_integer(value, "用户 ID", 1, (1 << 32) - 1) for value in ids]\n    if len(set(checked)) != len(checked):\n        raise MonthlyError("client_ids 不能重复。")\n    result["client_ids"] = sorted(checked)\n    if not isinstance(result.get("reenable_disabled", False), bool):\n        raise MonthlyError("reenable_disabled 必须是 true 或 false。")\n    result["reenable_disabled"] = result.get("reenable_disabled", False)\n    for name, fallback in (("token_file", DEFAULT_TOKEN), ("state_file", DEFAULT_STATE),\n                           ("lock_file", DEFAULT_LOCK)):\n        result[name] = _absolute(result.get(name, fallback), name)\n    if len({result[name] for name in ("token_file", "state_file", "lock_file")}) != 3:\n        raise MonthlyError("令牌、状态和锁文件必须分别使用不同路径。")\n    schedule = schedule_from_config(result)\n    result["anchor_time"] = schedule.clock.strftime("%H:%M:%S")\n    result["first_reset"] = schedule.first.replace(tzinfo=None).isoformat(timespec="seconds")\n    return result\n\n\ndef _canonical(value):\n    # RawMessage 在不同版本可能是 JSON 值或 JSON 字符串；比较语义，忽略排版。\n    if isinstance(value, str):\n        try:\n            return json.loads(value)\n        except ValueError:\n            return value\n    return value\n\n\ndef _fingerprint(value):\n    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)\n    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()\n\n\ndef _plan_hash(config):\n    # 状态不能无提示地移交给另一个服务/面板，或沿用在不同账单周期上。\n    keys = ("service", "endpoint", "first_reset", "anchor_day", "anchor_time", "timezone",\n            "client_ids", "reenable_disabled")\n    return _fingerprint({key: config[key] for key in keys})\n\n\ndef validate_client(client, expected_id):\n    if not isinstance(client, dict) or not CLIENT_FIELDS <= client.keys():\n        raise MonthlyError("按 ID 读取的完整用户字段不齐全；已停止回写。")\n    if _integer(client["id"], "响应用户 ID", 1, (1 << 32) - 1) != expected_id:\n        raise MonthlyError("API 返回的用户 ID 与请求不一致。")\n    for key in ("enable", "autoReset", "delayStart"):\n        if not isinstance(client[key], bool):\n            raise MonthlyError(f"用户 {expected_id} 的 {key} 字段类型不兼容。")\n    for key in ("up", "down", "totalUp", "totalDown", "volume", "expiry", "createdAt",\n                "onlineAt", "resetDays", "nextReset"):\n        _integer(client[key], f"用户 {expected_id} 的 {key}")\n    for key in ("name", "desc", "group", "remark"):\n        if not isinstance(client[key], str) or (key == "name" and not client[key].strip()):\n            raise MonthlyError(f"用户 {expected_id} 的 {key} 字段类型不兼容。")\n    if not isinstance(_canonical(client["config"]), dict):\n        raise MonthlyError("完整用户缺少协议 config；禁止用精简列表回写。")\n    if not all(isinstance(_canonical(client[key]), list) for key in ("inbounds", "links")):\n        raise MonthlyError("完整用户缺少 inbounds/links；已停止回写。")\n    if any(client["total" + key.capitalize()] + client[key] > MAX_COUNTER for key in ("up", "down")):\n        raise MonthlyError("用户累计计数即将超出服务端整数范围，请先人工核查。")\n    return copy.deepcopy(client)\n\n\ndef _get_client(api, client_id):\n    clients = api.clients(client_id)\n    if not isinstance(clients, list) or len(clients) != 1:\n        raise MonthlyError(f"无法唯一读取用户 {client_id}；用户可能已删除。")\n    return validate_client(clients[0], client_id)\n\n\ndef _static_hash(client):\n    kept = {key: (_canonical(value) if key in JSON_FIELDS else value)\n            for key, value in client.items() if key not in MANAGED_FIELDS}\n    return _fingerprint(kept)\n\n\ndef _check_global(api):\n    settings = api.settings()\n    if not isinstance(settings, dict) or not isinstance(settings.get("globalReset"), str):\n        raise MonthlyError("settings 未提供可核实的 globalReset 字段，当前版本不兼容。")\n    value = settings["globalReset"].strip()\n    if value not in ("", "off"):\n        # 不在此处关闭全局任务：那会影响未选中的用户，须交由交互安装器确认。\n        raise MonthlyError("S-UI 已配置重置全部流量的 globalReset；请先明确处理全局任务与本计划的冲突。")\n\n\ndef _host_key(value):\n    if not isinstance(value, str) or not value:\n        raise MonthlyError("节点链接缺少可核实的服务器 Host。")\n    value = value.strip().strip("[]")\n    try:\n        return str(ipaddress.ip_address(value))\n    except ValueError:\n        return value.lower().rstrip(".")\n\n\ndef _link_host(uri):\n    """只解析现有 URI 的服务器，不输出 UUID/密码；不自行重新生成节点。"""\n    if not isinstance(uri, str):\n        raise MonthlyError("现有 local 链接的 URI 字段不兼容。")\n    try:\n        parsed = urlsplit(uri)\n        if parsed.scheme == "vmess":\n            encoded = uri.split("://", 1)[1].split("#", 1)[0].split("?", 1)[0]\n            decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_").decode("utf-8")\n            return _host_key(json.loads(decoded)["add"])\n        if parsed.scheme == "ss" and "@" not in parsed.netloc:\n            # SIP002 通常将 userinfo 编码；旧格式可能把 userinfo@host:port 全部编码。\n            encoded = uri.split("://", 1)[1].split("#", 1)[0].split("?", 1)[0].rstrip("/")\n            decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_").decode("utf-8")\n            parsed = urlsplit("ss://" + decoded)\n        return _host_key(parsed.hostname)\n    except (ValueError, KeyError, TypeError, UnicodeError):\n        raise MonthlyError("不能解析现有 local 链接的服务器；为避免重建错误，已停止月度写入。") from None\n\n\ndef _check_link_rebuild(config, api, before):\n    """任何写入都可能让官方 editbulk 重建 local links，必须在 POST 前核实 Host。\n\n    空 Addrs 时官方 LinkGenerator 使用 HTTP 请求 Host。API 可以连接 loopback，\n    但 Host 必须与该入站现有 local URI 的服务器一致；有显式 Addrs 时使用\n    入站自己的 server，不依赖面板 Host。无法核实的情形直接停止，不在写后\n    才发现节点已变成 127.0.0.1。即使不选择重新启用，原生到期/流量 Job 也\n    可能在 GET→POST 间修改 DB.enable，因此所有提交都执行这个保守前检。\n    """\n    ids = _canonical(before["inbounds"])\n    ids = [_integer(value, "入站 ID", 1, (1 << 32) - 1) for value in ids]\n    if not ids:\n        return  # 没有入站并集时，官方 editbulk 不调用链接重建函数。\n    if not callable(getattr(api, "inbounds", None)):\n        raise MonthlyError("月度写入需要按 ID 核实完整入站 Addrs；API 适配器缺少 inbounds(id)。")\n    links = _canonical(before["links"])\n    for inbound_id in ids:\n        found = api.inbounds(inbound_id)\n        if (not isinstance(found, list) or len(found) != 1 or not isinstance(found[0], dict) or\n                found[0].get("id") != inbound_id or "addrs" not in found[0]):\n            raise MonthlyError("无法唯一读取完整入站及 Addrs，已停止月度写入。")\n        inbound = found[0]\n        if inbound.get("type") not in LINK_TYPES:\n            continue\n        addrs = _canonical(inbound["addrs"])\n        if addrs is None:\n            addrs = []  # 官方 json.Unmarshal(null) 得到空切片，随后回退到请求 Host。\n        if not isinstance(addrs, list):\n            raise MonthlyError("入站 Addrs 格式不兼容，已停止月度写入。")\n        tagged = [item for item in links if isinstance(item, dict) and item.get("type") == "local" and\n                  item.get("remark") == inbound.get("tag")]\n        if not tagged:\n            raise MonthlyError("入站没有可核实的现有 local 链接，已停止月度写入。")\n        current_hosts = {_link_host(item.get("uri")) for item in tagged}\n        if addrs:\n            if any(not isinstance(item, dict) or not isinstance(item.get("server"), str) or not item["server"]\n                   for item in addrs):\n                raise MonthlyError("入站显式 Addrs 缺少服务器，已停止月度写入。")\n            if current_hosts != {_host_key(item["server"]) for item in addrs}:\n                raise MonthlyError("入站显式 Addrs 与现有 local 节点服务器不同；已在清零前停止，请先核实入站与订阅。")\n            continue\n        if current_hosts != {_host_key(config["endpoint"]["host"])}:\n            raise MonthlyError("空 Addrs 入站的现有节点服务器与 API Host 不同；请保留原公网 Host 或设置显式 Addrs，再启用月度恢复。")\n\n\ndef preflight_selected(config, api):\n    """只读核实所选用户、全局冲突及任何提交所需的 Host/Addrs。\n\n    不要求首次边界仍在未来，适用于重复配置和已核实的同服务 endpoint 重绑定。\n    返回完整对象仅供安装器内存使用，不能把这些含 UUID/密码的对象写入日志。\n    """\n    checked = validate_config(config)\n    _check_global(api)\n    selected = [_get_client(api, client_id) for client_id in checked["client_ids"]]\n    for before in selected:\n        _check_link_rebuild(checked, api, before)\n    return selected\n\n\ndef prepare_selected(config, api, now=None, *, allow_elapsed=False):\n    """只关闭所选用户的原生开关；不提前清零、延期或修改额度。\n\n    官方 v1.6.10 的保存逻辑：up/down 同时为零表示清零，任一个非零则从\n    数据库保留当前计数。使用 up=1/down=0 哨兵，避免“读取时为零、提交前\n    已产生新流量”的竞争条件。此约定只在已核对的完整 API 模型上使用。\n\n    初次安装仍要求首次边界在未来。只有安装器已持锁、核实本实例原计划及\n    完成/未决账本，并完成用户审核后，才可显式传入 allow_elapsed=True，\n    保留既有计划的历史首次边界。本函数即使允许历史边界也只关闭原生开关；\n    它不运行月度重置、不追溯清零、不推进到期时间，也不初始化或更改账本。\n    """\n    config = validate_config(config)\n    schedule = schedule_from_config(config)\n    current = now or datetime.now(UTC)\n    if not isinstance(current, datetime) or current.tzinfo is None:\n        raise MonthlyError("now 必须带时区。")\n    if not isinstance(allow_elapsed, bool):\n        raise MonthlyError("allow_elapsed 必须是显式布尔值。")\n    if not allow_elapsed and schedule.first.astimezone(UTC) <= current.astimezone(UTC):\n        raise MonthlyError("交互配置的首次重置时间需要晚于当前时间；不能在安装时追溯清零。")\n    # 先核实全部所选 ID，避免后面的用户不存在时已经改变前面的开关。\n    selected = preflight_selected(config, api)\n    result = {"selected": [], "changed": [], "first_reset": schedule.first.isoformat(),\n              "next_expiry": schedule.next_after(schedule.first).isoformat()}\n    for before in selected:\n        client_id = before["id"]\n        if before["autoReset"] or before["delayStart"]:\n            desired = copy.deepcopy(before)\n            desired.update(autoReset=False, delayStart=False, up=1, down=0)\n            api.save_client(desired)\n            after = _get_client(api, client_id)\n            if (after["autoReset"] or after["delayStart"] or after["expiry"] != before["expiry"] or\n                    after["enable"] != before["enable"] or _static_hash(after) != _static_hash(before) or\n                    after["totalUp"] != before["totalUp"] or after["totalDown"] != before["totalDown"] or\n                    after["up"] < before["up"] or after["down"] < before["down"]):\n                raise MonthlyError(f"用户 {client_id} 的原生开关修改未通过完整复核；请人工核查。")\n            result["changed"].append(client_id)\n        else:\n            after = before\n        result["selected"].append({"id": client_id, "name": after["name"],\n                                   "current_expiry": after["expiry"], "volume": after["volume"],\n                                   "enable": after["enable"], "autoReset": after["autoReset"],\n                                   "delayStart": after["delayStart"]})\n    return result\n\n\ndef initial_state(config):\n    config = validate_config(config)\n    return {"schema": SCHEMA, "owner": "reality-site-monthly", "plan_hash": _plan_hash(config),\n            "clients": {}}\n\n\ndef rebind_endpoint(config, state, new_endpoint):\n    """传输变化时保留完成/未决账本，仅重绑定 endpoint 与计划指纹。\n\n    安装器必须先核实新旧地址属于同一个已运行的 systemd 服务及数据库，并持有\n    与 helper 相同的月度锁，再同步原子保存配置和状态。本函数不联网、不改\n    用户、不清空账本；若两文件之间断电，指纹不匹配会阻止任务写 API。\n    """\n    checked = validate_config(config)\n    _state_check(checked, state)\n    updated = copy.deepcopy(checked)\n    updated["endpoint"] = validate_endpoint(new_endpoint)\n    updated = validate_config(updated)\n    state["plan_hash"] = _plan_hash(updated)\n    return updated\n\n\ndef _journal_entry_check(entry, *, retired=False):\n    """逐字段核验现有 intent，允许保留旧完成记录与附加审计字段。\n\n    日历迁移后不能用新锚点改写旧 period/due_epoch/target_expiry：它们是\n    真实原请求的证据，必须保留；这里仅核实它们自身的格式与时间一致性。\n    归档用户只允许已经完成的请求，未决请求绝不以“移除用户”方式掩盖。\n    """\n    allowed = ("complete",) if retired else ("complete", "pending", "uncertain", "committed_unconfirmed")\n    if (not isinstance(entry, dict) or entry.get("status") not in allowed or\n            not isinstance(entry.get("before"), dict) or\n            not isinstance(entry.get("static_hash"), str) or\n            not re.fullmatch(r"[a-f0-9]{64}", entry["static_hash"])):\n        raise MonthlyError("月度账本格式损坏；禁止清空账本后自动重试清零。")\n    due_epoch = _integer(entry.get("due_epoch"), "账本 due_epoch")\n    target_expiry = _integer(entry.get("target_expiry"), "账本 target_expiry")\n    if not isinstance(entry.get("period"), str) or not isinstance(entry.get("expected_enable"), bool):\n        raise MonthlyError("月度账本字段不兼容。")\n    try:\n        period = datetime.fromisoformat(entry["period"])\n        if period.tzinfo is None or int(period.timestamp()) != due_epoch or target_expiry <= due_epoch:\n            raise ValueError("inconsistent journal time")\n    except (ValueError, TypeError, OSError, OverflowError):\n        raise MonthlyError("月度账本时间字段不一致；不能改写旧请求或重新清零。") from None\n    for field in ("expiry", "up", "down", "totalUp", "totalDown"):\n        _integer(entry["before"].get(field), "账本 " + field)\n    if not isinstance(entry["before"].get("enable"), bool):\n        raise MonthlyError("月度账本 enable 字段不兼容。")\n    for field in ("acknowledged", "observed", "manually_confirmed"):\n        if field in entry and not isinstance(entry[field], bool):\n            raise MonthlyError("月度账本确认字段不兼容。")\n\n\ndef _state_id_key(key):\n    if (not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]*", key) or\n            int(key) > (1 << 32) - 1):\n        raise MonthlyError("月度归档或水位的用户 ID 不兼容。")\n\n\ndef _state_check(config, state):\n    if not isinstance(state, dict):\n        raise MonthlyError("月度状态必须是 JSON 对象。")\n    if not state:\n        state.update(initial_state(config))\n    if (state.get("schema") != SCHEMA or state.get("owner") != "reality-site-monthly" or\n            state.get("plan_hash") != _plan_hash(config) or not isinstance(state.get("clients"), dict)):\n        raise MonthlyError("状态属于其他服务或账单计划；请在交互安装器中核实后重新建立计划。")\n    active_ids = {str(value) for value in config["client_ids"]}\n    for key, entry in state["clients"].items():\n        if key not in active_ids:\n            raise MonthlyError("月度账本格式损坏；禁止清空账本后自动重试清零。")\n        _journal_entry_check(entry)\n    # 新字段均为 schema=1 的可选扩展：旧账本缺少它们仍正常读取，不能为了\n    # 升级助手而清空已有完成记录。未知的其他顶层字段也保留给审计使用。\n    retired = state.get("retired_clients", {})\n    floors = state.get("completion_floor", {})\n    if not isinstance(retired, dict) or not isinstance(floors, dict):\n        raise MonthlyError("月度归档或完成水位格式损坏；禁止重新初始化账本。")\n    for key, entry in retired.items():\n        _state_id_key(key)\n        if key in active_ids:\n            raise MonthlyError("同一用户同时在活动计划和归档中；不能自动选择旧记录。")\n        _journal_entry_check(entry, retired=True)\n    known_entries = set(state["clients"]) | set(retired)\n    for key, month in floors.items():\n        _state_id_key(key)\n        if (key not in known_entries or not isinstance(month, str) or\n                not re.fullmatch(r"\\d{4}-(?:0[1-9]|1[0-2])", month) or month[:4] == "0000"):\n            raise MonthlyError("月度完成水位不兼容；不能丢弃水位后重复清零。")\n\n\ndef _month_watermark(moment):\n    return f"{moment.year:04d}-{moment.month:02d}"\n\n\ndef reconcile_plan(old_config, state, candidate):\n    """同实例的显式计划迁移：保留原请求，更新绑定，不重置账本。\n\n    调用者必须持有共享锁，并已从运行实例核实 service、数据库、endpoint。\n    本函数只操作内存；安装器再原子保存候选配置与这个完整 state。保存中\n    断电造成两文件指纹不一致时，运行助手会拒绝 API 写入而不是丢弃账本。\n\n    已完成用户离开选择范围时归档；重新加入相同 ID 时恢复原记录。同一\n    自然月换成更晚日号也不能再清零，故另外保留 YYYY-MM 完成水位。原\n    complete intent 的 period、due_epoch、target_expiry 和 before 均不改写。\n    """\n    checked_old = validate_config(old_config)\n    checked_new = validate_config(candidate)\n    if not isinstance(state, dict) or not state:\n        raise MonthlyError("计划迁移缺少已绑定的完整账本；不能以空账本代替原历史。")\n    _state_check(checked_old, state)\n    if checked_old["service"] != checked_new["service"]:\n        raise MonthlyError("新计划不是同一 S-UI 服务；不能迁移原用户账本。")\n    protected = ("first_reset", "anchor_day", "anchor_time", "timezone", "client_ids", "reenable_disabled")\n    plan_changed = any(checked_old[key] != checked_new[key] for key in protected)\n    if not plan_changed:\n        # 连接/令牌更新不改变原请求语义，继续使用原重绑定路径；包括未决\n        # 请求的 acknowledged/observed 等所有字段都保持原样。\n        rebind_endpoint(checked_old, state, checked_new["endpoint"])\n        return checked_new\n    if any(entry["status"] != "complete" for entry in state["clients"].values()):\n        raise MonthlyError("存在未决月度请求；只能更新同实例连接，确认原请求后才能迁移日历或用户。")\n    updated = copy.deepcopy(state)\n    entries = updated["clients"]\n    retired = updated.setdefault("retired_clients", {})\n    floors = updated.setdefault("completion_floor", {})\n    old_ids = {str(value) for value in checked_old["client_ids"]}\n    new_ids = {str(value) for value in checked_new["client_ids"]}\n    for key in old_ids - new_ids:\n        if key in entries:\n            retired[key] = entries.pop(key)\n    for key in new_ids - old_ids:\n        if key in retired:\n            entries[key] = retired.pop(key)\n    schedule = schedule_from_config(checked_new)\n    for key, entry in {**retired, **entries}.items():\n        # 原完成月与新时区换算出的完成月取更晚值：跨时区迁移也不能因\n        # 时间落到前月而降低已处理水位。这个保守水位不改原完成记录。\n        try:\n            original = datetime.fromisoformat(entry["period"])\n            current_zone = datetime.fromtimestamp(entry["due_epoch"], schedule.zone)\n        except (ValueError, TypeError, OSError, OverflowError):\n            raise MonthlyError("完成记录不能换算成新日历；尚未迁移账本。") from None\n        floors[key] = max(floors.get(key, ""), _month_watermark(original), _month_watermark(current_zone))\n    updated["plan_hash"] = _plan_hash(checked_new)\n    _state_check(checked_new, updated)\n    state.update(updated)  # 全部验证后才原地提交，保留未识别的审计/扩展字段。\n    return checked_new\n\n\ndef _check_expiry_schedule(client, schedule):\n    """以当前 API 到期值核对原始自然月锚点；不据此自动改 VPS 账单日。"""\n    expiry = client["expiry"]\n    if expiry == 0:\n        raise ScheduleDrift("用户实际到期时间为不限期；请在月度菜单核对并同步计划，旧定时任务未写入。")\n    try:\n        local = datetime.fromtimestamp(expiry, schedule.zone)\n        expected = schedule.at(local.year, local.month)\n    except (ValueError, TypeError, OSError, OverflowError):\n        raise ScheduleDrift("用户实际到期时间不能匹配当前日历；旧定时任务未写入。") from None\n    if int(expected.timestamp()) != expiry:\n        raise ScheduleDrift("用户实际到期日号、时刻或时区已偏离原月度计划；请在菜单同步，旧定时任务未写入。")\n\n\ndef _persist(state, callback):\n    if callback is not None:\n        # 回调必须同步原子写入并 fsync。失败直接上抛，禁止继续发送写 API。\n        callback(copy.deepcopy(state))\n\n\ndef _intent(before, due, target, config):\n    return {"status": "pending", "period": due.isoformat(), "due_epoch": int(due.timestamp()),\n            "target_expiry": int(target.timestamp()), "expected_enable":\n                True if config["reenable_disabled"] else before["enable"],\n            "static_hash": _static_hash(before),\n            "before": {key: before[key] for key in\n                       ("expiry", "up", "down", "totalUp", "totalDown", "enable")}}\n\n\ndef _observed_commit(client, intent, acknowledged=False):\n    before = intent["before"]\n    if (client["expiry"] != intent["target_expiry"] or client["autoReset"] or client["delayStart"] or\n            client["enable"] != intent["expected_enable"] or _static_hash(client) != intent["static_hash"]):\n        return False\n    # 实时统计会在重置后很快再产生非零 up/down，不能要求回读永远等于 0。\n    # 累计计数至少包含重置前已观测的流量，才有清零曾执行的证据。\n    if any(client["total" + key.capitalize()] < before["total" + key.capitalize()] + before[key]\n           for key in ("up", "down")):\n        return False\n    observable = (before["expiry"] != intent["target_expiry"] or\n                  before["enable"] != intent["expected_enable"] or before["up"] > 0 or before["down"] > 0)\n    # 请求已获确认且原本没有流量、回读也没有流量：期望结果已满足。\n    # 无响应且所有字段原本就匹配时无法判定，必须保守停下，不能盲目重发。\n    return observable or (acknowledged and client["up"] == 0 and client["down"] == 0)\n\n\ndef run_due(config, api, state, now=None, persist=None):\n    """执行最近到期的月度边界，只操作指定用户。\n\n    state 原地更新；返回值包括同一 state。纯函数测试可不提供 persist；\n    正式调用必须提供持久化回调，或直接使用本文件的 CLI（已带锁和 fsync）。\n    API 应实现 settings()、clients(id)、save_client(完整对象) 三个方法。\n    """\n    config = validate_config(config)\n    _state_check(config, state)\n    schedule = schedule_from_config(config)\n    due = schedule.due(now or datetime.now(UTC))\n    result = {"due": due.isoformat() if due else None, "changed": [], "verified": [],\n              "skipped": [], "errors": [], "state": state}\n    if due is None:\n        return result\n    _check_global(api)\n    target = schedule.next_after(due)\n    entries = state["clients"]\n    for client_id in config["client_ids"]:\n        key = str(client_id)\n        previous = entries.get(key)\n        if previous and previous.get("status") in ("pending", "uncertain", "committed_unconfirmed"):\n            try:\n                current = _get_client(api, client_id)\n                observed = _observed_commit(current, previous, previous.get("acknowledged", False))\n            except (MonthlyError, OSError, ValueError, TypeError, KeyError):\n                observed = False\n            if observed and previous.get("acknowledged") is True:\n                # 已持久化 API 成功确认，先前只是回读失败；现在复核通过即可完成。\n                previous.update(status="complete", observed=True)\n                result["verified"].append(client_id)\n                _persist(state, persist)\n                if previous["due_epoch"] >= int(due.timestamp()):\n                    result["skipped"].append(client_id)\n                    continue\n                # 上次已确认的请求属于更早月份；继续处理当前最近周期一次。\n            elif observed:\n                # 崩溃可能发生在收到成功响应、尚未记账时。只能证明数据库已写入，\n                # 无法证明核心已应用，因此仍留待管理员核查，不自动再清零。\n                previous.update(status="committed_unconfirmed", observed=True)\n                result["verified"].append(client_id)\n                _persist(state, persist)\n                result["errors"].append({"id": client_id, "code": "manual_review",\n                                         "message": "先前清零请求仅确认数据库提交；已阻止重复清零，请核查核心。"})\n                continue\n            else:\n                previous.update(status="uncertain", observed=False)\n                _persist(state, persist)\n                result["errors"].append({"id": client_id, "code": "manual_review",\n                                         "message": "先前清零请求结果未完全确认；仅回读，已阻止重复清零，请核查数据库与核心。"})\n                continue\n        if previous and previous.get("status") == "complete":\n            if previous.get("due_epoch", -1) >= int(due.timestamp()):\n                result["skipped"].append(client_id)\n                continue\n        elif previous:\n            result["errors"].append({"id": client_id, "code": "invalid_journal",\n                                     "message": "用户账本状态无效；已停止自动写入。"})\n            continue\n        floor = state.get("completion_floor", {}).get(key)\n        if floor and _month_watermark(due) <= floor:\n            # 旧账单日20已完成，迁移到同月25后due_epoch会变大；不能因此\n            # 重复清掉同一自然月的新流量。水位独立保存，原complete证据不改。\n            result["skipped"].append(client_id)\n            continue\n        try:\n            before = _get_client(api, client_id)\n            _check_expiry_schedule(before, schedule)\n            if before["autoReset"] or before["delayStart"]:\n                raise MonthlyError("原生 autoReset/delayStart 已重新开启，请先处理冲突。")\n            if before["expiry"] > int(target.timestamp()):\n                raise MonthlyError("已有到期时间晚于目标下月边界；已阻止缩短到期时间及清零，请核实计划。")\n            _check_link_rebuild(config, api, before)\n            # 入站/链接核查需要额外请求，管理员可能在此期间刚改到期、额度、\n            # 凭据或原生开关。写意图前再读完整最新对象，并重新检查；实际\n            # 新字段作为本次before保留，不从此前读取或旧账本补回旧值。\n            before = _get_client(api, client_id)\n            _check_expiry_schedule(before, schedule)\n            if before["autoReset"] or before["delayStart"]:\n                raise MonthlyError("原生 autoReset/delayStart 已重新开启，请先处理冲突。")\n            if before["expiry"] > int(target.timestamp()):\n                raise MonthlyError("已有到期时间晚于目标下月边界；已阻止缩短到期时间及清零，请核实计划。")\n            _check_link_rebuild(config, api, before)\n        except (MonthlyError, OSError, ValueError, TypeError) as error:\n            result["errors"].append({"id": client_id, "code": "schedule_drift" if isinstance(error, ScheduleDrift) else "preflight",\n                                     "message": str(error) if isinstance(error, MonthlyError) else "读取完整用户失败；尚未发送清零请求。"})\n            continue\n        intent = _intent(before, due, target, config)\n        entries[key] = intent\n        _persist(state, persist)  # 必须位于 POST 前；崩溃恢复才知道有一个未决请求。\n        desired = copy.deepcopy(before)\n        desired.update(up=0, down=0, expiry=int(target.timestamp()), autoReset=False,\n                       delayStart=False, enable=intent["expected_enable"])\n        acknowledged = False\n        try:\n            api.save_client(desired)\n            acknowledged = True\n        except Exception:\n            # 失败响应也可能发生在数据库提交之后。不要把它当作可安全重试的证据。\n            pass\n        intent["acknowledged"] = acknowledged\n        try:\n            after = _get_client(api, client_id)\n            observed = _observed_commit(after, intent, acknowledged)\n        except (MonthlyError, OSError, ValueError, TypeError):\n            observed = False\n        if observed and acknowledged:\n            intent.update(status="complete", observed=True)\n            result["changed"].append(client_id)\n            result["verified"].append(client_id)\n        else:\n            intent.update(status="committed_unconfirmed" if observed else "uncertain", observed=observed)\n            result["errors"].append({"id": client_id, "code": "manual_review",\n                                     "message": "清零请求结果未完全确认；已记账并停止该用户的重复写入，请核查数据库与核心。"})\n            if observed:\n                result["verified"].append(client_id)\n        _persist(state, persist)\n    return result\n\n\ndef acknowledge_client(config, state, api, client_id):\n    """管理员已核查核心后，解除一个已观察到提交的未决账本；本函数不清零。"""\n    config = validate_config(config)\n    _state_check(config, state)\n    if client_id not in config["client_ids"]:\n        raise MonthlyError("该用户未在当前月度计划中。")\n    entry = state["clients"].get(str(client_id))\n    if not entry or entry.get("status") not in ("pending", "uncertain", "committed_unconfirmed"):\n        raise MonthlyError("该用户没有待确认的请求。")\n    if not _observed_commit(_get_client(api, client_id), entry, acknowledged=True):\n        raise MonthlyError("未观察到原请求完整提交；不能把它标记为完成。请先人工处理，不要直接再次清零。")\n    entry.update(status="complete", observed=True, acknowledged=True, manually_confirmed=True)\n    return state\n\n\ndef _local_connect(address):\n    ip = ipaddress.ip_address(address)\n    if ip.is_loopback:\n        return\n    try:\n        command = subprocess.run(["ip", "-j", "address", "show"], check=True, capture_output=True,\n                                 text=True, timeout=5)\n        local = {str(ipaddress.ip_address(item["local"])) for link in json.loads(command.stdout)\n                 for item in link.get("addr_info", []) if "local" in item}\n    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):\n        raise MonthlyError("无法核实 API 实际连接 IP 是否属于本机；需要 iproute2。") from None\n    if str(ip) not in local:\n        raise MonthlyError("月度 API 只能连接 loopback 或已核实属于本机的地址，不能发送令牌到远端。")\n\n\nclass API:\n    """连接本机 IP，同时保留原 Host、TLS SNI 和完整面板路径。"""\n\n    def __init__(self, endpoint, token, *, ca_file=None):\n        self.endpoint = validate_endpoint(endpoint)\n        _local_connect(self.endpoint["connect"])\n        if not isinstance(token, str) or not token or len(token) > 4096 or any(not 33 <= ord(c) <= 126 for c in token):\n            raise MonthlyError("API 令牌为空或包含不允许的字符。")\n        self._token = token\n        self._ca_file = ca_file or endpoint.get("ca_file")\n\n    def request(self, name, form=None):\n        endpoint = self.endpoint\n        host = "[" + endpoint["host"] + "]" if ":" in endpoint["host"] else endpoint["host"]\n        connection = http.client.HTTPConnection(endpoint["connect"], endpoint["port"], timeout=15)\n        try:\n            connection.connect()\n            if endpoint["scheme"] == "https":\n                context = ssl.create_default_context(cafile=self._ca_file)\n                connection.sock = context.wrap_socket(connection.sock, server_hostname=endpoint["host"])\n            headers = {"Host": host + ":" + str(endpoint["port"]), "Token": self._token}\n            body = None\n            if form is not None:\n                body = urlencode(form).encode("utf-8")\n                headers["Content-Type"] = "application/x-www-form-urlencoded"\n            connection.request("POST" if form is not None else "GET",\n                               endpoint["path"] + "apiv2/" + name, body, headers)\n            response = connection.getresponse()\n            raw = response.read(MAX_RESPONSE + 1)\n            if response.status != 200 or len(raw) > MAX_RESPONSE:\n                raise APIError("S-UI API 状态码或响应长度异常；请核实地址、路径与令牌。")\n            payload = json.loads(raw)\n            if not isinstance(payload, dict) or payload.get("success") is not True:\n                raise APIError("S-UI API 未确认成功；未输出正文或令牌。")\n            return payload.get("obj")\n        except (OSError, ValueError, http.client.HTTPException):\n            raise APIError("S-UI API 请求、TLS 校验或 JSON 解析失败；未输出正文或令牌。") from None\n        finally:\n            connection.close()\n\n    def settings(self):\n        settings = self.request("settings")\n        if not isinstance(settings, dict) or not all(isinstance(k, str) and isinstance(v, str)\n                                                   for k, v in settings.items()):\n            raise APIError("S-UI settings 响应格式不兼容。")\n        return settings\n\n    def clients(self, client_id=None):\n        name = "clients"\n        if client_id is not None:\n            client_id = _integer(client_id, "用户 ID", 1, (1 << 32) - 1)\n            name += "?id=" + str(client_id)\n        rows = normalize_api_rows(self.request(name), "clients", requested_id=client_id,\n                                  single_fields=CLIENT_FIELDS)\n        # 每次调用都重新 GET 当前对象；按 ID 读取的对象需完整校验后才能交给\n        # 月度计划/菜单。空结果留给调用方提示删除，不回退到已保存的旧用户。\n        return [validate_client(row, client_id) for row in rows] if client_id is not None else rows\n\n    def inbounds(self, inbound_id):\n        inbound_id = _integer(inbound_id, "入站 ID", 1, (1 << 32) - 1)\n        name = "inbounds?id=" + str(inbound_id)\n        return normalize_api_rows(self.request(name), "inbounds", requested_id=inbound_id,\n                                  single_fields=frozenset(("id", "type", "tag", "addrs")))\n\n    def save_client(self, client):\n        # edit 无条件重建 local links，空 Addrs 会使用请求 Host 改写 server。\n        # 单元素 editbulk 在 enable/inbounds 不变时从数据库保留 Config/Links；\n        # 原生 Job 可能并发改变 enable，所以任何提交都须执行 _check_link_rebuild 前检。\n        self.request("save", {"object": "clients", "action": "editbulk",\n                              "data": json.dumps([client], ensure_ascii=False, allow_nan=False)})\n\n\ndef require_linux_root():\n    if sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0 or fcntl is None:\n        raise MonthlyError("正式运行需要 Linux root；Windows 仅用于运行纯函数测试。")\n\n\ndef _check_ancestors(path):\n    for parent in reversed(path.parents):\n        if parent.is_symlink():\n            raise MonthlyError("私有文件路径不能经过符号链接。")\n        if not parent.is_dir():\n            raise MonthlyError("私有文件的父目录不存在；请先用安装器创建目录。")\n\n\ndef _check_private_fd(fd):\n    metadata = os.fstat(fd)\n    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or\n            stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):\n        raise MonthlyError("私有文件需要是 root 所有、0600 或更严格的单链接普通文件。")\n\n\ndef read_private(path, limit=MAX_RESPONSE):\n    require_linux_root()\n    path = Path(path)\n    _check_ancestors(path)\n    try:\n        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n    except OSError:\n        raise MonthlyError("无法安全读取私有文件；请核实路径、所有者和权限。") from None\n    try:\n        _check_private_fd(fd)\n        with os.fdopen(fd, "rb", closefd=False) as handle:\n            result = handle.read(limit + 1)\n        if len(result) > limit:\n            raise MonthlyError("私有文件超过允许长度。")\n        return result.decode("utf-8")\n    except UnicodeError:\n        raise MonthlyError("私有文件必须使用 UTF-8 编码。") from None\n    finally:\n        os.close(fd)\n\n\ndef write_private_json(path, value):\n    """原子替换、fsync 文件与目录；权限不依赖调用者当前 umask。"""\n    require_linux_root()\n    path = Path(path)\n    _check_ancestors(path)\n    parent = path.parent.stat()\n    if parent.st_uid != 0 or stat.S_IMODE(parent.st_mode) & 0o022:\n        raise MonthlyError("状态目录需要 root 所有，且不能允许其他用户写入。")\n    if path.is_symlink():\n        raise MonthlyError("禁止替换符号链接状态文件。")\n    if path.exists():\n        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n        try:\n            _check_private_fd(fd)\n        finally:\n            os.close(fd)\n    data = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\\n").encode("utf-8")\n    fd, temporary = tempfile.mkstemp(prefix=".s-ui-monthly-", dir=path.parent)\n    try:\n        os.fchmod(fd, 0o600)\n        with os.fdopen(fd, "wb") as handle:\n            handle.write(data)\n            handle.flush()\n            os.fsync(handle.fileno())\n        os.replace(temporary, path)\n        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)\n        try:\n            os.fsync(directory)\n        finally:\n            os.close(directory)\n    finally:\n        if os.path.exists(temporary):\n            os.unlink(temporary)\n\n\ndef _load_state(config):\n    path = Path(config["state_file"])\n    if not path.exists() and not path.is_symlink():\n        # 安装器会显式建立新计划账本。已运行计划若丢失账本，自动重建会让同一\n        # 周期再清零，因此 CLI 只能失败；纯函数 initial_state 仅用于明确新建。\n        raise MonthlyError("月度账本缺失；已停止全部 API 操作，请核查备份，不能自动重建后重试清零。")\n    try:\n        state = json.loads(read_private(path, 1024 * 1024))\n    except ValueError:\n        raise MonthlyError("月度状态 JSON 损坏；禁止清空账本后自动重试清零。") from None\n    if not isinstance(state, dict) or not state:\n        # _state_check 为纯函数测试允许 {} 明确新建，但正式 CLI 不得用这个捷径：\n        # 被误截断成 {} 的旧账本与明确新计划无法区分，必须保守停止。\n        raise MonthlyError("月度账本为空或不完整；已停止全部 API 操作，不能自动重建后重试清零。")\n    _state_check(config, state)\n    return state\n\n\ndef _acquire_lock(fd, seconds):\n    """默认非阻塞；定时器可明确选择最多 60 秒的有界等待，不轮询 API。"""\n    seconds = _integer(seconds, "--wait-lock", 0, 60)\n    deadline = time.monotonic() + seconds\n    while True:\n        try:\n            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n            return True\n        except BlockingIOError:\n            if seconds == 0:\n                return False\n            remaining = deadline - time.monotonic()\n            if remaining <= 0:\n                raise MonthlyError("等待月度锁超时；本次未发送任何 API 请求，请在安装器释放锁后重新补查。")\n            time.sleep(min(0.1, remaining))\n            if time.monotonic() >= deadline:\n                raise MonthlyError("等待月度锁超时；本次未发送任何 API 请求，请在安装器释放锁后重新补查。")\n\n\ndef main(argv=None):\n    parser = argparse.ArgumentParser(description="S-UI 自然月账单重置；仅操作配置中的用户。")\n    parser.add_argument("--config", default=DEFAULT_CONFIG)\n    parser.add_argument("--status", action="store_true", help="只显示日期与安全摘要，不调用 API")\n    parser.add_argument("--wait-lock", type=int, default=0,\n                        help="定时器专用锁等待秒数，0 默认非阻塞，范围 0～60；不轮询 API")\n    parser.add_argument("--acknowledge-client", type=int, help="人工核查后确认一个已观察到提交的用户")\n    parser.add_argument("--confirm-core-applied", action="store_true", help="确认已人工检查数据库及核心")\n    args = parser.parse_args(argv)\n    lock = None\n    try:\n        _integer(args.wait_lock, "--wait-lock", 0, 60)\n        require_linux_root()\n        config = validate_config(json.loads(read_private(args.config, 1024 * 1024)))\n        original_lock_file = config["lock_file"]\n        lock_path = Path(config["lock_file"])\n        _check_ancestors(lock_path)\n        lock = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)\n        _check_private_fd(lock)\n        if not _acquire_lock(lock, args.wait_lock):\n            print("已有月度任务运行，本次未发送任何请求。")\n            return 0\n        # 等待期间安装器可能已原子替换 endpoint、Token 路径和计划。拿到锁后\n        # 重新读取全部配置，避免请求旧面板；锁路径变化则不能继续沿用旧锁。\n        config = validate_config(json.loads(read_private(args.config, 1024 * 1024)))\n        if config["lock_file"] != original_lock_file:\n            raise MonthlyError("等待期间月度锁路径已改变；未发送 API 请求，请使用新配置重新运行。")\n        state = _load_state(config)\n        schedule = schedule_from_config(config)\n        due = schedule.due(datetime.now(UTC))\n        if args.status:\n            print(json.dumps({"service": config["service"], "first_reset": schedule.first.isoformat(),\n                              "anchor_day": schedule.day, "timezone": config["timezone"],\n                              "due": due.isoformat() if due else None,\n                              "clients": {key: {field: entry.get(field) for field in\n                                               ("status", "period", "target_expiry", "observed")}\n                                          for key, entry in state["clients"].items()}},\n                             ensure_ascii=False, indent=2))\n            return 0\n        if args.acknowledge_client is not None and not args.confirm_core_applied:\n            raise MonthlyError("确认未决请求需要同时指定 --confirm-core-applied，表示已人工核查核心。")\n        if args.confirm_core_applied and args.acknowledge_client is None:\n            raise MonthlyError("--confirm-core-applied 需要同时指定 --acknowledge-client ID。")\n        token = read_private(config["token_file"], 8192).strip()\n        api = API(config["endpoint"], token)\n        if args.acknowledge_client is not None:\n            acknowledge_client(config, state, api, args.acknowledge_client)\n            write_private_json(config["state_file"], state)\n            print(f"已记录用户 {args.acknowledge_client} 的人工核查结果；没有再次清零。")\n            return 0\n        result = run_due(config, api, state, persist=lambda value: write_private_json(config["state_file"], value))\n        print(json.dumps({key: result[key] for key in ("due", "changed", "verified", "skipped", "errors")},\n                         ensure_ascii=False))\n        return 1 if result["errors"] else 0\n    except (MonthlyError, OSError, ValueError) as error:\n        # 标准库/网络原始异常可能含路径、请求正文；仅 MonthlyError 可直接显示。\n        message = str(error) if isinstance(error, MonthlyError) else "配置或私有文件操作失败；未输出令牌或 API 正文。"\n        print("错误：" + message, file=sys.stderr)\n        return 1\n    finally:\n        if lock is not None:\n            os.close(lock)\n\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'
ROUTE_GUARD_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""S-UI 中国目的地路由保护：只修改原生 base config，MIT license。\n\n本文件由 manager 注入其 Deployment / SuiBinder / SuiAPI，正式的一文件\nshell 安装包也嵌入同一份源码。它不读取或修改客户端流量、到期时间、\n入站监听、防火墙、SSH、FRP 或 EasyTier 配置。\n\nToken API 只能读取 stored base config，不能导出由数据库合成的完整\nsing-box 配置。下述独立 checker 因此只验证新增路由/DNS片段及规则集；\n保存后另行检查 base config 回读和核心 Uptime 重置，不把 HTTP 200\n或旧核心仍在运行误当作新配置已经生效。\n"""\nfrom __future__ import annotations\n\nfrom contextlib import contextmanager\nimport copy\nfrom dataclasses import asdict, dataclass\nimport datetime\nimport hashlib\nimport http.client\nimport json\nimport os\nfrom pathlib import Path\nimport platform\nimport re\nimport shutil\nimport stat\nimport tarfile\nimport tempfile\nimport time\nimport urllib.request\n\n\nOWNER = "reality-site-setup"\nSCHEMA = 1\nDOMAIN_TAG = "reality-site-cn-domain"\nIP_TAG = "reality-site-cn-ip"\nDNS_TAG = "reality-site-cn-dns"\nRULE_URLS = {\n    DOMAIN_TAG: "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set/geosite-cn.srs",\n    IP_TAG: "https://raw.githubusercontent.com/SagerNet/sing-geoip/rule-set/geoip-cn.srs",\n}\nPROBE_DOMAINS = (\n    "www.gstatic.com", "connectivitycheck.gstatic.com", "connectivitycheck.android.com",\n    "cp.cloudflare.com", "www.google.com", "www.cloudflare.com",\n)\n# 仅允许操作者明确选中代理协议的入站；不把 TUN、direct 或其他业务\n# 的流量自动纳入保护范围。协议名单不是对其监听参数的修改。\nPROXY_TYPES = frozenset(("vless", "vmess", "trojan", "shadowsocks", "hysteria",\n                         "hysteria2", "tuic", "anytls", "socks", "http", "mixed", "snell"))\nNETWORK_ERRORS = (OSError, RuntimeError, ValueError, http.client.HTTPException)\n\n\ndef canonical(value):\n    """指纹覆盖完整 JSON 语义，不依赖面板序列化后的空格和字典顺序。"""\n    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),\n                      allow_nan=False).encode("utf-8")\n\n\ndef fingerprint(value):\n    return hashlib.sha256(canonical(value)).hexdigest()\n\n\ndef clean_label(value):\n    """列表中的名称不允许借控制字符清屏、伪造提示或回显终端转义序列。"""\n    return "".join(c for c in str(value) if ord(c) >= 32 and ord(c) != 127)\n\n\ndef valid_tag(value):\n    if (not isinstance(value, str) or not value or len(value.encode("utf-8")) > 256 or\n            any(ord(c) < 32 or ord(c) == 127 for c in value)):\n        raise ValueError("入站/出站 tag 为空、过长或含控制字符。")\n    return value\n\n\ndef valid_probe_domain(value):\n    if not isinstance(value, str):\n        raise ValueError("检测例外必须是精确域名。")\n    try:\n        value = value.strip().rstrip(".").lower().encode("idna").decode("ascii")\n    except UnicodeError as error:\n        raise ValueError("检测例外域名编码无效。") from error\n    labels = value.split(".")\n    if (len(value) > 253 or len(labels) < 2 or labels[-1].isdigit() or\n            not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)):\n        raise ValueError("检测例外必须是精确域名，不能填写 URL、IP、通配符或路径。")\n    return value\n\n\ndef parse_version(value):\n    match = re.fullmatch(r"v?(\\d+)\\.(\\d+)\\.(\\d+)", str(value))\n    if not match:\n        raise RuntimeError("无法识别实际 sing-box 稳定版本；未猜测版本或写入配置。")\n    version = tuple(map(int, match.groups()))\n    if version < (1, 14, 0):\n        raise RuntimeError("中国路由功能使用 sing-box 1.14 原生 HTTP client/initial_path，要求核心至少 1.14.0。")\n    return version\n\n\n@dataclass(frozen=True)\nclass ConfigSnapshot:\n    config: dict\n    stamp: str | None = None\n\n\ndef load_snapshot(api):\n    """apiv2/config 的 obj.config 是 base JSON；不存在的 stamp 不伪造。"""\n    obj = api.request("config")\n    if not isinstance(obj, dict) or not isinstance(obj.get("config"), dict):\n        raise RuntimeError("S-UI config 响应结构不兼容；尚未发送配置修改。")\n    config = copy.deepcopy(obj["config"])\n    canonical(config)\n    stamp = obj.get("configStamp")\n    if stamp is not None and (not isinstance(stamp, str) or not stamp or len(stamp) > 256):\n        raise RuntimeError("S-UI configStamp 不兼容；禁止略去并发保护继续保存。")\n    return ConfigSnapshot(config, stamp)\n\n\ndef load_inventory(api):\n    """使用数据库原生 tag，而不是假设名为 direct 的出站一定存在。"""\n    result = {}\n    for name in ("inbounds", "outbounds"):\n        obj = api.request(name)\n        if not isinstance(obj, dict) or not isinstance(obj.get(name), list):\n            raise RuntimeError("S-UI " + name + " 响应结构不兼容。")\n        rows = copy.deepcopy(obj[name])\n        tags = []\n        for row in rows:\n            if not isinstance(row, dict) or not isinstance(row.get("type"), str):\n                raise RuntimeError("S-UI 入站/出站对象不兼容。")\n            tags.append(valid_tag(row.get("tag")))\n            if "enable" in row and not isinstance(row["enable"], bool):\n                raise RuntimeError("S-UI 入站启用状态不兼容。")\n        if len(tags) != len(set(tags)):\n            raise RuntimeError("S-UI 入站/出站 tag 重复；未尝试修复原有对象。")\n        result[name] = rows\n    return result\n\n\ndef core_status(api):\n    obj = api.request("status?r=sys,sbd")\n    if not isinstance(obj, dict) or not isinstance(obj.get("sbd"), dict):\n        raise RuntimeError("S-UI 未提供可核验的核心状态。")\n    sbd = obj["sbd"]\n    uptime = sbd.get("stats", {}).get("Uptime") if isinstance(sbd.get("stats"), dict) else None\n    if (not isinstance(sbd.get("running"), bool) or isinstance(uptime, bool) or\n            not isinstance(uptime, int) or uptime < 0):\n        raise RuntimeError("S-UI running/Uptime 响应不兼容。")\n    maintenance = sbd.get("maintenance", False)\n    if not isinstance(maintenance, bool):\n        raise RuntimeError("S-UI 维护状态不兼容。")\n    sysinfo = obj.get("sys")\n    if not isinstance(sysinfo, dict):\n        raise RuntimeError("S-UI 未返回内置核心版本，禁止凭面板版本猜测。")\n    version = sysinfo.get("coreVersion")\n    parse_version(version)\n    return {"running": sbd["running"], "uptime": uptime,\n            "maintenance": maintenance, "core_version": str(version).lstrip("v")}\n\n\ndef _section(config, name):\n    result = config.get(name, {})\n    if not isinstance(result, dict):\n        raise RuntimeError("已有 " + name + " 不是 JSON 对象，拒绝覆盖。")\n    return copy.deepcopy(result)\n\n\ndef _array(section, name):\n    values = section.get(name, [])\n    if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):\n        raise RuntimeError("已有 " + name + " 不是对象列表，拒绝覆盖。")\n    return copy.deepcopy(values)\n\n\ndef _tags(item):\n    value = item.get("tag")\n    if isinstance(value, str):\n        return [value]\n    if isinstance(value, list) and all(isinstance(tag, str) for tag in value):\n        return value\n    return []\n\n\ndef _remove_owned_items(items, expected, *, label):\n    """只剥离回执记录且完全相同的项；不按 tag 猜测所有权后删除。"""\n    result = copy.deepcopy(items)\n    for item in expected:\n        indices = [index for index, value in enumerate(result) if value == item]\n        if len(indices) != 1:\n            raise RuntimeError("此前托管的 " + label + " 已被修改或重复；保留现状并停止。")\n        result.pop(indices[0])\n    return result\n\n\ndef _contains_reference(value, tag):\n    if isinstance(value, dict):\n        return any(_contains_reference(item, tag) for item in value.values())\n    if isinstance(value, list):\n        return any(_contains_reference(item, tag) for item in value)\n    return value == tag\n\n\ndef _inbound_scope(rule):\n    value = rule.get("inbound")\n    values = [value] if isinstance(value, str) else value\n    if not isinstance(values, list) or not values:\n        return None\n    try:\n        return tuple(sorted(set(valid_tag(item) for item in values)))\n    except ValueError:\n        return None\n\n\ndef _one_rule_set(rule, tag):\n    value = rule.get("rule_set")\n    return value == tag or value == [tag]\n\n\ndef _guard_role(rule, role, *, scope=None, probe_markers=()):\n    """检查已明确定位的五条规则，不扫描符合薄形状的后续替代候选。\n\n    普通 route.rules 没有所有权 tag。保留中国 rule-set tag、共同入站\n    范围和检测标记限制允许的参数编辑；这些形状本身不能证明所有权。\n    调用者只允许唯一完整旧块，或原开头连续五条且身份约束固定的块。\n    不能过滤掉修改后的真正自有规则，再删除后面碰巧合格的外来规则。\n    """\n    current_scope = _inbound_scope(rule)\n    if current_scope is None or (scope is not None and current_scope != scope):\n        return False\n    keys = set(rule)\n    if role == "probe":\n        if keys != {"inbound", "domain", "port", "action", "outbound"} or rule.get("action") != "route":\n            return False\n        names = rule["domain"]\n        names = [names] if isinstance(names, str) else names\n        ports = rule["port"]\n        ports = [ports] if isinstance(ports, int) and not isinstance(ports, bool) else ports\n        if (not isinstance(names, list) or not names or not isinstance(ports, list) or not ports or\n                any(isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535 for value in ports)):\n            return False\n        try:\n            names = [valid_probe_domain(name) for name in names]\n            valid_tag(rule["outbound"])\n        except ValueError:\n            return False\n        return bool(set(names).intersection(probe_markers) and set(ports).intersection((80, 443)))\n    if role == "sniff":\n        return (rule.get("action") == "sniff" and {"inbound", "action"} <= keys and\n                keys <= {"inbound", "action", "sniffer", "timeout"})\n    if role == "resolve":\n        return (rule.get("action") == "resolve" and {"inbound", "action"} <= keys and\n                keys <= {"inbound", "action", "server", "strategy", "disable_cache",\n                         "disable_optimistic_cache", "rewrite_ttl", "client_subnet", "timeout"})\n    tag = DOMAIN_TAG if role == "cn-domain" else IP_TAG if role == "cn-ip" else None\n    return bool(tag and rule.get("action") == "reject" and _one_rule_set(rule, tag) and\n                {"inbound", "rule_set", "action"} <= keys and\n                keys <= {"inbound", "rule_set", "action", "method", "no_drop"})\n\n\ndef live_managed_block(config, previous):\n    """只从明确的边界恢复自有区域，保留所有其他规则及其相对顺序。\n\n    完整旧五规则的唯一连续块允许位于任意位置，前后可以有外来规则。\n    没有完全相等的旧块时，只接受原开头连续五条的参数编辑，并固定\n    历史入站范围、角色顺序、检测标记及保留 tag 的独占引用。普通规则\n    没有所有权标识，不能扫描后面的薄候选来替换一个已被编辑的旧项。\n    外来穿插、同时移位/编辑、额外 matcher 或身份约束变化均保留并停止。\n    """\n    if (not isinstance(previous, dict) or previous.get("owner") != OWNER or\n            previous.get("schema") != SCHEMA or not isinstance(previous.get("managed"), dict)):\n        raise RuntimeError("路由回执格式或所有权异常。")\n    managed = previous["managed"]\n    if any(not isinstance(managed.get(key), list) for key in ("rules", "rule_sets", "dns_servers")):\n        raise RuntimeError("路由回执缺少完整托管块。")\n    expected = managed["rules"]\n    roles = ("probe", "sniff", "cn-domain", "resolve", "cn-ip")\n    if len(expected) != 5 or not all(isinstance(rule, dict) for rule in expected):\n        raise RuntimeError("回执不是本脚本的五条 guard 规则，不能据此恢复所有权。")\n    old_markers = expected[0].get("domain", [])\n    old_markers = [old_markers] if isinstance(old_markers, str) else old_markers\n    if not isinstance(old_markers, list):\n        raise RuntimeError("回执的检测域名形状异常，不能恢复规则所有权。")\n    try:\n        markers = set(PROBE_DOMAINS).union(valid_probe_domain(value) for value in old_markers)\n    except ValueError as error:\n        raise RuntimeError("回执的检测域名无效，不能恢复规则所有权。") from error\n    expected_scope = _inbound_scope(expected[0])\n    if (expected_scope is None or not all(isinstance(rule, dict) and\n            _guard_role(rule, role, scope=expected_scope, probe_markers=markers)\n            for rule, role in zip(expected, roles))):\n        raise RuntimeError("回执不是本脚本的五条 guard 规则，不能据此恢复所有权。")\n    # 旧回执必须记载我们原本创建的两个固定tag；首次运行遇到同名规则\n    # 仍拒绝接管，不能通过碰巧相同的配置建立所有权。\n    leased = managed["rule_sets"]\n    if (len(leased) != 2 or not all(isinstance(item, dict) and isinstance(item.get("tag"), str) for item in leased) or\n            {item["tag"] for item in leased} != set(RULE_URLS) or\n            not all(isinstance(item, dict) and item.get("type") == "remote" and\n                    item.get("url") == RULE_URLS.get(item.get("tag")) for item in leased)):\n        raise RuntimeError("回执缺少本脚本原有的两个中国 rule-set tag，不能接管当前规则集。")\n    if managed["dns_servers"] not in ([], [{"type": "local", "tag": DNS_TAG}]):\n        raise RuntimeError("回执的 DNS 所有权记录不是本脚本创建的 local server，不能据此删除当前解析器。")\n    route, dns = _section(config, "route"), _section(config, "dns")\n    rules, sets, servers = _array(route, "rules"), _array(route, "rule_set"), _array(dns, "servers")\n    set_indices = []\n    for tag in RULE_URLS:\n        indices = [index for index, item in enumerate(sets) if tag in _tags(item)]\n        if len(indices) != 1:\n            raise RuntimeError(f"保留的 rule-set tag {tag} 当前找到 {len(indices)} 项（可能已改名或重复），不能唯一确认自有区域。")\n        if _tags(sets[indices[0]]) != [tag]:\n            raise RuntimeError("保留的 rule-set tag " + tag + " 合并了其他 tag，不能删除其外来别名。")\n        set_indices.extend(indices)\n    # 扫描完整的五条旧规则只产生线性数量的起点，不扫描每个动作后配对\n    # 猜测身份。只有整个内容未变的连续块才有可迁移的历史依据。\n    starts = [index for index in range(max(0, len(rules) - len(expected) + 1))\n              if rules[index:index + len(expected)] == expected]\n    if len(starts) > 1:\n        raise RuntimeError(f"完整旧 guard 连续块当前找到 {len(starts)} 处，存在归属歧义，未选择或删除任何副本。")\n    if starts:\n        indices = tuple(range(starts[0], starts[0] + len(expected)))\n    else:\n        if len(rules) < len(expected):\n            raise RuntimeError("找不到完整旧 guard 连续块，当前规则不足五条，无法证明自有区域，未删除任何规则。")\n        # 参数编辑只检查原开头固定的五条。若原项增加 matcher、移位或\n        # 换了身份范围，不能再从后面的同 action 规则中挑一个替代项。\n        for index, role in enumerate(roles):\n            if not _guard_role(rules[index], role, scope=expected_scope, probe_markers=markers):\n                raise RuntimeError(\n                    f"找不到完整旧 guard 连续块，原开头第 {index + 1} 条 {role} 身份约束不符"\n                    "（额外/未知匹配字段、入站范围不一致、角色/检测标记变化或外来规则穿插）；"\n                    "存在归属歧义，未扫描后续替代候选，未删除任何规则。")\n        for position, tag in ((2, DOMAIN_TAG), (4, IP_TAG)):\n            references = [index for index, rule in enumerate(rules) if _contains_reference(rule, tag)]\n            if references != [position]:\n                raise RuntimeError(\n                    f"参数编辑模式下保留的 {tag} 当前有 {len(references)} 处 guard 引用，"\n                    "存在归属歧义；不能接管原开头的外来块或借用 tag 的其他规则。")\n        indices = tuple(range(len(expected)))\n    # DNS项仍仅凭完整相等证明所有权；不把管理员改造的解析器强制改回local。\n    _remove_owned_items(servers, managed["dns_servers"], label="DNS server")\n    return {"rules": [copy.deepcopy(rules[index]) for index in indices],\n            "rule_indices": indices, "rule_sets": [copy.deepcopy(sets[index]) for index in set_indices],\n            "rule_set_indices": set_indices, "dns_servers": copy.deepcopy(managed["dns_servers"])}\n\n\ndef build_removal_plan(config, previous, core_version):\n    """从本轮实时配置撤销自有五规则，不回放历史完整配置。\n\n    规则集与 DNS 只有在去掉自身定义后不再被整个 base 引用时才移除。\n    保留依赖会随 removed 回执继续记载，供下一次安装证明归属；物理\n    initial_path 种子和私有备份始终保留，其他 tag 可能复用同一文件。\n    """\n    parse_version(core_version)\n    result = copy.deepcopy(config)\n    current = live_managed_block(result, previous)\n    route = _section(result, "route")\n    indices = set(current["rule_indices"])\n    route["rules"] = [rule for index, rule in enumerate(_array(route, "rules")) if index not in indices]\n    result["route"] = route\n    retained = {"rules": [], "rule_sets": [], "dns_servers": []}\n    for section, array, label, values in (\n            ("route", "rule_set", "rule-set", current["rule_sets"]),\n            ("dns", "servers", "DNS server", current["dns_servers"])):\n        for item in values:\n            candidate = copy.deepcopy(result)\n            target = _section(candidate, section)\n            target[array] = _remove_owned_items(_array(target, array), [item], label=label)\n            candidate[section] = target\n            tags = _tags(item)\n            if any(_contains_reference(candidate, tag) for tag in tags):\n                retained["rule_sets" if section == "route" else "dns_servers"].append(copy.deepcopy(item))\n            else:\n                result = candidate\n    parameters = copy.deepcopy(previous.get("parameters", {}))\n    parameters["core_version"] = str(core_version).lstrip("v")\n    canonical(result)\n    return {"config": result, "managed": retained, "parameters": parameters,\n            "former_managed": {key: copy.deepcopy(current[key]) for key in\n                               ("rules", "rule_sets", "dns_servers")},\n            "operation": "remove", "final_status": "removed"}\n\n\ndef reactivated_receipt(config, previous):\n    """取消后若管理员恢复了旧完整块，按实时证据恢复归属视图。\n\n    返回的是内存视图，原私有回执仍用于提交前 CAS；不能直接改旧回执。\n    部分恢复或同时改形状无法证明完整所有权时停止，避免忽略实际块，\n    然后重复添加，或把“回执 removed”误报为真实规则已取消。\n    """\n    if not previous or previous.get("status") != "removed":\n        return previous\n    former = previous.get("former_managed")\n    feature = previous.get("feature", "cn-route")\n    count = 5 if feature == "cn-route" else 4 if feature == "youtube" else 0\n    if (not isinstance(former, dict) or not isinstance(former.get("rules"), list) or\n            len(former["rules"]) != count or not count or\n            not all(isinstance(rule, dict) for rule in former["rules"])):\n        raise RuntimeError("已取消回执缺少完整的历史归属块，不能同步实际状态。")\n    rules = _array(_section(config, "route"), "rules")\n    expected = former["rules"]\n    starts = [index for index in range(max(0, len(rules) - count + 1)) if rules[index:index + count] == expected]\n    if len(starts) > 1:\n        raise RuntimeError("取消后发现多个恢复的旧完整块，归属歧义，未修改规则。")\n    if starts:\n        active = copy.deepcopy(previous)\n        active.update(status="active", managed=copy.deepcopy(former))\n        return active\n    markers = [expected[2], expected[4]] if feature == "cn-route" else expected[1:]\n    identity_keys = ("inbound", "domain", "domain_suffix", "rule_set", "action")\n    identity = lambda value: {key: value[key] for key in identity_keys if key in value}\n    if any(identity(rule) == identity(marker) for rule in rules for marker in markers):\n        raise RuntimeError("取消后发现部分恢复或编辑的历史规则，无法证明完整归属；未重复安装或误报已取消。")\n    return previous\n\n\ndef removed_dependencies(config, previous):\n    """只复用已取消回执保留的完整依赖；不按固定 tag 接管陌生对象。"""\n    managed = previous.get("managed")\n    if not isinstance(managed, dict) or managed.get("rules") != []:\n        raise RuntimeError("已取消回执缺少明确的空规则块，未接管依赖。")\n    sets, servers = managed.get("rule_sets"), managed.get("dns_servers")\n    if (not isinstance(sets, list) or not isinstance(servers, list) or\n            any(not isinstance(item, dict) or item.get("tag") not in RULE_URLS or\n                item.get("type") != "remote" or item.get("url") != RULE_URLS[item["tag"]]\n                for item in sets) or len({item["tag"] for item in sets}) != len(sets) or\n            servers not in ([], [{"type": "local", "tag": DNS_TAG}])):\n        raise RuntimeError("已取消回执的保留规则集或 DNS 归属不兼容，未接管。")\n    route, dns = _section(config, "route"), _section(config, "dns")\n    _remove_owned_items(_array(route, "rule_set"), sets, label="保留 rule-set")\n    _remove_owned_items(_array(dns, "servers"), servers, label="保留 DNS server")\n    return copy.deepcopy(managed)\n\n\ndef build_plan(config, inbound_tags, probe_outbound, core_version, *, previous=None,\n               probe_domains=PROBE_DOMAINS, initial_paths=None):\n    """纯函数：保留完整 base JSON、原规则及顺序，只在前面加入托管块。\n\n    route.rules 没有 tag/comment 字段，因此不能添加假的识别字段。\n    回执记录历史所有权；完整旧五规则可唯一定位迁移，原开头的连续\n    五条允许固定身份约束内的参数编辑；不能证明的穿插或同时移位/编辑\n    保留并停止，不扫描外来薄候选作为旧项的替代品。\n    """\n    parse_version(core_version)\n    if not isinstance(config, dict):\n        raise ValueError("base config 必须是 JSON 对象。")\n    if not isinstance(inbound_tags, (list, tuple)):\n        raise ValueError("所选入站必须是 tag 列表。")\n    tags = list(dict.fromkeys(valid_tag(tag) for tag in inbound_tags))\n    if not tags:\n        raise ValueError("必须明确选择至少一个代理入站；不会默认接管所有入站。")\n    outbound = valid_tag(probe_outbound)\n    domains = list(dict.fromkeys(valid_probe_domain(host) for host in probe_domains))\n    if not domains or not all(isinstance(host, str) and host for host in domains):\n        raise ValueError("连通性检测例外域名不能为空。")\n    initial_paths = dict(initial_paths or {})\n    if set(initial_paths) != set(RULE_URLS) or not all(str(value).startswith("/") for value in initial_paths.values()):\n        raise ValueError("必须提供两份已校验规则集的本机绝对 initial_path。")\n    result = copy.deepcopy(config)\n    previous = reactivated_receipt(result, previous)\n    route, dns = _section(result, "route"), _section(result, "dns")\n    old_rules, rule_sets, dns_servers = (_array(route, "rules"), _array(route, "rule_set"),\n                                         _array(dns, "servers"))\n    retained_dns = []\n    if previous is not None and previous.get("status") == "removed":\n        managed = removed_dependencies(result, previous)\n        rule_sets = _remove_owned_items(rule_sets, managed["rule_sets"], label="保留 rule-set")\n        dns_servers = _remove_owned_items(dns_servers, managed["dns_servers"], label="保留 DNS server")\n        # 保留的 local DNS 可能被外来规则引用，重新安装时用完全相同的\n        # 定义再次加入候选；最终配置始终有该 tag，不能留下悬空依赖。\n        retained_dns = managed["dns_servers"]\n    elif previous is not None:\n        managed = live_managed_block(result, previous)\n        indices = set(managed["rule_indices"])\n        old_rules = [rule for index, rule in enumerate(old_rules) if index not in indices]\n        set_indices = set(managed["rule_set_indices"])\n        rule_sets = [item for index, item in enumerate(rule_sets) if index not in set_indices]\n        dns_servers = _remove_owned_items(dns_servers, managed["dns_servers"], label="DNS server")\n        residual = copy.deepcopy(result)\n        residual["route"] = dict(route, rules=old_rules, rule_set=rule_sets)\n        residual["dns"] = dict(dns, servers=dns_servers)\n        # 解析器也可能被 route.default_domain_resolver、HTTP client 或\n        # 其他原配置引用；检查整个剥离后的 base，不能仅看 dns.final。\n        if managed["dns_servers"] and _contains_reference(residual, DNS_TAG):\n            raise RuntimeError("管理员的新规则引用了托管 DNS tag；请先核对依赖，脚本未删除该解析器。")\n    reserved = {DOMAIN_TAG, IP_TAG}\n    if any(reserved.intersection(_tags(item)) for item in rule_sets):\n        raise RuntimeError("已有同名中国规则集不属于本脚本，拒绝接管。")\n    if any(DNS_TAG in _tags(item) for item in dns_servers):\n        raise RuntimeError("已有同名 DNS server 不属于本脚本，拒绝接管。")\n    # 域名例外在 sniff 前只匹配请求本来携带的目标域名。不会在 sniff 后\n    # 再次放行伪造 Google/Cloudflare SNI 的中国 IP 请求；这仍不是身份 ACL。\n    rules = [{"inbound": tags, "domain": domains, "port": [80, 443],\n              "action": "route", "outbound": outbound},\n             {"inbound": tags, "action": "sniff", "sniffer": ["http", "tls", "quic"]},\n             {"inbound": tags, "rule_set": [DOMAIN_TAG], "action": "reject"}]\n    resolve = {"inbound": tags, "action": "resolve"}\n    owned_dns = retained_dns\n    if retained_dns and not dns_servers:\n        resolve["server"] = DNS_TAG\n    elif not dns_servers:\n        # 有自定义 DNS 策略而没有任何 server 时不强行绕开它。默认空 DNS\n        # 才补 local server，为域名请求的后续中国 IP 规则提供解析结果。\n        if dns.get("rules") or dns.get("final"):\n            raise RuntimeError("已有 DNS 路由策略但没有 server；请先在 S-UI 配置解析器。")\n        owned_dns = [{"type": "local", "tag": DNS_TAG}]\n        resolve["server"] = DNS_TAG\n    # resolve.server 留空时由原有 DNS router/final 选解析器，保留用户策略。\n    rules.extend((resolve, {"inbound": tags, "rule_set": [IP_TAG], "action": "reject"}))\n    owned_sets = [{"type": "remote", "tag": tag, "format": "binary", "url": url,\n                   "initial_path": str(initial_paths[tag]), "http_client": {"detour": outbound},\n                   "update_interval": "1d"} for tag, url in RULE_URLS.items()]\n    route["rules"] = rules + old_rules\n    route["rule_set"] = rule_sets + owned_sets\n    # 无需改变 dns.final、strategy、rules、缓存、outbounds 或系统 DNS。\n    dns["servers"] = dns_servers + owned_dns\n    result["route"], result["dns"] = route, dns\n    canonical(result)\n    return {"config": result, "managed": {"rules": rules, "rule_sets": owned_sets,\n            "dns_servers": owned_dns}, "parameters": {"inbound_tags": tags,\n            "probe_outbound": outbound, "probe_domains": domains,\n            "core_version": str(core_version).lstrip("v")}}\n\n\ndef syntax_fragment(plan):\n    """只检查新增片段：dummy direct/DNS 提供引用，不冒充 DB完整配置。\n\n    使用与线上相同的 remote HTTP client/initial_path 语法。check 不执行\n    box.Start，不能验证规则集内容；调用者另用 rule-set decompile 检查。\n    原有用户路由、DNS、入站/TLS 的运行兼容性由真正的 S-UI 核心决定。\n    """\n    managed = plan["managed"]\n    servers = copy.deepcopy(managed["dns_servers"])\n    if not servers:\n        servers = [{"type": "local", "tag": "reality-site-check-dns"}]\n    return {"log": {"level": "error"}, "dns": {"servers": servers},\n            "outbounds": [{"type": "direct", "tag": plan["parameters"]["probe_outbound"]}],\n            "route": {"rules": copy.deepcopy(managed["rules"]),\n                      "rule_set": copy.deepcopy(managed["rule_sets"])}}\n\n\ndef _safe_parents(path):\n    for parent in Path(path).parents:\n        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):\n            raise RuntimeError("路由文件路径经过符号链接或非目录，拒绝操作：" + str(parent))\n\n\ndef _private_file(path):\n    path = Path(path)\n    _safe_parents(path)\n    if path.is_symlink() or not path.is_file():\n        raise RuntimeError("路由私有文件不是普通文件：" + str(path))\n    metadata = path.stat()\n    if (metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):\n        raise RuntimeError("路由私有文件需 root 所有、0600 或更严格且只有一个硬链接。")\n\n\ndef _sync_directory(path):\n    # Linux 的目录 fsync 保证 intent/receipt 的 rename 本身持久化，防止\n    # 崩溃后丢掉“可能已经发出的 POST”记录而自动重发。Windows仅用于mock测试。\n    if os.name == "posix":\n        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)\n        try:\n            os.fsync(fd)\n        finally:\n            os.close(fd)\n\n\ndef private_json(path, value):\n    path = Path(path)\n    _safe_parents(path)\n    path.parent.mkdir(parents=True, exist_ok=True)\n    if path.exists() or path.is_symlink():\n        _private_file(path)\n    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8") + b"\\n"\n    fd, temporary = tempfile.mkstemp(prefix=".route-", dir=path.parent)\n    temporary = Path(temporary)\n    try:\n        os.fchmod(fd, 0o600) if hasattr(os, "fchmod") else temporary.chmod(0o600)\n        with os.fdopen(fd, "wb") as output:\n            output.write(data)\n            output.flush()\n            os.fsync(output.fileno())\n        os.replace(temporary, path)\n        _sync_directory(path.parent)\n    finally:\n        temporary.unlink(missing_ok=True)\n\n\ndef private_read(path):\n    _private_file(path)\n    with Path(path).open("rb") as source:\n        data = source.read(8 * 1024 * 1024 + 1)\n    if len(data) > 8 * 1024 * 1024:\n        raise RuntimeError("路由私有 JSON 文件过大。")\n    return json.loads(data)\n\n\nclass HTTPSOnly(urllib.request.HTTPRedirectHandler):\n    def redirect_request(self, request, fp, code, msg, headers, newurl):\n        if not newurl.startswith("https://"):\n            raise RuntimeError("规则集/checker 下载被重定向到非 HTTPS 地址。")\n        return super().redirect_request(request, fp, code, msg, headers, newurl)\n\n\ndef download(url, limit, *, timeout=30):\n    if not url.startswith("https://"):\n        raise ValueError("下载仅允许 HTTPS。")\n    # 不读取 HTTP_PROXY/HTTPS_PROXY；核心配置不能依赖操作者当前代理。\n    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), HTTPSOnly())\n    request = urllib.request.Request(url, headers={"User-Agent": "reality-site-setup-route-guard/1"})\n    with opener.open(request, timeout=timeout) as response:\n        if response.status != 200:\n            raise RuntimeError("规则集/checker 下载状态码异常。")\n        data = response.read(limit + 1)\n    if len(data) > limit:\n        raise RuntimeError("规则集/checker 下载超过允许的长度。")\n    return data\n\n\ndef install_seed(folder, tag, data):\n    """规则种子按内容 SHA256命名，已有文件只核对，不覆盖其他内容。"""\n    if len(data) < 8 or data[:3] != b"SRS" or data[3] > 4:\n        raise RuntimeError("下载内容不是兼容的 sing-box SRS 规则集。")\n    folder = Path(folder)\n    _safe_parents(folder / "placeholder")\n    missing = []\n    cursor = folder\n    while not cursor.exists():\n        missing.append(cursor)\n        cursor = cursor.parent\n    for directory in reversed(missing):\n        directory.mkdir(mode=0o755)\n        # mkdir 的 mode 受 umask 限制；只明确设置本次新建的目录，已有\n        # 受限目录不被静默放宽。后续 runuser 检查真实服务读权限。\n        directory.chmod(0o755)\n    if folder.stat().st_uid != 0 or stat.S_IMODE(folder.stat().st_mode) & 0o022:\n        raise RuntimeError("规则种子目录必须由 root 管理，且不能允许其他用户写入。")\n    digest = hashlib.sha256(data).hexdigest()\n    path = folder / (tag + "-" + digest + ".srs")\n    if path.exists() or path.is_symlink():\n        metadata = path.lstat()\n        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_nlink != 1 or\n                stat.S_IMODE(metadata.st_mode) & 0o022 or path.read_bytes() != data):\n            raise RuntimeError("已有同名种子文件的类型、权限或内容异常；未覆盖。")\n    else:\n        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)\n        fd = os.open(path, flags, 0o644)\n        os.fchmod(fd, 0o644) if hasattr(os, "fchmod") else path.chmod(0o644)\n        with os.fdopen(fd, "wb") as output:\n            output.write(data)\n            output.flush()\n            os.fsync(output.fileno())\n        _sync_directory(folder)\n    return path, digest\n\n\nclass RouteGuard:\n    """manager 调用的安装入口；所有修改在共享 S-UI 月度 flock 内完成。"""\n    feature = "cn-route"\n    def __init__(self, deployment, host, *, binder=None, checker=None, sleeper=None, clock=None,\n                 monotonic=None, downloader=None, monthly=None, boot_id=None):\n        self.deployment, self.host = deployment, host\n        self.paths, self.run = deployment.paths, deployment.run\n        self.binder = binder or host.SuiBinder(deployment)\n        self.monthly = monthly or host.SuiMonthlyManager(deployment, binder=self.binder)\n        self.checker = checker\n        self.sleep = sleeper or time.sleep\n        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))\n        self.monotonic = monotonic or time.monotonic\n        self.boot_id = boot_id or self.kernel_boot_id\n        self.download = downloader or download\n        self.receipt_path = self.paths.at("/var/lib/reality-site/s-ui-route-guard.json")\n        # /var/lib/reality-site 可能已被旧安装设为 0700；规则本身不是秘密，\n        # 放在 share 下供非 root S-UI 服务读，同时只允许 root 写入。\n        self.seed_folder = self.paths.at("/usr/local/share/reality-site/rule-sets")\n\n    def kernel_boot_id(self):\n        path = self.paths.at("/proc/sys/kernel/random/boot_id")\n        try:\n            value = path.read_text("ascii").strip()\n        except OSError as error:\n            raise RuntimeError("无法读取 Linux boot_id，不能可靠确认跨进程核心重建。") from error\n        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value):\n            raise RuntimeError("Linux boot_id 格式不兼容，未猜测重建状态。")\n        return value\n\n    def say(self, message):\n        self.host.say(message)\n\n    def existing(self):\n        if not self.receipt_path.exists() and not self.receipt_path.is_symlink():\n            return None\n        receipt = private_read(self.receipt_path)\n        if (not isinstance(receipt, dict) or receipt.get("owner") != OWNER or\n                receipt.get("schema") != SCHEMA or receipt.get("status") not in\n                ("active", "removed", "pending", "rollback-unconfirmed") or\n                receipt.get("feature", "cn-route") != self.feature):\n            raise RuntimeError("现有路由回执格式、状态或所有权异常，未接管。")\n        return receipt\n\n    def other_pending(self, service):\n        """合作功能共享一份 base，未知提交不能被另一个菜单的保存掩盖。"""\n        for name in ("s-ui-route-guard.json", "s-ui-youtube.json"):\n            path = self.paths.at("/var/lib/reality-site/" + name)\n            if path == self.receipt_path or (not path.exists() and not path.is_symlink()):\n                continue\n            receipt = private_read(path)\n            if (not isinstance(receipt, dict) or receipt.get("owner") != OWNER or\n                    receipt.get("schema") != SCHEMA or receipt.get("status") not in\n                    ("active", "removed", "pending", "rollback-unconfirmed")):\n                raise RuntimeError("另一路由功能回执异常，未覆盖未知操作：" + str(path))\n            if (receipt.get("service") == service.unit and receipt.get("db_folder") == str(service.db_folder) and\n                    receipt["status"] in ("pending", "rollback-unconfirmed")):\n                raise RuntimeError("另一路由功能仍有未决保存/恢复，请先核验原操作；未提交新配置：" + str(path))\n\n    def connect(self, args):\n        """实时发现服务、入口与令牌；回执只用于同实例归属和审计。"""\n        previous = self.existing()\n        service = self.binder.discover_service(getattr(args, "sui_service", None))\n        if previous and (previous.get("service") != service.unit or\n                         previous.get("db_folder") != str(service.db_folder)):\n            raise RuntimeError("现有回执属于另一个 S-UI 服务/数据库，未接管。")\n        endpoint = self.endpoint(args, service, previous)\n        token = self.binder.access_token(args, service)\n        api = self.binder.api_factory(endpoint, token,\n            ca_file=getattr(args, "sui_ca_file", None), insecure=getattr(args, "sui_api_insecure", False))\n        return previous, service, endpoint, api\n\n    @contextmanager\n    def shared_lock(self):\n        allowed = False\n        try:\n            with self.monthly.lock():\n                if self.paths.sui_monthly_config.exists() or self.paths.sui_monthly_config.is_symlink():\n                    config = self.monthly.existing()\n                    self.monthly.existing_state(config)\n                    allowed = self.monthly.timer_enabled()\n                yield\n        finally:\n            # 仅对原本启用的月度计划补查；不 enable/重启任意用户任务。\n            # 路由菜单不显示账单提示，但仍保留释放锁后的正常补查。\n            self.monthly.post_lock_check(allowed, announce=False)\n\n    def endpoint(self, args, service, previous):\n        # 当前 DB 的端口/路径/监听优先；旧路由回执仅在二进制身份也匹配时\n        # 补充 Host 等缺项。旧版无 binary 的回执仍能审计原规则，不猜其入口。\n        fallback = None\n        if previous and self.host.SuiBinder._record_matches(previous, service):\n            fallback = self.host.SuiBinder._saved_endpoint(previous.get("endpoint"))\n        return self.binder.panel_endpoint(args, service, fallback=fallback)\n\n    def selection(self, args, inventory, previous):\n        selectable = [row for row in inventory["inbounds"]\n                      if row["type"] in PROXY_TYPES and row.get("enable", True)]\n        if not selectable:\n            raise RuntimeError("没有可选的已启用代理入站。")\n        self.say("需要保护的已启用代理入站（仅所选入站受中国目的地规则约束）：")\n        for index, row in enumerate(selectable, 1):\n            self.say(f"  {index}: {clean_label(row[\'tag\'])} / {clean_label(row[\'type\'])}")\n        given = getattr(args, "sui_inbound_tags", None)\n        old_parameters = previous.get("parameters", {}) if previous else {}\n        if given is not None:\n            tags = [valid_tag(tag.strip()) for tag in str(given).split(",") if tag.strip()]\n        else:\n            # 回车始终全选本轮显示的已启用代理入站，包括已有回执时；手工\n            # 输入序号仍可选子集。停用或非代理入站不属于 selectable。\n            default = ",".join(str(index) for index in range(1, len(selectable) + 1))\n            selected = self.host.ask("选择入站序号（回车全选，多个用逗号分隔）", default)\n            if not str(selected).strip():\n                selected = default\n            if not re.fullmatch(r"\\d+(?:\\s*,\\s*\\d+)*", selected):\n                raise ValueError("请明确输入有效的入站序号。")\n            indices = list(dict.fromkeys(int(value.strip()) for value in selected.split(",")))\n            if any(index < 1 or index > len(selectable) for index in indices):\n                raise ValueError("所选入站序号超出列表。")\n            tags = [selectable[index - 1]["tag"] for index in indices]\n        allowed = {row["tag"] for row in selectable}\n        if not tags or not set(tags) <= allowed:\n            raise ValueError("所选 tag 不是已启用的代理入站；没有修改任何对象。")\n        direct = [row["tag"] for row in inventory["outbounds"] if row["type"] == "direct"]\n        if not direct:\n            raise RuntimeError("请先在 S-UI 出站管理创建 direct 出站；不会只在 base JSON 添加被数据库覆盖的假出站。")\n        self.say("可用于连通性检测和规则下载的现有 direct 出站：" + ", ".join(map(clean_label, direct)))\n        preferred = old_parameters.get("probe_outbound")\n        default_out = preferred if preferred in direct else (direct[0] if len(direct) == 1 else "")\n        outbound = (getattr(args, "sui_probe_outbound", None) or\n                    self.host.ask("选择现有 direct 出站 tag", default_out))\n        if outbound not in direct:\n            raise ValueError("检测例外/规则下载必须引用一个现有 direct 出站 tag。")\n        extra = getattr(args, "sui_probe_domains", None)\n        if extra is None:\n            old_extra = [name for name in old_parameters.get("probe_domains", []) if name not in PROBE_DOMAINS]\n            extra = self.host.ask("额外放行的精确检测域名（逗号分隔；回车仅保留默认）", ",".join(old_extra))\n        domains = list(PROBE_DOMAINS)\n        if str(extra).strip():\n            domains.extend(self.host.domain(name.strip()) for name in str(extra).split(",") if name.strip())\n        return list(dict.fromkeys(tags)), outbound, list(dict.fromkeys(domains))\n\n    def folder(self):\n        name = self.clock().strftime("%Y%m%dT%H%M%S%fZ") + "-s-ui-route-guard"\n        _safe_parents(self.paths.backups / "placeholder")\n        self.paths.backups.mkdir(parents=True, mode=0o700, exist_ok=True)\n        # 随机后缀避免同一秒重复操作或时钟回拨时撞上前一份私有备份。\n        path = Path(tempfile.mkdtemp(prefix=name + "-", dir=self.paths.backups))\n        path.chmod(0o700)\n        if path.stat().st_uid != 0:\n            raise RuntimeError("路由备份目录必须由 root 管理。")\n        return path\n\n    def checker_version(self, binary, expected):\n        result = self.run([binary, "version"], check=False, quiet=True, timeout=10)\n        match = re.search(r"sing-box version\\s+(\\S+)", result.stdout or "")\n        return bool(result.returncode == 0 and match and match[1].lstrip("v") == expected)\n\n    @contextmanager\n    def matching_checker(self, args, version):\n        """优先同版本已安装 checker，否则临时下载校验后的官方资产。\n\n        临时二进制不会替换系统内核或 S-UI 的嵌入核心；下载失败就停止，\n        不降低为“跳过检查继续保存”。GitHub release digest 通过 HTTPS\n        元数据获取，要求 SHA256且核对实际大小，不执行下载得到的脚本。\n        """\n        specified = getattr(args, "sui_route_checker", None)\n        if self.checker is not None:\n            yield Path(self.checker)\n            return\n        candidates = [specified] if specified else [shutil.which("sing-box"), "/usr/local/bin/sing-box", "/usr/bin/sing-box"]\n        for value in dict.fromkeys(item for item in candidates if item):\n            binary = Path(value)\n            if not binary.is_absolute() or binary.is_symlink() or not binary.is_file():\n                if specified:\n                    raise ValueError("--sui-route-checker 必须是现有绝对路径普通文件。")\n                continue\n            _safe_parents(binary)\n            metadata = binary.stat()\n            if metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) & 0o022:\n                if specified:\n                    raise ValueError("checker 必须由 root 管理，其他用户不可写。")\n                continue\n            if self.checker_version(binary, version):\n                yield binary\n                return\n            if specified:\n                raise RuntimeError("指定 checker 版本与 S-UI 实际内置核心不同；未降级检查。")\n        machines = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}\n        arch = machines.get(platform.machine().lower())\n        if platform.system() != "Linux" or not arch:\n            raise RuntimeError("自动 checker 下载仅支持 Debian Linux amd64/arm64；请提供同版本 checker。")\n        self.say("未发现同版本 checker，正在临时下载并校验官方 sing-box " + version + "（不安装或替换核心）…")\n        release = json.loads(self.download("https://api.github.com/repos/SagerNet/sing-box/releases/tags/v" + version,\n                                           2 * 1024 * 1024))\n        name = "sing-box-" + version + "-linux-" + arch + ".tar.gz"\n        assets = release.get("assets", []) if isinstance(release, dict) else []\n        matching = [asset for asset in assets if isinstance(asset, dict) and asset.get("name") == name]\n        if len(matching) != 1 or release.get("tag_name") != "v" + version or release.get("draft") or release.get("prerelease"):\n            raise RuntimeError("没有唯一的同版本官方稳定 checker 资产。")\n        asset = matching[0]\n        digest = asset.get("digest", "")\n        size = asset.get("size")\n        url = "https://github.com/SagerNet/sing-box/releases/download/v" + version + "/" + name\n        if (not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest) or\n                isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= 100 * 1024 * 1024 or\n                asset.get("browser_download_url") != url):\n            raise RuntimeError("官方资产缺少可核验的 SHA256/长度，未执行下载内容。")\n        data = self.download(url, size, timeout=60)\n        if len(data) != size or hashlib.sha256(data).hexdigest() != digest[7:]:\n            raise RuntimeError("官方 checker 资产长度或 SHA256 校验失败。")\n        with tempfile.TemporaryDirectory(prefix="reality-route-check-") as temporary:\n            directory = Path(temporary)\n            directory.chmod(0o700)\n            archive = directory / "checker.tar.gz"\n            archive.write_bytes(data)\n            with tarfile.open(archive, "r:gz") as package:\n                members = [item for item in package.getmembers() if item.isfile() and\n                           item.name == name[:-7] + "/sing-box"]\n                if len(members) != 1 or not 0 < members[0].size <= 200 * 1024 * 1024:\n                    raise RuntimeError("官方 checker 压缩包中的二进制路径或长度异常。")\n                source = package.extractfile(members[0])\n                if source is None:\n                    raise RuntimeError("官方 checker 压缩包缺少二进制。")\n                binary = directory / "sing-box"\n                with source, binary.open("wb") as output:\n                    shutil.copyfileobj(source, output)\n                binary.chmod(0o700)\n            if not self.checker_version(binary, version):\n                raise RuntimeError("校验后的 checker 自报版本仍不匹配。")\n            yield binary\n\n    def syntax_check(self, binary, plan, seeds, folder):\n        for tag, seed in seeds.items():\n            output = folder / (tag + ".decoded.json")\n            self.run([binary, "rule-set", "decompile", "--output", output, seed], quiet=True, timeout=30)\n            if not output.is_file() or output.is_symlink():\n                raise RuntimeError("checker 未输出规则集解析结果。")\n            output.chmod(0o600)\n            decoded = json.loads(output.read_text("utf-8"))\n            if not isinstance(decoded, dict) or not isinstance(decoded.get("rules"), list) or not decoded["rules"]:\n                raise RuntimeError("中国规则集为空或无法解码；未保存配置。")\n        fragment = folder / "route-syntax-fragment.json"\n        private_json(fragment, syntax_fragment(plan))\n        self.run([binary, "check", "-c", fragment], quiet=True, timeout=30)\n        self.say("新增路由/DNS片段和实际 SRS 内容已通过同版本 checker；这不是数据库合成的完整核心预检。")\n\n    def show_plan(self, plan, folder, stamp):\n        params = plan["parameters"]\n        self.say("\\n即将写入的 S-UI 中国目的地路由计划：")\n        self.say("  所选入站：" + ", ".join(map(clean_label, params["inbound_tags"])))\n        self.say("  精确检测域名（仅 80/443，放在 sniff 和拒绝规则前）：" + ", ".join(params["probe_domains"]))\n        self.say("  检测及规则下载出站：" + clean_label(params["probe_outbound"]))\n        self.say("  顺序：显式检测域名 → sniff → 中国域名拒绝 → 原 DNS 策略解析 → 中国 IP 拒绝 → 原路由。")\n        self.say("  中国 IP 规则覆盖 IPv4/IPv6；混合解析结果中有中国地址可能使整次请求被拒绝。")\n        self.say("  IP+嗅探域名不重新匹配检测例外；域名规则不能作为严格身份认证。")\n        self.say("  私有备份、原配置和完整候选：" + str(folder))\n        if stamp is None:\n            self.say("  此面板未提供 configStamp：保存前会重读比对；无法承诺消除其他管理员的同时写入窗口。")\n\n    def baseline(self, api, *, allow_stopped=False):\n        status = core_status(api)\n        if status["maintenance"] or (not status["running"] and not allow_stopped):\n            raise RuntimeError("S-UI 核心未运行或处于维护模式；未强制启用核心或保存配置。")\n        def measured(value):\n            return dict(value, when=self.clock().isoformat(), monotonic=self.monotonic(), boot_id=self.boot_id())\n        if not status["running"]:\n            return measured(status)\n        # 秒级 Uptime 在刚启动时不足以分辨重建，先等它超过观测误差。\n        for _ in range(5):\n            if status["uptime"] >= 3:\n                return measured(status)\n            self.sleep(1)\n            status = core_status(api)\n            if not status["running"] or status["maintenance"]:\n                raise RuntimeError("核心在保存前改变状态，未提交配置。")\n        raise RuntimeError("核心 Uptime 无法形成有效基线，未提交配置。")\n\n    def _save(self, api, config, stamp):\n        form = {"object": "config", "action": "set",\n                "data": json.dumps(config, ensure_ascii=False, allow_nan=False)}\n        if stamp is not None:\n            form["configBase"] = stamp\n        # 仅调用一次，绝不使用 object=settings 的 protected config键。\n        api.request("save", form)\n\n    def observe(self, api, receipt, *, seconds=40):\n        """保存回读 + 实际重建证据；超时/旧核心运行一律返回未确认。"""\n        target = receipt["target_hash"]\n        baseline = receipt["baseline"]\n        measured_at = baseline.get("monotonic")\n        if (isinstance(measured_at, bool) or not isinstance(measured_at, (int, float)) or\n                not isinstance(baseline.get("boot_id"), str) or self.boot_id() != baseline["boot_id"]):\n            # reboot 改变boot_id；不能拿上次启动的单调时钟数值确认本次\n            # 重建，也不能以wall日期差猜测。保留pending供人工核对。\n            return {"kind": "unknown", "snapshot": None, "status": None}\n        deadline = self.monotonic() + seconds\n        stopped = not baseline["running"]\n        consecutive = 0\n        last_status, last_snapshot = None, None\n        while self.monotonic() <= deadline:\n            try:\n                snapshot = load_snapshot(api)\n                last_snapshot = snapshot\n                current = fingerprint(snapshot.config)\n                if current != target:\n                    if current != receipt["before_hash"]:\n                        return {"kind": "conflict", "snapshot": snapshot, "status": last_status}\n                    consecutive = 0\n                else:\n                    sampled_at = self.monotonic()\n                    status = core_status(api)\n                    last_status = status\n                    if status["core_version"] != receipt["parameters"]["core_version"]:\n                        return {"kind": "conflict", "snapshot": snapshot, "status": status}\n                    if status["maintenance"]:\n                        return {"kind": "maintenance", "snapshot": snapshot, "status": status}\n                    if not status["running"]:\n                        stopped = True\n                        consecutive = 0\n                    else:\n                        elapsed = sampled_at - measured_at\n                        # Linux同boot的monotonic可跨进程比较，NTP或人工\n                        # 前/后调wall clock不会制造Uptime重置假阳性。\n                        # 留2秒秒级采样裕量；wall UTC仅用于审计展示。\n                        # sampled_at在请求状态之前取下界，不能把状态回包\n                        # 的网络/调度延迟算进已报告的旧Uptime后制造重启。\n                        reset = elapsed >= 0 and status["uptime"] + 2 < baseline["uptime"] + elapsed\n                        if stopped or reset:\n                            consecutive += 1\n                            if consecutive >= 2:\n                                return {"kind": "confirmed", "snapshot": snapshot, "status": status}\n                        else:\n                            consecutive = 0\n            except NETWORK_ERRORS:\n                consecutive = 0\n                # 不能用早先一次 stopped 的旧样本，在最后几次API失败后\n                # 猜测‘核心仍停止’并触发回滚。\n                last_status = None\n            if self.monotonic() >= deadline:\n                break\n            self.sleep(1)\n        if (last_snapshot and fingerprint(last_snapshot.config) == target and last_status and\n                not last_status["running"] and not last_status["maintenance"]):\n            return {"kind": "stopped", "snapshot": last_snapshot, "status": last_status}\n        return {"kind": "unknown", "snapshot": last_snapshot, "status": last_status}\n\n    def complete(self, receipt, observation):\n        receipt = copy.deepcopy(receipt)\n        receipt.update(status=receipt.get("final_status", "active"), verified_at=self.clock().isoformat(),\n                       observed_core=observation["status"])\n        private_json(self.receipt_path, receipt)\n        if receipt["status"] == "removed":\n            self.say("已取消本脚本的中国目的地屏蔽；配置读回一致，并观察到核心重新启动。")\n            self.say("仍被外来配置引用的依赖、规则种子和私有审计备份已保留。")\n        else:\n            self.say("S-UI base 配置已读回一致，并观察到核心重新启动；中国规则仅作用于所选代理入站。")\n            self.say("请用客户端分别验证一个中国域名、中国 IPv4/IPv6 与检测域名；真实访问结果尚未自动测验。")\n        return receipt\n\n    def refresh_active(self, previous, plan, endpoint, service, api, snapshot, inventory, hashes):\n        """完全no-op也同步同实例元数据；历史备份与未决审计字段保留。\n\n        不发save、不强制核心重建。先再读实际配置、对象清单与运行状态，\n        然后核对私有回执仍是本次读取的active版本，避免覆盖另一个intent。\n        """\n        if not previous or previous.get("status") not in ("active", "removed"):\n            raise RuntimeError("无变更元数据同步仅适用于同实例的 active 回执，不能改写未决 intent。")\n        latest, current_inventory, current_core = load_snapshot(api), load_inventory(api), core_status(api)\n        if (latest.config != snapshot.config or latest.stamp != snapshot.stamp or\n                current_inventory != inventory or not current_core["running"] or current_core["maintenance"] or\n                current_core["core_version"] != plan["parameters"]["core_version"]):\n            raise RuntimeError("无变更复核时 S-UI 配置、对象或核心状态已改变，未同步旧元数据。")\n        receipt = self.existing()\n        if (receipt != previous or receipt.get("status") != previous["status"] or receipt.get("service") != service.unit or\n                receipt.get("db_folder") != str(service.db_folder)):\n            raise RuntimeError("路由回执已改变或属于另一实例，未覆盖新回执或未决 intent。")\n        updated = copy.deepcopy(receipt)\n        parameters = copy.deepcopy(updated.get("parameters", {}))\n        managed = copy.deepcopy(updated.get("managed", {}))\n        if not isinstance(parameters, dict) or not isinstance(managed, dict):\n            raise RuntimeError("active 回执的参数或托管元数据格式异常。")\n        parameters.update(copy.deepcopy(plan["parameters"]))\n        managed.update(copy.deepcopy(plan["managed"]))\n        updated.update(endpoint=asdict(endpoint), binary=str(service.binary), parameters=parameters,\n                       managed=managed, seed_sha256=copy.deepcopy(hashes), target_hash=fingerprint(latest.config),\n                       observed_core=current_core, verified_at=self.clock().isoformat())\n        if "final_status" in plan:\n            updated.update(status=plan["final_status"], final_status=plan["final_status"],\n                           operation=plan.get("operation", "install"))\n        private_json(self.receipt_path, updated)\n        self.say("现有配置与计划完全相同，已同步当前入口、核心版本和核验元数据；无需保存或重建核心。")\n        return updated\n\n    def backup_config(self, receipt, name):\n        folder = Path(receipt["backup"])\n        _safe_parents(folder)\n        try:\n            folder.resolve().relative_to(self.paths.backups.resolve())\n        except ValueError as error:\n            raise RuntimeError("路由备份路径超出本脚本目录。") from error\n        value = private_read(folder / name)\n        if not isinstance(value, dict):\n            raise RuntimeError("路由备份 JSON 不是对象。")\n        return value\n\n    def rollback(self, api, receipt):\n        """只恢复本次 base config，并发修改后禁止回滚；不替换整个数据库。"""\n        current = load_snapshot(api)\n        if fingerprint(current.config) != receipt["target_hash"]:\n            raise RuntimeError("配置已被并发修改，未执行回滚；保留私有备份及未决回执。")\n        before = self.backup_config(receipt, "base-before.json")\n        if fingerprint(before) != receipt["before_hash"]:\n            raise RuntimeError("原配置备份指纹不一致，未执行回滚。")\n        receipt = copy.deepcopy(receipt)\n        baseline = self.baseline(api, allow_stopped=True)\n        current = load_snapshot(api)\n        if fingerprint(current.config) != receipt["target_hash"]:\n            raise RuntimeError("配置在回滚基线采样期间被修改，未执行恢复请求。")\n        receipt["status"] = "rollback-unconfirmed"\n        receipt["rollback_baseline"] = baseline\n        receipt["rollback_attempted_at"] = self.clock().isoformat()\n        private_json(self.receipt_path, receipt)\n        try:\n            self._save(api, before, current.stamp)\n        except NETWORK_ERRORS:\n            pass  # 可能已提交，必须读回，不能再发第二次恢复请求。\n        original_target = receipt["target_hash"]\n        reverse = copy.deepcopy(receipt)\n        reverse["target_hash"], reverse["before_hash"] = receipt["before_hash"], original_target\n        # 采真实恢复前状态；候选核心可能已被watchdog拉起，不能强制写\n        # false/0 后把仅DB恢复但旧核心一直运行误判成恢复已生效。\n        reverse["baseline"] = baseline\n        observed = self.observe(api, reverse, seconds=30)\n        if observed["kind"] != "confirmed":\n            raise RuntimeError("局部恢复结果未确认；保留备份和 rollback-unconfirmed 回执，未重发恢复请求。")\n        previous = self.backup_config(receipt, "receipt-before.json")\n        if previous:\n            private_json(self.receipt_path, previous)\n        else:\n            # 无旧托管配置时恢复为空 active 回执不可用，移走至私有备份\n            # 留审计记录；不会删除面板数据或任何原生功能。\n            destination = Path(receipt["backup"]) / "rolled-back-receipt.json"\n            os.replace(self.receipt_path, destination)\n            _sync_directory(destination.parent)\n            _sync_directory(self.receipt_path.parent)\n        raise RuntimeError("新核心未成功运行，已恢复本次修改前的 base 配置并观察到核心启动；原数据库和用户数据保留。")\n\n    def resume_pending(self, api, receipt):\n        """重跑先处理原 intent；不能把结果未知当作从未保存后重复写入。"""\n        if receipt["status"] == "rollback-unconfirmed":\n            raise RuntimeError("上次局部恢复结果未确认；请先核对私有备份和核心日志，脚本未重发任何写入。")\n        self.say("发现上次未决配置请求，先只读核验原操作，不提交新配置…")\n        candidate = self.backup_config(receipt, "base-candidate.json")\n        if fingerprint(candidate) != receipt.get("target_hash"):\n            raise RuntimeError("未决候选文件指纹异常。")\n        observed = self.observe(api, receipt, seconds=15)\n        if observed["kind"] == "confirmed":\n            return self.complete(receipt, observed)\n        if observed["kind"] == "stopped":\n            self.rollback(api, receipt)\n        raise RuntimeError("上次保存/重建仍未确认或配置已改变；未重发。请核对核心日志与私有候选：" + receipt["backup"])\n\n    def submit_plan(self, api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,\n                    *, hashes=None, prompt="确认保存以上路由配置"):\n        """共用单次保存事务：具体候选先备份，确认默认 n，intent 早于 POST。\n\n        安装、撤销与 YouTube 配置共用同一套 CAS、库存及回执复核和\n        核心重建观察；请求结果未知只读重查，不把未知当作失败后重发。\n        """\n        if not self.host.confirm_yes_no(prompt):\n            self.say("已保留可审核的私有候选和备份，尚未保存 S-UI 配置。")\n            return None\n        baseline = self.baseline(api)\n        if baseline["core_version"] != initial["core_version"]:\n            raise RuntimeError("核心版本在候选校验后改变，未保存旧版本计划。")\n        latest = load_snapshot(api)\n        if latest.config != snapshot.config or latest.stamp != snapshot.stamp or load_inventory(api) != inventory:\n            raise RuntimeError("S-UI 配置或入站/出站已被并发修改，未提交旧计划。")\n        self.other_pending(service)\n        receipt = {"owner": OWNER, "schema": SCHEMA, "status": "pending", "feature": self.feature,\n                   "operation": plan.get("operation", "install"), "final_status": plan.get("final_status", "active"),\n                   "service": service.unit, "binary": str(service.binary), "db_folder": str(service.db_folder),\n                   "endpoint": asdict(endpoint), "backup": str(folder),\n                   "before_hash": fingerprint(snapshot.config), "target_hash": fingerprint(plan["config"]),\n                   "baseline": baseline, "parameters": plan["parameters"], "managed": plan["managed"],\n                   "seed_sha256": hashes or {}, "created_at": self.clock().isoformat()}\n        if "former_managed" in plan:\n            receipt["former_managed"] = copy.deepcopy(plan["former_managed"])\n        if self.existing() != previous:\n            raise RuntimeError("路由回执已被并发修改，未覆盖新回执或未决 intent，也未提交旧计划。")\n        private_json(self.receipt_path, receipt)\n        self.say("正在原生保存 base config，并等待核心重新启动的可观察证据…")\n        response_unknown = False\n        try:\n            self._save(api, plan["config"], latest.stamp)\n        except NETWORK_ERRORS:\n            response_unknown = True\n            self.say("保存响应未确认；正在只读核验，未重发请求。")\n        observed = self.observe(api, receipt)\n        if observed["kind"] == "confirmed":\n            result = self.complete(receipt, observed)\n            if response_unknown:\n                self.say("虽然保存响应未收到，配置回读和核心重建证据已确认。")\n            return result\n        if observed["kind"] == "stopped":\n            self.rollback(api, receipt)\n        raise RuntimeError("配置保存或核心重建未能确认；保留 pending 回执，不重发、不重启整个面板。核对：" + str(folder))\n\n    def remove(self, settings, args):\n        """撤销仅本功能的当前托管块；后续手工配置和 YouTube 块均保留。"""\n        with self.shared_lock():\n            previous, service, endpoint, api = self.connect(args)\n            if previous and previous["status"] not in ("active", "removed"):\n                return self.resume_pending(api, previous)\n            self.other_pending(service)\n            snapshot, inventory, initial = load_snapshot(api), load_inventory(api), core_status(api)\n            if not initial["running"] or initial["maintenance"]:\n                raise RuntimeError("核心未运行或处于维护模式，尚未撤销任何规则。")\n            if not previous:\n                self.say("未找到本脚本的回国屏蔽回执；未删除可能由管理员创建的规则。")\n                return None\n            ownership_previous = reactivated_receipt(snapshot.config, previous)\n            if ownership_previous["status"] == "removed":\n                managed = removed_dependencies(snapshot.config, previous)\n                plan = {"config": snapshot.config, "managed": managed,\n                        "parameters": dict(previous["parameters"], core_version=initial["core_version"])}\n                return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory,\n                                           previous.get("seed_sha256", {}))\n            plan = build_removal_plan(snapshot.config, ownership_previous, initial["core_version"])\n            folder = self.folder()\n            private_json(folder / "base-before.json", snapshot.config)\n            private_json(folder / "receipt-before.json", previous)\n            private_json(folder / "base-candidate.json", plan["config"])\n            private_json(folder / "managed-block.json", plan["managed"])\n            self.binder.official_backup(service, folder)\n            self.say("即将取消当前可证明归属的五条中国目的地屏蔽规则，保留全部外来规则及其顺序。")\n            if plan["managed"]["rule_sets"] or plan["managed"]["dns_servers"]:\n                self.say("仍被其他配置引用的自有规则集或 local DNS 将保留。")\n            self.say("完整候选与原生数据库备份：" + str(folder))\n            return self.submit_plan(api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,\n                                    hashes=previous.get("seed_sha256", {}), prompt="确认取消本脚本的回国流量屏蔽")\n\n    def setup(self, settings, args):\n        """完成计划、规则数据校验及私有备份后，交互确认是最后一步。"""\n        with self.shared_lock():\n            previous, service, endpoint, api = self.connect(args)\n            if previous and previous["status"] not in ("active", "removed"):\n                return self.resume_pending(api, previous)\n            self.other_pending(service)\n            snapshot, inventory = load_snapshot(api), load_inventory(api)\n            initial = core_status(api)\n            if not initial["running"] or initial["maintenance"]:\n                raise RuntimeError("核心未运行或处于维护模式；尚未写入配置。")\n            ownership_previous = reactivated_receipt(snapshot.config, previous)\n            preferences = ownership_previous\n            if ownership_previous and ownership_previous["status"] == "active":\n                # 交互默认值来自当前可证明的块；回执只提供历史所有权，\n                # 不让旧出站tag或旧检测域名覆盖管理员已经修改的实际值。\n                current = live_managed_block(snapshot.config, ownership_previous)\n                probe = current["rules"][0]\n                preferences = copy.deepcopy(ownership_previous)\n                values = copy.deepcopy(preferences.get("parameters", {}))\n                if not isinstance(values, dict):\n                    raise RuntimeError("active 回执参数格式异常，未生成更新候选。")\n                values.update(probe_outbound=probe["outbound"], probe_domains=probe["domain"])\n                if isinstance(values["probe_domains"], str):\n                    values["probe_domains"] = [values["probe_domains"]]\n                preferences["parameters"] = values\n            tags, outbound, domains = self.selection(args, inventory, preferences)\n            folder = self.folder()\n            private_json(folder / "base-before.json", snapshot.config)\n            private_json(folder / "receipt-before.json", previous or {})\n            self.say("正在备份 S-UI 原生数据库并下载中国域名/IP规则集…")\n            self.binder.official_backup(service, folder)\n            seeds, hashes, initial_paths = {}, {}, {}\n            for tag, url in RULE_URLS.items():\n                data = self.download(url, 4 * 1024 * 1024)\n                seed, digest = install_seed(self.seed_folder, tag, data)\n                if service.user not in ("root", "0"):\n                    readable = self.run(["runuser", "-u", service.user, "--", "test", "-r", seed],\n                                        check=False, quiet=True, timeout=10)\n                    if readable.returncode:\n                        raise RuntimeError("S-UI 服务用户不能读取规则种子；未放宽私有配置权限或保存配置。")\n                seeds[tag], hashes[tag] = seed, digest\n                # 隔离测试 root 路径不能写入生产配置；生产 root=/ 时一致。\n                relative = seed.relative_to(self.paths.root)\n                initial_paths[tag] = "/" + relative.as_posix()\n            plan = build_plan(snapshot.config, tags, outbound, initial["core_version"], previous=ownership_previous,\n                              probe_domains=domains, initial_paths=initial_paths)\n            if previous and previous["status"] == "removed" and ownership_previous["status"] == "active":\n                plan["final_status"] = "active"\n            private_json(folder / "base-candidate.json", plan["config"])\n            private_json(folder / "managed-block.json", plan["managed"])\n            # 隔离测试中仅片段的 initial_path 指向测试根，实际候选仍是Linux绝对路径。\n            checked_plan = copy.deepcopy(plan)\n            for item in checked_plan["managed"]["rule_sets"]:\n                item["initial_path"] = str(seeds[item["tag"]])\n            with self.matching_checker(args, initial["core_version"]) as binary:\n                self.syntax_check(binary, checked_plan, seeds, folder)\n            self.show_plan(plan, folder, snapshot.stamp)\n            if plan["config"] == snapshot.config:\n                return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory, hashes)\n            return self.submit_plan(api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,\n                                    hashes=hashes)\n'
NETWORK_TUNE_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""Debian 原生网络测绘与可回滚调优。\n\n该助手需要 Win11 配套程序测量家庭宽带到 VPS 的真实链路。测绘阶段只\n创建本轮测试进程和临时文件；算法对比通过本工具的可审查 socket hook\n设置 iperf 子进程，绝不先修改全机拥塞控制。全机 sysctl 仅在生成候选\n后暂时试用，并通过看门狗和匹配值回滚保护。所有控制请求双向 HMAC，\n不会通过明文 HTTP 传递一次性 secret 或 S-UI 的令牌。\n"""\n\nfrom __future__ import annotations\n\nimport atexit\nimport base64\nimport copy\nimport ctypes\nfrom dataclasses import dataclass\nimport datetime\nimport fnmatch\nimport hashlib\nimport hmac\nfrom http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\nimport ipaddress\nimport json\nimport math\nimport os\nfrom pathlib import Path\nimport re\nimport secrets\nimport shutil\nimport signal\nimport socket\nimport stat\nimport statistics\nimport subprocess\nimport sys\nimport tempfile\nimport threading\nimport time\n\ntry:\n    import fcntl\nexcept ImportError:  # Windows 只运行模拟测试；正式写入仅允许原生 Linux。\n    fcntl = None\n\n\nPROTOCOL = 1\nOWNER = "reality-site-network-tune"\nMARKER = "# Managed by " + OWNER\nMAX_BODY = 2 * 1024 * 1024\nMAX_SESSION_SECONDS = 45 * 60\nMiB = 1024 * 1024\nGiB = 1024 * MiB\nSYSCTL_KEYS = (\n    "net.ipv4.tcp_congestion_control", "net.core.default_qdisc",\n    "net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem", "net.core.rmem_max",\n    "net.core.wmem_max", "net.ipv4.tcp_moderate_rcvbuf",\n    "net.ipv4.tcp_slow_start_after_idle", "vm.swappiness",\n)\nCASE_KINDS = {"ping", "tcp", "udp"}\nCASE_PHASES = {"baseline", "algorithm", "candidate", "fallback", "verify"}\nHEX32 = re.compile(r"[a-f0-9]{32}\\Z")\nHEX64 = re.compile(r"[a-f0-9]{64}\\Z")\n\n\nclass TuneError(RuntimeError):\n    """仅此异常内容允许直接展示，原始网络异常和控制 body 不写入终端。"""\n\n\ndef canonical(value):\n    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),\n                      allow_nan=False).encode("utf-8")\n\n\ndef finite(value, name, minimum=0, maximum=float("inf")):\n    if (isinstance(value, bool) or not isinstance(value, (int, float)) or\n            not math.isfinite(value) or not minimum <= value <= maximum):\n        raise TuneError(name + " 必须是范围内的有限数值。")\n    return value\n\n\ndef integer(value, name, minimum=0, maximum=(1 << 63) - 1):\n    finite(value, name, minimum, maximum)\n    if not isinstance(value, int):\n        raise TuneError(name + " 必须是整数。")\n    return value\n\n\ndef digest(body):\n    return hashlib.sha256(body).hexdigest()\n\n\ndef request_signature(secret, method, path, session_id, timestamp, nonce, body):\n    message = "\\n".join((method, path, session_id, str(timestamp), nonce, digest(body)))\n    return hmac.new(secret, message.encode("utf-8"), hashlib.sha256).hexdigest()\n\n\ndef response_signature(secret, nonce, status, timestamp, body):\n    message = "\\n".join(("RESPONSE", nonce, str(status), str(timestamp), digest(body)))\n    return hmac.new(secret, message.encode("utf-8"), hashlib.sha256).hexdigest()\n\n\nclass Authenticator:\n    """校验原始字节，timestamp 限时，nonce 全会话防重放且有固定上限。"""\n\n    def __init__(self, secret, session_id, *, clock=time.time, lifetime=MAX_SESSION_SECONDS):\n        if not isinstance(secret, bytes) or len(secret) != 32 or not HEX32.fullmatch(session_id):\n            raise TuneError("控制会话身份格式错误。")\n        self.secret, self.session_id, self.clock = secret, session_id, clock\n        self.expires = clock() + lifetime\n        self.seen = set()\n        self.lock = threading.Lock()\n\n    def verify(self, method, path, headers, body):\n        if path not in ("/api/v1/join", "/api/v1/next", "/api/v1/result", "/api/v1/abort"):\n            raise TuneError("未知控制路径。")\n        nonce = headers.get("X-RT-Nonce", "")\n        stamp = headers.get("X-RT-Time", "")\n        signature = headers.get("X-RT-Signature", "")\n        if (headers.get("X-RT-Session") != self.session_id or not HEX32.fullmatch(nonce) or\n                not re.fullmatch(r"0|[1-9][0-9]{0,11}", stamp) or not HEX64.fullmatch(signature)):\n            raise TuneError("控制认证字段缺失或非法。")\n        now = self.clock()\n        if now > self.expires:\n            raise TuneError("一次性测试会话已过期。")\n        timestamp = int(stamp)\n        if not (path == "/api/v1/join" and timestamp == 0) and abs(now - timestamp) > 60:\n            raise TuneError("控制请求时间已超出窗口。")\n        expected = request_signature(self.secret, method, path, self.session_id, timestamp, nonce, body)\n        if not hmac.compare_digest(expected, signature):\n            raise TuneError("控制请求签名无效。")\n        with self.lock:\n            if nonce in self.seen:\n                raise TuneError("控制请求 nonce 已使用，拒绝重放。")\n            if len(self.seen) >= 16384:\n                raise TuneError("本轮控制请求数量超过上限。")\n            self.seen.add(nonce)\n        return nonce\n\n\ndef validate_case(value):\n    if not isinstance(value, dict):\n        raise TuneError("测试任务必须是对象。")\n    case = copy.deepcopy(value)\n    if (not isinstance(case.get("id"), str) or not re.fullmatch(r"[a-z0-9-]{1,80}", case["id"]) or\n            case.get("kind") not in CASE_KINDS or case.get("family") not in (4, 6) or\n            isinstance(case["family"], bool) or case.get("direction") not in ("upload", "download") or\n            case.get("phase") not in CASE_PHASES):\n        raise TuneError("测试任务标识、家族或方向错误。")\n    try:\n        address = ipaddress.ip_address(case["address"])\n    except (KeyError, TypeError, ValueError):\n        raise TuneError("测试地址必须为明确的公网 IP。") from None\n    if address.version != case["family"] or not address.is_global:\n        raise TuneError("测试 IP 与协议家族不一致或不是公网地址。")\n    integer(case.get("port"), "测试端口", 1024, 65535)\n    integer(case.get("streams"), "测试流数", 1, 4)\n    integer(case.get("seconds"), "测试秒数", 5, 30)\n    integer(case.get("omit"), "启动忽略秒数", 0, min(5, case["seconds"] - 1))\n    integer(case.get("count"), "ping 数量", 4 if case["kind"] == "ping" else 0,\n            60 if case["kind"] == "ping" else 0)\n    integer(case.get("payload_bytes"), "测试载荷", 0, 1472)\n    integer(case.get("bitrate_bps"), "UDP 发送速率", 0, 2_000_000_000)\n    if case["kind"] == "udp" and (case["bitrate_bps"] < 1 or case["payload_bytes"] != 1200 or\n                                  case["streams"] != 1):\n        raise TuneError("UDP 测试必须指定速率和 1200 字节载荷。")\n    if case.get("algorithm") not in ("", "bbr", "cubic"):\n        raise TuneError("算法标签格式错误。")\n    if case["kind"] == "tcp" and (case["payload_bytes"] or case["bitrate_bps"]):\n        raise TuneError("TCP 描述不得包含 UDP 速率或载荷。")\n    if case["kind"] in ("ping", "udp") and case["algorithm"]:\n        raise TuneError("ICMP/UDP 描述不得指定 TCP 拥塞算法。")\n    if case["kind"] == "ping" and not (32 <= case["payload_bytes"] <= 1472 and\n            case["direction"] == "download" and case["streams"] == 1 and\n            case["seconds"] == 5 and case["omit"] == 0 and case["bitrate_bps"] == 0):\n        raise TuneError("ICMP 描述字段与协议约定不一致。")\n    return case\n\n\ndef validate_result(value, case, session_id):\n    if not isinstance(value, dict) or value.get("protocol") != PROTOCOL or value.get("session_id") != session_id:\n        raise TuneError("测试结果协议或会话不匹配。")\n    for key in ("id", "kind", "family", "direction"):\n        if value.get(key) != case[key] or isinstance(value.get(key), bool):\n            raise TuneError("测试结果与已下发任务不匹配。")\n    if not isinstance(value.get("success"), bool):\n        raise TuneError("测试成功标记必须为布尔值。")\n    error = value.get("error", "")\n    if not isinstance(error, str) or len(error.encode("utf-8")) > 4096:\n        raise TuneError("测试错误文本超过上限。")\n    # 只复制协议字段。phase、streams、algorithm、服务端证据等字段必须由已下发\n    # 的 Case 和本机观测补充，绝不能由客户端提交的同名字段覆盖。\n    result = {key: copy.deepcopy(value[key]) for key in\n              ("protocol", "session_id", "id", "kind", "family", "direction", "success", "error",\n               "ping", "iperf") if key in value}\n    if not result["success"]:\n        return result\n    if case["kind"] == "ping":\n        metric = result.get("ping")\n        if not isinstance(metric, dict):\n            raise TuneError("ping 结果缺少统计。")\n        sent = integer(metric.get("sent"), "ping 已发送", 1, 60)\n        received = integer(metric.get("received"), "ping 已收到", 0, sent)\n        samples = metric.get("samples_ms")\n        if not isinstance(samples, list) or len(samples) != received or sent != case["count"]:\n            raise TuneError("ping 样本数量不一致。")\n        for sample in samples:\n            finite(sample, "RTT 样本", 0, 60_000)\n        finite(metric.get("loss_percent"), "ping 丢包率", 0, 100)\n        for key in ("min_ms", "mean_ms", "p95_ms", "max_ms"):\n            finite(metric.get(key), "ping " + key, 0, 60_000)\n        if abs(metric["loss_percent"] - (sent - received) * 100 / sent) > 0.05:\n            raise TuneError("ping 丢包率与包计数不一致。")\n        if received == 0:\n            raise TuneError("ping 没有有效 RTT 样本。")\n        expected = {"min_ms": min(samples), "mean_ms": statistics.mean(samples),\n                    "p95_ms": percentile(samples, 0.95), "max_ms": max(samples)}\n        if any(abs(metric[key] - amount) > max(0.1, amount * 0.001)\n               for key, amount in expected.items()):\n            raise TuneError("ping 汇总与原始 RTT 样本不一致。")\n    else:\n        metric = result.get("iperf")\n        if not isinstance(metric, dict) or metric.get("protocol") != ("UDP" if case["kind"] == "udp" else "TCP"):\n            raise TuneError("iperf 协议统计不匹配。")\n        finite(metric.get("seconds"), "iperf 时间", 0.1, case["seconds"] + case["omit"] + 30)\n        for key in ("sender_bytes", "receiver_bytes", "sender_bps", "receiver_bps"):\n            finite(metric.get(key), "iperf " + key, 0, 100_000_000_000)\n        if metric["receiver_bytes"] <= 0 or metric["receiver_bps"] <= 0:\n            raise TuneError("iperf 未测得有效接收吞吐。")\n        calculated = metric["receiver_bytes"] * 8 / metric["seconds"]\n        # 两端结束时刻可相差少量时间；超过 10% 的算术偏差不能成为调优依据。\n        if abs(metric["receiver_bps"] - calculated) > max(1000, calculated * 0.10):\n            raise TuneError("iperf 接收字节、时长和吞吐不一致。")\n        for key in ("retransmits", "lost_packets", "packets", "max_rtt_us"):\n            if key in metric and metric[key] is not None:\n                finite(metric[key], "iperf " + key, 0, (1 << 53) - 1)\n        for key in ("jitter_ms", "loss_percent", "local_cpu_percent", "remote_cpu_percent"):\n            if key in metric and metric[key] is not None:\n                finite(metric[key], "iperf " + key, 0, 100 if key == "loss_percent" else\n                       (60_000 if key == "jitter_ms" else 100_000))\n        if case["kind"] == "udp":\n            packets = integer(metric.get("packets"), "UDP 包数量", 1, (1 << 53) - 1)\n            lost = integer(metric.get("lost_packets"), "UDP 丢包数量", 0, packets)\n            if abs(metric["loss_percent"] - lost * 100 / packets) > 0.1:\n                raise TuneError("UDP 丢包率与计数不一致。")\n    return result\n\n\ndef percentile(samples, fraction):\n    if not samples:\n        raise TuneError("缺少 RTT 样本。")\n    ordered = sorted(samples)\n    return ordered[max(0, min(len(ordered) - 1, math.ceil(len(ordered) * fraction) - 1))]\n\n\ndef round_mib(value):\n    return math.ceil(value / MiB) * MiB\n\n\ndef buffer_plan(baseline, results, capacities, devices):\n    """BDP 是链路所需在途字节，socket 上限另给记账余量并受物理 RAM 限制。\n\n    默认和最低阈值沿用当前系统，不根据一次低吞吐无限减小窗口；带宽\n    上限由套餐/家庭宽带输入和实测值共同约束。tcp_mem 的页数阈值保持\n    内核原生内存压力控制，不能把参考脚本的 102 GiB 粘到小内存 VPS。\n    """\n    integer(devices, "设备数", 1, 100)\n    memory = integer(baseline["memory"].get("effective_total", baseline["memory"]["mem_total"]),\n                     "可用物理内存", 64 * MiB)\n    families = {row["family"] for row in results if row.get("kind") in ("tcp", "ping")}\n    rtt_by_family = {}\n    for family in families:\n        rtts = [sample for row in results if row.get("kind") == "ping" and row.get("success") and\n                row["family"] == family for sample in row["ping"]["samples_ms"] if sample > 0]\n        if len(rtts) < 4:\n            raise TuneError("IPv" + str(family) + " RTT 样本不足，不能计算 BDP；原缓冲保持原值。")\n        # 每个家族独立判断。IPv4/IPv6 可有不同而稳定的路由，不能混合后把较慢\n        # 的家族当成异常，也不能让较多的 IPv4 样本掩盖少量较慢的 IPv6 样本。\n        if max(rtts) > max(50, statistics.median(rtts) * 3) or percentile(rtts, 0.95) > 3000:\n            raise TuneError("IPv" + str(family) + " RTT 波动异常，请空载重测。")\n        rtt_by_family[family] = percentile(rtts, 0.95)\n    if not rtt_by_family:\n        raise TuneError("缺少真实链路的 TCP/RTT 样本，未生成固定调优值。")\n    rtt = max(rtt_by_family.values())\n    down = min(finite(capacities["vps_mbps"], "VPS Mbps", 1, 100000),\n               finite(capacities["down_mbps"], "家庭下行 Mbps", 1, 100000)) * 1_000_000\n    up = min(capacities["vps_mbps"], finite(capacities["up_mbps"], "家庭上行 Mbps", 1, 100000)) * 1_000_000\n    bandwidth = max(down, up)\n    bdp = math.ceil(bandwidth * rtt / 8000)\n    # TCP skb 记账/应用读取余量不等于 BDP 本身。采用 1.5 倍起点，复测\n    # 必须证明收益；每 socket 上限最高 32 MiB 和物理 RAM 的 1/16。\n    desired = round_mib(max(2 * MiB, bdp * 1.5))\n    reserve = max(64 * MiB, math.ceil(memory * 0.20))\n    available = baseline["memory"]["mem_available"]\n    # 设备数不是实际连接数：每台设备仅用两个活跃方向作为保守预算起点。节点\n    # 的真实连接数仍可能更多，最终要通过同期内存压力复测，不能承诺十台设备\n    # 各有一个最大 socket 就等于所有业务的内存上限。\n    concurrent_units = devices * 2\n    pool = max(0, min(math.floor(memory * 0.60), available - reserve))\n    memory_cap = max(0, min(32 * MiB, memory // 16, pool // concurrent_units))\n    if memory_cap < MiB:\n        memory_cap = 0  # 没有至少 1 MiB 新预算时不为兜底突破保留量。\n    maximum = min(desired, memory_cap)\n    values = baseline["sysctl"]\n    rmem = parse_triplet(values["net.ipv4.tcp_rmem"])\n    wmem = parse_triplet(values["net.ipv4.tcp_wmem"])\n    # 不为满足新预算而静默降低已有最大值。已有配置超过预算时不再扩大；\n    # 算法候选仍可单独复测，内存保护会拒绝进一步恶化的窗口候选。\n    receive = max(rmem[2], maximum)\n    send = max(wmem[2], maximum)\n    within_budget = max(receive, send) <= memory_cap\n    if not within_budget:\n        receive, send = rmem[2], wmem[2]\n    candidate = {\n        "net.ipv4.tcp_rmem": " ".join(map(str, (rmem[0], rmem[1], receive))),\n        "net.ipv4.tcp_wmem": " ".join(map(str, (wmem[0], wmem[1], send))),\n        # TCP 自动调节上限和 SO_RCVBUF/SO_SNDBUF 的 core 上限是不同\n        # 控制项。core 只按本轮受 RAM 限制的目标扩大，不能用保留下来的\n        # 旧 TCP 巨大上限作为扩大依据；已有超预算 core 也只保留，不缩小。\n        "net.core.rmem_max": str(max(int(values["net.core.rmem_max"]), maximum)) if within_budget\n                             else values["net.core.rmem_max"],\n        "net.core.wmem_max": str(max(int(values["net.core.wmem_max"]), maximum)) if within_budget\n                             else values["net.core.wmem_max"],\n        "net.ipv4.tcp_moderate_rcvbuf": "1" if within_budget\n                                     else values.get("net.ipv4.tcp_moderate_rcvbuf", "1"),\n    }\n    return {"candidate": candidate, "rtt_p95_ms": rtt, "bandwidth_bps": int(bandwidth),\n            "bdp_bytes": bdp, "buffer_bytes": maximum, "memory_cap_bytes": memory_cap,\n            "memory_capped": desired > memory_cap, "devices": devices, "budget_units": concurrent_units,\n            "socket_pool_budget_bytes": pool, "rtt_by_family_ms": rtt_by_family,\n            "paths": {str(family): {"rtt_p95_ms": latency,\n                       "download_bdp_bytes": math.ceil(down * latency / 8000),\n                       "upload_bdp_bytes": math.ceil(up * latency / 8000)}\n                      for family, latency in rtt_by_family.items()},\n            "note": "BDP 是在途数据而非精确 socket 记账大小；受 RAM 约束时不能承诺填满额定链路。"\n                    "设备数只是并发预算起点；socket 缓冲不能由 Swap 承担，tcp_mem 保持原值。"}\n\n\ndef parse_triplet(value):\n    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\\s+[0-9]+\\s+[0-9]+", value.strip()):\n        raise TuneError("当前 TCP 缓冲三元组格式错误。")\n    values = list(map(int, value.split()))\n    if not 0 < values[0] <= values[1] <= values[2] <= (1 << 31) - 1:\n        raise TuneError("当前 TCP 缓冲三元组范围错误。")\n    return values\n\n\ndef swap_plan(baseline, samples, disk_free):\n    """仅根据本轮用户态内存压力与已有 Swap 决定是否补充，不调整旧 Swap。"""\n    if len(samples) < 3:\n        raise TuneError("有效内存压力样本不足，保留现有 Swap；不能声明已测得所需容量。")\n    rows = [baseline["memory"], *samples]\n    total = baseline["memory"].get("effective_total", baseline["memory"]["mem_total"])\n    minimum = min(row["mem_available"] for row in rows)\n    pressure = max(row.get("psi_some_avg10", 0) for row in rows)\n    reserve = max(64 * MiB, math.ceil(total * 0.20))\n    existing = baseline["memory"]["swap_total"]\n    if minimum >= reserve and pressure < 1.0:\n        target = existing\n        reason = "本轮短时测试未提供补充 Swap 的依据，保留现有容量；不能代表长期业务足够。"\n    else:\n        deficit = max(0, reserve - minimum)\n        used = max(row.get("swap_total", existing) - row.get("swap_free", existing) for row in rows)\n        target = min(2 * GiB, max(512 * MiB,\n                     round_mib(used + max(256 * MiB, deficit * 2 + total / 2))))\n        target = max(existing, target)\n        reason = "实测可用内存/PSI 出现压力，按缺口补充用户态 Swap；不以 Swap 代替 socket RAM。"\n    added = max(0, target - existing)\n    if added and baseline["memory"].get("cgroup_swap_max") == 0:\n        raise TuneError("当前 cgroup 禁止 Swap，保留原配置，不在宿主机盲目创建交换文件。")\n    if added and disk_free < added + max(2 * GiB, total):\n        raise TuneError("磁盘余量不足以新增 Swap 并保留系统空间；现有 Swap 未改变。")\n    return {"target_bytes": target, "existing_bytes": existing, "add_bytes": added,\n            "minimum_available_bytes": minimum, "psi_some_avg10": pressure, "reason": reason}\n\n\ndef result_matrix(results):\n    matrix = {}\n    for row in results:\n        if not row.get("success") or row.get("kind") not in CASE_KINDS:\n            raise TuneError("受测矩阵包含失败项，保留原配置。")\n        key = (row["kind"], row["family"], row.get("direction", "download"),\n               row.get("streams", 1), row.get("bitrate_bps", 0),\n               row.get("payload_bytes", 32 if row["kind"] == "ping" else 0))\n        matrix[key] = matrix.get(key, 0) + 1\n    if not matrix:\n        raise TuneError("缺少受测矩阵。")\n    return matrix\n\n\ndef score(results):\n    """按家族/方向/单流四流分别比较，不用多流掩盖单流退化。"""\n    grouped = {}\n    for result in results:\n        if result.get("kind") != "tcp":\n            continue\n        if not result.get("success"):\n            raise TuneError("TCP 测试有失败，不能自动接受候选。")\n        key = (result["family"], result["direction"], result.get("streams", 1))\n        amount = finite(result["iperf"]["receiver_bps"], "TCP 接收吞吐", 0.001, 100_000_000_000)\n        grouped.setdefault(key, []).append(amount)\n    if not grouped:\n        raise TuneError("缺少有效 TCP 吞吐样本。")\n    return {key: statistics.median(values) for key, values in grouped.items()}\n\n\ndef accepts_candidate(before, after, *, minimum_gain=1.08):\n    """任何家族/方向明显回退都拒绝，UDP 和 RTT 也有独立保护门槛。"""\n    try:\n        if result_matrix(before) != result_matrix(after):\n            return False, "复测没有覆盖相同的 TCP、UDP 与 RTT 矩阵，保留原配置。"\n        old, new = score(before), score(after)\n    except (TuneError, KeyError, TypeError, ValueError):\n        return False, "基线或复测缺少有效统计，保留原配置。"\n    if set(old) != set(new):\n        return False, "复测没有覆盖相同的双栈/方向/流数，保留原配置。"\n    ratios = [new[key] / old[key] for key in old]\n    if min(ratios) < 0.90:\n        return False, "至少一项 TCP 吞吐下降超过 10%，回滚候选。"\n    for result in after:\n        if not result.get("success"):\n            return False, "复测有失败，回滚候选。"\n        if result["kind"] == "ping":\n            peers = [row for row in before if row["kind"] == "ping" and row["family"] == result["family"]]\n            if peers and result["ping"]["p95_ms"] > max(row["ping"]["p95_ms"] for row in peers) * 1.20 + 5:\n                return False, "空载 RTT 明显上升，回滚候选。"\n        elif result["kind"] == "udp":\n            peers = [row for row in before if row["kind"] == "udp" and row["family"] == result["family"] and\n                     row["direction"] == result["direction"] and row.get("bitrate_bps") == result.get("bitrate_bps")]\n            if peers and result["iperf"]["loss_percent"] > max(row["iperf"]["loss_percent"] for row in peers) + 1:\n                return False, "UDP 丢包率明显增加，回滚候选。"\n    gain = statistics.geometric_mean(ratios)\n    if gain < minimum_gain:\n        return False, f"综合吞吐收益 {100 * (gain - 1):.1f}% 未达到 {100 * (minimum_gain - 1):.1f}%，保留原配置。"\n    return True, f"复测综合吞吐提高 {100 * (gain - 1):.1f}%，未发现受测家族/方向明显退化。"\n\n\nSOCKET_SHIM_C = r\'\'\'/* 本工具只对子进程的普通 TCP socket 显式选择算法。\n * 不更改 sysctl，不触碰业务进程，不替换内核或删除任何原生功能。\n * 显式 TCP_CONGESTION 能被被动连接继承；最终仍用 ss/iperf 核实实际算法。\n */\n#define _GNU_SOURCE\n#include <dlfcn.h>\n#include <errno.h>\n#include <netinet/in.h>\n#include <netinet/tcp.h>\n#include <stdlib.h>\n#include <string.h>\n#include <sys/socket.h>\n#include <unistd.h>\nint socket(int domain, int type, int protocol) {\n    static int (*real_socket)(int,int,int);\n    if (!real_socket) real_socket = dlsym(RTLD_NEXT, "socket");\n    if (!real_socket) { errno=ENOSYS; return -1; }\n    int fd=real_socket(domain,type,protocol);\n    const char *cc=getenv("REALITY_TUNE_CC");\n    if (fd>=0 && cc && *cc && (domain==AF_INET || domain==AF_INET6)\n        && (type & 0xf)==SOCK_STREAM && (protocol==0 || protocol==IPPROTO_TCP)) {\n        size_t n=strlen(cc);\n        /* Python 调用端只允许当前可用的算法；这里再限制标识字符和长度。 */\n        int valid=n>0 && n<=32;\n        for (size_t i=0; i<n; i++) if (!((cc[i]>=\'a\' && cc[i]<=\'z\') ||\n            (cc[i]>=\'0\' && cc[i]<=\'9\') || cc[i]==\'_\' || cc[i]==\'-\')) valid=0;\n        if (!valid || setsockopt(fd,IPPROTO_TCP,TCP_CONGESTION,cc,(socklen_t)n)<0) {\n            int saved=valid ? errno : EINVAL; close(fd); errno=saved; return -1;\n        }\n    }\n    return fd;\n}\n\'\'\'\n\n\ndef private_json(path, value):\n    """同目录原子写入并 fsync；文件/目录只让 root 访问。"""\n    path = Path(path)\n    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)\n    if path.is_symlink() or (path.exists() and not path.is_file()):\n        raise TuneError("私有测试文件不是普通文件，未覆盖其他路径。")\n    descriptor, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)\n    try:\n        os.fchmod(descriptor, 0o600)\n        with os.fdopen(descriptor, "wb") as output:\n            output.write(canonical(value) + b"\\n")\n            output.flush()\n            os.fsync(output.fileno())\n        os.replace(temporary, path)\n        if hasattr(os, "O_DIRECTORY"):\n            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)\n            try:\n                os.fsync(directory)\n            finally:\n                os.close(directory)\n    finally:\n        if os.path.exists(temporary):\n            os.unlink(temporary)\n\n\ndef memory_stats(root=Path("/")):\n    values = {}\n    for line in (root / "proc/meminfo").read_text("utf-8").splitlines():\n        match = re.fullmatch(r"([A-Za-z_()]+):\\s+([0-9]+)\\s+kB", line)\n        if match:\n            values[match.group(1)] = int(match.group(2)) * 1024\n    if "MemTotal" not in values or "MemAvailable" not in values:\n        raise TuneError("内核没有提供 MemAvailable，不能按内存压力分配 Swap。")\n    row = {"mem_total": values["MemTotal"], "mem_available": values["MemAvailable"],\n           "swap_total": values.get("SwapTotal", 0), "swap_free": values.get("SwapFree", 0),\n           "psi_some_avg10": 0.0, "psi_full_avg10": 0.0}\n    psi = root / "proc/pressure/memory"\n    if psi.is_file():\n        for line in psi.read_text("ascii").splitlines():\n            match = re.match(r"(some|full)\\s+avg10=([0-9.]+)", line)\n            if match:\n                row["psi_" + match.group(1) + "_avg10"] = float(match.group(2))\n    # 某些容器展示宿主机 MemTotal；将 cgroup v2 的实际配额纳入预算。KVM VPS\n    # 没有较小配额时沿用原值。此处只读，不更改 cgroup 或宿主机限制。\n    row["effective_total"] = row["mem_total"]\n    cgroup = root / "proc/self/cgroup"\n    if cgroup.is_file():\n        for line in cgroup.read_text("utf-8").splitlines():\n            if not line.startswith("0::"):\n                continue\n            relative = line[3:].lstrip("/")\n            if any(piece in (".", "..") for piece in relative.split("/")):\n                raise TuneError("cgroup 路径异常，未使用宿主机 RAM 计算预算。")\n            folder = root / "sys/fs/cgroup" / relative\n            for name in ("memory.max", "memory.swap.max"):\n                path = folder / name\n                if path.is_file():\n                    text = path.read_text("ascii").strip()\n                    if text != "max" and text.isdecimal():\n                        amount = int(text)\n                        if name == "memory.max":\n                            row["effective_total"] = min(row["mem_total"], amount)\n                            current = folder / "memory.current"\n                            if current.is_file():\n                                used = int(current.read_text("ascii").strip())\n                                row["mem_available"] = min(row["mem_available"], max(0, amount - used))\n                        else:\n                            row["cgroup_swap_max"] = amount\n    return row\n\n\nclass NativeBackend:\n    """原生命令和私有临时子进程；可注入 runner 供不连接 VPS 的测试。"""\n\n    def __init__(self, deployment, folder):\n        self.deployment, self.folder = deployment, Path(folder)\n        self.root = deployment.paths.root\n        self.process = None\n        self.current_case = None\n        self.samples = []\n        self.algorithms = set()\n        self.child_output = None\n        self.shim = None\n        self.stop_sample = threading.Event()\n        self.sample_thread = None\n        self.sample_failures = 0\n        self.expected_algorithm = None\n        self.guard = None\n        self.status = None\n\n    def call(self, command, *, check=True, timeout=20):\n        return self.deployment.run(command, check=check, quiet=True, timeout=timeout)\n\n    def get_sysctl(self, key):\n        if key not in SYSCTL_KEYS:\n            raise TuneError("未知 sysctl 键，未运行命令。")\n        return " ".join(self.call(["sysctl", "-n", key]).stdout.split())\n\n    def baseline(self):\n        available = self.call(["sysctl", "-n", "net.ipv4.tcp_available_congestion_control"]).stdout.split()\n        if any(not re.fullmatch(r"[a-z0-9_-]{1,32}", item) for item in available):\n            raise TuneError("可用算法列表不兼容。")\n        values = {key: self.get_sysctl(key) for key in SYSCTL_KEYS}\n        parse_triplet(values["net.ipv4.tcp_rmem"])\n        parse_triplet(values["net.ipv4.tcp_wmem"])\n        qdiscs = self.call(["tc", "-j", "qdisc", "show"], check=False)\n        try:\n            actual_qdisc = json.loads(qdiscs.stdout) if qdiscs.returncode == 0 else []\n        except ValueError:\n            actual_qdisc = []\n        return {"kernel": self.call(["uname", "-r"]).stdout.strip(), "available_algorithms": available,\n                "sysctl": values, "memory": memory_stats(self.root), "actual_qdisc": actual_qdisc}\n\n    def compile_shim(self, available):\n        compiler = shutil.which("cc") or shutil.which("gcc")\n        if not compiler:\n            return False\n        source, target = self.folder / "tcp-socket.c", self.folder / "tcp-socket.so"\n        source.write_text(SOCKET_SHIM_C, "utf-8")\n        source.chmod(0o600)\n        result = self.call([compiler, "-shared", "-fPIC", "-O2", "-Wall", "-Wextra", "-Werror",\n                            "-o", str(target), str(source), "-ldl"], check=False)\n        if result.returncode != 0 or not target.is_file():\n            return False\n        target.chmod(0o700)\n        # 不启动网络服务：普通 socket 的 getsockopt 先证明显式选择生效。\n        script = "import socket; s=socket.socket(); print(s.getsockopt(socket.IPPROTO_TCP,socket.TCP_CONGESTION,32).split(b\'\\\\0\')[0].decode())"\n        for algorithm in available:\n            if algorithm not in ("bbr", "cubic"):\n                continue\n            env = dict(os.environ, LD_PRELOAD=str(target), REALITY_TUNE_CC=algorithm)\n            checked = subprocess.run(["python3", "-B", "-c", script], env=env, text=True,\n                                     capture_output=True, timeout=10)\n            if checked.returncode or checked.stdout.strip() != algorithm:\n                return False\n        self.shim = target\n        return True\n\n    def addresses(self):\n        rows = json.loads(self.call(["ip", "-j", "address", "show"]).stdout)\n        result = []\n        for interface in rows:\n            if "UP" not in interface.get("flags", []):\n                continue\n            for info in interface.get("addr_info", []):\n                try:\n                    address = ipaddress.ip_address(info.get("local", ""))\n                except ValueError:\n                    continue\n                if address.is_global and not info.get("temporary") and str(address) not in result:\n                    result.append(str(address))\n        return sorted(result, key=lambda text: (ipaddress.ip_address(text).version, text))\n\n    def choose_port(self, family):\n        kind = socket.AF_INET6 if family == 6 else socket.AF_INET\n        with socket.socket(kind, socket.SOCK_STREAM) as listener:\n            if family == 6:\n                listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)\n            listener.bind(("::" if family == 6 else "0.0.0.0", 0))\n            return listener.getsockname()[1]\n\n    def begin_sampling(self):\n        self.stop_sample.clear()\n\n        def sample():\n            while not self.stop_sample.wait(1):\n                try:\n                    self.samples.append(memory_stats(self.root))\n                    process, case = self.process, self.current_case\n                    if process and case and case["kind"] == "tcp":\n                        found = self.call(["ss", "-tinp", "( sport = :" + str(case["port"]) + " )"], check=False)\n                        owned = False\n                        for line in found.stdout.splitlines():\n                            if "pid=" in line:\n                                owned = re.search(r"\\bpid=" + str(process.pid) + r"\\b", line) is not None\n                            elif owned:\n                                match = re.match(r"\\s*([a-z0-9_-]+)\\s+wscale:", line)\n                                if match:\n                                    self.algorithms.add(match.group(1))\n                except (OSError, ValueError, TuneError, subprocess.SubprocessError, RuntimeError):\n                    # 不把缺失样本当成「没有压力」。最终内存保护/Swap 规划会\n                    # 检查失败计数，不能在读数失效时自动保存候选。\n                    self.sample_failures += 1\n\n        self.sample_thread = threading.Thread(target=sample, name="network-tune-sampler", daemon=True)\n        self.sample_thread.start()\n\n    def prepare(self, case):\n        case["port"] = self.choose_port(case["family"])\n        if self.status:\n            self.status(copy.deepcopy(case))\n        if case["kind"] == "ping":\n            return\n        self.finish_process()\n        self.current_case = copy.deepcopy(case)\n        self.algorithms = set()\n        stdout_path = self.folder / (case["id"] + "-server.json")\n        stderr_path = self.folder / (case["id"] + "-server.err")\n        self.child_output = stdout_path\n        env = dict(os.environ)\n        if case["kind"] == "tcp" and self.shim and case["algorithm"]:\n            env.update(LD_PRELOAD=str(self.shim), REALITY_TUNE_CC=case["algorithm"])\n        with stdout_path.open("wb") as output, stderr_path.open("wb") as error:\n            stdout_path.chmod(0o600)\n            stderr_path.chmod(0o600)\n            # prctl 的 parent-death signal 由新 Python 子进程设置后 exec iperf，\n            # 不使用多线程父进程中的 preexec_fn。即使主程序在登记 PID 前被\n            # SIGKILL，临时 iperf 仍随父进程退出，不遗留后台测速服务。\n            wrapper = ("import ctypes,os,sys; p=int(sys.argv[1]); "\n                       "c=ctypes.CDLL(None,use_errno=True); "\n                       "ok=c.prctl(1,15,0,0,0)==0 and os.getppid()==p; "\n                       "sys.exit(70) if not ok else os.execvp(sys.argv[2],sys.argv[2:])")\n            command = ["python3", "-B", "-c", wrapper, str(os.getpid()), "iperf3", "-s", "-1",\n                       "-p", str(case["port"]), "-B", case["address"], "-J", "--forceflush",\n                       "-6" if case["family"] == 6 else "-4"]\n            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,\n                stdout=output, stderr=error, env=env, start_new_session=True)\n        if self.guard:\n            self.guard.track_child(self.process.pid)\n        deadline = time.monotonic() + 5\n        while time.monotonic() < deadline:\n            if self.process.poll() is not None:\n                raise TuneError("临时 iperf 服务启动失败，未改变全机算法。")\n            listen = self.call(["ss", "-H", "-lntp", "-6" if case["family"] == 6 else "-4"], check=False)\n            if any(re.search(r"\\bpid=" + str(self.process.pid) + r"\\b", row) and\n                   re.search(r":" + str(case["port"]) + r"\\s", row) for row in listen.stdout.splitlines()):\n                return\n            time.sleep(0.05)\n        raise TuneError("没有确认临时 iperf 监听，未向客户端下发测试。")\n\n    def complete(self, result):\n        if self.current_case and self.process:\n            case = self.current_case\n            try:\n                self.process.wait(timeout=5 if result.get("success") else 0.1)\n            except subprocess.TimeoutExpired:\n                self.finish_process()\n                result["success"] = False\n                result["error"] = "服务端未按期结束，结果不可用于调优。"\n            if self.child_output and self.child_output.is_file() and self.child_output.stat().st_size <= MAX_BODY:\n                try:\n                    server = json.loads(self.child_output.read_text("utf-8"))\n                    end = server.get("end", {})\n                    name = ("sender_tcp_congestion" if case["direction"] == "download"\n                            else "receiver_tcp_congestion")\n                    # 另一个字段表示 Windows 对端算法，不能混入 VPS 的证据。\n                    if isinstance(end.get(name), str):\n                        self.algorithms.add(end[name])\n                    if server.get("error") or not isinstance(end, dict):\n                        raise TuneError("服务端 iperf 结果不可用。")\n                    role = "sender" if case["direction"] == "download" else "receiver"\n                    # 服务端 reverse 模式的 sum_received 可能只是零值占位，\n                    # 而客户端已交换到真实接收统计。只核验 VPS 本地角色：\n                    # download=sum_sent，upload=sum_received；不能强求两个\n                    # 端点的服务端 JSON 都有有效 sum_received。\n                    local = end.get("sum_sent" if role == "sender" else "sum_received")\n                    if isinstance(local, dict) and "bits_per_second" in local:\n                        actual = finite(local["bits_per_second"], "本机吞吐", 0.001,\n                                        100_000_000_000)\n                        submitted = result.get("iperf", {}).get(role + "_bps", 0)\n                        if result.get("success") and abs(actual - submitted) > max(1000, actual * 0.10):\n                            raise TuneError("两端同一角色的吞吐统计不一致。")\n                        result["server_local_bps"] = actual\n                        result["server_local_role"] = role\n                    else:\n                        raise TuneError("服务端没有有效的本地角色统计。")\n                    result["server_result_verified"] = True\n                except (TuneError, ValueError, KeyError, TypeError, AttributeError):\n                    result["success"] = False\n                    result["error"] = "两端 iperf 统计无法核实，结果不可用于调优。"\n                    result["server_result_verified"] = False\n            else:\n                result["success"] = False\n                result["error"] = "服务端 iperf 统计缺失，结果不可用于调优。"\n            result["server_algorithms"] = sorted(self.algorithms)\n            expected = case["algorithm"] or self.expected_algorithm\n            result["algorithm_verified"] = bool(expected) and self.algorithms == {expected}\n        self.finish_process()\n        return result\n\n    def finish_process(self):\n        process, self.process = self.process, None\n        if process and process.poll() is None:\n            process.terminate()\n            try:\n                process.wait(timeout=3)\n            except subprocess.TimeoutExpired:\n                process.kill()\n                process.wait(timeout=3)\n        if process and self.guard:\n            try:\n                self.guard.untrack_child(process.pid)\n            except TuneError:\n                # 看门狗到期后账本可能已恢复，进程仍须完成准确清理。\n                pass\n        self.current_case = None\n\n    def close(self):\n        self.stop_sample.set()\n        if self.sample_thread:\n            self.sample_thread.join(timeout=3)\n        self.finish_process()\n\n\nclass SessionController:\n    """服务端决定测试参数；客户端只能完成当前任务或取消。"""\n\n    def __init__(self, backend, *, clock=time.time, lifetime=MAX_SESSION_SECONDS):\n        self.backend, self.clock = backend, clock\n        self.secret, self.session_id = secrets.token_bytes(32), secrets.token_hex(16)\n        self.auth = Authenticator(self.secret, self.session_id, clock=clock, lifetime=lifetime)\n        self.condition = threading.Condition()\n        self.client = None\n        self.client_peer = None\n        self.queue, self.active = [], None\n        self.results, self.result_hashes = {}, {}\n        self.finished = False\n        self.aborted = False\n        self.failure = None\n        self.summary = {}\n        self.active_deadline = None\n        self.preparing = False\n        self.done_delivered = threading.Event()\n\n    def bootstrap(self, endpoints):\n        return base64.urlsafe_b64encode(canonical({"protocol": PROTOCOL, "session_id": self.session_id,\n            "secret": self.secret.hex(), "endpoints": endpoints, "expires_unix": int(self.auth.expires)})).rstrip(b"=").decode()\n\n    def join(self, value, peer):\n        if (not isinstance(value, dict) or value.get("protocol") != PROTOCOL or\n                value.get("session_id") != self.session_id or not isinstance(value.get("client"), dict)):\n            raise TuneError("客户端协议不匹配。")\n        client = value["client"]\n        if (client.get("platform") != "windows" or not isinstance(client.get("iperf_version"), str) or\n                not client["iperf_version"] or len(client["iperf_version"]) > 512 or\n                not isinstance(client.get("ipv4"), bool) or not isinstance(client.get("ipv6"), bool) or\n                client.get("direct_confirmed") is not True):\n            raise TuneError("客户端工具或直连状态未确认。")\n        with self.condition:\n            if self.client is not None and (self.client != client or self.client_peer != peer):\n                raise TuneError("会话已绑定另一客户端，拒绝重新绑定。")\n            self.client, self.client_peer = copy.deepcopy(client), peer\n            self.condition.notify_all()\n        return {"ok": True, "protocol": PROTOCOL, "session_id": self.session_id}\n\n    def next(self):\n        with self.condition:\n            if not self.client:\n                raise TuneError("请先完成已认证的客户端登记。")\n            if self.aborted or self.failure:\n                return {"state": "error", "message": self.failure or "测试已取消。"}\n            if self.finished:\n                return {"state": "done", "summary": self.summary}\n            # 测试服务由持久的 run_phase 协调线程准备。Linux PDEATHSIG 绑定的\n            # 「父亲」是创建子进程的线程；若在短命 HTTP 线程 Popen，响应结束\n            # 会让 iperf 被误杀，不能把 prepare 放在 next 的 HTTP 调用栈。\n            if self.active:\n                return {"state": "case", "case": copy.deepcopy(self.active)}\n            return {"state": "wait", "retry_after_ms": 1000}\n\n    def submit(self, value):\n        with self.condition:\n            if not isinstance(value, dict):\n                raise TuneError("结果必须为对象。")\n            task_id = value.get("id")\n            value_hash = digest(canonical(value))\n            if task_id in self.result_hashes:\n                if self.result_hashes[task_id] != value_hash:\n                    raise TuneError("同一任务重复上报了不同结果，未继续。")\n                return {"ok": True, "duplicate": True}\n            if self.active is None or task_id != self.active["id"]:\n                raise TuneError("结果不是当前已下发任务。")\n            result = validate_result(value, self.active, self.session_id)\n            result.update(phase=self.active["phase"], streams=self.active["streams"],\n                          bitrate_bps=self.active["bitrate_bps"], algorithm=self.active["algorithm"],\n                          payload_bytes=self.active["payload_bytes"], case_seconds=self.active["seconds"],\n                          case_omit=self.active["omit"], server_address=self.active["address"],\n                          server_port=self.active["port"])\n            result = self.backend.complete(result)\n            self.results[task_id], self.result_hashes[task_id] = result, value_hash\n            self.active = None\n            self.active_deadline = None\n            self.condition.notify_all()\n        return {"ok": True}\n\n    def run_phase(self, cases, *, timeout=15 * 60):\n        ids = [case["id"] for case in cases]\n        if len(set(ids)) != len(ids):\n            raise TuneError("本轮任务 ID 重复。")\n        with self.condition:\n            if self.active or self.queue or self.preparing:\n                raise TuneError("上一阶段尚未结束，不能覆盖任务。")\n            if any(task_id in self.results for task_id in ids):\n                raise TuneError("任务 ID 已经完成，不能再次使用。")\n            self.queue = [validate_case(case) for case in cases]\n            self.condition.notify_all()\n            deadline = time.monotonic() + timeout\n        while True:\n            with self.condition:\n                if not self.queue:\n                    break\n                if self.aborted or self.failure or self.clock() > self.auth.expires:\n                    raise TuneError(self.failure or "测试取消或一次性会话到期。")\n                active = self.queue.pop(0)\n                self.preparing = True\n            try:\n                # 本方法的线程从准备开始一直活到结果收齐，确保 PR_SET_PDEATHSIG\n                # 不会因某个 HTTP 请求线程正常结束而杀掉待测监听。\n                self.backend.prepare(active)\n            except Exception:\n                with self.condition:\n                    self.preparing = False\n                    self.failure = "临时测试服务准备失败，未下发错误参数。"\n                    self.condition.notify_all()\n                raise TuneError(self.failure) from None\n            with self.condition:\n                self.preparing = False\n                if self.aborted or self.failure or self.clock() > self.auth.expires:\n                    raise TuneError(self.failure or "测试取消或一次性会话到期。")\n                self.active = active\n                self.active_deadline = time.monotonic() + (active["count"] * 2 + 30\n                        if active["kind"] == "ping" else active["seconds"] + active["omit"] + 45)\n                self.condition.notify_all()\n                while self.active:\n                    if self.aborted or self.failure or self.clock() > self.auth.expires:\n                        raise TuneError(self.failure or "测试取消或一次性会话到期。")\n                    if time.monotonic() > deadline or time.monotonic() > self.active_deadline:\n                        raise TuneError("客户端测试超时，原配置/候选将保持或回滚。")\n                    self.condition.wait(timeout=1)\n        return [copy.deepcopy(self.results[task_id]) for task_id in ids]\n\n    def abort(self, value=None):\n        with self.condition:\n            self.aborted = True\n            self.condition.notify_all()\n        return {"ok": True}\n\n    def done(self, summary):\n        with self.condition:\n            self.summary = copy.deepcopy(summary)\n            self.finished = True\n            self.condition.notify_all()\n\n\nclass ControlHandler(BaseHTTPRequestHandler):\n    """只接受小型 JSON 和四条固定路径；不把请求体、签名或 secret 写日志。"""\n    server_version = "Network-Tune"\n    sys_version = ""\n    protocol_version = "HTTP/1.0"\n\n    def log_message(self, *_):\n        pass\n\n    def setup(self):\n        self.request.settimeout(10)\n        super().setup()\n\n    def do_GET(self):\n        self.handle_api()\n\n    def do_POST(self):\n        self.handle_api()\n\n    def handle_api(self):\n        controller = self.server.controller\n        status, nonce = 200, self.headers.get("X-RT-Nonce", "")\n        try:\n            raw_length = self.headers.get("Content-Length", "0")\n            if not re.fullmatch(r"0|[1-9][0-9]{0,7}", raw_length) or int(raw_length) > MAX_BODY:\n                raise TuneError("控制请求体超过上限。")\n            if self.headers.get("Transfer-Encoding"):\n                raise TuneError("不接受分块控制请求。")\n            deadline = time.monotonic() + 10\n            chunks, remaining = [], int(raw_length)\n            while remaining:\n                budget = deadline - time.monotonic()\n                if budget <= 0:\n                    raise TuneError("控制请求整体读取超时。")\n                if hasattr(self, "request"):\n                    self.request.settimeout(budget)\n                reader = getattr(self.rfile, "read1", self.rfile.read)\n                chunk = reader(min(65536, remaining))\n                if not chunk:\n                    break\n                chunks.append(chunk)\n                remaining -= len(chunk)\n            body = b"".join(chunks)\n            if len(body) != int(raw_length):\n                raise TuneError("控制请求体未完整到达。")\n            nonce = controller.auth.verify(self.command, self.path, self.headers, body)\n            if self.command == "GET" and self.path == "/api/v1/next" and not body:\n                output = controller.next()\n            elif self.command == "POST" and self.path != "/api/v1/next":\n                value = json.loads(body.decode("utf-8"))\n                if not isinstance(value, dict):\n                    raise TuneError("控制 JSON 顶层必须是对象。")\n                if self.path == "/api/v1/join":\n                    output = controller.join(value, self.client_address[0])\n                elif self.path == "/api/v1/result":\n                    output = controller.submit(value)\n                elif self.path == "/api/v1/abort":\n                    if value.get("protocol") != PROTOCOL or value.get("session_id") != controller.session_id:\n                        raise TuneError("取消请求不是当前会话。")\n                    output = controller.abort(value)\n                else:\n                    raise TuneError("控制方法与路径不匹配。")\n            else:\n                raise TuneError("控制方法与路径不匹配。")\n            output = dict(output, protocol=PROTOCOL, session_id=controller.session_id)\n        except (TuneError, ValueError, UnicodeError, RecursionError) as error:\n            status = 409 if isinstance(error, TuneError) else 400\n            output = {"protocol": PROTOCOL, "session_id": controller.session_id, "state": "error",\n                      "message": str(error) if isinstance(error, TuneError) else "控制 JSON 无效。"}\n        except (OSError, KeyError, TypeError):\n            status = 500\n            output = {"state": "error", "message": "控制请求处理失败，未输出原始请求。"}\n        payload, stamp = canonical(output), int(controller.clock())\n        self.send_response(status)\n        self.send_header("Content-Type", "application/json; charset=utf-8")\n        self.send_header("Content-Length", str(len(payload)))\n        self.send_header("Cache-Control", "no-store")\n        self.send_header("X-RT-Time", str(stamp))\n        if HEX32.fullmatch(nonce):\n            self.send_header("X-RT-Nonce", nonce)\n            self.send_header("X-RT-Signature", response_signature(controller.secret, nonce, status, stamp, payload))\n        self.end_headers()\n        self.wfile.write(payload)\n        self.wfile.flush()\n        if status == 200 and output.get("state") == "done":\n            controller.done_delivered.set()\n\n\nclass ControlServer(ThreadingHTTPServer):\n    daemon_threads = True\n    block_on_close = False\n    request_queue_size = 16\n\n    def __init__(self, family, port, controller):\n        self.address_family = socket.AF_INET6 if family == 6 else socket.AF_INET\n        self.controller = controller\n        self.capacity = threading.BoundedSemaphore(16)\n        self.connections = set()\n        self.connection_lock = threading.Lock()\n        super().__init__(("::" if family == 6 else "0.0.0.0", port), ControlHandler, bind_and_activate=False)\n        if family == 6:\n            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)\n        self.server_bind()\n        self.server_activate()\n\n    def process_request(self, request, client_address):\n        if not self.capacity.acquire(blocking=False):\n            self.shutdown_request(request)\n            return\n        try:\n            super().process_request(request, client_address)\n        except Exception:\n            self.capacity.release()\n            raise\n\n    def process_request_thread(self, request, client_address):\n        try:\n            super().process_request_thread(request, client_address)\n        finally:\n            self.capacity.release()\n\n    def get_request(self):\n        request, address = super().get_request()\n        with self.connection_lock:\n            self.connections.add(request)\n        return request, address\n\n    def shutdown_request(self, request):\n        try:\n            super().shutdown_request(request)\n        finally:\n            with self.connection_lock:\n                self.connections.discard(request)\n\n    def close_connections(self):\n        """关闭本轮已经接受的 socket，清理时不只关闭新连接的 listener。"""\n        with self.connection_lock:\n            current = tuple(self.connections)\n        for request in current:\n            try:\n                request.shutdown(socket.SHUT_RDWR)\n            except OSError:\n                pass\n\n\ndef process_start(pid, root=Path("/")):\n    """PID 加 /proc 的 starttime 一起识别，防止 PID 重用后误杀业务进程。"""\n    try:\n        text = (root / "proc" / str(pid) / "stat").read_text("ascii")\n        # comm 字段可以含空格和括号，不能直接对整行 split。\n        fields = text[text.rfind(")") + 2:].split()\n        # zombie 已没有可运行的代码或活动 listener，不能因为尚待父进程\n        # waitpid 就把它误报成清理失败；看门狗也应把 zombie 父进程视为死亡。\n        return None if fields[0] in ("Z", "X") else fields[19]\n    except (OSError, IndexError):\n        return None\n\n\ndef sysctl_value(key, value):\n    """允许恢复原值，但仅写入显式 allowlist 中的原生参数。"""\n    if key not in SYSCTL_KEYS or not isinstance(value, str):\n        raise TuneError("sysctl 候选包含未知字段。")\n    value = " ".join(value.split())\n    if key in ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem"):\n        parse_triplet(value)\n    elif key in ("net.ipv4.tcp_congestion_control", "net.core.default_qdisc"):\n        if not re.fullmatch(r"[a-z0-9_-]{1,32}", value):\n            raise TuneError("sysctl 算法/队列标识无效。")\n    elif not value.isdecimal() or int(value) > (1 << 31) - 1:\n        raise TuneError("sysctl 数值无效。")\n    return value\n\n\ndef safe_directory(path, mode=0o700):\n    """检查祖先目录，拒绝沿符号链接创建私有账本/临时文件。"""\n    path = Path(path)\n    for ancestor in (*reversed(path.parents), path):\n        if ancestor.is_symlink() or (ancestor.exists() and not ancestor.is_dir()):\n            raise TuneError("私有测试目录存在符号链接或非目录，未写入。")\n    path.mkdir(parents=True, exist_ok=True, mode=mode)\n    path.chmod(mode)\n    return path\n\n\ndef file_version(path, maximum=1024 * 1024):\n    """在同一 fd 上获取字节与元数据，再复核路径仍指向同一版本。"""\n    path = Path(path)\n    if any(ancestor.is_symlink() for ancestor in (*path.parents, path)):\n        raise TuneError("配置路径含符号链接，停止使用快照。")\n    if not path.exists():\n        return None, None, None\n    if not path.is_file():\n        raise TuneError("配置目标不是普通文件。")\n    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))\n    with os.fdopen(descriptor, "rb") as source:\n        before = os.fstat(source.fileno())\n        body = source.read(maximum + 1)\n        after = os.fstat(source.fileno())\n    latest = path.stat()\n    signature = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,\n                               stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)\n    if signature(before) != signature(after) or signature(after) != signature(latest):\n        raise TuneError("配置文件在读取过程中变化，停止使用不一致快照。")\n    if len(body) > maximum:\n        raise TuneError("配置文件过大，停止自动合并。")\n    return body, after, (digest(body), *signature(after))\n\n\ndef atomic_bytes(path, value, *, mode=0o600, uid=None, gid=None):\n    path = Path(path)\n    if any(ancestor.is_symlink() for ancestor in path.parents):\n        raise TuneError("配置祖先目录含符号链接，未写入。")\n    if path.is_symlink() or (path.exists() and not path.is_file()):\n        raise TuneError("配置目标不是普通文件，未覆盖。")\n    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)\n    try:\n        os.fchmod(fd, mode)\n        if uid is not None and hasattr(os, "fchown"):\n            os.fchown(fd, uid, gid)\n        with os.fdopen(fd, "wb") as output:\n            output.write(value)\n            output.flush()\n            os.fsync(output.fileno())\n        os.replace(name, path)\n        if hasattr(os, "O_DIRECTORY"):\n            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)\n            try:\n                os.fsync(fd)\n            finally:\n                os.close(fd)\n    finally:\n        if os.path.exists(name):\n            os.unlink(name)\n\n\n# 独立看门狗只执行本工具固定的恢复逻辑，不接收客户端命令。它不继承 SSH\n# 会话或终端：父进程被 SIGKILL、SSH 断线、心跳停滞或 45 分钟到期时，仍能\n# 按「当前值等于本轮候选」恢复。发现管理员新值时保留新值并记为未覆盖。\n# 以下源码随安装器公开，避免依赖不可审查的后台二进制。\nWATCHDOG_SOURCE = r\'\'\'\nimport base64,fcntl,hashlib,json,os,pathlib,re,shutil,signal,stat,subprocess,sys,tempfile,time\nfolder=pathlib.Path(sys.argv[1])\nroot=pathlib.Path(sys.argv[2])\nexpected=root/"run/reality-site"\nif folder.is_symlink() or folder.parent.resolve()!=expected.resolve() or not folder.name.startswith("network-tune-"):\n    raise SystemExit(70)\nif folder.stat().st_uid!=os.getuid() or stat.S_IMODE(folder.stat().st_mode)&0o077:\n    raise SystemExit(70)\njournal=folder/"transaction.json"\nheartbeat=folder/"heartbeat"\nlock=folder/"transaction.lock"\nallowed={"net.ipv4.tcp_congestion_control","net.core.default_qdisc","net.ipv4.tcp_rmem",\n         "net.ipv4.tcp_wmem","net.core.rmem_max","net.core.wmem_max",\n         "net.ipv4.tcp_moderate_rcvbuf","net.ipv4.tcp_slow_start_after_idle","vm.swappiness"}\ndef read():\n    if journal.is_symlink() or journal.stat().st_size>2097152:\n        raise ValueError("journal")\n    return json.loads(journal.read_text("utf-8"))\ndef atomic(path,body,mode=0o600,uid=None,gid=None):\n    if any(p.is_symlink() for p in (*path.parents,path)) or (path.exists() and not path.is_file()):\n        return False\n    fd,name=tempfile.mkstemp(prefix="."+path.name+".",dir=path.parent)\n    try:\n        os.fchmod(fd,mode)\n        if uid is not None:\n            os.fchown(fd,uid,gid)\n        with os.fdopen(fd,"wb") as out:\n            out.write(body);out.flush();os.fsync(out.fileno())\n        os.replace(name,path)\n        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)\n        try:os.fsync(fd)\n        finally:os.close(fd)\n        return True\n    finally:\n        if os.path.exists(name):os.unlink(name)\ndef start(pid):\n    try:\n        text=(root/"proc"/str(pid)/"stat").read_text("ascii")\n        fields=text[text.rfind(")")+2:].split()\n        return None if fields[0] in ("Z","X") else fields[19]\n    except (OSError,IndexError):return None\ndef command(args):\n    return subprocess.run(args,capture_output=True,text=True,timeout=10,\n                          env=dict(os.environ,LC_ALL="C"))\ndef recover(data):\n    outcomes=[]\n    if data.get("status") not in ("committed","closed") and not data.get("network_committed"):\n        for entry in reversed(data.get("files",[])):\n            try:\n                path=pathlib.Path(entry["path"])\n                if path!=root/"etc/sysctl.d/99-bbr-direct.conf":\n                    outcomes.append({"file":"invalid","restored":False});continue\n                if any(p.is_symlink() for p in (*path.parents,path)) or not path.is_file():\n                    outcomes.append({"file":str(path),"restored":False});continue\n                current=path.read_bytes()\n                if hashlib.sha256(current).hexdigest()!=entry["after_sha256"]:\n                    outcomes.append({"file":str(path),"external_change":True});continue\n                if entry["before_b64"] is None:\n                    path.unlink()\n                    restored=not path.exists()\n                else:\n                    original=base64.b64decode(entry["before_b64"])\n                    restored=atomic(path,original,entry["mode"],entry["uid"],entry["gid"])\n                    restored=restored and path.is_file() and path.read_bytes()==original\n                outcomes.append({"file":str(path),"restored":restored})\n            except (OSError,ValueError,KeyError,TypeError):\n                # 某个配置恢复失败不能阻断所有内核参数恢复。\n                outcomes.append({"file":entry.get("path","invalid"),"restored":False})\n        for key,entry in reversed(list(data.get("keys",{}).items())):\n            if entry.get("attempted") is not True:\n                continue\n            if key not in allowed or not all(isinstance(entry.get(k),str) and\n                    re.fullmatch(r"[a-z0-9_ -]{1,128}",entry[k]) for k in ("before","candidate")):\n                outcomes.append({"key":"invalid","restored":False});continue\n            try:\n                current=command(["sysctl","-n",key])\n                value=" ".join(current.stdout.split())\n                if current.returncode:\n                    outcomes.append({"key":key,"restored":False});continue\n                if value==entry["before"]:\n                    outcomes.append({"key":key,"restored":True});continue\n                if value!=entry["candidate"]:\n                    outcomes.append({"key":key,"external_change":True});continue\n                changed=command(["sysctl","-w",key+"="+entry["before"]])\n                verified=command(["sysctl","-n",key])\n                outcomes.append({"key":key,"restored":changed.returncode==0 and\n                                 " ".join(verified.stdout.split())==entry["before"]})\n            except (OSError,subprocess.SubprocessError):\n                outcomes.append({"key":key,"restored":False})\n    # 只杀由本次 Popen 登记、且 starttime 未变的进程，绝不 pkill / killall。\n    remaining=[]\n    for child in data.get("children",[]):\n        pid=child.get("pid");birth=child.get("start")\n        if not isinstance(pid,int) or pid<=1 or not isinstance(birth,str) or start(pid)!=birth:\n            continue\n        try:\n            os.kill(pid,signal.SIGTERM)\n            deadline=time.monotonic()+3\n            while time.monotonic()<deadline and start(pid)==birth:time.sleep(0.05)\n            if start(pid)==birth:\n                os.kill(pid,signal.SIGKILL)\n                deadline=time.monotonic()+1\n                while time.monotonic()<deadline and start(pid)==birth:time.sleep(0.05)\n            cleaned=start(pid)!=birth\n        except ProcessLookupError:cleaned=True\n        except OSError:cleaned=False\n        outcomes.append({"child":pid,"restored":cleaned})\n        if not cleaned:remaining.append(child)\n    data["children"]=remaining\n    pending=any(not row.get("restored") and not row.get("external_change") for row in outcomes)\n    data["status"]="recovery_pending" if pending else "recovered"\n    data["recovery"]=outcomes\n    atomic(journal,json.dumps(data,ensure_ascii=False,separators=(",",":")).encode()+b"\\n")\n    return outcomes\natomic(folder/"watchdog.ready",b"ready\\n")\nwhile True:\n    try:\n        data=read()\n        if data.get("status")=="closed":break\n        alive=start(data["parent_pid"])==data["parent_start"]\n        stale=time.time()-heartbeat.stat().st_mtime>60\n        expired=time.time()>data["expires_unix"]\n        if not alive or stale or expired:\n            with lock.open("a+b") as handle:\n                fcntl.flock(handle,fcntl.LOCK_EX)\n                data=read()\n                if data.get("status")!="closed":\n                    recover(data)\n            if not alive and data.get("status")=="recovered":\n                # shutil 的 Linux 实现避免沿目录中的符号链接递归删除。\n                if folder.parent.resolve()==expected.resolve() and not folder.is_symlink():\n                    shutil.rmtree(folder)\n            break\n        time.sleep(1)\n    except (OSError,ValueError,KeyError,TypeError):\n        # 账本不可读时不可构造恢复参数。保留目录，主程序会因看门狗退出而停止。\n        break\n\'\'\'\n\n\nclass RuntimeTransaction:\n    """运行值、持久配置与独立看门狗共用的原子账本。"""\n\n    def __init__(self, backend, folder, baseline, *, start_watchdog=True):\n        self.backend, self.folder, self.root = backend, Path(folder), backend.root\n        self.original = copy.deepcopy(baseline["sysctl"])\n        self.journal = self.folder / "transaction.json"\n        self.lock = self.folder / "transaction.lock"\n        self.heartbeat = self.folder / "heartbeat"\n        self.stop = threading.Event()\n        self.heart_thread = None\n        self.watcher = None\n        self.closed = False\n        self.mutex = threading.RLock()\n        lease = self.root / "run/lock/reality-site-network-tune.lock"\n        if any(ancestor.is_symlink() for ancestor in (*lease.parents, lease)):\n            raise TuneError("实例调优锁路径含符号链接，未启动事务。")\n        lease.parent.mkdir(parents=True, exist_ok=True)\n        self.lease = lease.open("a+b")\n        os.chmod(lease, 0o600)\n        if fcntl:\n            try:\n                fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)\n            except OSError:\n                self.lease.close()\n                raise TuneError("本 VPS 已有测绘/恢复事务运行，请等待该事务完成。") from None\n        for sibling in self.folder.parent.glob("network-tune-*"):\n            old = sibling / "transaction.json"\n            if sibling == self.folder or sibling.is_symlink() or not old.is_file() or old.is_symlink():\n                continue\n            try:\n                if old.stat().st_size <= MAX_BODY and json.loads(old.read_text("utf-8")).get("status") == "recovery_pending":\n                    self.lease.close()\n                    raise TuneError("本 VPS 存在未完成的恢复账本：" + str(old) + "；先核对原生恢复失败原因。")\n            except (ValueError, AttributeError):\n                self.lease.close()\n                raise TuneError("旧调优账本不可核实，停止新增事务。") from None\n        self.data = {"schema": 1, "parent_pid": os.getpid(),\n                     "parent_start": process_start(os.getpid(), self.root),\n                     "expires_unix": int(time.time() + MAX_SESSION_SECONDS),\n                     "status": "measuring", "keys": {}, "files": [], "children": []}\n        private_json(self.journal, self.data)\n        atomic_bytes(self.heartbeat, b"active\\n")\n        atomic_bytes(self.lock, b"")\n        if start_watchdog:\n            if fcntl is None or not self.data["parent_start"]:\n                raise TuneError("不能建立原生进程身份/文件锁，未试用 sysctl。")\n            self.watcher = subprocess.Popen(["python3", "-B", "-c", WATCHDOG_SOURCE,\n                str(self.folder), str(self.root)], stdin=subprocess.DEVNULL,\n                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,\n                pass_fds=(self.lease.fileno(),))\n            deadline = time.monotonic() + 5\n            while not (self.folder / "watchdog.ready").is_file():\n                if self.watcher.poll() is not None or time.monotonic() > deadline:\n                    self.close()\n                    raise TuneError("恢复看门狗未就绪，未修改 sysctl。")\n                time.sleep(0.05)\n            self.heart_thread = threading.Thread(target=self._beat, name="network-tune-heartbeat",\n                                                daemon=True)\n            self.heart_thread.start()\n\n    def _beat(self):\n        while not self.stop.wait(1):\n            try:\n                os.utime(self.heartbeat, None)\n            except OSError:\n                return\n\n    def _update(self, change):\n        # Linux flock 保护主线程、HTTP 线程和看门狗；Windows 单元测试采用\n        # 同步模拟，不启动独立恢复进程。\n        with self.mutex, self.lock.open("a+b") as handle:\n            if fcntl:\n                fcntl.flock(handle, fcntl.LOCK_EX)\n            current = json.loads(self.journal.read_text("utf-8"))\n            if current.get("status") in ("recovered", "recovery_pending"):\n                raise TuneError("看门狗已恢复本轮候选，停止继续写入。")\n            change(current)\n            private_json(self.journal, current)\n            self.data = current\n\n    def ensure_active(self):\n        if self.closed or (self.watcher and self.watcher.poll() is not None):\n            raise TuneError("恢复看门狗已停止，不能继续保存候选。")\n        current = json.loads(self.journal.read_text("utf-8"))\n        if current["status"] in ("recovered", "recovery_pending") or time.time() > current["expires_unix"]:\n            raise TuneError("调优事务到期或已恢复，停止写入。")\n\n    def track_child(self, pid):\n        birth = process_start(pid, self.root)\n        if birth:\n            self._update(lambda data: data["children"].append({"pid": pid, "start": birth}))\n\n    def untrack_child(self, pid):\n        if not self.closed and self.journal.is_file():\n            self._update(lambda data: data.update(\n                children=[row for row in data["children"] if row["pid"] != pid]))\n\n    def apply(self, candidate):\n        self.ensure_active()\n        if self.data["keys"]:\n            raise TuneError("上一候选尚未恢复，禁止叠加未知配置。")\n        values = {key: sysctl_value(key, value) for key, value in candidate.items()}\n        # 复核当前运行值，管理员已经更新的参数不能从旧 baseline 覆盖回来。\n        for key in values:\n            if self.backend.get_sysctl(key) != self.original[key]:\n                raise TuneError("运行参数已被其他操作改变，停止试用；未覆盖新设置。")\n        records = {key: {"before": self.original[key], "candidate": value, "attempted": False}\n                   for key, value in values.items()}\n        changed = {key: entry for key, entry in records.items() if entry["candidate"] != entry["before"]}\n        def write_values(data):\n            self.ensure_active()\n            data.update(status="trial", keys=records, files=[])\n            # 先持久化 intent，再在同一个锁内完成所有写入；看门狗不能在\n            # apply 途中恢复后让主线程继续写尚未处理的候选。\n            private_json(self.journal, data)\n            self.data = copy.deepcopy(data)\n            for key, entry in changed.items():\n                self.ensure_active()\n                if self.backend.get_sysctl(key) != entry["before"]:\n                    raise TuneError("该键在写入前已被管理员改变，未覆盖新值。")\n                # 尚未尝试的键不能凭值相等认领。写入尝试前持久化归属证据，\n                # SIGKILL 后看门狗只处理确已进入本轮写调用的键。\n                entry["attempted"] = True\n                private_json(self.journal, data)\n                self.data = copy.deepcopy(data)\n                self.backend.call(["sysctl", "-w", key + "=" + entry["candidate"]])\n                if self.backend.get_sysctl(key) != entry["candidate"]:\n                    raise TuneError("sysctl 热加载核验失败，恢复本轮候选。")\n        try:\n            self._update(write_values)\n            return bool(changed)\n        except BaseException:\n            self.rollback()\n            raise\n\n    def register_file(self, path, before, after, metadata):\n        self.ensure_active()\n        entry = {"path": str(path), "before_b64": None if before is None else\n                 base64.b64encode(before).decode(), "after_sha256": digest(after),\n                 "mode": metadata["mode"], "uid": metadata.get("uid"), "gid": metadata.get("gid")}\n        self._update(lambda data: data["files"].append(entry))\n\n    def write_file(self, path, before, after, metadata, check):\n        """文件 intent 与 rename 共用恢复锁，避免过期恢复后迟到的写入。"""\n        entry = {"path": str(path), "before_b64": None if before is None else\n                 base64.b64encode(before).decode(), "after_sha256": digest(after),\n                 "mode": metadata["mode"], "uid": metadata.get("uid"), "gid": metadata.get("gid")}\n\n        def replace(data):\n            self.verify()\n            if not check():\n                raise TuneError("配置文件在写入前变化，未覆盖。")\n            data["files"].append(entry)\n            private_json(self.journal, data)\n            self.data = copy.deepcopy(data)\n            atomic_bytes(path, after, **metadata)\n        self._update(replace)\n\n    def verify(self):\n        self.ensure_active()\n        for key, entry in self.data["keys"].items():\n            if self.backend.get_sysctl(key) != entry["candidate"]:\n                raise TuneError("候选运行值已变化，未保存；恢复仅处理仍属于本轮的值。")\n        for entry in self.data["files"]:\n            path = Path(entry["path"])\n            if path.is_symlink() or not path.is_file() or digest(path.read_bytes()) != entry["after_sha256"]:\n                raise TuneError("候选配置文件已变化，未完成提交。")\n\n    def commit(self):\n        def finish(data):\n            self.verify()\n            # 若后续仅子进程清理失败而进入 recovery_pending，仍需保留\n            # 已完成验收和提交的网络配置，不能把它当成未验收候选回滚。\n            data.update(status="committed", network_committed=True)\n        self._update(finish)\n\n    def rollback(self):\n        with self.mutex, self.lock.open("a+b") as handle:\n            if fcntl:\n                fcntl.flock(handle, fcntl.LOCK_EX)\n            return self._rollback_locked()\n\n    def _rollback_locked(self):\n        outcomes = []\n        if not self.journal.is_file():\n            return outcomes\n        current = json.loads(self.journal.read_text("utf-8"))\n        if current["status"] in ("committed", "closed") or current.get("network_committed"):\n            return outcomes\n        if current["status"] == "recovered":\n            return current.get("recovery", [])\n        for entry in reversed(current["files"]):\n            try:\n                path = Path(entry["path"])\n                if any(ancestor.is_symlink() for ancestor in (*path.parents, path)):\n                    raise TuneError("恢复路径祖先发生变化。")\n                if not path.is_file() or digest(path.read_bytes()) != entry["after_sha256"]:\n                    outcomes.append({"file": str(path), "external_change": True})\n                    continue\n                if entry["before_b64"] is None:\n                    path.unlink()\n                else:\n                    atomic_bytes(path, base64.b64decode(entry["before_b64"]), mode=entry["mode"],\n                                 uid=entry["uid"], gid=entry["gid"])\n                outcomes.append({"file": str(path), "restored": True})\n            except (OSError, ValueError, KeyError, TypeError, TuneError):\n                outcomes.append({"file": entry.get("path", "invalid"), "restored": False})\n        for key, entry in reversed(list(current["keys"].items())):\n            if entry.get("attempted") is not True:\n                continue\n            try:\n                value = self.backend.get_sysctl(key)\n                if value == entry["before"]:\n                    outcomes.append({"key": key, "restored": True})\n                    continue\n                if value != entry["candidate"]:\n                    outcomes.append({"key": key, "external_change": True})\n                    continue\n                self.backend.call(["sysctl", "-w", key + "=" + entry["before"]])\n                outcomes.append({"key": key, "restored": self.backend.get_sysctl(key) == entry["before"]})\n            except (OSError, RuntimeError, subprocess.SubprocessError):\n                outcomes.append({"key": key, "restored": False})\n        failed = any(not row.get("restored") and not row.get("external_change") for row in outcomes)\n        # 若原生命令失败，保留恢复记录让独立看门狗再处理；不能假称已回滚。\n        if not failed:\n            current.update(status="measuring", keys={}, files=[], recovery=outcomes)\n            private_json(self.journal, current)\n            self.data = current\n        else:\n            current.update(status="recovery_pending", recovery=outcomes)\n            private_json(self.journal, current)\n            self.data = current\n        return outcomes\n\n    def cleanup_children(self):\n        """后端清理失败时仍独立回收本轮准确登记的测速进程。"""\n        with self.mutex, self.lock.open("a+b") as handle:\n            if fcntl:\n                fcntl.flock(handle, fcntl.LOCK_EX)\n            if not self.journal.is_file():\n                return []\n            data = json.loads(self.journal.read_text("utf-8"))\n            outcomes, remaining = [], []\n            for child in data.get("children", []):\n                pid, birth = child.get("pid"), child.get("start")\n                if (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or\n                        not isinstance(birth, str) or process_start(pid, self.root) != birth):\n                    continue\n                # 每次发信号前核实 PID 与 starttime；从不 pkill/killall，\n                # 也不把复用到同一 PID 的其他业务进程认领为本轮资源。\n                try:\n                    if process_start(pid, self.root) == birth:\n                        os.kill(pid, signal.SIGTERM)\n                    deadline = time.monotonic() + 3\n                    while time.monotonic() < deadline and process_start(pid, self.root) == birth:\n                        time.sleep(0.05)\n                    if process_start(pid, self.root) == birth:\n                        os.kill(pid, signal.SIGKILL)\n                        deadline = time.monotonic() + 1\n                        while time.monotonic() < deadline and process_start(pid, self.root) == birth:\n                            time.sleep(0.05)\n                    cleaned = process_start(pid, self.root) != birth\n                except ProcessLookupError:\n                    cleaned = True\n                except OSError:\n                    cleaned = False\n                outcomes.append({"child": pid, "restored": cleaned})\n                if not cleaned:\n                    remaining.append(child)\n                elif sys.platform == "linux":\n                    # 登记的 Popen 是本进程的直接子进程，尽可能回收已退出\n                    # 状态；看门狗先回收或 init 已接管时不能因此中止清理。\n                    try:\n                        os.waitpid(pid, os.WNOHANG)\n                    except (OSError, ChildProcessError):\n                        pass\n            data["children"] = remaining\n            data["child_cleanup"] = outcomes\n            if remaining:\n                if data["status"] == "committed":\n                    data["network_committed"] = True\n                data["status"] = "recovery_pending"\n            private_json(self.journal, data)\n            self.data = data\n            if remaining:\n                raise TuneError("本轮测速进程仍未全部退出，保留看门狗与恢复账本。")\n            return outcomes\n\n    def close(self):\n        if self.closed:\n            return\n        try:\n            try:\n                self.rollback()\n            finally:\n                # 后端 finish_process/close 或某个恢复文件失败不能跳过\n                # 这一步；必须先确认准确登记的子进程退出再关闭看门狗。\n                self.cleanup_children()\n            if self.journal.is_file():\n                state = json.loads(self.journal.read_text("utf-8"))\n                if state["status"] not in ("recovered", "recovery_pending"):\n                    # 有尚未恢复的键时不能撤销看门狗；它会在心跳停止后再恢复。\n                    if state["status"] == "committed" or (state["status"] == "measuring" and\n                            not state.get("keys") and not state.get("files")):\n                        self._update(lambda data: data.update(status="closed"))\n                if state["status"] == "recovery_pending" and self.watcher and self.watcher.poll() is None:\n                    # 主线程恢复失败时立即让独立看门狗再试，不能继续活跃心跳\n                    # 将恢复拖到会话到期。\n                    self.stop.set()\n                    os.utime(self.heartbeat, (0, 0))\n        finally:\n            self.stop.set()\n            if self.watcher and self.watcher.poll() is None and self.heartbeat.is_file():\n                try:\n                    if json.loads(self.journal.read_text("utf-8")).get("status") != "closed":\n                        os.utime(self.heartbeat, (0, 0))\n                except (OSError, ValueError, AttributeError):\n                    # 账本不可读时不能猜测恢复参数，更不能杀掉承担恢复的\n                    # 看门狗；停止心跳并保留其文件以便核对。\n                    pass\n            if self.heart_thread:\n                self.heart_thread.join(timeout=2)\n            if self.watcher:\n                try:\n                    self.watcher.wait(timeout=3)\n                except subprocess.TimeoutExpired:\n                    # 不杀仍承担恢复任务的看门狗。清理方必须因此保留账本目录。\n                    pass\n            if self.lease and not self.lease.closed:\n                self.lease.close()\n            self.closed = True\n\n\ndef parse_sysctl_assignments(content, keys):\n    """识别唯一、简单的赋值；重复项、通配项或复杂语法不能猜测后覆盖。"""\n    found = {}\n    for number, line in enumerate(content.splitlines(keepends=True)):\n        body = line.strip()\n        if not body or body.startswith(("#", ";")):\n            continue\n        token = re.split(r"[\\s=]", body, maxsplit=1)[0].lstrip("-").replace("/", ".")\n        touched = [key for key in keys if token == key or\n                   (any(character in token for character in "*?[") and fnmatch.fnmatchcase(key, token))]\n        if not touched:\n            continue\n        match = re.fullmatch(r"(\\s*-?[A-Za-z0-9_.\\/]+\\s*=\\s*)([^#;\\r\\n]*?)(\\s*(?:[#;].*)?)(\\r?\\n)?", line)\n        if not match or token not in keys or token in found:\n            raise TuneError("sysctl 配置包含重复或复杂的受管赋值，未覆盖原文。")\n        found[token] = (number, match)\n    return found\n\n\ndef merge_sysctl_content(content, candidate, note=""):\n    """原样保留非候选键、中文注释、缩进与换行，只替换已确认简单赋值的值。"""\n    values = {key: sysctl_value(key, value) for key, value in candidate.items()}\n    assignments = parse_sysctl_assignments(content, values)\n    lines = content.splitlines(keepends=True)\n    for key, (number, match) in assignments.items():\n        lines[number] = match[1] + values[key] + match[3] + (match[4] or "")\n    combined = "".join(lines)\n    if combined and not combined.endswith("\\n"):\n        combined += "\\n"\n    if MARKER not in combined:\n        combined += "\\n" + MARKER + "\\n"\n        combined += "# 本段仅保存经家里联通↔VPS 实测及复测接受的原生参数；失败由账本回滚。\\n"\n        if note:\n            combined += "# " + note.replace("\\n", " ") + "\\n"\n    for key, value in values.items():\n        if key not in assignments:\n            combined += key + " = " + value + "\\n"\n    return combined\n\n\nclass SysctlPersistence:\n    """只管理固定文件；备份、并发复核后原子写入，不执行 sysctl --system。"""\n    def __init__(self, deployment):\n        self.paths = deployment.paths\n        self.path = self.paths.at("/etc/sysctl.d/99-bbr-direct.conf")\n        self.original = None\n        self.metadata = {"mode": 0o644, "uid": None, "gid": None}\n        self.fingerprint = None\n\n    def capture(self):\n        self.original, info, self.fingerprint = self._version()\n        if info is not None:\n            self.metadata = {"mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid, "gid": info.st_gid}\n        return self\n\n    def _version(self):\n        return file_version(self.path, 512 * 1024)\n\n    def _fingerprint(self):\n        return self._version()[2]\n\n    def conflicts(self, candidate):\n        # 同名配置采用 /etc、/run、/usr/local/lib、/usr/lib 的原生优先级。\n        # 比目标文件更早的默认值可以被本文件正常覆盖；更晚的冲突值会在\n        # 重启/其他原生 reload 时反覆盖候选，因此拒绝保存而不删别的文件。\n        effective = {}\n        for relative in ("/etc/sysctl.d", "/run/sysctl.d", "/usr/local/lib/sysctl.d",\n                         "/usr/lib/sysctl.d", "/lib/sysctl.d"):\n            folder = self.paths.at(relative)\n            if folder.is_dir():\n                for path in sorted(folder.glob("*.conf")):\n                    effective.setdefault(path.name, path)\n        suspects = [path for name, path in effective.items() if name > self.path.name]\n        last = self.paths.at("/etc/sysctl.conf")\n        if last.is_file():\n            suspects.append(last)\n        for path in suspects:\n            if not path.is_file():\n                continue\n            if path.stat().st_size > 512 * 1024:\n                raise TuneError("后续 sysctl 文件过大，无法核实启动冲突。")\n            content = path.read_text("utf-8")\n            for key, (_, match) in parse_sysctl_assignments(content, candidate).items():\n                if sysctl_value(key, match[2].strip()) != candidate[key]:\n                    raise TuneError("较晚的 sysctl 配置与候选冲突：" + str(path) +\n                                    "；未修改其他文件。")\n\n    def write(self, candidate, guard, note=""):\n        values = {key: sysctl_value(key, value) for key, value in candidate.items()}\n        if self.fingerprint != self._fingerprint():\n            raise TuneError("sysctl 文件已被修改，未用旧快照覆盖新设置。")\n        self.conflicts(values)\n        content = (self.original or b"").decode("utf-8")\n        after = merge_sysctl_content(content, values, note).encode("utf-8")\n        if after == self.original:\n            return None\n        folder = self.paths.at("/var/lib/reality-site/backups") / (\n            datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-network-tune")\n        safe_directory(folder)\n        if self.original is not None:\n            atomic_bytes(folder / "99-bbr-direct.conf.backup", self.original)\n        private_json(folder / "manifest.json", {"path": str(self.path), "absent": self.original is None,\n                                              **self.metadata})\n        self.path.parent.mkdir(parents=True, exist_ok=True)\n        # 最接近 rename 的一次复核与写入共用恢复锁；恢复仍匹配摘要。\n        guard.write_file(self.path, self.original, after, self.metadata,\n                         lambda: self.fingerprint == self._fingerprint())\n        return str(folder)\n\n\ndef accepts_memory(before, after, *, read_failures=0):\n    """网络收益不能以新内存压力换取；Swap 也不能抵消 socket RAM 耗尽。"""\n    if len(before) < 3 or len(after) < 3 or read_failures:\n        return False, "内存压力采样缺失，未接受候选。"\n    total = min(row.get("effective_total", row["mem_total"]) for row in before)\n    reserve = max(64 * MiB, math.ceil(total * 0.20))\n    previous = min(row["mem_available"] for row in before)\n    current = min(row["mem_available"] for row in after)\n    # 原系统已低于保留量时，要求候选至少不再明显恶化；不承诺原配置健康。\n    floor = max(16 * MiB, min(reserve, math.floor(previous * 0.90)))\n    if current < floor:\n        return False, "候选使可用物理内存进一步不足，恢复窗口；不会以 Swap 补偿。"\n    for key, allowance in (("psi_some_avg10", 1.0), ("psi_full_avg10", 0.5)):\n        if max(row.get(key, 0) for row in after) > max(row.get(key, 0) for row in before) + allowance:\n            return False, "候选增加了内存停顿，恢复原参数。"\n    return True, "本轮物理内存与 PSI 未出现明显退化；仍需观察长期业务负载。"\n\n\ndef stable_tcp(results, *, maximum_spread=1.35):\n    """至少两轮、相同维度的吞吐不能相差过大，否则不从噪声中挑出赢家。"""\n    grouped = {}\n    for row in results:\n        if row["kind"] == "tcp":\n            if not row.get("success"):\n                return False\n            key = (row["family"], row["direction"], row.get("streams", 1))\n            grouped.setdefault(key, []).append(row["iperf"]["receiver_bps"])\n    return bool(grouped) and all(len(values) >= 2 and min(values) > 0 and\n                                max(values) / min(values) <= maximum_spread\n                                for values in grouped.values())\n\n\ndef native_swaps(root=Path("/")):\n    result = []\n    lines = (root / "proc/swaps").read_text("utf-8").splitlines()\n    for line in lines[1:]:\n        fields = line.split()\n        if len(fields) != 5 or not fields[2].isdecimal() or not fields[3].isdecimal():\n            raise TuneError("原生 Swap 列表格式异常，未创建新交换文件。")\n        result.append({"path": fields[0], "size_bytes": int(fields[2]) * 1024,\n                       "used_bytes": int(fields[3]) * 1024})\n    return result\n\n\nclass SwapAllocator:\n    """只新增本工具自有文件，绝不缩小、swapoff 或删除原有交换区。"""\n    def __init__(self, deployment, *, activator=None):\n        self.deployment, self.paths = deployment, deployment.paths\n        self.folder = self.paths.at("/var/lib/reality-site/swap")\n        self.fstab = self.paths.at("/etc/fstab")\n        if activator is not None and not callable(activator):\n            raise TuneError("隔离 Swap 激活器必须是明确的可调用测试对象。")\n        # mount/PID/network namespace 都不能隔离系统 Swap。测试必须显式\n        # 注入假激活器，不能因为使用临时 root 就回落到真实系统调用。\n        self.injected_activator = activator is not None\n        self.activator = self._native_activate if activator is None else activator\n\n    def _require_native(self):\n        if (sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0 or\n                self.paths.root != Path("/")):\n            raise TuneError("真实 Swap 激活仅允许原生 Linux/root /；隔离测试必须注入假激活器。")\n\n    def _native_activate(self, descriptor_path):\n        self._require_native()\n        # util-linux 的 swapon 会先 canonicalize 输入，将 /proc/PID/fd/N\n        # 还原成原路径再打开；不能据此保证打开的仍是本轮持有的 inode。\n        # glibc 的 swapon wrapper 直接传递原字符串给内核。内核沿 procfd\n        # 取到已持有的 f_path；原文件若已 unlink，系统调用会失败而非打开\n        # 同名替换文件。这里绝不使用 swapon CLI 作为失败后的回退。\n        try:\n            library = ctypes.CDLL(None, use_errno=True)\n            activate = library.swapon\n        except (OSError, AttributeError):\n            raise TuneError("系统 libc 不提供原生 swapon，未启用新交换文件。") from None\n        activate.argtypes = (ctypes.c_char_p, ctypes.c_int)\n        activate.restype = ctypes.c_int\n        if activate(os.fsencode(descriptor_path), 0) != 0:\n            error = ctypes.get_errno()\n            raise TuneError("原生 swapon 失败：errno " + str(error) + "（" +\n                            os.strerror(error) + "）；保留活动状态核验与安全清理。")\n\n    def apply(self, plan, session_id):\n        amount = plan["add_bytes"]\n        if not amount:\n            return {"added_bytes": 0, "reason": plan["reason"]}\n        if not self.injected_activator:\n            self._require_native()\n        integer(amount, "新增 Swap 字节", MiB, 2 * GiB)\n        if not HEX32.fullmatch(session_id):\n            raise TuneError("Swap 会话编号无效。")\n        if any(ancestor.is_symlink() for ancestor in (*self.fstab.parents, self.fstab)) or not self.fstab.is_file():\n            raise TuneError("fstab 不是安全的普通文件，未创建 Swap。")\n        before, metadata, fingerprint = file_version(self.fstab)\n        safe_directory(self.folder)\n        filesystem = self.deployment.run(["findmnt", "-n", "-o", "FSTYPE", "--target", str(self.folder)],\n                                         quiet=True).stdout.strip()\n        if filesystem not in ("ext2", "ext3", "ext4", "xfs"):\n            raise TuneError("Swap 目录文件系统不是受支持的 ext/XFS，未猜测创建方式。")\n        free = shutil.disk_usage(self.folder).free\n        if free < amount + max(2 * GiB, plan.get("effective_total", 0)):\n            raise TuneError("Swap 创建前磁盘余量已变化，未占满系统盘。")\n        current = native_swaps(self.paths.root)\n        if sum(row["size_bytes"] for row in current) > plan["existing_bytes"] + MiB:\n            raise TuneError("现有 Swap 已被其他操作新增，请重新测绘后计算差额。")\n        path = self.folder / ("swap-" + session_id + ".swap")\n        if path.exists() or path.is_symlink():\n            raise TuneError("本轮 Swap 文件名已存在，未覆盖。")\n        # O_EXCL 明确取得本轮文件所有权；清理时还会核实 inode 与活动状态。\n        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)\n        created = os.fstat(fd)\n        inode, device = created.st_ino, created.st_dev\n        descriptor_path = "/proc/" + str(os.getpid()) + "/fd/" + str(fd)\n        active = False\n        def owns_path():\n            if any(ancestor.is_symlink() for ancestor in (*path.parents, path)) or not path.exists():\n                return False\n            current, held = path.lstat(), os.fstat(fd)\n            return (stat.S_ISREG(current.st_mode) and current.st_ino == inode and\n                    current.st_dev == device and current.st_nlink == 1 and\n                    held.st_ino == inode and held.st_dev == device and held.st_nlink == 1)\n\n        def check_owned():\n            if not owns_path():\n                raise TuneError("Swap 路径所有权发生变化，停止所有格式化/启用操作。")\n\n        def is_active():\n            for row in native_swaps(self.paths.root):\n                if row["path"] in (str(path), descriptor_path):\n                    return True\n                try:\n                    current = os.stat(row["path"])\n                    if (current.st_dev, current.st_ino) == (device, inode):\n                        return True\n                except OSError:\n                    continue\n            return False\n\n        def drift_receipt():\n            return {"added_bytes": amount, "path": str(path), "persistent": False,\n                    "reason": "新 Swap 已活动，fstab 同时发生变化，保留文件等待人工核对。"}\n\n        try:\n            check_owned()\n            # /proc/本进程/fd 保持指向已取得的 inode。即使路径在两个复核点\n            # 之间被替换，原生命令也不能格式化管理员的另一个文件。\n            self.deployment.run(["fallocate", "-l", str(amount), descriptor_path], quiet=True)\n            check_owned()\n            if hasattr(os, "fchmod"):\n                os.fchmod(fd, 0o600)\n            else:  # 仅供 Windows 假命令回归；正式分配已限定 Linux。\n                path.chmod(0o600)\n            check_owned()\n            self.deployment.run(["mkswap", "--label", "reality-tune", descriptor_path], quiet=True)\n            check_owned()\n            self.activator(descriptor_path)\n            active = is_active()\n            if not active:\n                raise TuneError("新增 Swap 未在内核活动列表中出现。")\n            check_owned()\n            # 如果管理员同时改 fstab，宁可保留已经使用中的新文件，也不能\n            # 删除活动交换文件或用旧 fstab 覆盖管理员设置。\n            if file_version(self.fstab)[2] != fingerprint:\n                return drift_receipt()\n            backup = self.paths.at("/var/lib/reality-site/backups") / (\n                datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-swap")\n            safe_directory(backup)\n            atomic_bytes(backup / "fstab.backup", before)\n            text = before.decode("utf-8")\n            if text and not text.endswith("\\n"):\n                text += "\\n"\n            text += "\\n# Managed by " + OWNER + "；保留原有全部交换区。\\n"\n            text += str(path) + " none swap sw 0 0\\n"\n            check_owned()\n            if file_version(self.fstab)[2] != fingerprint:\n                return drift_receipt()\n            atomic_bytes(self.fstab, text.encode("utf-8"), mode=stat.S_IMODE(metadata.st_mode),\n                         uid=metadata.st_uid, gid=metadata.st_gid)\n            return {"added_bytes": amount, "path": str(path), "persistent": True,\n                    "backup": str(backup), "reason": plan["reason"]}\n        except BaseException:\n            try:\n                active = active or is_active()\n            except (OSError, TuneError):\n                active = True  # 活动状态无法确认时保留，绝不能删除可能正在使用的文件。\n            if not active and owns_path():\n                path.unlink()\n            raise\n        finally:\n            os.close(fd)\n\n\nclass NetworkTuner:\n    """与主菜单衔接；没有有效两端测量时不套固定值、不使用随机外部测速站。"""\n\n    def __init__(self, deployment, host_module, *, backend_factory=NativeBackend,\n                 transaction_factory=RuntimeTransaction):\n        self.deployment, self.host = deployment, host_module\n        self.paths = deployment.paths\n        self.backend_factory, self.transaction_factory = backend_factory, transaction_factory\n        self.case_number = 0\n        self.controller = None\n        self.backend = None\n        self.address_map = {}\n        self.seconds = 10\n        self.capacities = {}\n\n    def require_native(self):\n        if sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0:\n            raise TuneError("正式测绘/调优必须在 Debian Linux 以 root 运行。")\n        if self.paths.root != Path("/"):\n            raise TuneError("非真实系统 root 仅允许隔离单元测试，不能执行正式网络调优。")\n        # 共享宿主网络的容器可能把 sysctl 写入宿主机。此功能部署到原生 VPS，\n        # 不猜测容器隔离权限；KVM 等虚拟机不受此检查影响。\n        probe = self.deployment.run(["systemd-detect-virt", "--container"], check=False, quiet=True)\n        if probe.returncode == 0:\n            raise TuneError("检测到容器环境，请在 VPS 原生系统执行，未修改宿主机参数。")\n\n    def dependencies(self, skip_compare):\n        wanted = []\n        for executable, package in (("iperf3", "iperf3"), ("ip", "iproute2"), ("ss", "iproute2"),\n                                    ("tc", "iproute2"), ("sysctl", "procps"), ("findmnt", "util-linux")):\n            if not shutil.which(executable) and package not in wanted:\n                wanted.append(package)\n        if not skip_compare and not (shutil.which("cc") or shutil.which("gcc")):\n            wanted.extend(("gcc", "libc6-dev"))\n        if wanted:\n            self.host.say("安装缺少的 Debian 原生依赖：" + "、".join(wanted))\n            self.deployment.run(["apt-get", "update"], quiet=True, timeout=240)\n            self.deployment.run(["apt-get", "-y", "--no-install-recommends",\n                                 "-o", "Dpkg::Options::=--force-confold", "install", *wanted],\n                                quiet=True, timeout=600)\n\n    @staticmethod\n    def arg(args, name, default=None):\n        value = getattr(args, name, None)\n        return default if value is None else value\n\n    def inputs(self, args, actual_addresses):\n        previous = {}\n        receipt = self.paths.at("/var/lib/reality-site/network-tune/latest.json")\n        if receipt.is_file() and not receipt.is_symlink() and receipt.stat().st_size < 8 * MiB:\n            try:\n                previous = json.loads(receipt.read_text("utf-8")).get("capacities", {})\n            except (ValueError, TypeError, AttributeError):\n                previous = {}\n        capacities = {}\n        for name, default, prompt in (("vps_mbps", 1000, "VPS 套餐带宽 Mbps"),\n                                      ("down_mbps", 1000, "家里联通下行带宽 Mbps"),\n                                      ("up_mbps", 200, "家里联通上行带宽 Mbps")):\n            value = getattr(args, "tune_" + name, None)\n            if value is None:\n                try:\n                    default = finite(previous.get(name, default), name, 1, 100000)\n                except TuneError:\n                    pass\n                try:\n                    value = float(self.host.ask(prompt, default))\n                except (TypeError, ValueError):\n                    raise TuneError(prompt + " 必须是数字。") from None\n            capacities[name] = finite(value, prompt, 1, 100000)\n        devices = getattr(args, "tune_devices", None)\n        if devices is None:\n            try:\n                devices = int(self.host.ask("预计同时使用的设备数（不是精确连接数）", 10))\n            except (TypeError, ValueError):\n                raise TuneError("设备数必须是整数。") from None\n        integer(devices, "设备数", 1, 100)\n        self.seconds = integer(self.arg(args, "tune_seconds", 10), "单项测试秒数", 5, 30)\n        wait = integer(self.arg(args, "tune_join_timeout", 300), "加入等待秒数", 30, 900)\n        for family in (4, 6):\n            rows = [value for value in actual_addresses if ipaddress.ip_address(value).version == family]\n            selected = getattr(args, "tune_address" + str(family), None)\n            if selected is not None:\n                try:\n                    selected = str(ipaddress.ip_address(selected))\n                except (TypeError, ValueError):\n                    raise TuneError("手工测速地址必须是本机公网 IP。") from None\n                if selected not in rows:\n                    raise TuneError("指定 IPv" + str(family) + " 不属于本机可用公网地址。")\n            elif len(rows) > 1:\n                self.host.say("检测到本机多个 IPv" + str(family) + "：" + "、".join(rows))\n                selected = self.host.ask("选择该家族的测速地址", rows[0])\n                if selected not in rows:\n                    raise TuneError("请选择已列出的本机地址。")\n            elif rows:\n                selected = rows[0]\n            if selected:\n                self.address_map[family] = selected\n        if not self.address_map:\n            raise TuneError("未发现本机公网 IPv4/IPv6，不能测试真实家里链路。")\n        self.capacities = capacities\n        return capacities, devices, wait\n\n    def case(self, phase, kind, family, direction="download", *, streams=1,\n             bitrate=0, payload=0, algorithm=""):\n        self.case_number += 1\n        return validate_case({"id": phase + "-" + str(self.case_number) + "-" + secrets.token_hex(4),\n            "phase": phase, "kind": kind, "family": family, "address": self.address_map[family],\n            "port": 30000, "direction": direction, "streams": streams,\n            "seconds": 5 if kind == "ping" else self.seconds,\n            "omit": 0 if kind == "ping" else min(2, self.seconds - 1),\n            "count": 20 if kind == "ping" else 0, "bitrate_bps": bitrate,\n            "payload_bytes": payload, "algorithm": algorithm})\n\n    def matrix(self, phase):\n        cases = []\n        for family in self.address_map:\n            for payload in (32, 1200):\n                cases.append(self.case(phase, "ping", family, payload=payload))\n            # 两轮固定维度，四流只能用于测量并行瓶颈，不能掩盖单流退化。\n            for repeat in range(2):\n                for direction in ("download", "upload"):\n                    for streams in (1, 4):\n                        cases.append(self.case(phase, "tcp", family, direction, streams=streams))\n            for direction, limit in (("download", self.capacities["down_mbps"]),\n                                     ("upload", self.capacities["up_mbps"])):\n                link = min(limit, self.capacities["vps_mbps"]) * 1_000_000\n                rates = sorted({int(max(100_000, min(2_000_000_000, link * part)))\n                                for part in (0.02, 0.10)})\n                for rate in rates:\n                    cases.append(self.case(phase, "udp", family, direction, bitrate=rate, payload=1200))\n        return cases\n\n    def phase(self, label, cases):\n        self.host.say(label + "：共 " + str(len(cases)) + " 项；逐项测速并采样内存。")\n        start = len(self.backend.samples)\n        failures = self.backend.sample_failures\n        rows = self.controller.run_phase(cases, timeout=min(20 * 60,\n                        max(120, len(cases) * (self.seconds + 35))))\n        samples = copy.deepcopy(self.backend.samples[start:])\n        return rows, samples, self.backend.sample_failures - failures\n\n    def algorithm_candidate(self, baseline):\n        available = baseline["available_algorithms"]\n        current = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]\n        if not {"bbr", "cubic"} <= set(available) or not self.backend.shim:\n            return current, {"compared": False, "reason": "缺少原生 BBR/CUBIC 或可验证 socket hook。"}\n        cases = []\n        # ABBA 交错排列减少时间漂移；每种算法、家族、方向和流数各有两轮。\n        for algorithm in ("bbr", "cubic", "cubic", "bbr"):\n            for family in self.address_map:\n                for direction in ("download", "upload"):\n                    for streams in (1, 4):\n                        cases.append(self.case("algorithm", "tcp", family, direction,\n                                               streams=streams, algorithm=algorithm))\n        rows, samples, failures = self.phase("原生 BBR/CUBIC 对比（不改全机默认）", cases)\n        grouped = {algorithm: [row for row in rows if row["algorithm"] == algorithm]\n                   for algorithm in ("bbr", "cubic")}\n        evidence = {"compared": True, "results": rows}\n        if failures or any(not row.get("algorithm_verified") for row in rows) or not all(\n                stable_tcp(values) for values in grouped.values()):\n            evidence["reason"] = "实际 socket 算法/重复吞吐/内存采样不可靠，保留原算法。"\n            return current, evidence\n        choose_bbr, reason_bbr = accepts_candidate(grouped["cubic"], grouped["bbr"])\n        choose_cubic, reason_cubic = accepts_candidate(grouped["bbr"], grouped["cubic"])\n        if choose_bbr:\n            selected, reason = "bbr", reason_bbr\n        elif choose_cubic:\n            selected, reason = "cubic", reason_cubic\n        else:\n            selected, reason = current, "对比收益不足，保留当前默认算法；窗口候选仍单独完整复测。"\n        evidence.update(selected=selected, reason=reason)\n        return selected, evidence\n\n    @staticmethod\n    def fallback_candidate(baseline, plan, algorithm):\n        # 只取参考脚本中可解释的起点，绝不复制 tcp_mem、百万队列/并发、\n        # TIME_WAIT、keepalive、重传次数等没有测量依据的全局改动。\n        cap = plan["memory_cap_bytes"]\n        values = baseline["sysctl"]\n        candidate = dict(plan["candidate"])\n        originals = {key: parse_triplet(values[key]) for key in\n                     ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem")}\n        within_budget = max(row[2] for row in originals.values()) <= cap\n        maximum = min(32 * MiB, cap)\n        for key, original in originals.items():\n            target = max(original[2], maximum) if within_budget else original[2]\n            candidate[key] = " ".join(map(str, (*original[:2], target)))\n        for key in ("net.core.rmem_max", "net.core.wmem_max"):\n            candidate[key] = str(max(int(values[key]), maximum)) if within_budget else values[key]\n        if not within_budget:\n            candidate["net.ipv4.tcp_moderate_rcvbuf"] = values.get("net.ipv4.tcp_moderate_rcvbuf", "1")\n        candidate["net.ipv4.tcp_congestion_control"] = algorithm\n        return candidate\n\n    def report(self, value):\n        folder = safe_directory(self.paths.at("/var/lib/reality-site/network-tune"))\n        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")\n        path = folder / (stamp + ".json")\n        cleaned = self.report_value(value)\n        private_json(path, cleaned)\n        private_json(folder / "latest.json", cleaned)\n        return str(path)\n\n    @staticmethod\n    def report_value(value):\n        if isinstance(value, dict):\n            return {key: NetworkTuner.report_value(item) for key, item in value.items()\n                    if key not in ("session_id", "secret", "signature", "nonce", "bootstrap")}\n        if isinstance(value, list):\n            return [NetworkTuner.report_value(item) for item in value]\n        return value\n\n    def setup(self, settings, args):\n        del settings  # 网络调优不从网站/S-UI 缓存补造环境。\n        self.require_native()\n        self.dependencies(bool(self.arg(args, "tune_skip_compare", False)))\n        run_folder = safe_directory(self.paths.at("/run/reality-site"))\n        folder = Path(tempfile.mkdtemp(prefix="network-tune-", dir=run_folder))\n        folder.chmod(0o700)\n        servers, threads = [], []\n        guard = None\n        report = {"schema": 1, "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),\n                  "applied": False, "results": [], "swap": {"added_bytes": 0},\n                  "scope": "家里联通↔本 VPS；Linux TCP 不改变 TUIC/Hysteria2 的应用 QUIC 算法。"}\n        completed = False\n        report_path = None\n        try:\n            self.backend = self.backend_factory(self.deployment, folder)\n            initial = self.backend.call(["sysctl", "-n", "net.ipv4.tcp_available_congestion_control"]).stdout.split()\n            loaded = False\n            if "bbr" not in initial and shutil.which("modprobe"):\n                # 注册当前内核已经提供的原生模块，绝不升级内核或改全局默认算法。\n                probe = self.backend.call(["modprobe", "tcp_bbr"], check=False)\n                loaded = probe.returncode == 0\n            baseline = self.backend.baseline()\n            baseline["initial_available_algorithms"] = initial\n            baseline["native_bbr_module_load_requested"] = "bbr" not in initial\n            baseline["native_bbr_module_loaded"] = loaded\n            report["baseline"] = baseline\n            capacities, devices, join_timeout = self.inputs(args, self.backend.addresses())\n            report.update(capacities=capacities, devices=devices, addresses=self.address_map)\n            persistence = SysctlPersistence(self.deployment).capture()\n            guard = self.transaction_factory(self.backend, folder, baseline)\n            self.backend.guard = guard\n            self.backend.status = lambda case: self.host.say(\n                "IPv" + str(case["family"]) + " " + case["kind"].upper() +\n                " " + case["direction"] + " 临时入口 " + case["address"] + ":" + str(case["port"]))\n            self.backend.expected_algorithm = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]\n            if not self.arg(args, "tune_skip_compare", False):\n                report["socket_hook_compiled"] = self.backend.compile_shim(baseline["available_algorithms"])\n            self.controller = SessionController(self.backend)\n            endpoints = []\n            for family, address in self.address_map.items():\n                server = ControlServer(family, 0, self.controller)\n                servers.append(server)\n                port = server.server_address[1]\n                host = "[" + address + "]" if family == 6 else address\n                endpoints.append({"family": family, "url": "http://" + host + ":" + str(port)})\n                self.host.say("已创建本轮 IPv" + str(family) + " 控制入口：" + endpoints[-1]["url"])\n                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1},\n                                          name="network-tune-http-" + str(family), daemon=True)\n                thread.start()\n                threads.append(thread)\n            self.host.say("请在 Win11 配套 exe 中确认直连，并隐藏粘贴下面的一次性连接码；45 分钟后失效。")\n            self.host.say("测速会产生真实双向流量。IPv4/IPv6、TCP 单流/四流、UDP 分级均会独立测试；"\n                          "临时端口不自动修改防火墙，取消或失败时保留/恢复原参数。")\n            self.host.say(self.controller.bootstrap(endpoints))\n            deadline = time.monotonic() + join_timeout\n            with self.controller.condition:\n                while self.controller.client is None:\n                    guard.ensure_active()\n                    if self.controller.aborted or time.monotonic() > deadline:\n                        raise TuneError("未等到有效 Win11 客户端，未应用固定调优值。")\n                    self.controller.condition.wait(timeout=1)\n            missing = [family for family in self.address_map\n                       if not self.controller.client["ipv" + str(family)]]\n            if missing:\n                raise TuneError("Windows 缺少 IPv" + "、".join(map(str, missing)) +\n                                " 能力；双栈测绘不完整，未跳过家族保存配置。")\n            self.backend.begin_sampling()\n            before, before_memory, before_failures = self.phase("基线双栈 TCP/UDP/RTT 测绘",\n                                                               self.matrix("baseline"))\n            report["results"].extend(before)\n            report["baseline_memory_samples"] = before_memory\n            if before_failures or not stable_tcp(before) or any(not row.get("success") for row in before):\n                raise TuneError("基线存在失败、重复吞吐波动或内存采样缺失；不能以固定参数掩盖。")\n            if any(row["kind"] == "tcp" and not row.get("algorithm_verified") for row in before):\n                raise TuneError("没有核实 VPS 当前 TCP 算法，不能判断调优收益。")\n            planner_baseline = copy.deepcopy(baseline)\n            planner_baseline["memory"]["mem_available"] = min(\n                row["mem_available"] for row in [baseline["memory"], *before_memory])\n            plan = buffer_plan(planner_baseline, before, capacities, devices)\n            report["buffer_plan"] = plan\n            self.host.say("BDP = " + str(plan["bandwidth_bps"]) + " bit/s × " +\n                          str(plan["rtt_p95_ms"]) + " ms ÷ 8000 = " +\n                          str(plan["bdp_bytes"]) + " 字节；本轮缓冲预算 " +\n                          str(plan["buffer_bytes"] // MiB) + " MiB。")\n            if plan["memory_capped"]:\n                self.host.say("物理内存/设备预算限制了窗口，不能承诺填满套餐带宽；Swap 不承担 socket RAM。")\n            algorithm = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]\n            if not self.arg(args, "tune_skip_compare", False):\n                algorithm, evidence = self.algorithm_candidate(baseline)\n                report["algorithm_comparison"] = evidence\n                report["results"].extend(evidence.get("results", []))\n            candidate = dict(plan["candidate"], **{"net.ipv4.tcp_congestion_control": algorithm})\n            report["candidate"] = candidate\n            if self.arg(args, "tune_dry_run", False):\n                report["decision"] = "仅测绘和预算，未临时写全机 sysctl，未新增 Swap。"\n            else:\n                accepted = False\n                candidates = [("candidate", candidate)]\n                if not self.arg(args, "tune_no_fallback", False):\n                    fallback = self.fallback_candidate(baseline, plan, algorithm)\n                    if fallback != candidate:\n                        candidates.append(("fallback", fallback))\n                for phase, trial in candidates:\n                    # 剩余时限不足时不启动不能完成的复测。\n                    workload = self.matrix(phase)\n                    estimate = sum(row["count"] * 2 + 5 if row["kind"] == "ping" else\n                                   row["seconds"] + row["omit"] + 5 for row in workload)\n                    if time.time() + estimate + 30 >= self.controller.auth.expires:\n                        report["decision"] = "会话剩余时间不足，原参数保持；未启动额外候选。"\n                        break\n                    if all(trial[key] == baseline["sysctl"][key] for key in trial):\n                        report["decision"] = "实测候选与现有原生参数一致，不重复写入。"\n                        continue\n                    guard.apply(trial)\n                    self.backend.expected_algorithm = trial["net.ipv4.tcp_congestion_control"]\n                    try:\n                        after, after_memory, failures = self.phase(\n                            "BDP 候选完整复测" if phase == "candidate" else "受内存约束的参考备选复测",\n                            workload)\n                        report["results"].extend(after)\n                        report.setdefault("trial_memory_samples", {})[phase] = after_memory\n                        network_ok, message = accepts_candidate(before, after)\n                        memory_ok, memory_message = accepts_memory(before_memory, after_memory,\n                                                                   read_failures=failures)\n                        reliable = stable_tcp(after) and all(row.get("algorithm_verified", True)\n                                                           for row in after if row["kind"] == "tcp")\n                        report.setdefault("trials", []).append({"phase": phase, "values": trial,\n                            "accepted": network_ok and memory_ok and reliable, "network": message,\n                            "memory": memory_message, "repeat_reliable": reliable})\n                        if network_ok and memory_ok and reliable:\n                            guard.verify()\n                            backup = persistence.write(trial, guard, "BDP " + str(plan["bdp_bytes"]) +\n                                                       " 字节；socket 最大值受物理 RAM 约束。")\n                            guard.commit()\n                            report.update(applied=True, selected=trial, backup=backup, decision=message)\n                            accepted = True\n                            break\n                    finally:\n                        if not accepted:\n                            report.setdefault("rollbacks", []).append(guard.rollback())\n                            self.backend.expected_algorithm = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]\n                if not accepted and "decision" not in report:\n                    report["decision"] = "候选没有达到收益/稳定性门槛，原配置已保留/恢复。"\n                # Swap 独立于窗口收益，仅使用未临时改全机参数的基线证据。\n                if not self.arg(args, "tune_no_swap", False):\n                    if self.backend.sample_failures:\n                        report["swap"]["reason"] = "内存读数存在失效，未自动新增 Swap。"\n                    else:\n                        disk = shutil.disk_usage(self.paths.root).free\n                        swap = swap_plan(baseline, before_memory, disk)\n                        swap["effective_total"] = baseline["memory"].get("effective_total",\n                                                                        baseline["memory"]["mem_total"])\n                        report["swap_plan"] = swap\n                        report["swap"] = SwapAllocator(self.deployment).apply(swap, self.controller.session_id)\n                else:\n                    report["swap"]["reason"] = "用户参数要求不新增 Swap。"\n            report["final_sysctl"] = {key: self.backend.get_sysctl(key) for key in SYSCTL_KEYS}\n            report["completed_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()\n            report_path = self.report(report)\n            self.host.say(report["decision"])\n            self.host.say("本轮报告：" + report_path)\n            # 完成结果先交给客户端；等待它取走已签名摘要后再关闭 listener。\n            self.controller.done({"applied": report["applied"], "decision": report["decision"],\n                                  "algorithm": report["final_sysctl"]["net.ipv4.tcp_congestion_control"],\n                                  "buffer_bytes": plan["buffer_bytes"],\n                                  "swap_added_bytes": report["swap"]["added_bytes"]})\n            completed = True\n            delivered = getattr(self.controller, "done_delivered", None)\n            report["client_done_delivered"] = bool(delivered and delivered.wait(timeout=15))\n            return report\n        except BaseException as error:\n            if guard:\n                report["rollbacks"] = [guard.rollback()]\n            report["error"] = str(error) if isinstance(error, TuneError) else "测试或原生操作未完成，已进入恢复。"\n            if report["applied"]:\n                report["partial_completion"] = "网络候选已经验收并提交；后续独立操作失败不撤销该已提交结果。"\n            report["failed_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()\n            report_path = self.report(report)\n            if self.controller:\n                with self.controller.condition:\n                    self.controller.failure = report["error"]\n                    self.controller.condition.notify_all()\n                time.sleep(1)\n            self.host.say("本轮没有完成全部验收；报告：" + report_path)\n            raise\n        finally:\n            active_exception = sys.exc_info()[0] is not None\n            cleanup_errors = []\n            if self.controller and not completed:\n                try:\n                    self.controller.abort()\n                except Exception:\n                    cleanup_errors.append("控制会话取消失败")\n            for server in servers:\n                for action in ("close_connections", "shutdown", "server_close"):\n                    method = getattr(server, action, None)\n                    if method:\n                        try:\n                            method()\n                        except Exception:\n                            cleanup_errors.append("控制监听 " + action + " 失败")\n            for thread in threads:\n                try:\n                    thread.join(timeout=2)\n                except Exception:\n                    cleanup_errors.append("控制线程清理失败")\n            if self.backend:\n                try:\n                    self.backend.close()\n                except Exception:\n                    cleanup_errors.append("测速进程清理失败")\n            if guard:\n                try:\n                    guard.close()\n                except Exception:\n                    cleanup_errors.append("事务恢复/关闭失败")\n            # 仅清理本轮目录。若原生恢复失败，看门狗仍在运行则保留其账本，\n            # 不能为了「无痕」删除还承担恢复任务的文件，更不清系统日志。\n            watcher = getattr(guard, "watcher", None)\n            watcher_running = bool(watcher and watcher.poll() is None)\n            pending = False\n            if guard and getattr(guard, "journal", None) and guard.journal.is_file():\n                try:\n                    ledger = json.loads(guard.journal.read_text("utf-8"))\n                    unresolved = any(row.get("attempted") for row in ledger.get("keys", {}).values()) or ledger.get("files")\n                    pending = (ledger.get("status") == "recovery_pending" or\n                               (unresolved and ledger.get("status") not in ("committed", "closed", "recovered")))\n                    report["recovery_outcomes"] = ledger.get("recovery", [])\n                except (OSError, ValueError, TypeError):\n                    pending = True\n            removed = False\n            if not watcher_running and not pending and not cleanup_errors:\n                if folder.parent.resolve() == run_folder.resolve() and not folder.is_symlink():\n                    try:\n                        shutil.rmtree(folder)\n                        removed = True\n                    except OSError:\n                        cleanup_errors.append("本轮临时目录清理失败")\n            report["cleanup"] = {"temporary_directory_removed": removed,\n                                 "watchdog_running": watcher_running, "recovery_pending": bool(pending),\n                                 "errors": cleanup_errors}\n            if not removed:\n                report["cleanup"]["retained_ledger_directory"] = str(folder)\n            if report_path:\n                try:\n                    cleaned = self.report_value(report)\n                    private_json(report_path, cleaned)\n                    private_json(self.paths.at("/var/lib/reality-site/network-tune/latest.json"), cleaned)\n                except Exception:\n                    cleanup_errors.append("清理后的报告更新失败")\n            if cleanup_errors and not active_exception:\n                raise TuneError("本轮资源清理未全部完成，已保留恢复账本；请查看报告。")\n'
SOCKS_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""在已安装的 S-UI 中创建专用、带密码认证的 SOCKS5 入站。MIT license。\n\n本助手由 manager 注入 Deployment、SuiBinder 和 SuiMonthlyManager，既可\n作为维护源码加载，也可完整嵌入发布脚本。它不安装第二套代理服务、不修改\n已有用户的凭据、不接管已有入站、不配置防火墙或 Nginx，不重启整个面板。\n\nS-UI 入站 DTO 会丢弃顶层 users，真正认证数据来自 clients.config.socks。\n因此这里严格执行：新用户（尚未分配入站）→ 停用的新入站并绑定用户 →\n实时读回密码与绑定 → 只启用该新入站 → 本机认证握手。每次 POST 之前\n持久保存未决回执，超时或丢失响应不自动重发，不自动删除任何对象。\n"""\nfrom __future__ import annotations\n\nfrom contextlib import contextmanager\nimport copy\nfrom dataclasses import asdict\nimport datetime\nimport getpass\nimport hashlib\nimport http.client\nimport ipaddress\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport secrets\nimport socket\nimport stat\nimport tempfile\nimport warnings\n\n\nOWNER = "reality-site-setup"\nSCHEMA = 1\nRECEIPT = "/var/lib/reality-site/s-ui-socks.json"\nMAX_JSON = 8 * 1024 * 1024\nSOCKS_ARGUMENTS = ("socks_listen", "socks_port", "socks_tag", "socks_username",\n                   "socks_server", "socks_password_file")\n\n\nclass SocksError(RuntimeError):\n    """只包含预先写好的提示；不把 API 原始正文或认证资料放进异常。"""\n\n\ndef canonical(value):\n    return json.dumps(value, ensure_ascii=False, sort_keys=True,\n                      separators=(",", ":"), allow_nan=False).encode("utf-8")\n\n\ndef fingerprint(value):\n    return hashlib.sha256(canonical(value)).hexdigest()\n\n\ndef integer(value, label, low=1, high=(1 << 32) - 1):\n    # bool 是 int 的子类，但 true 绝不能悄悄变成 ID/端口 1。\n    if isinstance(value, bool):\n        raise ValueError(label + "必须是有效整数。")\n    if isinstance(value, str):\n        if not re.fullmatch(r"[0-9]+", value):\n            raise ValueError(label + "必须是有效整数。")\n        value = int(value)\n    if not isinstance(value, int) or not low <= value <= high:\n        raise ValueError(label + "超出允许范围。")\n    return value\n\n\ndef username(value):\n    # 这是新增专用账号的规则，不用于改名或限制面板已有的任意用户名。\n    # ASCII 名称同时适用于 SOCKS 的字节长度和 S-UI 的订阅标识。\n    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{2,63}", value):\n        raise ValueError("SOCKS 用户名需为 3–64 个英文字母、数字、点、下划线或横杠。")\n    return value\n\n\ndef tag(value):\n    if (not isinstance(value, str) or not value or len(value.encode("utf-8")) > 256 or\n            any(ord(c) < 32 or ord(c) == 127 for c in value)):\n        raise ValueError("SOCKS 入站标签为空、过长或含控制字符。")\n    return value\n\n\ndef password(value):\n    # RFC 1929 的用户名、密码长度字段都是一个字节。按 UTF-8 字节数\n    # 检查，不能把“255 个汉字”误当成 255 字节。手工密码至少 12 字节。\n    if (not isinstance(value, str) or not 12 <= len(value.encode("utf-8")) <= 255 or\n            any(ord(c) < 32 or ord(c) == 127 for c in value)):\n        raise ValueError("SOCKS 密码需为 12–255 个 UTF-8 字节，不能包含控制字符。")\n    return value\n\n\ndef safe_parents(path):\n    for parent in Path(path).absolute().parents:\n        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):\n            raise SocksError("SOCKS 私有文件路径经过符号链接或非目录，拒绝操作。")\n\n\ndef private_metadata(metadata):\n    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or\n            stat.S_IMODE(metadata.st_mode) & 0o077 or metadata.st_nlink != 1):\n        raise SocksError("SOCKS 私有文件必须是 root 所有、0600 或更严格的单链接普通文件。")\n\n\ndef private_bytes(path, limit=MAX_JSON):\n    """有界读取自己的回执/凭据；拒绝软链接、FIFO、硬链接与读取竞态。"""\n    path = Path(path).absolute()\n    safe_parents(path)\n    try:\n        before = path.lstat()\n        private_metadata(before)\n        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)\n        fd = os.open(path, flags)\n        try:\n            actual = os.fstat(fd)\n            private_metadata(actual)\n            if (before.st_dev, before.st_ino) != (actual.st_dev, actual.st_ino):\n                raise SocksError("SOCKS 私有文件身份在读取时改变，拒绝操作。")\n            with os.fdopen(fd, "rb", closefd=False) as source:\n                data = source.read(limit + 1)\n        finally:\n            os.close(fd)\n    except OSError:\n        raise SocksError("不能安全读取 SOCKS 私有文件。") from None\n    if len(data) > limit:\n        raise SocksError("SOCKS 私有文件超过允许长度。")\n    return data\n\n\ndef private_read(path):\n    try:\n        return json.loads(private_bytes(path))\n    except (ValueError, UnicodeError):\n        raise SocksError("SOCKS 私有 JSON 文件格式不兼容。") from None\n\n\ndef sync_directory(path):\n    # Linux 目录 fsync 保证 rename 持久化，崩溃后仍保留“可能已发出”的\n    # 请求标记。Windows 只运行 mock 测试，不承担生产权限语义。\n    if os.name == "posix":\n        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)\n        try:\n            os.fsync(fd)\n        finally:\n            os.close(fd)\n\n\ndef private_json(path, value):\n    path = Path(path).absolute()\n    safe_parents(path)\n    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)\n    if path.exists() or path.is_symlink():\n        private_metadata(path.lstat())\n    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8") + b"\\n"\n    fd, temporary = tempfile.mkstemp(prefix=".socks-", dir=path.parent)\n    temporary = Path(temporary)\n    try:\n        os.fchmod(fd, 0o600) if hasattr(os, "fchmod") else temporary.chmod(0o600)\n        with os.fdopen(fd, "wb") as output:\n            output.write(data)\n            output.flush()\n            os.fsync(output.fileno())\n        os.replace(temporary, path)\n        sync_directory(path.parent)\n    finally:\n        temporary.unlink(missing_ok=True)\n\n\ndef password_from_file(path):\n    try:\n        value = private_bytes(path, 4096).decode("utf-8")\n    except UnicodeError:\n        raise SocksError("SOCKS 密码文件必须使用 UTF-8。") from None\n    # 允许文本文件末尾的一次换行，保留密码本身的空格；不能用 strip()\n    # 使输入的密码与客户端使用的密码不一致。多个换行仍会被控制字符检查拒绝。\n    value = value.removesuffix("\\r\\n") if value.endswith("\\r\\n") else value.removesuffix("\\n")\n    return password(value)\n\n\ndef hidden_password():\n    """无 TTY 时禁止 getpass 降级回显；留空生成密码并只写入私有文件。"""\n    try:\n        with warnings.catch_warnings():\n            warnings.simplefilter("error", getpass.GetPassWarning)\n            first = getpass.getpass("SOCKS5 密码（输入不显示；回车生成随机密码）：")\n            if first == "":\n                return secrets.token_urlsafe(24), True\n            password(first)\n            second = getpass.getpass("再次输入 SOCKS5 密码（输入不显示）：")\n    except (EOFError, OSError, getpass.GetPassWarning):\n        raise SocksError("无法安全隐藏输入；非交互运行请使用 --socks-password-file。") from None\n    if first != second:\n        raise ValueError("两次 SOCKS5 密码不一致，尚未创建对象。")\n    return first, False\n\n\ndef json_field(value, label):\n    # 原生 json.RawMessage 返回 JSON 对象/数组。兼容已经确认过的旧数据\n    # 字符串编码，但不把缺字段、非法 JSON 或 null 伪造为有效配置。\n    if isinstance(value, str):\n        try:\n            return json.loads(value)\n        except (ValueError, UnicodeError):\n            raise SocksError(label + "不是有效 JSON。") from None\n    return copy.deepcopy(value)\n\n\ndef rows(api, name, selected_id=None):\n    request = name + ("?id=" + str(integer(selected_id, "对象 ID")) if selected_id is not None else "")\n    obj = api.request(request)\n    if not isinstance(obj, dict) or name not in obj:\n        raise SocksError("S-UI " + name + " 响应格式不兼容，未猜测对象。")\n    values = obj[name]\n    # Go 的 nil slice 在空查询时为 null，等价于没有对象，绝不等价于\n    # 一份可回写的完整用户/入站。所有非空结果都要求真实 ID。\n    if values is None:\n        return []\n    if not isinstance(values, list) or not all(isinstance(row, dict) for row in values):\n        raise SocksError("S-UI " + name + " 列表格式不兼容。")\n    result = copy.deepcopy(values)\n    ids = [integer(row.get("id"), "对象 ID") for row in result]\n    for row, value in zip(result, ids):\n        row["id"] = value\n    if len(ids) != len(set(ids)):\n        raise SocksError("S-UI 对象 ID 重复，尚未写入配置。")\n    if selected_id is not None and any(value != selected_id for value in ids):\n        raise SocksError("S-UI 按 ID 查询返回其他对象，拒绝操作。")\n    return result\n\n\ndef inventory(api):\n    current = {name: rows(api, name) for name in ("clients", "inbounds")}\n    for client in current["clients"]:\n        if not isinstance(client.get("name"), str) or not isinstance(client.get("enable"), bool):\n            raise SocksError("S-UI 用户摘要缺少名称或启用状态。")\n    for inbound in current["inbounds"]:\n        if (not isinstance(inbound.get("tag"), str) or not isinstance(inbound.get("type"), str) or\n                not isinstance(inbound.get("enable"), bool)):\n            raise SocksError("S-UI 入站摘要缺少标签、类型或启用状态。")\n    return current\n\n\ndef one_by_name(current, name, field, value):\n    found = [row for row in current[name] if row.get(field) == value]\n    if len(found) != 1:\n        raise SocksError("新增 SOCKS 对象未唯一读回；没有自动重发请求。")\n    return found[0]\n\n\ndef full_client(api, client_id, parameters, secret, inbound_ids):\n    found = rows(api, "clients", client_id)\n    if len(found) != 1:\n        raise SocksError("新增 SOCKS 用户已删除或没有唯一读回。")\n    client = found[0]\n    required = ("id", "name", "enable", "config", "inbounds", "links", "volume", "expiry")\n    if any(key not in client for key in required):\n        raise SocksError("新增 SOCKS 用户缺少完整字段，未把摘要当作完整用户。")\n    config = json_field(client["config"], "用户配置")\n    assigned = json_field(client["inbounds"], "用户入站列表")\n    links = json_field(client["links"], "用户链接列表")\n    expected = {"socks": {"username": parameters["username"], "password": secret}}\n    if (client["name"] != parameters["username"] or client["enable"] is not True or\n            config != expected or assigned != inbound_ids or not isinstance(links, list) or\n            client["volume"] != 0 or client["expiry"] != 0 or client.get("autoReset", False) is not False):\n        raise SocksError("专用 SOCKS 用户的认证、入站绑定或独立限制已改变，未启用/接管。")\n    return client\n\n\ndef full_inbound(api, inbound_id, parameters, enabled):\n    found = rows(api, "inbounds", inbound_id)\n    if len(found) != 1:\n        raise SocksError("新增 SOCKS 入站已删除或没有唯一读回。")\n    inbound = found[0]\n    required = ("id", "type", "tag", "enable", "tls_id", "addrs", "out_json", "listen", "listen_port")\n    if any(key not in inbound for key in required):\n        raise SocksError("新增 SOCKS 入站缺少完整字段，未把摘要回写为完整入站。")\n    expected_addrs = [{"server": parameters["server"], "server_port": parameters["port"]}]\n    if (inbound["type"] != "socks" or inbound["tag"] != parameters["tag"] or\n            inbound["enable"] is not enabled or inbound["tls_id"] != 0 or\n            inbound["listen"] != parameters["listen"] or inbound["listen_port"] != parameters["port"] or\n            json_field(inbound["addrs"], "入站连接地址") != expected_addrs or\n            not isinstance(json_field(inbound["out_json"], "入站客户端配置"), dict) or\n            any(key in inbound for key in ("users", "tls", "transport", "detour"))):\n        raise SocksError("新增 SOCKS 入站的身份、监听、连接地址或协议已改变，拒绝接管。")\n    return inbound\n\n\ndef read_exact(sock, length):\n    result = bytearray()\n    while len(result) < length:\n        chunk = sock.recv(length - len(result))\n        if not chunk:\n            raise SocksError("SOCKS 本机认证握手提前关闭，未确认认证生效。")\n        result.extend(chunk)\n    return bytes(result)\n\n\ndef auth_probe(address, number, user, secret, *, connector=None):\n    """只做本机握手，不发送 CONNECT/UDP ASSOCIATE，不访问任何代理目标。\n\n    错误密码完全独立随机生成。上游 SOCKS 库可能把错误的尝试密码写入\n    日志，不能用“真实密码改一个字符”的方式泄漏真实密码的大部分内容。\n    """\n    connector = connector or socket.create_connection\n    user_bytes, password_bytes = user.encode("utf-8"), secret.encode("utf-8")\n    wrong = secrets.token_urlsafe(24)\n    while wrong == secret:\n        wrong = secrets.token_urlsafe(24)\n    try:\n        with connector((address, number), timeout=5) as sock:\n            sock.settimeout(5)\n            sock.sendall(b"\\x05\\x01\\x00")\n            if read_exact(sock, 2) != b"\\x05\\xff":\n                raise SocksError("SOCKS 入站没有拒绝无密码认证，验收失败。")\n        for candidate, expected_success in ((password_bytes, True), (wrong.encode("ascii"), False)):\n            with connector((address, number), timeout=5) as sock:\n                sock.settimeout(5)\n                sock.sendall(b"\\x05\\x01\\x02")\n                if read_exact(sock, 2) != b"\\x05\\x02":\n                    raise SocksError("SOCKS 入站未选择用户名密码认证，验收失败。")\n                sock.sendall(b"\\x01" + bytes((len(user_bytes),)) + user_bytes +\n                             bytes((len(candidate),)) + candidate)\n                response = read_exact(sock, 2)\n                if response[0] != 1 or (response[1] == 0) is not expected_success:\n                    raise SocksError("SOCKS 正确/错误密码验收不一致。")\n    except (OSError, http.client.HTTPException):\n        raise SocksError("SOCKS 本机认证握手失败，未输出认证资料。") from None\n    return {"no_auth_rejected": True, "correct_password_accepted": True,\n            "wrong_password_rejected": True, "proxy_target_requested": False}\n\n\nclass SocksInstaller:\n    """manager 的独立入口；创建专用对象，不替用户改变既有认证/账单。"""\n\n    def __init__(self, deployment, host, *, binder=None, monthly=None, clock=None, probe=None):\n        self.deployment, self.host = deployment, host\n        self.paths, self.run = deployment.paths, deployment.run\n        self.binder = binder or host.SuiBinder(deployment)\n        self.monthly = monthly or host.SuiMonthlyManager(deployment, binder=self.binder)\n        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc))\n        self.probe = probe or auth_probe\n        self.receipt_path = self.paths.at(RECEIPT)\n\n    def say(self, message):\n        self.host.say(message)\n\n    @contextmanager\n    def shared_lock(self):\n        allowed = False\n        try:\n            with self.monthly.lock():\n                if self.paths.sui_monthly_config.exists() or self.paths.sui_monthly_config.is_symlink():\n                    config = self.monthly.existing()\n                    self.monthly.existing_state(config)\n                    allowed = self.monthly.timer_enabled()\n                yield\n        finally:\n            # SOCKS 操作不打印账单提示；原已启用计划仍在释放共享锁后补查。\n            self.monthly.post_lock_check(allowed, announce=False)\n\n    def existing(self):\n        if not self.receipt_path.exists() and not self.receipt_path.is_symlink():\n            return None\n        value = private_read(self.receipt_path)\n        if (not isinstance(value, dict) or value.get("owner") != OWNER or value.get("schema") != SCHEMA or\n                value.get("status") not in ("pending", "active", "cancelled", "disabled", "verification-failed") or\n                not isinstance(value.get("parameters"), dict) or not isinstance(value.get("backup"), str)):\n            raise SocksError("已有 SOCKS 回执格式、状态或所有权异常，未覆盖。")\n        return value\n\n    def folder(self):\n        safe_parents(self.paths.backups / "placeholder")\n        self.paths.backups.mkdir(parents=True, mode=0o700, exist_ok=True)\n        metadata = self.paths.backups.stat()\n        if metadata.st_uid != 0 or (os.name == "posix" and stat.S_IMODE(metadata.st_mode) & 0o022):\n            raise SocksError("SOCKS 备份父目录必须由 root 管理且其他用户不可写。")\n        prefix = self.clock().strftime("%Y%m%dT%H%M%S%fZ") + "-s-ui-socks-"\n        folder = Path(tempfile.mkdtemp(prefix=prefix, dir=self.paths.backups))\n        folder.chmod(0o700)\n        return folder\n\n    def check_service(self, service):\n        current = self.binder.discover_service(service.unit)\n        fields = ("unit", "binary", "db_folder", "database", "pid")\n        if any(getattr(current, key) != getattr(service, key) for key in fields):\n            raise SocksError("S-UI 实例或进程在操作中改变；未把旧计划提交到新实例。")\n\n    def core_running(self, api):\n        obj = api.request("status?r=sbd")\n        status = obj.get("sbd") if isinstance(obj, dict) else None\n        if (not isinstance(status, dict) or status.get("running") is not True or\n                status.get("maintenance", False) is not False):\n            raise SocksError("S-UI 核心未运行、处于维护模式或状态不兼容，尚未提交 SOCKS 修改。")\n\n    def ports_available(self, current, number, *, own_id=None):\n        # 本功能没有端口复用逻辑；同端口的其他 TCP/UDP socket 或已配置\n        # 入站都停止。不会猜测它能停用，更不会挪走 443/Nginx/SSH/FRP。\n        if any(row.get("id") != own_id and row.get("listen_port") == number for row in current["inbounds"]):\n            raise SocksError("SOCKS 端口已被其他 S-UI 入站配置使用，请选择空闲端口。")\n        result = self.run(["ss", "-H", "-lntup"], quiet=True, timeout=10)\n        if result.returncode != 0:\n            raise SocksError("读取 TCP/UDP 监听端口失败，未猜测空闲状态。")\n        parsed = self.host.parse_listening_ports(result.stdout)\n        if len(parsed) != len([line for line in result.stdout.splitlines() if line.strip()]):\n            raise SocksError("不能完整识别当前 TCP/UDP 监听端口，未猜测空闲状态。")\n        if any(row["port"] == number for row in parsed):\n            raise SocksError("SOCKS 端口已有 TCP/UDP 监听；不会停止或覆盖已有服务。")\n\n    def parameters(self, args, current):\n        def value(key, prompt, default):\n            provided = getattr(args, key, None)\n            return provided if provided is not None else self.host.ask(prompt, default)\n\n        address = str(ipaddress.ip_address(value("socks_listen", "SOCKS5 监听地址（默认仅本机；可选 0.0.0.0 / ::）", "127.0.0.1")))\n        local = self.binder.local_addresses()\n        parsed = ipaddress.ip_address(address)\n        if not parsed.is_unspecified and address not in local:\n            raise ValueError("SOCKS 监听地址必须是本机已配置的 IP，或 0.0.0.0 / ::。")\n        number = integer(value("socks_port", "SOCKS5 TCP 监听端口", "1080"), "SOCKS 端口", 1, 65535)\n        if number in (80, 443):\n            raise ValueError("SOCKS 本功能不复用 80/443，请为 ACME、HTTPS 和 REALITY 保留这些端口。")\n        chosen_user = username(value("socks_username", "新专用 SOCKS5 用户名（即 S-UI 用户名称）", "socks-user"))\n        chosen_tag = tag(value("socks_tag", "新 SOCKS5 入站标签", "socks5-" + str(number)))\n        if any(row["name"] == chosen_user for row in current["clients"]):\n            raise SocksError("该 SOCKS 用户名称已存在；本功能不会修改或复用已有凭据。")\n        if any(row["tag"] == chosen_tag for row in current["inbounds"]):\n            raise SocksError("该 SOCKS 入站标签已存在；本功能不会修改或接管已有入站。")\n        self.ports_available(current, number)\n        default_server = ("::1" if address == "::" else "127.0.0.1" if address == "0.0.0.0" else address)\n        server = str(value("socks_server", "SOCKS5 客户端连接地址（域名或 IP；用于订阅链接）", default_server)).strip()\n        try:\n            server = str(ipaddress.ip_address(server))\n        except ValueError:\n            server = self.host.domain(server)\n        if server in ("0.0.0.0", "::"):\n            raise ValueError("客户端连接地址不能填写通配监听地址。")\n        return {"listen": address, "port": number, "tag": chosen_tag,\n                "username": chosen_user, "server": server}\n\n    def persist(self, receipt, *, expected):\n        # 共享锁约束本脚本的合作进程；外部管理员可能不持锁。保存前还要\n        # 核对自己的上次回执，禁止把新写入的未决记录覆盖为另一次请求。\n        if self.existing() != expected:\n            raise SocksError("SOCKS 回执已被并发修改，未覆盖新记录或发送请求。")\n        receipt = copy.deepcopy(receipt)\n        receipt["updated_at"] = self.clock().isoformat()\n        private_json(Path(receipt["backup"]) / "receipt.json", receipt)\n        private_json(self.receipt_path, receipt)\n        return receipt\n\n    def post(self, api, service, receipt, step, form):\n        self.check_service(service)\n        receipt = self.persist({**receipt, "status": "pending", "step": step}, expected=receipt)\n        try:\n            api.request("save", form)\n        except Exception as error:\n            # HTTP 200 中的 success=false 同样是失败。只保存异常类型，\n            # 不记录 str(error)、响应正文、POST data 或认证资料。\n            failed = {**receipt, "request_error": type(error).__name__, "not_retried": True}\n            self.persist(failed, expected=receipt)\n            raise SocksError("S-UI 未确认 SOCKS 保存成功；请求可能已提交，未自动重发。回执：" +\n                             str(self.receipt_path)) from None\n        return receipt\n\n    def bound_pair(self, api, receipt, secret, *, enabled):\n        parameters = receipt["parameters"]\n        current = inventory(api)\n        client_row = one_by_name(current, "clients", "name", parameters["username"])\n        inbound_row = one_by_name(current, "inbounds", "tag", parameters["tag"])\n        if client_row["id"] != receipt["client_id"] or inbound_row["id"] != receipt["inbound_id"]:\n            raise SocksError("新增 SOCKS 对象的 ID 已改变，拒绝接管其他对象。")\n        # GetAll 的 users 是关联用户名称摘要（包括停用用户），不是可回写\n        # 的认证数组。这里只用来确认没有其他用户被并发绑定到专用入站。\n        if inbound_row.get("users") != [parameters["username"]]:\n            raise SocksError("专用 SOCKS 入站不再仅绑定本次新用户，未启用或修改。")\n        client = full_client(api, receipt["client_id"], parameters, secret, [receipt["inbound_id"]])\n        inbound = full_inbound(api, receipt["inbound_id"], parameters, enabled)\n        return current, client, inbound\n\n    def local_probe(self, api, service, receipt, secret):\n        self.check_service(service)\n        self.core_running(api)\n        current, client, inbound = self.bound_pair(api, receipt, secret, enabled=True)\n        parameters = receipt["parameters"]\n        address = parameters["listen"]\n        connect = "::1" if address == "::" else "127.0.0.1" if address == "0.0.0.0" else address\n        # 复用现有监听所有权核验，确认这确实是所选 S-UI 主进程的\n        # TCP socket，不能把另一服务碰巧回应 SOCKS 当成验收成功。\n        endpoint = self.host.SuiEndpoint("http", connect, parameters["port"], "/", connect)\n        self.binder.listeners(service, [endpoint])\n        observed = self.probe(connect, parameters["port"], parameters["username"], secret)\n        if observed != {"no_auth_rejected": True, "correct_password_accepted": True,\n                        "wrong_password_rejected": True, "proxy_target_requested": False}:\n            raise SocksError("SOCKS 本机认证验收未返回完整证据。")\n        # 握手期间可能有独立管理员改配置，再读一次，不能把旧认证证据\n        # 与新用户状态拼接成成功。此锁不被描述为跨 API 的数据库 CAS。\n        self.bound_pair(api, receipt, secret, enabled=True)\n        return observed, client, inbound\n\n    def review_pending(self, api, service, previous):\n        """重新进入时实时观察未决创建；不重发，不自动继续剩余写入。"""\n        current = inventory(api)\n        parameters = previous["parameters"]\n        clients = [row for row in current["clients"] if row["name"] == parameters.get("username")]\n        inbounds = [row for row in current["inbounds"] if row["tag"] == parameters.get("tag")]\n        self.say("上次 SOCKS 创建尚未确认；当前同名用户 " + str(len(clients)) +\n                 " 个、同标签入站 " + str(len(inbounds)) + " 个，未重新提交。")\n        # 只有“启用请求已发出”的阶段且 ID 都已经确认，才能以只读\n        # 验收把迟到的成功恢复为 active。其他半完成阶段不自动续写。\n        if previous.get("step") == "enable-sent" and previous.get("client_id") and previous.get("inbound_id"):\n            credentials = private_read(Path(previous["backup"]) / "credentials.json")\n            if not isinstance(credentials, dict) or credentials.get("username") != parameters.get("username"):\n                raise SocksError("未决 SOCKS 的私有凭据不兼容，未猜测认证。")\n            secret = password(credentials.get("password"))\n            observed, client, inbound = self.local_probe(api, service, previous, secret)\n            active = self.persist({**previous, "status": "active", "step": "verified",\n                                   "authentication": observed}, expected=previous)\n            self.say("上次启用现已通过实时认证读回；没有发送新的保存请求。")\n            return active\n        raise SocksError("请先在 S-UI 核对未决专用用户/入站及回执；本功能不会重复创建、删除或接管：" +\n                         str(self.receipt_path))\n\n    def disable_new_inbound(self, api, service, receipt):\n        """认证验收失败时只停用本次已确认的新入站，绝不恢复全数据库。\n\n        ID 在本次创建后已经确认，且在操作前列表中不存在；停用前再次\n        检查协议/标签/监听/客户端地址和服务进程。若身份改变或 API 不可用，\n        保留未决回执停止，不能盲目停用另一个管理员改变后的对象。\n        """\n        self.check_service(service)\n        current = full_inbound(api, receipt["inbound_id"], receipt["parameters"], True)\n        disabled = copy.deepcopy(current)\n        disabled["enable"] = False\n        private_json(Path(receipt["backup"]) / "inbound-disable-after-failure.json", disabled)\n        receipt = self.post(api, service, receipt, "disable-sent",\n                            {"object": "inbounds", "action": "edit", "data": canonical(disabled).decode("utf-8")})\n        full_inbound(api, receipt["inbound_id"], receipt["parameters"], False)\n        return self.persist({**receipt, "status": "disabled", "step": "disabled-after-verification-failure"},\n                            expected=receipt)\n\n    def install(self, args):\n        """直接命令入口；所有提示只在调用本功能时显示，与主菜单无关。"""\n        self.say("SOCKS5 使用用户名密码认证，本身不提供 TLS；默认仅监听本机 127.0.0.1。")\n        self.say("公网监听请使用可信网络或外层加密；本功能不修改防火墙、Nginx 或已有协议。")\n        with self.shared_lock():\n            previous = self.existing()\n            service = self.binder.discover_service(getattr(args, "sui_service", None))\n            if previous and (previous.get("service") != service.unit or\n                             previous.get("binary") != str(service.binary) or\n                             previous.get("db_folder") != str(service.db_folder)):\n                raise SocksError("已有 SOCKS 回执属于另一 S-UI 实例，未覆盖或接管。")\n            endpoint = self.binder.panel_endpoint(args, service)\n            api = self.binder.api_factory(endpoint, self.binder.access_token(args, service),\n                                         ca_file=getattr(args, "sui_ca_file", None),\n                                         insecure=getattr(args, "sui_api_insecure", False))\n            self.core_running(api)\n            if previous and previous["status"] == "pending":\n                return self.review_pending(api, service, previous)\n            current = inventory(api)\n            parameters = self.parameters(args, current)\n            supplied_file = getattr(args, "socks_password_file", None)\n            secret, generated = ((password_from_file(supplied_file), False) if supplied_file else hidden_password())\n            client = {"enable": True, "name": parameters["username"],\n                      "config": {"socks": {"username": parameters["username"], "password": secret}},\n                      "inbounds": [], "links": [], "volume": 0, "expiry": 0,\n                      "up": 0, "down": 0, "desc": "专用 SOCKS5 认证用户（由 reality-site 创建）",\n                      "group": "reality-site-socks", "remark": "", "delayStart": False,\n                      "autoReset": False, "resetDays": 0, "nextReset": 0,\n                      "totalUp": 0, "totalDown": 0}\n            inbound = {"type": "socks", "tag": parameters["tag"], "enable": False, "tls_id": 0,\n                       "listen": parameters["listen"], "listen_port": parameters["port"],\n                       "addrs": [{"server": parameters["server"], "server_port": parameters["port"]}],\n                       "out_json": {}}\n            folder = self.folder()\n            private_json(folder / "inventory-before.json", current)\n            private_json(folder / "receipt-before.json", previous or {})\n            private_json(folder / "credentials.json", {"username": parameters["username"], "password": secret,\n                                                       "generated": generated})\n            private_json(folder / "client-new.json", client)\n            private_json(folder / "inbound-new-disabled.json", inbound)\n            self.binder.official_backup(service, folder)\n            self.say("即将新建专用 SOCKS5：" + parameters["username"] + " / " + parameters["tag"] +\n                     "；监听 " + parameters["listen"] + ":" + str(parameters["port"]))\n            self.say("客户端连接地址：" + parameters["server"] + ":" + str(parameters["port"]) + "。")\n            self.say("该专用用户：流量不限、永不过期、不开原生自动重置，不共享其他用户的月度账单。")\n            self.say("后续须保持至少一个有效认证用户；停用/删除最后一个用户前应先停用 SOCKS 入站。")\n            self.say("私有备份与认证资料：" + str(folder) + "（目录 0700，文件 0600；密码不回显）。")\n            explicit = all(getattr(args, key, None) is not None for key in SOCKS_ARGUMENTS)\n            if not explicit and not self.host.confirm_yes_no("确认创建以上专用用户和入站"):\n                self.say("已保留私有候选和备份，尚未发送任何 S-UI 保存请求。")\n                return None\n            # 备份/确认期间不能沿用旧列表或旧实例；名称及端口须再次核实。\n            self.check_service(service)\n            self.core_running(api)\n            latest = inventory(api)\n            if (any(row["name"] == parameters["username"] for row in latest["clients"]) or\n                    any(row["tag"] == parameters["tag"] for row in latest["inbounds"])):\n                raise SocksError("确认期间出现同名 SOCKS 对象，尚未发送创建请求。")\n            self.ports_available(latest, parameters["port"])\n            receipt = {"owner": OWNER, "schema": SCHEMA, "status": "pending", "step": "prepared",\n                       "service": service.unit, "binary": str(service.binary), "db_folder": str(service.db_folder),\n                       "database": str(service.database), "pid": service.pid, "endpoint": asdict(endpoint),\n                       "parameters": parameters, "backup": str(folder), "credential_file": str(folder / "credentials.json"),\n                       "client_id": None, "inbound_id": None, "created_at": self.clock().isoformat(),\n                       "operation_id": secrets.token_hex(16), "before_inventory_hash": fingerprint(latest)}\n            receipt = self.persist(receipt, expected=previous)\n            receipt = self.post(api, service, receipt, "client-sent",\n                                {"object": "clients", "action": "new", "data": canonical(client).decode("utf-8")})\n            saved = one_by_name(inventory(api), "clients", "name", parameters["username"])\n            if any(row["id"] == saved["id"] for row in latest["clients"]):\n                raise SocksError("SOCKS 创建返回已有用户 ID，未继续创建入站。")\n            confirmed = full_client(api, saved["id"], parameters, secret, [])\n            private_json(folder / "client-before-inbound.json", confirmed)\n            receipt = self.persist({**receipt, "client_id": saved["id"], "step": "client-confirmed"}, expected=receipt)\n            # 即使面板核心正在运行，这次 new 的 enable=false 也不启动监听；\n            # initUsers 会在数据库事务中把新入站 ID 加到专用用户 inbounds。\n            self.ports_available(inventory(api), parameters["port"])\n            receipt = self.post(api, service, receipt, "inbound-sent",\n                                {"object": "inbounds", "action": "new", "data": canonical(inbound).decode("utf-8"),\n                                 "initUsers": str(receipt["client_id"])})\n            saved_inbound = one_by_name(inventory(api), "inbounds", "tag", parameters["tag"])\n            if any(row["id"] == saved_inbound["id"] for row in latest["inbounds"]):\n                raise SocksError("SOCKS 创建返回已有入站 ID，拒绝启用。")\n            receipt = self.persist({**receipt, "inbound_id": saved_inbound["id"],\n                                    "step": "inbound-confirmed"}, expected=receipt)\n            current, confirmed, disabled = self.bound_pair(api, receipt, secret, enabled=False)\n            private_json(folder / "client-bound.json", confirmed)\n            private_json(folder / "inbound-before-enable.json", disabled)\n            self.check_service(service)\n            self.core_running(api)\n            self.ports_available(current, parameters["port"], own_id=receipt["inbound_id"])\n            # 对完整的最新专用入站仅改 enable，一律不把列表摘要或 users\n            # 回写给 API；后端启用时从已确认的数据库客户端注入真实认证。\n            current, confirmed, disabled = self.bound_pair(api, receipt, secret, enabled=False)\n            candidate = copy.deepcopy(disabled)\n            candidate["enable"] = True\n            private_json(folder / "inbound-enable.json", candidate)\n            receipt = self.post(api, service, receipt, "enable-sent",\n                                {"object": "inbounds", "action": "edit", "data": canonical(candidate).decode("utf-8")})\n            # 出错不重发启用或全库恢复。对于已确认创建的新入站，认证\n            # 验收失败会尝试单独停用；保存响应不明则在 post() 内停止。\n            try:\n                observed, confirmed, enabled = self.local_probe(api, service, receipt, secret)\n            except Exception as error:\n                receipt = self.persist({**receipt, "verification_error": type(error).__name__}, expected=receipt)\n                try:\n                    self.disable_new_inbound(api, service, receipt)\n                except Exception:\n                    raise SocksError("SOCKS 认证验收失败，停用新入站也未能确认；未重试或删除对象，请立即核对回执：" +\n                                     str(self.receipt_path)) from None\n                raise SocksError("SOCKS 认证验收失败，已停用本次新建入站；用户和备份保留，请核对回执：" +\n                                 str(self.receipt_path)) from None\n            private_json(folder / "client-after.json", confirmed)\n            private_json(folder / "inbound-after.json", enabled)\n            receipt = self.persist({**receipt, "status": "active", "step": "verified",\n                                    "authentication": observed}, expected=receipt)\n            self.say("SOCKS5 已创建并验证：无认证被拒绝，正确密码可认证，错误密码被拒绝。")\n            self.say("回执：" + str(self.receipt_path) + "；认证资料：" + str(folder / "credentials.json"))\n            return receipt\n\n\n# 保留简单别名，便于与其他独立助手一样从测试或维护代码加载。\nInstaller = SocksInstaller\n'
YOUTUBE_SOURCE = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""S-UI 服务端 YouTube/Music 域名路由；独立回执，可从实时配置撤销。\n\nGUARD_MODULE 由 manager 显式注入，单文件部署也使用相同的保存事务。\n服务端只知道目标域名/IP，不能可靠识别同设备上的 App。默认优先\nMusic：共享 API、图片与 googlevideo.com 媒体直连 VPS；部分普通\nYouTube 视频因此也直连。此限制在最终保存前明确展示。\n"""\nfrom __future__ import annotations\n\nimport copy\nfrom pathlib import Path\n\n\nguard = GUARD_MODULE\nMUSIC_DOMAINS = ("music.youtube.com",)\nSHARED_DOMAINS = ("youtubei.youtube.com", "youtubei.googleapis.com", "youtube.googleapis.com",\n                  "yt3.ggpht.com", "yt4.ggpht.com")\nSHARED_SUFFIXES = ("googlevideo.com", "ytimg.com")\nYOUTUBE_SUFFIXES = ("youtube.com", "youtu.be", "youtube-nocookie.com")\nPROXY_OUTBOUND_TYPES = frozenset(("socks", "http", "shadowsocks", "vmess", "vless", "trojan",\n                                 "hysteria", "hysteria2", "tuic", "wireguard", "ssh", "tor",\n                                 "anytls", "shadowtls", "naive"))\n\n\ndef _names(value):\n    return [value] if isinstance(value, str) else value if isinstance(value, list) else []\n\n\ndef _scope_matches(rule, inbound_tags):\n    # 无作用域或反向匹配保守视为可能影响所选入站；不凭未知 logical\n    # 条件宣称“肯定不匹配”后越过已有安全策略。\n    scope = guard._inbound_scope(rule)\n    return rule.get("invert", False) or scope is None or bool(set(scope).intersection(inbound_tags))\n\n\ndef _dns_only(rule):\n    return set(_names(rule.get("protocol"))) == {"dns"} and not rule.get("invert", False)\n\n\ndef _is_route(rule):\n    return rule.get("action", "route" if "outbound" in rule else "") == "route"\n\n\ndef _media_overlap(rule):\n    """仅对明确的精确域名/后缀证明不重叠；未知 matcher 保守报告冲突。"""\n    if _dns_only(rule):\n        return False\n    if rule.get("invert") or rule.get("type") == "logical" or any(\n            key in rule for key in ("domain_keyword", "domain_regex", "rule_set")):\n        return True\n    domains, suffixes = _names(rule.get("domain")), _names(rule.get("domain_suffix"))\n    if not domains and not suffixes:\n        return True\n    exact = set(MUSIC_DOMAINS + SHARED_DOMAINS)\n    media_suffixes = SHARED_SUFFIXES + YOUTUBE_SUFFIXES\n    for name in domains:\n        if not isinstance(name, str):\n            return True\n        name = name.lower().rstrip(".")\n        if name in exact or any(name == suffix or name.endswith("." + suffix) for suffix in media_suffixes):\n            return True\n    for suffix in suffixes:\n        if not isinstance(suffix, str):\n            return True\n        suffix = suffix.lower().strip(".")\n        if any(name == suffix or name.endswith("." + suffix) for name in exact):\n            return True\n        if any(suffix == other or suffix.endswith("." + other) or other.endswith("." + suffix)\n               for other in media_suffixes):\n            return True\n    return False\n\n\ndef _role(rule, role, scope):\n    """固定域名范围和入站身份，只允许出站值及 sniff 参数的手工编辑。"""\n    if not isinstance(rule, dict) or guard._inbound_scope(rule) != scope:\n        return False\n    if role == "sniff":\n        return (rule.get("action") == "sniff" and {"inbound", "action"} <= set(rule) and\n                set(rule) <= {"inbound", "action", "sniffer", "timeout"})\n    expected = {"inbound", "action", "outbound"}\n    domain = MUSIC_DOMAINS if role == "music" else SHARED_DOMAINS if role == "shared" else ()\n    suffix = SHARED_SUFFIXES if role == "shared" else YOUTUBE_SUFFIXES if role == "youtube" else ()\n    if domain:\n        expected.add("domain")\n    if suffix:\n        expected.add("domain_suffix")\n    try:\n        guard.valid_tag(rule.get("outbound"))\n    except ValueError:\n        return False\n    return (set(rule) == expected and rule.get("action") == "route" and\n            set(_names(rule.get("domain"))) == set(domain) and\n            set(_names(rule.get("domain_suffix"))) == set(suffix))\n\n\ndef live_block(config, previous):\n    """唯一完整旧块可移位；编辑模式只检查历史位置与未改变的前缀。"""\n    if (not isinstance(previous, dict) or previous.get("owner") != guard.OWNER or\n            previous.get("schema") != guard.SCHEMA or previous.get("feature") != "youtube"):\n        raise RuntimeError("YouTube 回执归属或版本异常。")\n    managed = previous.get("managed")\n    if (not isinstance(managed, dict) or managed.get("rule_sets") != [] or managed.get("dns_servers") != [] or\n            not isinstance(managed.get("rules"), list) or len(managed["rules"]) != 4):\n        raise RuntimeError("YouTube 回执缺少完整四规则块，未猜测删除对象。")\n    expected = managed["rules"]\n    scope = guard._inbound_scope(expected[0])\n    roles = ("sniff", "music", "shared", "youtube")\n    if scope is None or not all(_role(rule, role, scope) for rule, role in zip(expected, roles)):\n        raise RuntimeError("YouTube 回执的域名范围或入站身份异常。")\n    rules = guard._array(guard._section(config, "route"), "rules")\n    starts = [index for index in range(max(0, len(rules) - len(expected) + 1))\n              if rules[index:index + len(expected)] == expected]\n    if len(starts) > 1:\n        raise RuntimeError("存在多个完整 YouTube 旧块，归属歧义，未删除任何规则。")\n    if starts:\n        start = starts[0]\n    else:\n        start = managed.get("rule_start")\n        if (isinstance(start, bool) or not isinstance(start, int) or start < 0 or start + 4 > len(rules) or\n                guard.fingerprint(rules[:start]) != managed.get("prefix_hash") or\n                not all(_role(rule, role, scope) for rule, role in zip(rules[start:start + 4], roles))):\n            raise RuntimeError("YouTube 旧块已混插、移位并编辑或改变身份，无法证明归属；保留现状并停止。")\n    return {"rules": copy.deepcopy(rules[start:start + 4]), "start": start}\n\n\ndef insertion_index(config, inbound_tags, *, cn_previous=None):\n    """不越过中国屏蔽和前置 reject/DNS，只在普通路由之前加入新策略。"""\n    rules = guard._array(guard._section(config, "route"), "rules")\n    lower = 0\n    if cn_previous and cn_previous.get("status") == "active":\n        current = guard.live_managed_block(config, cn_previous)\n        lower = max(current["rule_indices"]) + 1\n    allowed = {"reject", "sniff", "resolve", "hijack-dns", "route-options"}\n    # 不能在第一条普通 route 处直接结束扫描：它可能只匹配 example.com，\n    # 后面却还有 private IP reject。提前加入媒体 Direct 会绕过原本可达的\n    # 拒绝。以整份实时规则中最后一条适用保护为下界，再检查此前路由。\n    for index, rule in enumerate(rules):\n        if not _scope_matches(rule, inbound_tags):\n            continue\n        if rule.get("action") in allowed or _dns_only(rule):\n            lower = max(lower, index + 1)\n        elif not _is_route(rule):\n            raise RuntimeError(f"第 {index + 1} 条路由动作无法安全判断插入位置；未修改其优先级。")\n    for index, rule in enumerate(rules[:lower]):\n        if _scope_matches(rule, inbound_tags) and _is_route(rule) and _media_overlap(rule):\n            raise RuntimeError(f"第 {index + 1} 条前置 route 会抢先匹配 YouTube/Music；未越过已有拒绝、DNS 或中国屏蔽规则。")\n    for index in range(lower, len(rules)):\n        rule = rules[index]\n        if not _scope_matches(rule, inbound_tags) or _dns_only(rule):\n            continue\n        if _is_route(rule):\n            return index\n    return len(rules)\n\n\ndef build_plan(config, inbound_tags, direct_outbound, youtube_outbound, core_version,\n               *, previous=None, cn_previous=None):\n    """纯函数；Music 与共享域名 Direct，普通 YouTube 域名走显式选中出站。"""\n    guard.parse_version(core_version)\n    tags = list(dict.fromkeys(guard.valid_tag(tag) for tag in inbound_tags))\n    direct, youtube = guard.valid_tag(direct_outbound), guard.valid_tag(youtube_outbound)\n    if not tags or direct == youtube:\n        raise ValueError("必须选择代理入站以及两个不同的现有 Direct/澳门出站。")\n    result = copy.deepcopy(config)\n    previous = guard.reactivated_receipt(result, previous)\n    route = guard._section(result, "route")\n    old_rules = guard._array(route, "rules")\n    if previous and previous.get("status") == "active":\n        current = live_block(result, previous)\n        del old_rules[current["start"]:current["start"] + 4]\n        route["rules"] = old_rules\n        result["route"] = route\n    start = insertion_index(result, tags, cn_previous=cn_previous)\n    rules = [{"inbound": tags, "action": "sniff", "sniffer": ["http", "tls", "quic"]},\n             {"inbound": tags, "domain": list(MUSIC_DOMAINS), "action": "route", "outbound": direct},\n             {"inbound": tags, "domain": list(SHARED_DOMAINS), "domain_suffix": list(SHARED_SUFFIXES),\n              "action": "route", "outbound": direct},\n             {"inbound": tags, "domain_suffix": list(YOUTUBE_SUFFIXES), "action": "route", "outbound": youtube}]\n    route["rules"] = old_rules[:start] + rules + old_rules[start:]\n    result["route"] = route\n    guard.canonical(result)\n    return {"config": result, "managed": {"rules": rules, "rule_sets": [], "dns_servers": [],\n            "rule_start": start, "prefix_hash": guard.fingerprint(old_rules[:start])},\n            "parameters": {"inbound_tags": tags, "direct_outbound": direct, "youtube_outbound": youtube,\n                           "shared_policy": "direct", "core_version": str(core_version).lstrip("v")}}\n\n\ndef build_removal_plan(config, previous, core_version):\n    guard.parse_version(core_version)\n    current = live_block(config, previous)\n    result = copy.deepcopy(config)\n    route = guard._section(result, "route")\n    rules = guard._array(route, "rules")\n    del rules[current["start"]:current["start"] + 4]\n    route["rules"] = rules\n    result["route"] = route\n    return {"config": result, "managed": {"rules": [], "rule_sets": [], "dns_servers": []},\n            "parameters": dict(previous["parameters"], core_version=str(core_version).lstrip("v")),\n            "former_managed": {"rules": current["rules"], "rule_sets": [], "dns_servers": []},\n            "operation": "remove", "final_status": "removed"}\n\n\nclass YouTubeRouter(guard.RouteGuard):\n    """与中国屏蔽共享锁/提交观察，用独立回执证明这四条规则的归属。"""\n    feature = "youtube"\n\n    def __init__(self, deployment, host, **kwargs):\n        super().__init__(deployment, host, **kwargs)\n        self.receipt_path = self.paths.at("/var/lib/reality-site/s-ui-youtube.json")\n\n    def china_receipt(self, service):\n        path = self.paths.at("/var/lib/reality-site/s-ui-route-guard.json")\n        if not path.exists() and not path.is_symlink():\n            return None\n        receipt = guard.private_read(path)\n        if receipt.get("service") != service.unit or receipt.get("db_folder") != str(service.db_folder):\n            return None\n        return receipt\n\n    def selection(self, args, inventory, previous):\n        selectable = [row for row in inventory["inbounds"]\n                      if row["type"] in guard.PROXY_TYPES and row.get("enable", True)]\n        if not selectable:\n            raise RuntimeError("没有可选的已启用代理入站。")\n        self.say("应用 YouTube/Music 分流的已启用代理入站：")\n        for index, row in enumerate(selectable, 1):\n            self.say(f"  {index}: {guard.clean_label(row[\'tag\'])} / {guard.clean_label(row[\'type\'])}")\n        given = getattr(args, "sui_inbound_tags", None)\n        if given is not None:\n            tags = [guard.valid_tag(value.strip()) for value in given.split(",") if value.strip()]\n        else:\n            default = ",".join(str(index) for index in range(1, len(selectable) + 1))\n            entered = self.host.ask("选择入站序号（回车全选，多个用逗号分隔）", default) or default\n            if not guard.re.fullmatch(r"\\d+(?:\\s*,\\s*\\d+)*", entered):\n                raise ValueError("入站多选仅接受本轮列表的数字序号。")\n            indices = list(dict.fromkeys(int(value.strip()) for value in entered.split(",")))\n            if any(value < 1 or value > len(selectable) for value in indices):\n                raise ValueError("入站序号超出当前可选列表。")\n            tags = [selectable[value - 1]["tag"] for value in indices]\n        if not tags or not set(tags) <= {row["tag"] for row in selectable}:\n            raise ValueError("所选入站不在当前已启用代理列表。")\n        # direct 的非空 detour 表示仍经另一出站；不能以 type 或名称冒充\n        # VPS 本机直连。澳门出口的位置无法由标签证明，必须显式选择。\n        direct_rows = [row for row in inventory["outbounds"] if row["type"] == "direct" and not row.get("detour")]\n        proxy_rows = [row for row in inventory["outbounds"] if row["type"] in PROXY_OUTBOUND_TYPES]\n        if not direct_rows or not proxy_rows:\n            raise RuntimeError("请先在 S-UI 出站管理创建无 detour 的 direct 与澳门代理出站。")\n        parameters = previous.get("parameters", {}) if previous else {}\n\n        def choose(rows, argument, key, title):\n            self.say(title + "：")\n            for row in rows:\n                self.say("  " + guard.clean_label(row["tag"]) + " / " + guard.clean_label(row["type"]))\n            supplied = getattr(args, argument, None)\n            preferred = parameters.get(key)\n            default = preferred if preferred in {row["tag"] for row in rows} else ""\n            # 单选始终只选一个 tag；空值只可复用实时核验仍存在的旧值。\n            value = supplied if supplied is not None else self.host.ask("选择一个现有出站 tag", default)\n            if value not in {row["tag"] for row in rows}:\n                raise ValueError("必须明确选择本轮列出的一个现有出站 tag。")\n            return value\n\n        direct = choose(direct_rows, "sui_music_outbound", "direct_outbound", "Music 使用的 VPS Direct 出站")\n        youtube = choose(proxy_rows, "sui_youtube_outbound", "youtube_outbound", "YouTube 使用的澳门代理出站（请确认实际出口）")\n        return list(dict.fromkeys(tags)), direct, youtube\n\n    def complete(self, receipt, observation):\n        receipt = copy.deepcopy(receipt)\n        receipt.update(status=receipt.get("final_status", "active"), verified_at=self.clock().isoformat(),\n                       observed_core=observation["status"])\n        guard.private_json(self.receipt_path, receipt)\n        if receipt["status"] == "removed":\n            self.say("已取消本脚本的 YouTube/Music 配置，保留中国屏蔽及其他原路由；核心重建已确认。")\n        else:\n            self.say("YouTube/Music 路由已读回一致并确认核心重建。Music 和共享媒体优先 VPS Direct。")\n            self.say("部分 YouTube 视频也会 Direct；域名规则不能准确区分同设备的两个 App。")\n        return receipt\n\n    def setup(self, settings, args, *, remove=False):\n        with self.shared_lock():\n            previous, service, endpoint, api = self.connect(args)\n            if previous and previous["status"] not in ("active", "removed"):\n                return self.resume_pending(api, previous)\n            self.other_pending(service)\n            snapshot, inventory, initial = guard.load_snapshot(api), guard.load_inventory(api), guard.core_status(api)\n            if not initial["running"] or initial["maintenance"]:\n                raise RuntimeError("核心未运行或处于维护模式，尚未修改 YouTube 配置。")\n            ownership_previous = guard.reactivated_receipt(snapshot.config, previous)\n            if remove:\n                if not previous:\n                    self.say("没有本脚本创建的 YouTube 回执，未删除管理员规则。")\n                    return None\n                if ownership_previous["status"] == "removed":\n                    plan = {"config": snapshot.config, "managed": previous["managed"],\n                            "parameters": dict(previous["parameters"], core_version=initial["core_version"])}\n                    return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory, {})\n                plan = build_removal_plan(snapshot.config, ownership_previous, initial["core_version"])\n            else:\n                preferences = ownership_previous\n                if ownership_previous and ownership_previous["status"] == "active":\n                    current = live_block(snapshot.config, ownership_previous)\n                    preferences = copy.deepcopy(ownership_previous)\n                    preferences["parameters"].update(direct_outbound=current["rules"][1]["outbound"],\n                                                      youtube_outbound=current["rules"][3]["outbound"])\n                tags, direct, youtube = self.selection(args, inventory, preferences)\n                plan = build_plan(snapshot.config, tags, direct, youtube, initial["core_version"],\n                                  previous=ownership_previous, cn_previous=self.china_receipt(service))\n                if previous and previous["status"] == "removed" and ownership_previous["status"] == "active":\n                    plan["final_status"] = "active"\n            if plan["config"] == snapshot.config:\n                return self.refresh_active(previous, plan, endpoint, service, api, snapshot, inventory, {})\n            folder = self.folder()\n            guard.private_json(folder / "base-before.json", snapshot.config)\n            guard.private_json(folder / "receipt-before.json", previous or {})\n            guard.private_json(folder / "base-candidate.json", plan["config"])\n            guard.private_json(folder / "managed-block.json", plan["managed"])\n            self.binder.official_backup(service, folder)\n            if remove:\n                self.say("即将只移除当前可证明归属的四条 YouTube/Music 规则，保留全部其他配置。")\n            else:\n                fragment = {"log": {"level": "error"},\n                            "outbounds": [{"type": "direct", "tag": tag} for tag in (direct, youtube)],\n                            "route": {"rules": plan["managed"]["rules"]}}\n                checked = folder / "youtube-syntax-fragment.json"\n                guard.private_json(checked, fragment)\n                with self.matching_checker(args, initial["core_version"]) as binary:\n                    self.run([binary, "check", "-c", checked], quiet=True, timeout=30)\n                self.say("Music 与共享 API/图片/googlevideo.com 媒体：" + guard.clean_label(direct))\n                self.say("其余 youtube.com / youtu.be / youtube-nocookie.com：" + guard.clean_label(youtube))\n                self.say("共享域名优先 Music 直连；部分 YouTube 视频也会直连，不能保证按 App 完全区分。")\n                self.say("Direct 指本台 VPS 出口，已有前置拒绝/DNS/中国屏蔽规则继续生效。")\n                self.say("四规则片段已通过同版本 checker；真实媒体访问需要客户端验证。")\n            self.say("完整候选与原生数据库备份：" + str(folder))\n            if snapshot.stamp is None:\n                self.say("面板无 configStamp：会保存前复核，但无法消除外部管理员同时写入的窗口。")\n            return self.submit_plan(api, snapshot, inventory, initial, plan, previous, folder, service, endpoint,\n                                    prompt="确认取消 YouTube/Music 配置" if remove else "确认保存以上 YouTube/Music 路由")\n'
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
        zone = self.paths.at("/usr/share/zoneinfo/" + self.SHANGHAI)
        if not zone.is_file():
            # 最小化 Debian 镜像可能没有 tzdata，仅在缺失时安装原生时区数据库。
            self.run(["apt-get", "update"], timeout=600)
            self.run(["apt-get", "install", "-y", "--no-install-recommends", "tzdata"], timeout=600)
        if not zone.is_file():
            raise RuntimeError("tzdata 未提供 Asia/Shanghai，尚未修改时区。")
        previous = self.run(["timedatectl", "show", "--property=Timezone", "--value"], quiet=True).stdout.strip()
        if not previous:
            raise RuntimeError("无法读取当前系统时区，尚未修改配置。")
        localtime = self.paths.at("/etc/localtime")
        timezone = self.paths.at("/etc/timezone")
        if timezone.is_symlink() or (timezone.exists() and not timezone.is_file()):
            raise RuntimeError("/etc/timezone 类型异常，请先核对。")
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
        if marker.exists() or marker.is_symlink():
            # 安装标记的 port 是安装时快照；管理员修改实际 config.listen
            # 后必须采用新值，不能在 settings 已识别新端口后又误报旧端口。
            actual_port = self._openlist_actual()["site_port"]
            if actual_port != settings.site_port:
                raise RuntimeError("已有 OpenList Lite 实际端口为 " + str(actual_port) +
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
        resolved = certificate_addresses(settings.domain, public_resolver=public_certificate_addresses)
        say("HTTP-01 检查使用的域名地址：" + ", ".join(resolved))
        say("请确保这些地址的公网 TCP 80 持续可达，申请成功后也不要关闭；错误的 AAAA 或 CDN 代理可能导致验证失败。")
        self.bootstrap(settings)
        self.install_acme(settings)
        # 不硬编码 --keylength，交由官方 acme.sh 使用自身默认值。新版默认
        # 使用 ECC，已不再接受普通 ec-256 申请；安装仍用 --ecc 和固定路径。
        # 日后续期由 acme.sh 管理，不添加 --force 去绕过官方检查。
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
        for name in ("s-ui-route-guard.json", "s-ui-youtube.json"):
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
                raise RuntimeError("原月度账本仍有未决/未知请求；请先核查并通过菜单 12 确认，"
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
        "sui-monthly-status", "sui-monthly-stop", "sui-monthly-acknowledge", "sui-socks", "network-tune"])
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
    result.add_argument("--sui-youtube-outbound", help="YouTube 使用的现有澳门代理出站 tag；不能凭名称自动认定出口位置")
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


def execute_action(args, *, interactive=False):
    """只执行一项动作；其事务、回滚与 finally 完成后才把控制权交回菜单。"""
    if args.action != "network-tune" and tuning_arguments_supplied(args):
        raise ValueError("--tune-* 参数只用于独立 network-tune 动作。")
    if getattr(args, "hostname", None) is not None and args.action != "hostname":
        raise ValueError("--hostname 只用于 hostname 动作。")
    if args.action != "sui-socks" and any(getattr(args, key, None) is not None for key in SOCKS_ARGUMENTS):
        raise ValueError("--socks-* 参数只用于独立 sui-socks 动作。")
    sui_actions = ("sui-route", "sui-route-remove", "sui-youtube", "sui-youtube-remove",
                   "sui-panel-off", "sui-panel-on", "sui-monthly-setup",
                   "sui-monthly-status", "sui-monthly-stop", "sui-monthly-acknowledge", "sui-socks")
    sui_keys = ("sui_service", "sui_url", "sui_connect", "sui_token_file", "sui_new_token", "sui_ca_file", "sui_api_insecure",
                "sui_client_ids", "sui_first_reset", "sui_timezone", "sui_anchor_day", "sui_reenable",
                "sui_new_plan", "sui_ack_client", "sui_confirm_core_applied", "sui_inbound_tags",
                "sui_probe_outbound", "sui_probe_domains", "sui_route_checker",
                "sui_music_outbound", "sui_youtube_outbound")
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
    if args.action not in ("sui-route", "sui-youtube") and any(getattr(args, key) is not None for key in
            ("sui_inbound_tags", "sui_route_checker")):
        raise ValueError("入站选择和规则检查参数只用于 sui-route / sui-youtube 安装动作。")
    if args.action != "sui-route" and any(getattr(args, key) is not None for key in
            ("sui_probe_outbound", "sui_probe_domains")):
        raise ValueError("连通性检测参数只用于 sui-route。")
    if args.action != "sui-youtube" and any(getattr(args, key) is not None for key in
            ("sui_music_outbound", "sui_youtube_outbound")):
        raise ValueError("Music/YouTube 出站参数只用于 sui-youtube 安装动作。")
    if args.action == "network-tune":
        if args.apply or args.kernel_package:
            raise ValueError("--apply / --kernel-package 只用于独立内核维护动作。")
        # 仅借用 Deployment 的路径和执行器，不读站点/证书/S-UI 状态，
        # 也不进入账单锁；坏网站配置不能阻止从头测绘当前 VPS 的网络。
        deployment = Deployment()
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
    settings = deployment.settings(args, interactive=True) if interactive and args.action == "acme" else deployment.settings(args)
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


def menu_arguments(base, action):
    """每次从解析器默认值重建参数，只传递当前动作相关的显式输入。"""
    args = parser().parse_args([action])
    common = ("domain", "email", "site_port", "reality_port", "tls_port", "legacy_port",
              "sni_backend", "remove_sni_backend")
    sui = ("sui_service", "sui_url", "sui_connect", "sui_token_file", "sui_new_token", "sui_ca_file", "sui_api_insecure")
    keys = [] if action in ("network-tune", "sui-socks", "sui-route-remove",
                            "sui-youtube", "sui-youtube-remove") else list(common)
    if action == "network-tune":
        keys.extend(TUNE_VALUE_ARGUMENTS + TUNE_FLAG_ARGUMENTS)
    if action.startswith("sui-"):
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
        keys.extend(("sui_inbound_tags", "sui_music_outbound", "sui_youtube_outbound", "sui_route_checker"))
    if action == "sui-socks":
        keys.extend(SOCKS_ARGUMENTS)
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


def main():
    base = parser().parse_args()
    # 主菜单可以携带选项供第 16 项使用；其他直接入口（含月度子菜单）
    # 必须在请求输入或实例化业务管理器之前拒绝不属于当前动作的调优选项。
    if base.action not in ("menu", "network-tune") and tuning_arguments_supplied(base):
        raise ValueError("--tune-* 参数只用于独立 network-tune 动作。")
    if base.action != "sui-socks" and any(getattr(base, key, None) is not None for key in SOCKS_ARGUMENTS):
        raise ValueError("--socks-* 参数只用于独立 sui-socks 动作。")
    require_system()
    if base.action == "sui-monthly-menu":
        return monthly_menu(base)
    if base.action != "menu":
        # 自动化调用明确动作时保持单次执行及原错误退出码，不进入交互循环。
        return execute_action(base)
    choices = {"1": "site", "2": "acme", "3": "nginx", "5": "status",
               "6": "kernel-check", "7": "kernel-upgrade", "8": "kernel-cleanup",
               "9": "sui-route", "10": "sui-panel-off", "11": "sui-panel-on", "13": "ports",
               "14": "hostname", "15": "timezone-shanghai", "16": "network-tune",
               "17": "sui-route-remove", "18": "sui-youtube", "19": "sui-youtube-remove"}
    while True:
        say("\nReality Site 管理\n1. 安装伪装站\n2. 申请/安装证书\n3. 配置 Nginx\n5. 查看状态\n6. 检查内核更新\n7. 升级内核\n8. 清理旧内核\n9. S-UI 屏蔽代理回国流量\n10. 关闭公网面板\n11. 恢复公网面板\n12. S-UI 自然月计划\n13. 检查在用端口\n14. 修改主机名\n15. 设置上海时区（UTC+8）\n16. 一键测试与调优\n17. S-UI 取消屏蔽代理回国流量\n18. S-UI YouTube Music 直连、YouTube 澳门\n19. S-UI 取消 YouTube 配置\n0. 退出\n")
        try:
            selected = ask("请选择")
        except KeyboardInterrupt:
            say("输入 0 退出脚本。")
            continue
        if selected == "0":
            return 0
        if selected == "12":
            monthly_menu(base)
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
