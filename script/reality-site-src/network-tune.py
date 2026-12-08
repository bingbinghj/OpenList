#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Debian 原生网络测绘与可回滚调优。

该助手需要 Win11 配套程序测量家庭宽带到 VPS 的真实链路。测绘阶段只
创建本轮测试进程和临时文件；算法对比通过本工具的可审查 socket hook
设置 iperf 子进程，绝不先修改全机拥塞控制。全机 sysctl 仅在生成候选
后暂时试用，并通过看门狗和匹配值回滚保护。所有控制请求双向 HMAC，
不会通过明文 HTTP 传递一次性 secret 或 S-UI 的令牌。
"""

from __future__ import annotations

import atexit
import base64
import copy
import ctypes
from dataclasses import dataclass
import datetime
import fnmatch
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import stat
import statistics
import subprocess
import sys
import tempfile
import threading
import time

try:
    import fcntl
except ImportError:  # Windows 只运行模拟测试；正式写入仅允许原生 Linux。
    fcntl = None


PROTOCOL = 1
OWNER = "reality-site-network-tune"
MARKER = "# Managed by " + OWNER
MAX_BODY = 2 * 1024 * 1024
MAX_SESSION_SECONDS = 45 * 60
MiB = 1024 * 1024
GiB = 1024 * MiB
SYSCTL_KEYS = (
    "net.ipv4.tcp_congestion_control", "net.core.default_qdisc",
    "net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem", "net.core.rmem_max",
    "net.core.wmem_max", "net.ipv4.tcp_moderate_rcvbuf",
    "net.ipv4.tcp_slow_start_after_idle", "vm.swappiness",
)
CASE_KINDS = {"ping", "tcp", "udp"}
CASE_PHASES = {"baseline", "algorithm", "candidate", "fallback", "verify"}
HEX32 = re.compile(r"[a-f0-9]{32}\Z")
HEX64 = re.compile(r"[a-f0-9]{64}\Z")


class TuneError(RuntimeError):
    """仅此异常内容允许直接展示，原始网络异常和控制 body 不写入终端。"""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def finite(value, name, minimum=0, maximum=float("inf")):
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or
            not math.isfinite(value) or not minimum <= value <= maximum):
        raise TuneError(name + " 必须是范围内的有限数值。")
    return value


def integer(value, name, minimum=0, maximum=(1 << 63) - 1):
    finite(value, name, minimum, maximum)
    if not isinstance(value, int):
        raise TuneError(name + " 必须是整数。")
    return value


def digest(body):
    return hashlib.sha256(body).hexdigest()


def request_signature(secret, method, path, session_id, timestamp, nonce, body):
    message = "\n".join((method, path, session_id, str(timestamp), nonce, digest(body)))
    return hmac.new(secret, message.encode("utf-8"), hashlib.sha256).hexdigest()


def response_signature(secret, nonce, status, timestamp, body):
    message = "\n".join(("RESPONSE", nonce, str(status), str(timestamp), digest(body)))
    return hmac.new(secret, message.encode("utf-8"), hashlib.sha256).hexdigest()


class Authenticator:
    """校验原始字节，timestamp 限时，nonce 全会话防重放且有固定上限。"""

    def __init__(self, secret, session_id, *, clock=time.time, lifetime=MAX_SESSION_SECONDS):
        if not isinstance(secret, bytes) or len(secret) != 32 or not HEX32.fullmatch(session_id):
            raise TuneError("控制会话身份格式错误。")
        self.secret, self.session_id, self.clock = secret, session_id, clock
        self.expires = clock() + lifetime
        self.seen = set()
        self.lock = threading.Lock()

    def verify(self, method, path, headers, body):
        if path not in ("/api/v1/join", "/api/v1/next", "/api/v1/result", "/api/v1/abort"):
            raise TuneError("未知控制路径。")
        nonce = headers.get("X-RT-Nonce", "")
        stamp = headers.get("X-RT-Time", "")
        signature = headers.get("X-RT-Signature", "")
        if (headers.get("X-RT-Session") != self.session_id or not HEX32.fullmatch(nonce) or
                not re.fullmatch(r"0|[1-9][0-9]{0,11}", stamp) or not HEX64.fullmatch(signature)):
            raise TuneError("控制认证字段缺失或非法。")
        now = self.clock()
        if now > self.expires:
            raise TuneError("一次性测试会话已过期。")
        timestamp = int(stamp)
        if not (path == "/api/v1/join" and timestamp == 0) and abs(now - timestamp) > 60:
            raise TuneError("控制请求时间已超出窗口。")
        expected = request_signature(self.secret, method, path, self.session_id, timestamp, nonce, body)
        if not hmac.compare_digest(expected, signature):
            raise TuneError("控制请求签名无效。")
        with self.lock:
            if nonce in self.seen:
                raise TuneError("控制请求 nonce 已使用，拒绝重放。")
            if len(self.seen) >= 16384:
                raise TuneError("本轮控制请求数量超过上限。")
            self.seen.add(nonce)
        return nonce


def validate_case(value):
    if not isinstance(value, dict):
        raise TuneError("测试任务必须是对象。")
    case = copy.deepcopy(value)
    if (not isinstance(case.get("id"), str) or not re.fullmatch(r"[a-z0-9-]{1,80}", case["id"]) or
            case.get("kind") not in CASE_KINDS or case.get("family") not in (4, 6) or
            isinstance(case["family"], bool) or case.get("direction") not in ("upload", "download") or
            case.get("phase") not in CASE_PHASES):
        raise TuneError("测试任务标识、家族或方向错误。")
    try:
        address = ipaddress.ip_address(case["address"])
    except (KeyError, TypeError, ValueError):
        raise TuneError("测试地址必须为明确的公网 IP。") from None
    if address.version != case["family"] or not address.is_global:
        raise TuneError("测试 IP 与协议家族不一致或不是公网地址。")
    integer(case.get("port"), "测试端口", 1024, 65535)
    integer(case.get("streams"), "测试流数", 1, 4)
    integer(case.get("seconds"), "测试秒数", 5, 30)
    integer(case.get("omit"), "启动忽略秒数", 0, min(5, case["seconds"] - 1))
    integer(case.get("count"), "ping 数量", 4 if case["kind"] == "ping" else 0,
            60 if case["kind"] == "ping" else 0)
    integer(case.get("payload_bytes"), "测试载荷", 0, 1472)
    integer(case.get("bitrate_bps"), "UDP 发送速率", 0, 2_000_000_000)
    if case["kind"] == "udp" and (case["bitrate_bps"] < 1 or case["payload_bytes"] != 1200 or
                                  case["streams"] != 1):
        raise TuneError("UDP 测试必须指定速率和 1200 字节载荷。")
    if case.get("algorithm") not in ("", "bbr", "cubic"):
        raise TuneError("算法标签格式错误。")
    if case["kind"] == "tcp" and (case["payload_bytes"] or case["bitrate_bps"]):
        raise TuneError("TCP 描述不得包含 UDP 速率或载荷。")
    if case["kind"] in ("ping", "udp") and case["algorithm"]:
        raise TuneError("ICMP/UDP 描述不得指定 TCP 拥塞算法。")
    if case["kind"] == "ping" and not (32 <= case["payload_bytes"] <= 1472 and
            case["direction"] == "download" and case["streams"] == 1 and
            case["seconds"] == 5 and case["omit"] == 0 and case["bitrate_bps"] == 0):
        raise TuneError("ICMP 描述字段与协议约定不一致。")
    return case


def validate_result(value, case, session_id):
    if not isinstance(value, dict) or value.get("protocol") != PROTOCOL or value.get("session_id") != session_id:
        raise TuneError("测试结果协议或会话不匹配。")
    for key in ("id", "kind", "family", "direction"):
        if value.get(key) != case[key] or isinstance(value.get(key), bool):
            raise TuneError("测试结果与已下发任务不匹配。")
    if not isinstance(value.get("success"), bool):
        raise TuneError("测试成功标记必须为布尔值。")
    error = value.get("error", "")
    if not isinstance(error, str) or len(error.encode("utf-8")) > 4096:
        raise TuneError("测试错误文本超过上限。")
    # 只复制协议字段。phase、streams、algorithm、服务端证据等字段必须由已下发
    # 的 Case 和本机观测补充，绝不能由客户端提交的同名字段覆盖。
    result = {key: copy.deepcopy(value[key]) for key in
              ("protocol", "session_id", "id", "kind", "family", "direction", "success", "error",
               "ping", "iperf") if key in value}
    if not result["success"]:
        return result
    if case["kind"] == "ping":
        metric = result.get("ping")
        if not isinstance(metric, dict):
            raise TuneError("ping 结果缺少统计。")
        sent = integer(metric.get("sent"), "ping 已发送", 1, 60)
        received = integer(metric.get("received"), "ping 已收到", 0, sent)
        samples = metric.get("samples_ms")
        if not isinstance(samples, list) or len(samples) != received or sent != case["count"]:
            raise TuneError("ping 样本数量不一致。")
        for sample in samples:
            finite(sample, "RTT 样本", 0, 60_000)
        finite(metric.get("loss_percent"), "ping 丢包率", 0, 100)
        for key in ("min_ms", "mean_ms", "p95_ms", "max_ms"):
            finite(metric.get(key), "ping " + key, 0, 60_000)
        if abs(metric["loss_percent"] - (sent - received) * 100 / sent) > 0.05:
            raise TuneError("ping 丢包率与包计数不一致。")
        if received == 0:
            raise TuneError("ping 没有有效 RTT 样本。")
        expected = {"min_ms": min(samples), "mean_ms": statistics.mean(samples),
                    "p95_ms": percentile(samples, 0.95), "max_ms": max(samples)}
        if any(abs(metric[key] - amount) > max(0.1, amount * 0.001)
               for key, amount in expected.items()):
            raise TuneError("ping 汇总与原始 RTT 样本不一致。")
    else:
        metric = result.get("iperf")
        if not isinstance(metric, dict) or metric.get("protocol") != ("UDP" if case["kind"] == "udp" else "TCP"):
            raise TuneError("iperf 协议统计不匹配。")
        finite(metric.get("seconds"), "iperf 时间", 0.1, case["seconds"] + case["omit"] + 30)
        for key in ("sender_bytes", "receiver_bytes", "sender_bps", "receiver_bps"):
            finite(metric.get(key), "iperf " + key, 0, 100_000_000_000)
        if metric["receiver_bytes"] <= 0 or metric["receiver_bps"] <= 0:
            raise TuneError("iperf 未测得有效接收吞吐。")
        calculated = metric["receiver_bytes"] * 8 / metric["seconds"]
        # 两端结束时刻可相差少量时间；超过 10% 的算术偏差不能成为调优依据。
        if abs(metric["receiver_bps"] - calculated) > max(1000, calculated * 0.10):
            raise TuneError("iperf 接收字节、时长和吞吐不一致。")
        for key in ("retransmits", "lost_packets", "packets", "max_rtt_us"):
            if key in metric and metric[key] is not None:
                finite(metric[key], "iperf " + key, 0, (1 << 53) - 1)
        for key in ("jitter_ms", "loss_percent", "local_cpu_percent", "remote_cpu_percent"):
            if key in metric and metric[key] is not None:
                finite(metric[key], "iperf " + key, 0, 100 if key == "loss_percent" else
                       (60_000 if key == "jitter_ms" else 100_000))
        if case["kind"] == "udp":
            packets = integer(metric.get("packets"), "UDP 包数量", 1, (1 << 53) - 1)
            lost = integer(metric.get("lost_packets"), "UDP 丢包数量", 0, packets)
            if abs(metric["loss_percent"] - lost * 100 / packets) > 0.1:
                raise TuneError("UDP 丢包率与计数不一致。")
    return result


def percentile(samples, fraction):
    if not samples:
        raise TuneError("缺少 RTT 样本。")
    ordered = sorted(samples)
    return ordered[max(0, min(len(ordered) - 1, math.ceil(len(ordered) * fraction) - 1))]


def round_mib(value):
    return math.ceil(value / MiB) * MiB


def buffer_plan(baseline, results, capacities, devices):
    """BDP 是链路所需在途字节，socket 上限另给记账余量并受物理 RAM 限制。

    默认和最低阈值沿用当前系统，不根据一次低吞吐无限减小窗口；带宽
    上限由套餐/家庭宽带输入和实测值共同约束。tcp_mem 的页数阈值保持
    内核原生内存压力控制，不能把参考脚本的 102 GiB 粘到小内存 VPS。
    """
    integer(devices, "设备数", 1, 100)
    memory = integer(baseline["memory"].get("effective_total", baseline["memory"]["mem_total"]),
                     "可用物理内存", 64 * MiB)
    families = {row["family"] for row in results if row.get("kind") in ("tcp", "ping")}
    rtt_by_family = {}
    for family in families:
        rtts = [sample for row in results if row.get("kind") == "ping" and row.get("success") and
                row["family"] == family for sample in row["ping"]["samples_ms"] if sample > 0]
        if len(rtts) < 4:
            raise TuneError("IPv" + str(family) + " RTT 样本不足，不能计算 BDP；原缓冲保持原值。")
        # 每个家族独立判断。IPv4/IPv6 可有不同而稳定的路由，不能混合后把较慢
        # 的家族当成异常，也不能让较多的 IPv4 样本掩盖少量较慢的 IPv6 样本。
        if max(rtts) > max(50, statistics.median(rtts) * 3) or percentile(rtts, 0.95) > 3000:
            raise TuneError("IPv" + str(family) + " RTT 波动异常，请空载重测。")
        rtt_by_family[family] = percentile(rtts, 0.95)
    if not rtt_by_family:
        raise TuneError("缺少真实链路的 TCP/RTT 样本，未生成固定调优值。")
    rtt = max(rtt_by_family.values())
    down = min(finite(capacities["vps_mbps"], "VPS Mbps", 1, 100000),
               finite(capacities["down_mbps"], "家庭下行 Mbps", 1, 100000)) * 1_000_000
    up = min(capacities["vps_mbps"], finite(capacities["up_mbps"], "家庭上行 Mbps", 1, 100000)) * 1_000_000
    bandwidth = max(down, up)
    bdp = math.ceil(bandwidth * rtt / 8000)
    # TCP skb 记账/应用读取余量不等于 BDP 本身。采用 1.5 倍起点，复测
    # 必须证明收益；每 socket 上限最高 32 MiB 和物理 RAM 的 1/16。
    desired = round_mib(max(2 * MiB, bdp * 1.5))
    reserve = max(64 * MiB, math.ceil(memory * 0.20))
    available = baseline["memory"]["mem_available"]
    # 设备数不是实际连接数：每台设备仅用两个活跃方向作为保守预算起点。节点
    # 的真实连接数仍可能更多，最终要通过同期内存压力复测，不能承诺十台设备
    # 各有一个最大 socket 就等于所有业务的内存上限。
    concurrent_units = devices * 2
    pool = max(0, min(math.floor(memory * 0.60), available - reserve))
    memory_cap = max(0, min(32 * MiB, memory // 16, pool // concurrent_units))
    if memory_cap < MiB:
        memory_cap = 0  # 没有至少 1 MiB 新预算时不为兜底突破保留量。
    maximum = min(desired, memory_cap)
    values = baseline["sysctl"]
    rmem = parse_triplet(values["net.ipv4.tcp_rmem"])
    wmem = parse_triplet(values["net.ipv4.tcp_wmem"])
    # 不为满足新预算而静默降低已有最大值。已有配置超过预算时不再扩大；
    # 算法候选仍可单独复测，内存保护会拒绝进一步恶化的窗口候选。
    receive = max(rmem[2], maximum)
    send = max(wmem[2], maximum)
    within_budget = max(receive, send) <= memory_cap
    if not within_budget:
        receive, send = rmem[2], wmem[2]
    candidate = {
        "net.ipv4.tcp_rmem": " ".join(map(str, (rmem[0], rmem[1], receive))),
        "net.ipv4.tcp_wmem": " ".join(map(str, (wmem[0], wmem[1], send))),
        # TCP 自动调节上限和 SO_RCVBUF/SO_SNDBUF 的 core 上限是不同
        # 控制项。core 只按本轮受 RAM 限制的目标扩大，不能用保留下来的
        # 旧 TCP 巨大上限作为扩大依据；已有超预算 core 也只保留，不缩小。
        "net.core.rmem_max": str(max(int(values["net.core.rmem_max"]), maximum)) if within_budget
                             else values["net.core.rmem_max"],
        "net.core.wmem_max": str(max(int(values["net.core.wmem_max"]), maximum)) if within_budget
                             else values["net.core.wmem_max"],
        "net.ipv4.tcp_moderate_rcvbuf": "1" if within_budget
                                     else values.get("net.ipv4.tcp_moderate_rcvbuf", "1"),
    }
    return {"candidate": candidate, "rtt_p95_ms": rtt, "bandwidth_bps": int(bandwidth),
            "bdp_bytes": bdp, "buffer_bytes": maximum, "memory_cap_bytes": memory_cap,
            "memory_capped": desired > memory_cap, "devices": devices, "budget_units": concurrent_units,
            "socket_pool_budget_bytes": pool, "rtt_by_family_ms": rtt_by_family,
            "paths": {str(family): {"rtt_p95_ms": latency,
                       "download_bdp_bytes": math.ceil(down * latency / 8000),
                       "upload_bdp_bytes": math.ceil(up * latency / 8000)}
                      for family, latency in rtt_by_family.items()},
            "note": "BDP 是在途数据而非精确 socket 记账大小；受 RAM 约束时不能承诺填满额定链路。"
                    "设备数只是并发预算起点；socket 缓冲不能由 Swap 承担，tcp_mem 保持原值。"}


def parse_triplet(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\s+[0-9]+\s+[0-9]+", value.strip()):
        raise TuneError("当前 TCP 缓冲三元组格式错误。")
    values = list(map(int, value.split()))
    if not 0 < values[0] <= values[1] <= values[2] <= (1 << 31) - 1:
        raise TuneError("当前 TCP 缓冲三元组范围错误。")
    return values


def swap_plan(baseline, samples, disk_free):
    """仅根据本轮用户态内存压力与已有 Swap 决定是否补充，不调整旧 Swap。"""
    if len(samples) < 3:
        raise TuneError("有效内存压力样本不足，保留现有 Swap；不能声明已测得所需容量。")
    rows = [baseline["memory"], *samples]
    total = baseline["memory"].get("effective_total", baseline["memory"]["mem_total"])
    minimum = min(row["mem_available"] for row in rows)
    pressure = max(row.get("psi_some_avg10", 0) for row in rows)
    reserve = max(64 * MiB, math.ceil(total * 0.20))
    existing = baseline["memory"]["swap_total"]
    if minimum >= reserve and pressure < 1.0:
        target = existing
        reason = "本轮短时测试未提供补充 Swap 的依据，保留现有容量；不能代表长期业务足够。"
    else:
        deficit = max(0, reserve - minimum)
        used = max(row.get("swap_total", existing) - row.get("swap_free", existing) for row in rows)
        target = min(2 * GiB, max(512 * MiB,
                     round_mib(used + max(256 * MiB, deficit * 2 + total / 2))))
        target = max(existing, target)
        reason = "实测可用内存/PSI 出现压力，按缺口补充用户态 Swap；不以 Swap 代替 socket RAM。"
    added = max(0, target - existing)
    if added and baseline["memory"].get("cgroup_swap_max") == 0:
        raise TuneError("当前 cgroup 禁止 Swap，保留原配置，不在宿主机盲目创建交换文件。")
    if added and disk_free < added + max(2 * GiB, total):
        raise TuneError("磁盘余量不足以新增 Swap 并保留系统空间；现有 Swap 未改变。")
    return {"target_bytes": target, "existing_bytes": existing, "add_bytes": added,
            "minimum_available_bytes": minimum, "psi_some_avg10": pressure, "reason": reason}


def result_matrix(results):
    matrix = {}
    for row in results:
        if not row.get("success") or row.get("kind") not in CASE_KINDS:
            raise TuneError("受测矩阵包含失败项，保留原配置。")
        key = (row["kind"], row["family"], row.get("direction", "download"),
               row.get("streams", 1), row.get("bitrate_bps", 0),
               row.get("payload_bytes", 32 if row["kind"] == "ping" else 0))
        matrix[key] = matrix.get(key, 0) + 1
    if not matrix:
        raise TuneError("缺少受测矩阵。")
    return matrix


def score(results):
    """按家族/方向/单流四流分别比较，不用多流掩盖单流退化。"""
    grouped = {}
    for result in results:
        if result.get("kind") != "tcp":
            continue
        if not result.get("success"):
            raise TuneError("TCP 测试有失败，不能自动接受候选。")
        key = (result["family"], result["direction"], result.get("streams", 1))
        amount = finite(result["iperf"]["receiver_bps"], "TCP 接收吞吐", 0.001, 100_000_000_000)
        grouped.setdefault(key, []).append(amount)
    if not grouped:
        raise TuneError("缺少有效 TCP 吞吐样本。")
    return {key: statistics.median(values) for key, values in grouped.items()}


def accepts_candidate(before, after, *, minimum_gain=1.08):
    """任何家族/方向明显回退都拒绝，UDP 和 RTT 也有独立保护门槛。"""
    try:
        if result_matrix(before) != result_matrix(after):
            return False, "复测没有覆盖相同的 TCP、UDP 与 RTT 矩阵，保留原配置。"
        old, new = score(before), score(after)
    except (TuneError, KeyError, TypeError, ValueError):
        return False, "基线或复测缺少有效统计，保留原配置。"
    if set(old) != set(new):
        return False, "复测没有覆盖相同的双栈/方向/流数，保留原配置。"
    ratios = [new[key] / old[key] for key in old]
    if min(ratios) < 0.90:
        return False, "至少一项 TCP 吞吐下降超过 10%，回滚候选。"
    for result in after:
        if not result.get("success"):
            return False, "复测有失败，回滚候选。"
        if result["kind"] == "ping":
            peers = [row for row in before if row["kind"] == "ping" and row["family"] == result["family"]]
            if peers and result["ping"]["p95_ms"] > max(row["ping"]["p95_ms"] for row in peers) * 1.20 + 5:
                return False, "空载 RTT 明显上升，回滚候选。"
        elif result["kind"] == "udp":
            peers = [row for row in before if row["kind"] == "udp" and row["family"] == result["family"] and
                     row["direction"] == result["direction"] and row.get("bitrate_bps") == result.get("bitrate_bps")]
            if peers and result["iperf"]["loss_percent"] > max(row["iperf"]["loss_percent"] for row in peers) + 1:
                return False, "UDP 丢包率明显增加，回滚候选。"
    gain = statistics.geometric_mean(ratios)
    if gain < minimum_gain:
        return False, f"综合吞吐收益 {100 * (gain - 1):.1f}% 未达到 {100 * (minimum_gain - 1):.1f}%，保留原配置。"
    return True, f"复测综合吞吐提高 {100 * (gain - 1):.1f}%，未发现受测家族/方向明显退化。"


SOCKET_SHIM_C = r'''/* 本工具只对子进程的普通 TCP socket 显式选择算法。
 * 不更改 sysctl，不触碰业务进程，不替换内核或删除任何原生功能。
 * 显式 TCP_CONGESTION 能被被动连接继承；最终仍用 ss/iperf 核实实际算法。
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
int socket(int domain, int type, int protocol) {
    static int (*real_socket)(int,int,int);
    if (!real_socket) real_socket = dlsym(RTLD_NEXT, "socket");
    if (!real_socket) { errno=ENOSYS; return -1; }
    int fd=real_socket(domain,type,protocol);
    const char *cc=getenv("REALITY_TUNE_CC");
    if (fd>=0 && cc && *cc && (domain==AF_INET || domain==AF_INET6)
        && (type & 0xf)==SOCK_STREAM && (protocol==0 || protocol==IPPROTO_TCP)) {
        size_t n=strlen(cc);
        /* Python 调用端只允许当前可用的算法；这里再限制标识字符和长度。 */
        int valid=n>0 && n<=32;
        for (size_t i=0; i<n; i++) if (!((cc[i]>='a' && cc[i]<='z') ||
            (cc[i]>='0' && cc[i]<='9') || cc[i]=='_' || cc[i]=='-')) valid=0;
        if (!valid || setsockopt(fd,IPPROTO_TCP,TCP_CONGESTION,cc,(socklen_t)n)<0) {
            int saved=valid ? errno : EINVAL; close(fd); errno=saved; return -1;
        }
    }
    return fd;
}
'''


def private_json(path, value):
    """同目录原子写入并 fsync；文件/目录只让 root 访问。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise TuneError("私有测试文件不是普通文件，未覆盖其他路径。")
    descriptor, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            output.write(canonical(value) + b"\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        if hasattr(os, "O_DIRECTORY"):
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def memory_stats(root=Path("/")):
    values = {}
    for line in (root / "proc/meminfo").read_text("utf-8").splitlines():
        match = re.fullmatch(r"([A-Za-z_()]+):\s+([0-9]+)\s+kB", line)
        if match:
            values[match.group(1)] = int(match.group(2)) * 1024
    if "MemTotal" not in values or "MemAvailable" not in values:
        raise TuneError("内核没有提供 MemAvailable，不能按内存压力分配 Swap。")
    row = {"mem_total": values["MemTotal"], "mem_available": values["MemAvailable"],
           "swap_total": values.get("SwapTotal", 0), "swap_free": values.get("SwapFree", 0),
           "psi_some_avg10": 0.0, "psi_full_avg10": 0.0}
    psi = root / "proc/pressure/memory"
    if psi.is_file():
        for line in psi.read_text("ascii").splitlines():
            match = re.match(r"(some|full)\s+avg10=([0-9.]+)", line)
            if match:
                row["psi_" + match.group(1) + "_avg10"] = float(match.group(2))
    # 某些容器展示宿主机 MemTotal；将 cgroup v2 的实际配额纳入预算。KVM VPS
    # 没有较小配额时沿用原值。此处只读，不更改 cgroup 或宿主机限制。
    row["effective_total"] = row["mem_total"]
    cgroup = root / "proc/self/cgroup"
    if cgroup.is_file():
        for line in cgroup.read_text("utf-8").splitlines():
            if not line.startswith("0::"):
                continue
            relative = line[3:].lstrip("/")
            if any(piece in (".", "..") for piece in relative.split("/")):
                raise TuneError("cgroup 路径异常，未使用宿主机 RAM 计算预算。")
            folder = root / "sys/fs/cgroup" / relative
            for name in ("memory.max", "memory.swap.max"):
                path = folder / name
                if path.is_file():
                    text = path.read_text("ascii").strip()
                    if text != "max" and text.isdecimal():
                        amount = int(text)
                        if name == "memory.max":
                            row["effective_total"] = min(row["mem_total"], amount)
                            current = folder / "memory.current"
                            if current.is_file():
                                used = int(current.read_text("ascii").strip())
                                row["mem_available"] = min(row["mem_available"], max(0, amount - used))
                        else:
                            row["cgroup_swap_max"] = amount
    return row


class NativeBackend:
    """原生命令和私有临时子进程；可注入 runner 供不连接 VPS 的测试。"""

    def __init__(self, deployment, folder):
        self.deployment, self.folder = deployment, Path(folder)
        self.root = deployment.paths.root
        self.process = None
        self.current_case = None
        self.samples = []
        self.algorithms = set()
        self.child_output = None
        self.shim = None
        self.stop_sample = threading.Event()
        self.sample_thread = None
        self.sample_failures = 0
        self.expected_algorithm = None
        self.guard = None
        self.status = None

    def call(self, command, *, check=True, timeout=20):
        return self.deployment.run(command, check=check, quiet=True, timeout=timeout)

    def get_sysctl(self, key):
        if key not in SYSCTL_KEYS:
            raise TuneError("未知 sysctl 键，未运行命令。")
        return " ".join(self.call(["sysctl", "-n", key]).stdout.split())

    def baseline(self):
        available = self.call(["sysctl", "-n", "net.ipv4.tcp_available_congestion_control"]).stdout.split()
        if any(not re.fullmatch(r"[a-z0-9_-]{1,32}", item) for item in available):
            raise TuneError("可用算法列表不兼容。")
        values = {key: self.get_sysctl(key) for key in SYSCTL_KEYS}
        parse_triplet(values["net.ipv4.tcp_rmem"])
        parse_triplet(values["net.ipv4.tcp_wmem"])
        qdiscs = self.call(["tc", "-j", "qdisc", "show"], check=False)
        try:
            actual_qdisc = json.loads(qdiscs.stdout) if qdiscs.returncode == 0 else []
        except ValueError:
            actual_qdisc = []
        return {"kernel": self.call(["uname", "-r"]).stdout.strip(), "available_algorithms": available,
                "sysctl": values, "memory": memory_stats(self.root), "actual_qdisc": actual_qdisc}

    def compile_shim(self, available):
        compiler = shutil.which("cc") or shutil.which("gcc")
        if not compiler:
            return False
        source, target = self.folder / "tcp-socket.c", self.folder / "tcp-socket.so"
        source.write_text(SOCKET_SHIM_C, "utf-8")
        source.chmod(0o600)
        result = self.call([compiler, "-shared", "-fPIC", "-O2", "-Wall", "-Wextra", "-Werror",
                            "-o", str(target), str(source), "-ldl"], check=False)
        if result.returncode != 0 or not target.is_file():
            return False
        target.chmod(0o700)
        # 不启动网络服务：普通 socket 的 getsockopt 先证明显式选择生效。
        script = "import socket; s=socket.socket(); print(s.getsockopt(socket.IPPROTO_TCP,socket.TCP_CONGESTION,32).split(b'\\0')[0].decode())"
        for algorithm in available:
            if algorithm not in ("bbr", "cubic"):
                continue
            env = dict(os.environ, LD_PRELOAD=str(target), REALITY_TUNE_CC=algorithm)
            checked = subprocess.run(["python3", "-B", "-c", script], env=env, text=True,
                                     capture_output=True, timeout=10)
            if checked.returncode or checked.stdout.strip() != algorithm:
                return False
        self.shim = target
        return True

    def addresses(self):
        rows = json.loads(self.call(["ip", "-j", "address", "show"]).stdout)
        result = []
        for interface in rows:
            if "UP" not in interface.get("flags", []):
                continue
            for info in interface.get("addr_info", []):
                try:
                    address = ipaddress.ip_address(info.get("local", ""))
                except ValueError:
                    continue
                if address.is_global and not info.get("temporary") and str(address) not in result:
                    result.append(str(address))
        return sorted(result, key=lambda text: (ipaddress.ip_address(text).version, text))

    def choose_port(self, family):
        kind = socket.AF_INET6 if family == 6 else socket.AF_INET
        with socket.socket(kind, socket.SOCK_STREAM) as listener:
            if family == 6:
                listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            listener.bind(("::" if family == 6 else "0.0.0.0", 0))
            return listener.getsockname()[1]

    def begin_sampling(self):
        self.stop_sample.clear()

        def sample():
            while not self.stop_sample.wait(1):
                try:
                    self.samples.append(memory_stats(self.root))
                    process, case = self.process, self.current_case
                    if process and case and case["kind"] == "tcp":
                        found = self.call(["ss", "-tinp", "( sport = :" + str(case["port"]) + " )"], check=False)
                        owned = False
                        for line in found.stdout.splitlines():
                            if "pid=" in line:
                                owned = re.search(r"\bpid=" + str(process.pid) + r"\b", line) is not None
                            elif owned:
                                match = re.match(r"\s*([a-z0-9_-]+)\s+wscale:", line)
                                if match:
                                    self.algorithms.add(match.group(1))
                except (OSError, ValueError, TuneError, subprocess.SubprocessError, RuntimeError):
                    # 不把缺失样本当成「没有压力」。最终内存保护/Swap 规划会
                    # 检查失败计数，不能在读数失效时自动保存候选。
                    self.sample_failures += 1

        self.sample_thread = threading.Thread(target=sample, name="network-tune-sampler", daemon=True)
        self.sample_thread.start()

    def prepare(self, case):
        case["port"] = self.choose_port(case["family"])
        if self.status:
            self.status(copy.deepcopy(case))
        if case["kind"] == "ping":
            return
        self.finish_process()
        self.current_case = copy.deepcopy(case)
        self.algorithms = set()
        stdout_path = self.folder / (case["id"] + "-server.json")
        stderr_path = self.folder / (case["id"] + "-server.err")
        self.child_output = stdout_path
        env = dict(os.environ)
        if case["kind"] == "tcp" and self.shim and case["algorithm"]:
            env.update(LD_PRELOAD=str(self.shim), REALITY_TUNE_CC=case["algorithm"])
        with stdout_path.open("wb") as output, stderr_path.open("wb") as error:
            stdout_path.chmod(0o600)
            stderr_path.chmod(0o600)
            # prctl 的 parent-death signal 由新 Python 子进程设置后 exec iperf，
            # 不使用多线程父进程中的 preexec_fn。即使主程序在登记 PID 前被
            # SIGKILL，临时 iperf 仍随父进程退出，不遗留后台测速服务。
            wrapper = ("import ctypes,os,sys; p=int(sys.argv[1]); "
                       "c=ctypes.CDLL(None,use_errno=True); "
                       "ok=c.prctl(1,15,0,0,0)==0 and os.getppid()==p; "
                       "sys.exit(70) if not ok else os.execvp(sys.argv[2],sys.argv[2:])")
            command = ["python3", "-B", "-c", wrapper, str(os.getpid()), "iperf3", "-s", "-1",
                       "-p", str(case["port"]), "-B", case["address"], "-J", "--forceflush",
                       "-6" if case["family"] == 6 else "-4"]
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                stdout=output, stderr=error, env=env, start_new_session=True)
        if self.guard:
            self.guard.track_child(self.process.pid)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise TuneError("临时 iperf 服务启动失败，未改变全机算法。")
            listen = self.call(["ss", "-H", "-lntp", "-6" if case["family"] == 6 else "-4"], check=False)
            if any(re.search(r"\bpid=" + str(self.process.pid) + r"\b", row) and
                   re.search(r":" + str(case["port"]) + r"\s", row) for row in listen.stdout.splitlines()):
                return
            time.sleep(0.05)
        raise TuneError("没有确认临时 iperf 监听，未向客户端下发测试。")

    def complete(self, result):
        if self.current_case and self.process:
            case = self.current_case
            try:
                self.process.wait(timeout=5 if result.get("success") else 0.1)
            except subprocess.TimeoutExpired:
                self.finish_process()
                result["success"] = False
                result["error"] = "服务端未按期结束，结果不可用于调优。"
            if self.child_output and self.child_output.is_file() and self.child_output.stat().st_size <= MAX_BODY:
                try:
                    server = json.loads(self.child_output.read_text("utf-8"))
                    end = server.get("end", {})
                    name = ("sender_tcp_congestion" if case["direction"] == "download"
                            else "receiver_tcp_congestion")
                    # 另一个字段表示 Windows 对端算法，不能混入 VPS 的证据。
                    if isinstance(end.get(name), str):
                        self.algorithms.add(end[name])
                    if server.get("error") or not isinstance(end, dict):
                        raise TuneError("服务端 iperf 结果不可用。")
                    role = "sender" if case["direction"] == "download" else "receiver"
                    # 服务端 reverse 模式的 sum_received 可能只是零值占位，
                    # 而客户端已交换到真实接收统计。只核验 VPS 本地角色：
                    # download=sum_sent，upload=sum_received；不能强求两个
                    # 端点的服务端 JSON 都有有效 sum_received。
                    local = end.get("sum_sent" if role == "sender" else "sum_received")
                    if isinstance(local, dict) and "bits_per_second" in local:
                        actual = finite(local["bits_per_second"], "本机吞吐", 0.001,
                                        100_000_000_000)
                        submitted = result.get("iperf", {}).get(role + "_bps", 0)
                        if result.get("success") and abs(actual - submitted) > max(1000, actual * 0.10):
                            raise TuneError("两端同一角色的吞吐统计不一致。")
                        result["server_local_bps"] = actual
                        result["server_local_role"] = role
                    else:
                        raise TuneError("服务端没有有效的本地角色统计。")
                    result["server_result_verified"] = True
                except (TuneError, ValueError, KeyError, TypeError, AttributeError):
                    result["success"] = False
                    result["error"] = "两端 iperf 统计无法核实，结果不可用于调优。"
                    result["server_result_verified"] = False
            else:
                result["success"] = False
                result["error"] = "服务端 iperf 统计缺失，结果不可用于调优。"
            result["server_algorithms"] = sorted(self.algorithms)
            expected = case["algorithm"] or self.expected_algorithm
            result["algorithm_verified"] = bool(expected) and self.algorithms == {expected}
        self.finish_process()
        return result

    def finish_process(self):
        process, self.process = self.process, None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        if process and self.guard:
            try:
                self.guard.untrack_child(process.pid)
            except TuneError:
                # 看门狗到期后账本可能已恢复，进程仍须完成准确清理。
                pass
        self.current_case = None

    def close(self):
        self.stop_sample.set()
        if self.sample_thread:
            self.sample_thread.join(timeout=3)
        self.finish_process()


class SessionController:
    """服务端决定测试参数；客户端只能完成当前任务或取消。"""

    def __init__(self, backend, *, clock=time.time, lifetime=MAX_SESSION_SECONDS):
        self.backend, self.clock = backend, clock
        self.secret, self.session_id = secrets.token_bytes(32), secrets.token_hex(16)
        self.auth = Authenticator(self.secret, self.session_id, clock=clock, lifetime=lifetime)
        self.condition = threading.Condition()
        self.client = None
        self.client_peer = None
        self.queue, self.active = [], None
        self.results, self.result_hashes = {}, {}
        self.finished = False
        self.aborted = False
        self.failure = None
        self.summary = {}
        self.active_deadline = None
        self.preparing = False
        self.done_delivered = threading.Event()

    def bootstrap(self, endpoints):
        return base64.urlsafe_b64encode(canonical({"protocol": PROTOCOL, "session_id": self.session_id,
            "secret": self.secret.hex(), "endpoints": endpoints, "expires_unix": int(self.auth.expires)})).rstrip(b"=").decode()

    def join(self, value, peer):
        if (not isinstance(value, dict) or value.get("protocol") != PROTOCOL or
                value.get("session_id") != self.session_id or not isinstance(value.get("client"), dict)):
            raise TuneError("客户端协议不匹配。")
        client = value["client"]
        if (client.get("platform") != "windows" or not isinstance(client.get("iperf_version"), str) or
                not client["iperf_version"] or len(client["iperf_version"]) > 512 or
                not isinstance(client.get("ipv4"), bool) or not isinstance(client.get("ipv6"), bool) or
                client.get("direct_confirmed") is not True):
            raise TuneError("客户端工具或直连状态未确认。")
        with self.condition:
            if self.client is not None and (self.client != client or self.client_peer != peer):
                raise TuneError("会话已绑定另一客户端，拒绝重新绑定。")
            self.client, self.client_peer = copy.deepcopy(client), peer
            self.condition.notify_all()
        return {"ok": True, "protocol": PROTOCOL, "session_id": self.session_id}

    def next(self):
        with self.condition:
            if not self.client:
                raise TuneError("请先完成已认证的客户端登记。")
            if self.aborted or self.failure:
                return {"state": "error", "message": self.failure or "测试已取消。"}
            if self.finished:
                return {"state": "done", "summary": self.summary}
            # 测试服务由持久的 run_phase 协调线程准备。Linux PDEATHSIG 绑定的
            # 「父亲」是创建子进程的线程；若在短命 HTTP 线程 Popen，响应结束
            # 会让 iperf 被误杀，不能把 prepare 放在 next 的 HTTP 调用栈。
            if self.active:
                return {"state": "case", "case": copy.deepcopy(self.active)}
            return {"state": "wait", "retry_after_ms": 1000}

    def submit(self, value):
        with self.condition:
            if not isinstance(value, dict):
                raise TuneError("结果必须为对象。")
            task_id = value.get("id")
            value_hash = digest(canonical(value))
            if task_id in self.result_hashes:
                if self.result_hashes[task_id] != value_hash:
                    raise TuneError("同一任务重复上报了不同结果，未继续。")
                return {"ok": True, "duplicate": True}
            if self.active is None or task_id != self.active["id"]:
                raise TuneError("结果不是当前已下发任务。")
            result = validate_result(value, self.active, self.session_id)
            result.update(phase=self.active["phase"], streams=self.active["streams"],
                          bitrate_bps=self.active["bitrate_bps"], algorithm=self.active["algorithm"],
                          payload_bytes=self.active["payload_bytes"], case_seconds=self.active["seconds"],
                          case_omit=self.active["omit"], server_address=self.active["address"],
                          server_port=self.active["port"])
            result = self.backend.complete(result)
            self.results[task_id], self.result_hashes[task_id] = result, value_hash
            self.active = None
            self.active_deadline = None
            self.condition.notify_all()
        return {"ok": True}

    def run_phase(self, cases, *, timeout=15 * 60):
        ids = [case["id"] for case in cases]
        if len(set(ids)) != len(ids):
            raise TuneError("本轮任务 ID 重复。")
        with self.condition:
            if self.active or self.queue or self.preparing:
                raise TuneError("上一阶段尚未结束，不能覆盖任务。")
            if any(task_id in self.results for task_id in ids):
                raise TuneError("任务 ID 已经完成，不能再次使用。")
            self.queue = [validate_case(case) for case in cases]
            self.condition.notify_all()
            deadline = time.monotonic() + timeout
        while True:
            with self.condition:
                if not self.queue:
                    break
                if self.aborted or self.failure or self.clock() > self.auth.expires:
                    raise TuneError(self.failure or "测试取消或一次性会话到期。")
                active = self.queue.pop(0)
                self.preparing = True
            try:
                # 本方法的线程从准备开始一直活到结果收齐，确保 PR_SET_PDEATHSIG
                # 不会因某个 HTTP 请求线程正常结束而杀掉待测监听。
                self.backend.prepare(active)
            except Exception:
                with self.condition:
                    self.preparing = False
                    self.failure = "临时测试服务准备失败，未下发错误参数。"
                    self.condition.notify_all()
                raise TuneError(self.failure) from None
            with self.condition:
                self.preparing = False
                if self.aborted or self.failure or self.clock() > self.auth.expires:
                    raise TuneError(self.failure or "测试取消或一次性会话到期。")
                self.active = active
                self.active_deadline = time.monotonic() + (active["count"] * 2 + 30
                        if active["kind"] == "ping" else active["seconds"] + active["omit"] + 45)
                self.condition.notify_all()
                while self.active:
                    if self.aborted or self.failure or self.clock() > self.auth.expires:
                        raise TuneError(self.failure or "测试取消或一次性会话到期。")
                    if time.monotonic() > deadline or time.monotonic() > self.active_deadline:
                        raise TuneError("客户端测试超时，原配置/候选将保持或回滚。")
                    self.condition.wait(timeout=1)
        return [copy.deepcopy(self.results[task_id]) for task_id in ids]

    def abort(self, value=None):
        with self.condition:
            self.aborted = True
            self.condition.notify_all()
        return {"ok": True}

    def done(self, summary):
        with self.condition:
            self.summary = copy.deepcopy(summary)
            self.finished = True
            self.condition.notify_all()


class ControlHandler(BaseHTTPRequestHandler):
    """只接受小型 JSON 和四条固定路径；不把请求体、签名或 secret 写日志。"""
    server_version = "Network-Tune"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def log_message(self, *_):
        pass

    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def do_GET(self):
        self.handle_api()

    def do_POST(self):
        self.handle_api()

    def handle_api(self):
        controller = self.server.controller
        status, nonce = 200, self.headers.get("X-RT-Nonce", "")
        try:
            raw_length = self.headers.get("Content-Length", "0")
            if not re.fullmatch(r"0|[1-9][0-9]{0,7}", raw_length) or int(raw_length) > MAX_BODY:
                raise TuneError("控制请求体超过上限。")
            if self.headers.get("Transfer-Encoding"):
                raise TuneError("不接受分块控制请求。")
            deadline = time.monotonic() + 10
            chunks, remaining = [], int(raw_length)
            while remaining:
                budget = deadline - time.monotonic()
                if budget <= 0:
                    raise TuneError("控制请求整体读取超时。")
                if hasattr(self, "request"):
                    self.request.settimeout(budget)
                reader = getattr(self.rfile, "read1", self.rfile.read)
                chunk = reader(min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            body = b"".join(chunks)
            if len(body) != int(raw_length):
                raise TuneError("控制请求体未完整到达。")
            nonce = controller.auth.verify(self.command, self.path, self.headers, body)
            if self.command == "GET" and self.path == "/api/v1/next" and not body:
                output = controller.next()
            elif self.command == "POST" and self.path != "/api/v1/next":
                value = json.loads(body.decode("utf-8"))
                if not isinstance(value, dict):
                    raise TuneError("控制 JSON 顶层必须是对象。")
                if self.path == "/api/v1/join":
                    output = controller.join(value, self.client_address[0])
                elif self.path == "/api/v1/result":
                    output = controller.submit(value)
                elif self.path == "/api/v1/abort":
                    if value.get("protocol") != PROTOCOL or value.get("session_id") != controller.session_id:
                        raise TuneError("取消请求不是当前会话。")
                    output = controller.abort(value)
                else:
                    raise TuneError("控制方法与路径不匹配。")
            else:
                raise TuneError("控制方法与路径不匹配。")
            output = dict(output, protocol=PROTOCOL, session_id=controller.session_id)
        except (TuneError, ValueError, UnicodeError, RecursionError) as error:
            status = 409 if isinstance(error, TuneError) else 400
            output = {"protocol": PROTOCOL, "session_id": controller.session_id, "state": "error",
                      "message": str(error) if isinstance(error, TuneError) else "控制 JSON 无效。"}
        except (OSError, KeyError, TypeError):
            status = 500
            output = {"state": "error", "message": "控制请求处理失败，未输出原始请求。"}
        payload, stamp = canonical(output), int(controller.clock())
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-RT-Time", str(stamp))
        if HEX32.fullmatch(nonce):
            self.send_header("X-RT-Nonce", nonce)
            self.send_header("X-RT-Signature", response_signature(controller.secret, nonce, status, stamp, payload))
        self.end_headers()
        self.wfile.write(payload)
        self.wfile.flush()
        if status == 200 and output.get("state") == "done":
            controller.done_delivered.set()


class ControlServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 16

    def __init__(self, family, port, controller):
        self.address_family = socket.AF_INET6 if family == 6 else socket.AF_INET
        self.controller = controller
        self.capacity = threading.BoundedSemaphore(16)
        self.connections = set()
        self.connection_lock = threading.Lock()
        super().__init__(("::" if family == 6 else "0.0.0.0", port), ControlHandler, bind_and_activate=False)
        if family == 6:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        self.server_bind()
        self.server_activate()

    def process_request(self, request, client_address):
        if not self.capacity.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.capacity.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.capacity.release()

    def get_request(self):
        request, address = super().get_request()
        with self.connection_lock:
            self.connections.add(request)
        return request, address

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            with self.connection_lock:
                self.connections.discard(request)

    def close_connections(self):
        """关闭本轮已经接受的 socket，清理时不只关闭新连接的 listener。"""
        with self.connection_lock:
            current = tuple(self.connections)
        for request in current:
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def process_start(pid, root=Path("/")):
    """PID 加 /proc 的 starttime 一起识别，防止 PID 重用后误杀业务进程。"""
    try:
        text = (root / "proc" / str(pid) / "stat").read_text("ascii")
        # comm 字段可以含空格和括号，不能直接对整行 split。
        fields = text[text.rfind(")") + 2:].split()
        # zombie 已没有可运行的代码或活动 listener，不能因为尚待父进程
        # waitpid 就把它误报成清理失败；看门狗也应把 zombie 父进程视为死亡。
        return None if fields[0] in ("Z", "X") else fields[19]
    except (OSError, IndexError):
        return None


def sysctl_value(key, value):
    """允许恢复原值，但仅写入显式 allowlist 中的原生参数。"""
    if key not in SYSCTL_KEYS or not isinstance(value, str):
        raise TuneError("sysctl 候选包含未知字段。")
    value = " ".join(value.split())
    if key in ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem"):
        parse_triplet(value)
    elif key in ("net.ipv4.tcp_congestion_control", "net.core.default_qdisc"):
        if not re.fullmatch(r"[a-z0-9_-]{1,32}", value):
            raise TuneError("sysctl 算法/队列标识无效。")
    elif not value.isdecimal() or int(value) > (1 << 31) - 1:
        raise TuneError("sysctl 数值无效。")
    return value


def safe_directory(path, mode=0o700):
    """检查祖先目录，拒绝沿符号链接创建私有账本/临时文件。"""
    path = Path(path)
    for ancestor in (*reversed(path.parents), path):
        if ancestor.is_symlink() or (ancestor.exists() and not ancestor.is_dir()):
            raise TuneError("私有测试目录存在符号链接或非目录，未写入。")
    path.mkdir(parents=True, exist_ok=True, mode=mode)
    path.chmod(mode)
    return path


def operation_history_host(deployment):
    """仅接受调用者明确挂载的历史接口；直接隔离夹具保持原有行为。

    独立 Persistence/Swap 单元测试通常没有 history_host，此时不导入管理器，
    不创建新的永久历史。正式入口一旦挂载接口，就必须完整可用；不能因为
    缺少备份核心而静默继续真正的持久修改。
    """
    host = getattr(deployment, "history_host", None)
    if host is None:
        return None
    if any(not callable(getattr(host, name, None)) for name in
           ("prepare_network_operation", "begin_host_operation", "backup_module")):
        raise TuneError("网络操作历史接口不完整，未继续持久修改。")
    return host


def begin_network_history(deployment):
    """最早持久修改边界惰性落盘；同一轮的 sysctl/Swap 共用一条记录。"""
    host = operation_history_host(deployment)
    return host.begin_host_operation(deployment.paths) if host is not None else None


def new_native_backup(deployment, folder):
    """只创建直属新空目录，立即认领后再写材料，不接管已有空目录。

    claim_current_artifact 使用统一备份核心的当前操作 ContextVar。没有该
    上下文时保持原生备份行为；有上下文而认领失败则停止，不能回退成未
    受保护的材料目录。父路径检查先于 mkdir，拒绝沿链接创建文件。
    """
    folder = Path(folder)
    host = operation_history_host(deployment)
    claim = None
    if host is not None:
        module = host.backup_module()
        claim = getattr(module, "claim_current_artifact", None)
        if not callable(claim):
            raise TuneError("备份核心缺少原生材料认领接口，未创建备份目录。")
    for ancestor in (*reversed(folder.parents), folder):
        if ancestor.is_symlink() or (ancestor.exists() and not ancestor.is_dir()):
            raise TuneError("原生备份路径存在链接或非目录，未创建材料。")
    folder.mkdir(parents=True, mode=0o700, exist_ok=False)
    folder.chmod(0o700)
    if claim is not None:
        claim(folder)
    return folder


def file_version(path, maximum=1024 * 1024):
    """在同一 fd 上获取字节与元数据，再复核路径仍指向同一版本。"""
    path = Path(path)
    if any(ancestor.is_symlink() for ancestor in (*path.parents, path)):
        raise TuneError("配置路径含符号链接，停止使用快照。")
    if not path.exists():
        return None, None, None
    if not path.is_file():
        raise TuneError("配置目标不是普通文件。")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as source:
        before = os.fstat(source.fileno())
        body = source.read(maximum + 1)
        after = os.fstat(source.fileno())
    latest = path.stat()
    signature = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
                               stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)
    if signature(before) != signature(after) or signature(after) != signature(latest):
        raise TuneError("配置文件在读取过程中变化，停止使用不一致快照。")
    if len(body) > maximum:
        raise TuneError("配置文件过大，停止自动合并。")
    return body, after, (digest(body), *signature(after))


def atomic_bytes(path, value, *, mode=0o600, uid=None, gid=None):
    path = Path(path)
    if any(ancestor.is_symlink() for ancestor in path.parents):
        raise TuneError("配置祖先目录含符号链接，未写入。")
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise TuneError("配置目标不是普通文件，未覆盖。")
    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        if uid is not None and hasattr(os, "fchown"):
            os.fchown(fd, uid, gid)
        with os.fdopen(fd, "wb") as output:
            output.write(value)
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, path)
        if hasattr(os, "O_DIRECTORY"):
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


# 独立看门狗只执行本工具固定的恢复逻辑，不接收客户端命令。它不继承 SSH
# 会话或终端：父进程被 SIGKILL、SSH 断线、心跳停滞或 45 分钟到期时，仍能
# 按「当前值等于本轮候选」恢复。发现管理员新值时保留新值并记为未覆盖。
# 以下源码随安装器公开，避免依赖不可审查的后台二进制。
WATCHDOG_SOURCE = r'''
import base64,fcntl,hashlib,json,os,pathlib,re,shutil,signal,stat,subprocess,sys,tempfile,time
folder=pathlib.Path(sys.argv[1])
root=pathlib.Path(sys.argv[2])
expected=root/"run/reality-site"
if folder.is_symlink() or folder.parent.resolve()!=expected.resolve() or not folder.name.startswith("network-tune-"):
    raise SystemExit(70)
if folder.stat().st_uid!=os.getuid() or stat.S_IMODE(folder.stat().st_mode)&0o077:
    raise SystemExit(70)
journal=folder/"transaction.json"
heartbeat=folder/"heartbeat"
lock=folder/"transaction.lock"
allowed={"net.ipv4.tcp_congestion_control","net.core.default_qdisc","net.ipv4.tcp_rmem",
         "net.ipv4.tcp_wmem","net.core.rmem_max","net.core.wmem_max",
         "net.ipv4.tcp_moderate_rcvbuf","net.ipv4.tcp_slow_start_after_idle","vm.swappiness"}
def read():
    if journal.is_symlink() or journal.stat().st_size>2097152:
        raise ValueError("journal")
    return json.loads(journal.read_text("utf-8"))
def atomic(path,body,mode=0o600,uid=None,gid=None):
    if any(p.is_symlink() for p in (*path.parents,path)) or (path.exists() and not path.is_file()):
        return False
    fd,name=tempfile.mkstemp(prefix="."+path.name+".",dir=path.parent)
    try:
        os.fchmod(fd,mode)
        if uid is not None:
            os.fchown(fd,uid,gid)
        with os.fdopen(fd,"wb") as out:
            out.write(body);out.flush();os.fsync(out.fileno())
        os.replace(name,path)
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
        return True
    finally:
        if os.path.exists(name):os.unlink(name)
def start(pid):
    try:
        text=(root/"proc"/str(pid)/"stat").read_text("ascii")
        fields=text[text.rfind(")")+2:].split()
        return None if fields[0] in ("Z","X") else fields[19]
    except (OSError,IndexError):return None
def command(args):
    return subprocess.run(args,capture_output=True,text=True,timeout=10,
                          env=dict(os.environ,LC_ALL="C"))
def recover(data):
    outcomes=[]
    if data.get("status") not in ("committed","closed") and not data.get("network_committed"):
        for entry in reversed(data.get("files",[])):
            try:
                path=pathlib.Path(entry["path"])
                if path!=root/"etc/sysctl.d/99-bbr-direct.conf":
                    outcomes.append({"file":"invalid","restored":False});continue
                if any(p.is_symlink() for p in (*path.parents,path)) or not path.is_file():
                    outcomes.append({"file":str(path),"restored":False});continue
                current=path.read_bytes()
                if hashlib.sha256(current).hexdigest()!=entry["after_sha256"]:
                    outcomes.append({"file":str(path),"external_change":True});continue
                if entry["before_b64"] is None:
                    path.unlink()
                    restored=not path.exists()
                else:
                    original=base64.b64decode(entry["before_b64"])
                    restored=atomic(path,original,entry["mode"],entry["uid"],entry["gid"])
                    restored=restored and path.is_file() and path.read_bytes()==original
                outcomes.append({"file":str(path),"restored":restored})
            except (OSError,ValueError,KeyError,TypeError):
                # 某个配置恢复失败不能阻断所有内核参数恢复。
                outcomes.append({"file":entry.get("path","invalid"),"restored":False})
        for key,entry in reversed(list(data.get("keys",{}).items())):
            if entry.get("attempted") is not True:
                continue
            if key not in allowed or not all(isinstance(entry.get(k),str) and
                    re.fullmatch(r"[a-z0-9_ -]{1,128}",entry[k]) for k in ("before","candidate")):
                outcomes.append({"key":"invalid","restored":False});continue
            try:
                current=command(["sysctl","-n",key])
                value=" ".join(current.stdout.split())
                if current.returncode:
                    outcomes.append({"key":key,"restored":False});continue
                if value==entry["before"]:
                    outcomes.append({"key":key,"restored":True});continue
                if value!=entry["candidate"]:
                    outcomes.append({"key":key,"external_change":True});continue
                changed=command(["sysctl","-w",key+"="+entry["before"]])
                verified=command(["sysctl","-n",key])
                outcomes.append({"key":key,"restored":changed.returncode==0 and
                                 " ".join(verified.stdout.split())==entry["before"]})
            except (OSError,subprocess.SubprocessError):
                outcomes.append({"key":key,"restored":False})
    # 只杀由本次 Popen 登记、且 starttime 未变的进程，绝不 pkill / killall。
    remaining=[]
    for child in data.get("children",[]):
        pid=child.get("pid");birth=child.get("start")
        if not isinstance(pid,int) or pid<=1 or not isinstance(birth,str) or start(pid)!=birth:
            continue
        try:
            os.kill(pid,signal.SIGTERM)
            deadline=time.monotonic()+3
            while time.monotonic()<deadline and start(pid)==birth:time.sleep(0.05)
            if start(pid)==birth:
                os.kill(pid,signal.SIGKILL)
                deadline=time.monotonic()+1
                while time.monotonic()<deadline and start(pid)==birth:time.sleep(0.05)
            cleaned=start(pid)!=birth
        except ProcessLookupError:cleaned=True
        except OSError:cleaned=False
        outcomes.append({"child":pid,"restored":cleaned})
        if not cleaned:remaining.append(child)
    data["children"]=remaining
    pending=any(not row.get("restored") and not row.get("external_change") for row in outcomes)
    data["status"]="recovery_pending" if pending else "recovered"
    data["recovery"]=outcomes
    atomic(journal,json.dumps(data,ensure_ascii=False,separators=(",",":")).encode()+b"\n")
    return outcomes
atomic(folder/"watchdog.ready",b"ready\n")
while True:
    try:
        data=read()
        if data.get("status")=="closed":break
        alive=start(data["parent_pid"])==data["parent_start"]
        stale=time.time()-heartbeat.stat().st_mtime>60
        expired=time.time()>data["expires_unix"]
        if not alive or stale or expired:
            with lock.open("a+b") as handle:
                fcntl.flock(handle,fcntl.LOCK_EX)
                data=read()
                if data.get("status")!="closed":
                    recover(data)
            if not alive and data.get("status")=="recovered":
                # shutil 的 Linux 实现避免沿目录中的符号链接递归删除。
                if folder.parent.resolve()==expected.resolve() and not folder.is_symlink():
                    shutil.rmtree(folder)
            break
        time.sleep(1)
    except (OSError,ValueError,KeyError,TypeError):
        # 账本不可读时不可构造恢复参数。保留目录，主程序会因看门狗退出而停止。
        break
'''


class RuntimeTransaction:
    """运行值、持久配置与独立看门狗共用的原子账本。"""

    def __init__(self, backend, folder, baseline, *, start_watchdog=True):
        self.backend, self.folder, self.root = backend, Path(folder), backend.root
        self.original = copy.deepcopy(baseline["sysctl"])
        self.journal = self.folder / "transaction.json"
        self.lock = self.folder / "transaction.lock"
        self.heartbeat = self.folder / "heartbeat"
        self.stop = threading.Event()
        self.heart_thread = None
        self.watcher = None
        self.closed = False
        self.mutex = threading.RLock()
        lease = self.root / "run/lock/reality-site-network-tune.lock"
        if any(ancestor.is_symlink() for ancestor in (*lease.parents, lease)):
            raise TuneError("实例调优锁路径含符号链接，未启动事务。")
        lease.parent.mkdir(parents=True, exist_ok=True)
        self.lease = lease.open("a+b")
        os.chmod(lease, 0o600)
        if fcntl:
            try:
                fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self.lease.close()
                raise TuneError("本 VPS 已有测绘/恢复事务运行，请等待该事务完成。") from None
        for sibling in self.folder.parent.glob("network-tune-*"):
            old = sibling / "transaction.json"
            if sibling == self.folder or sibling.is_symlink() or not old.is_file() or old.is_symlink():
                continue
            try:
                if old.stat().st_size <= MAX_BODY and json.loads(old.read_text("utf-8")).get("status") == "recovery_pending":
                    self.lease.close()
                    raise TuneError("本 VPS 存在未完成的恢复账本：" + str(old) + "；先核对原生恢复失败原因。")
            except (ValueError, AttributeError):
                self.lease.close()
                raise TuneError("旧调优账本不可核实，停止新增事务。") from None
        self.data = {"schema": 1, "parent_pid": os.getpid(),
                     "parent_start": process_start(os.getpid(), self.root),
                     "expires_unix": int(time.time() + MAX_SESSION_SECONDS),
                     "status": "measuring", "keys": {}, "files": [], "children": []}
        private_json(self.journal, self.data)
        atomic_bytes(self.heartbeat, b"active\n")
        atomic_bytes(self.lock, b"")
        if start_watchdog:
            if fcntl is None or not self.data["parent_start"]:
                raise TuneError("不能建立原生进程身份/文件锁，未试用 sysctl。")
            self.watcher = subprocess.Popen(["python3", "-B", "-c", WATCHDOG_SOURCE,
                str(self.folder), str(self.root)], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                pass_fds=(self.lease.fileno(),))
            deadline = time.monotonic() + 5
            while not (self.folder / "watchdog.ready").is_file():
                if self.watcher.poll() is not None or time.monotonic() > deadline:
                    self.close()
                    raise TuneError("恢复看门狗未就绪，未修改 sysctl。")
                time.sleep(0.05)
            self.heart_thread = threading.Thread(target=self._beat, name="network-tune-heartbeat",
                                                daemon=True)
            self.heart_thread.start()

    def _beat(self):
        while not self.stop.wait(1):
            try:
                os.utime(self.heartbeat, None)
            except OSError:
                return

    def _update(self, change):
        # Linux flock 保护主线程、HTTP 线程和看门狗；Windows 单元测试采用
        # 同步模拟，不启动独立恢复进程。
        with self.mutex, self.lock.open("a+b") as handle:
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_EX)
            current = json.loads(self.journal.read_text("utf-8"))
            if current.get("status") in ("recovered", "recovery_pending"):
                raise TuneError("看门狗已恢复本轮候选，停止继续写入。")
            change(current)
            private_json(self.journal, current)
            self.data = current

    def ensure_active(self):
        if self.closed or (self.watcher and self.watcher.poll() is not None):
            raise TuneError("恢复看门狗已停止，不能继续保存候选。")
        current = json.loads(self.journal.read_text("utf-8"))
        if current["status"] in ("recovered", "recovery_pending") or time.time() > current["expires_unix"]:
            raise TuneError("调优事务到期或已恢复，停止写入。")

    def track_child(self, pid):
        birth = process_start(pid, self.root)
        if birth:
            self._update(lambda data: data["children"].append({"pid": pid, "start": birth}))

    def untrack_child(self, pid):
        if not self.closed and self.journal.is_file():
            self._update(lambda data: data.update(
                children=[row for row in data["children"] if row["pid"] != pid]))

    def apply(self, candidate):
        self.ensure_active()
        if self.data["keys"]:
            raise TuneError("上一候选尚未恢复，禁止叠加未知配置。")
        values = {key: sysctl_value(key, value) for key, value in candidate.items()}
        # 复核当前运行值，管理员已经更新的参数不能从旧 baseline 覆盖回来。
        for key in values:
            if self.backend.get_sysctl(key) != self.original[key]:
                raise TuneError("运行参数已被其他操作改变，停止试用；未覆盖新设置。")
        records = {key: {"before": self.original[key], "candidate": value, "attempted": False}
                   for key, value in values.items()}
        changed = {key: entry for key, entry in records.items() if entry["candidate"] != entry["before"]}
        def write_values(data):
            self.ensure_active()
            data.update(status="trial", keys=records, files=[])
            # 先持久化 intent，再在同一个锁内完成所有写入；看门狗不能在
            # apply 途中恢复后让主线程继续写尚未处理的候选。
            private_json(self.journal, data)
            self.data = copy.deepcopy(data)
            for key, entry in changed.items():
                self.ensure_active()
                if self.backend.get_sysctl(key) != entry["before"]:
                    raise TuneError("该键在写入前已被管理员改变，未覆盖新值。")
                # 尚未尝试的键不能凭值相等认领。写入尝试前持久化归属证据，
                # SIGKILL 后看门狗只处理确已进入本轮写调用的键。
                entry["attempted"] = True
                private_json(self.journal, data)
                self.data = copy.deepcopy(data)
                self.backend.call(["sysctl", "-w", key + "=" + entry["candidate"]])
                if self.backend.get_sysctl(key) != entry["candidate"]:
                    raise TuneError("sysctl 热加载核验失败，恢复本轮候选。")
        try:
            self._update(write_values)
            return bool(changed)
        except BaseException:
            self.rollback()
            raise

    def register_file(self, path, before, after, metadata):
        self.ensure_active()
        entry = {"path": str(path), "before_b64": None if before is None else
                 base64.b64encode(before).decode(), "after_sha256": digest(after),
                 "mode": metadata["mode"], "uid": metadata.get("uid"), "gid": metadata.get("gid")}
        self._update(lambda data: data["files"].append(entry))

    def write_file(self, path, before, after, metadata, check):
        """文件 intent 与 rename 共用恢复锁，避免过期恢复后迟到的写入。"""
        entry = {"path": str(path), "before_b64": None if before is None else
                 base64.b64encode(before).decode(), "after_sha256": digest(after),
                 "mode": metadata["mode"], "uid": metadata.get("uid"), "gid": metadata.get("gid")}

        def replace(data):
            self.verify()
            if not check():
                raise TuneError("配置文件在写入前变化，未覆盖。")
            data["files"].append(entry)
            private_json(self.journal, data)
            self.data = copy.deepcopy(data)
            atomic_bytes(path, after, **metadata)
        self._update(replace)

    def verify(self):
        self.ensure_active()
        for key, entry in self.data["keys"].items():
            if self.backend.get_sysctl(key) != entry["candidate"]:
                raise TuneError("候选运行值已变化，未保存；恢复仅处理仍属于本轮的值。")
        for entry in self.data["files"]:
            path = Path(entry["path"])
            if path.is_symlink() or not path.is_file() or digest(path.read_bytes()) != entry["after_sha256"]:
                raise TuneError("候选配置文件已变化，未完成提交。")

    def commit(self):
        def finish(data):
            self.verify()
            # 若后续仅子进程清理失败而进入 recovery_pending，仍需保留
            # 已完成验收和提交的网络配置，不能把它当成未验收候选回滚。
            data.update(status="committed", network_committed=True)
        self._update(finish)

    def rollback(self):
        with self.mutex, self.lock.open("a+b") as handle:
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_EX)
            return self._rollback_locked()

    def _rollback_locked(self):
        outcomes = []
        if not self.journal.is_file():
            return outcomes
        current = json.loads(self.journal.read_text("utf-8"))
        if current["status"] in ("committed", "closed") or current.get("network_committed"):
            return outcomes
        if current["status"] == "recovered":
            return current.get("recovery", [])
        for entry in reversed(current["files"]):
            try:
                path = Path(entry["path"])
                if any(ancestor.is_symlink() for ancestor in (*path.parents, path)):
                    raise TuneError("恢复路径祖先发生变化。")
                if not path.is_file() or digest(path.read_bytes()) != entry["after_sha256"]:
                    outcomes.append({"file": str(path), "external_change": True})
                    continue
                if entry["before_b64"] is None:
                    path.unlink()
                else:
                    atomic_bytes(path, base64.b64decode(entry["before_b64"]), mode=entry["mode"],
                                 uid=entry["uid"], gid=entry["gid"])
                outcomes.append({"file": str(path), "restored": True})
            except (OSError, ValueError, KeyError, TypeError, TuneError):
                outcomes.append({"file": entry.get("path", "invalid"), "restored": False})
        for key, entry in reversed(list(current["keys"].items())):
            if entry.get("attempted") is not True:
                continue
            try:
                value = self.backend.get_sysctl(key)
                if value == entry["before"]:
                    outcomes.append({"key": key, "restored": True})
                    continue
                if value != entry["candidate"]:
                    outcomes.append({"key": key, "external_change": True})
                    continue
                self.backend.call(["sysctl", "-w", key + "=" + entry["before"]])
                outcomes.append({"key": key, "restored": self.backend.get_sysctl(key) == entry["before"]})
            except (OSError, RuntimeError, subprocess.SubprocessError):
                outcomes.append({"key": key, "restored": False})
        failed = any(not row.get("restored") and not row.get("external_change") for row in outcomes)
        # 若原生命令失败，保留恢复记录让独立看门狗再处理；不能假称已回滚。
        if not failed:
            current.update(status="measuring", keys={}, files=[], recovery=outcomes)
            private_json(self.journal, current)
            self.data = current
        else:
            current.update(status="recovery_pending", recovery=outcomes)
            private_json(self.journal, current)
            self.data = current
        return outcomes

    def cleanup_children(self):
        """后端清理失败时仍独立回收本轮准确登记的测速进程。"""
        with self.mutex, self.lock.open("a+b") as handle:
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_EX)
            if not self.journal.is_file():
                return []
            data = json.loads(self.journal.read_text("utf-8"))
            outcomes, remaining = [], []
            for child in data.get("children", []):
                pid, birth = child.get("pid"), child.get("start")
                if (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or
                        not isinstance(birth, str) or process_start(pid, self.root) != birth):
                    continue
                # 每次发信号前核实 PID 与 starttime；从不 pkill/killall，
                # 也不把复用到同一 PID 的其他业务进程认领为本轮资源。
                try:
                    if process_start(pid, self.root) == birth:
                        os.kill(pid, signal.SIGTERM)
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline and process_start(pid, self.root) == birth:
                        time.sleep(0.05)
                    if process_start(pid, self.root) == birth:
                        os.kill(pid, signal.SIGKILL)
                        deadline = time.monotonic() + 1
                        while time.monotonic() < deadline and process_start(pid, self.root) == birth:
                            time.sleep(0.05)
                    cleaned = process_start(pid, self.root) != birth
                except ProcessLookupError:
                    cleaned = True
                except OSError:
                    cleaned = False
                outcomes.append({"child": pid, "restored": cleaned})
                if not cleaned:
                    remaining.append(child)
                elif sys.platform == "linux":
                    # 登记的 Popen 是本进程的直接子进程，尽可能回收已退出
                    # 状态；看门狗先回收或 init 已接管时不能因此中止清理。
                    try:
                        os.waitpid(pid, os.WNOHANG)
                    except (OSError, ChildProcessError):
                        pass
            data["children"] = remaining
            data["child_cleanup"] = outcomes
            if remaining:
                if data["status"] == "committed":
                    data["network_committed"] = True
                data["status"] = "recovery_pending"
            private_json(self.journal, data)
            self.data = data
            if remaining:
                raise TuneError("本轮测速进程仍未全部退出，保留看门狗与恢复账本。")
            return outcomes

    def close(self):
        if self.closed:
            return
        try:
            try:
                self.rollback()
            finally:
                # 后端 finish_process/close 或某个恢复文件失败不能跳过
                # 这一步；必须先确认准确登记的子进程退出再关闭看门狗。
                self.cleanup_children()
            if self.journal.is_file():
                state = json.loads(self.journal.read_text("utf-8"))
                if state["status"] not in ("recovered", "recovery_pending"):
                    # 有尚未恢复的键时不能撤销看门狗；它会在心跳停止后再恢复。
                    if state["status"] == "committed" or (state["status"] == "measuring" and
                            not state.get("keys") and not state.get("files")):
                        self._update(lambda data: data.update(status="closed"))
                if state["status"] == "recovery_pending" and self.watcher and self.watcher.poll() is None:
                    # 主线程恢复失败时立即让独立看门狗再试，不能继续活跃心跳
                    # 将恢复拖到会话到期。
                    self.stop.set()
                    os.utime(self.heartbeat, (0, 0))
        finally:
            self.stop.set()
            if self.watcher and self.watcher.poll() is None and self.heartbeat.is_file():
                try:
                    if json.loads(self.journal.read_text("utf-8")).get("status") != "closed":
                        os.utime(self.heartbeat, (0, 0))
                except (OSError, ValueError, AttributeError):
                    # 账本不可读时不能猜测恢复参数，更不能杀掉承担恢复的
                    # 看门狗；停止心跳并保留其文件以便核对。
                    pass
            if self.heart_thread:
                self.heart_thread.join(timeout=2)
            if self.watcher:
                try:
                    self.watcher.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    # 不杀仍承担恢复任务的看门狗。清理方必须因此保留账本目录。
                    pass
            if self.lease and not self.lease.closed:
                self.lease.close()
            self.closed = True


def parse_sysctl_assignments(content, keys):
    """识别唯一、简单的赋值；重复项、通配项或复杂语法不能猜测后覆盖。"""
    found = {}
    for number, line in enumerate(content.splitlines(keepends=True)):
        body = line.strip()
        if not body or body.startswith(("#", ";")):
            continue
        token = re.split(r"[\s=]", body, maxsplit=1)[0].lstrip("-").replace("/", ".")
        touched = [key for key in keys if token == key or
                   (any(character in token for character in "*?[") and fnmatch.fnmatchcase(key, token))]
        if not touched:
            continue
        match = re.fullmatch(r"(\s*-?[A-Za-z0-9_.\/]+\s*=\s*)([^#;\r\n]*?)(\s*(?:[#;].*)?)(\r?\n)?", line)
        if not match or token not in keys or token in found:
            raise TuneError("sysctl 配置包含重复或复杂的受管赋值，未覆盖原文。")
        found[token] = (number, match)
    return found


def merge_sysctl_content(content, candidate, note=""):
    """原样保留非候选键、中文注释、缩进与换行，只替换已确认简单赋值的值。"""
    values = {key: sysctl_value(key, value) for key, value in candidate.items()}
    assignments = parse_sysctl_assignments(content, values)
    lines = content.splitlines(keepends=True)
    for key, (number, match) in assignments.items():
        lines[number] = match[1] + values[key] + match[3] + (match[4] or "")
    combined = "".join(lines)
    if combined and not combined.endswith("\n"):
        combined += "\n"
    if MARKER not in combined:
        combined += "\n" + MARKER + "\n"
        combined += "# 本段仅保存经家里联通↔VPS 实测及复测接受的原生参数；失败由账本回滚。\n"
        if note:
            combined += "# " + note.replace("\n", " ") + "\n"
    for key, value in values.items():
        if key not in assignments:
            combined += key + " = " + value + "\n"
    return combined


class SysctlPersistence:
    """只管理固定文件；备份、并发复核后原子写入，不执行 sysctl --system。"""
    def __init__(self, deployment):
        self.deployment = deployment
        self.paths = deployment.paths
        self.path = self.paths.at("/etc/sysctl.d/99-bbr-direct.conf")
        self.original = None
        self.metadata = {"mode": 0o644, "uid": None, "gid": None}
        self.fingerprint = None

    def capture(self):
        self.original, info, self.fingerprint = self._version()
        if info is not None:
            self.metadata = {"mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid, "gid": info.st_gid}
        return self

    def _version(self):
        return file_version(self.path, 512 * 1024)

    def _fingerprint(self):
        return self._version()[2]

    def conflicts(self, candidate):
        # 同名配置采用 /etc、/run、/usr/local/lib、/usr/lib 的原生优先级。
        # 比目标文件更早的默认值可以被本文件正常覆盖；更晚的冲突值会在
        # 重启/其他原生 reload 时反覆盖候选，因此拒绝保存而不删别的文件。
        effective = {}
        for relative in ("/etc/sysctl.d", "/run/sysctl.d", "/usr/local/lib/sysctl.d",
                         "/usr/lib/sysctl.d", "/lib/sysctl.d"):
            folder = self.paths.at(relative)
            if folder.is_dir():
                for path in sorted(folder.glob("*.conf")):
                    effective.setdefault(path.name, path)
        suspects = [path for name, path in effective.items() if name > self.path.name]
        last = self.paths.at("/etc/sysctl.conf")
        if last.is_file():
            suspects.append(last)
        for path in suspects:
            if not path.is_file():
                continue
            if path.stat().st_size > 512 * 1024:
                raise TuneError("后续 sysctl 文件过大，无法核实启动冲突。")
            content = path.read_text("utf-8")
            for key, (_, match) in parse_sysctl_assignments(content, candidate).items():
                if sysctl_value(key, match[2].strip()) != candidate[key]:
                    raise TuneError("较晚的 sysctl 配置与候选冲突：" + str(path) +
                                    "；未修改其他文件。")

    def write(self, candidate, guard, note=""):
        values = {key: sysctl_value(key, value) for key, value in candidate.items()}
        if self.fingerprint != self._fingerprint():
            raise TuneError("sysctl 文件已被修改，未用旧快照覆盖新设置。")
        self.conflicts(values)
        content = (self.original or b"").decode("utf-8")
        after = merge_sysctl_content(content, values, note).encode("utf-8")
        if after == self.original:
            return None
        # 候选真正通过复测且持久文件有变化后，才保存试验前已在内存捕获
        # 的状态。guard.apply 的临时试验或无变化候选不会走到这里。
        begin_network_history(self.deployment)
        folder = self.paths.at("/var/lib/reality-site/backups") / (
            datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-network-tune")
        new_native_backup(self.deployment, folder)
        if self.original is not None:
            atomic_bytes(folder / "99-bbr-direct.conf.backup", self.original)
        private_json(folder / "manifest.json", {"path": str(self.path), "absent": self.original is None,
                                              **self.metadata})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 最接近 rename 的一次复核与写入共用恢复锁；恢复仍匹配摘要。
        guard.write_file(self.path, self.original, after, self.metadata,
                         lambda: self.fingerprint == self._fingerprint())
        return str(folder)


def accepts_memory(before, after, *, read_failures=0):
    """网络收益不能以新内存压力换取；Swap 也不能抵消 socket RAM 耗尽。"""
    if len(before) < 3 or len(after) < 3 or read_failures:
        return False, "内存压力采样缺失，未接受候选。"
    total = min(row.get("effective_total", row["mem_total"]) for row in before)
    reserve = max(64 * MiB, math.ceil(total * 0.20))
    previous = min(row["mem_available"] for row in before)
    current = min(row["mem_available"] for row in after)
    # 原系统已低于保留量时，要求候选至少不再明显恶化；不承诺原配置健康。
    floor = max(16 * MiB, min(reserve, math.floor(previous * 0.90)))
    if current < floor:
        return False, "候选使可用物理内存进一步不足，恢复窗口；不会以 Swap 补偿。"
    for key, allowance in (("psi_some_avg10", 1.0), ("psi_full_avg10", 0.5)):
        if max(row.get(key, 0) for row in after) > max(row.get(key, 0) for row in before) + allowance:
            return False, "候选增加了内存停顿，恢复原参数。"
    return True, "本轮物理内存与 PSI 未出现明显退化；仍需观察长期业务负载。"


def stable_tcp(results, *, maximum_spread=1.35):
    """至少两轮、相同维度的吞吐不能相差过大，否则不从噪声中挑出赢家。"""
    grouped = {}
    for row in results:
        if row["kind"] == "tcp":
            if not row.get("success"):
                return False
            key = (row["family"], row["direction"], row.get("streams", 1))
            grouped.setdefault(key, []).append(row["iperf"]["receiver_bps"])
    return bool(grouped) and all(len(values) >= 2 and min(values) > 0 and
                                max(values) / min(values) <= maximum_spread
                                for values in grouped.values())


def native_swaps(root=Path("/")):
    result = []
    lines = (root / "proc/swaps").read_text("utf-8").splitlines()
    for line in lines[1:]:
        fields = line.split()
        if len(fields) != 5 or not fields[2].isdecimal() or not fields[3].isdecimal():
            raise TuneError("原生 Swap 列表格式异常，未创建新交换文件。")
        result.append({"path": fields[0], "size_bytes": int(fields[2]) * 1024,
                       "used_bytes": int(fields[3]) * 1024})
    return result


class SwapAllocator:
    """只新增本工具自有文件，绝不缩小、swapoff 或删除原有交换区。"""
    def __init__(self, deployment, *, activator=None):
        self.deployment, self.paths = deployment, deployment.paths
        self.folder = self.paths.at("/var/lib/reality-site/swap")
        self.fstab = self.paths.at("/etc/fstab")
        if activator is not None and not callable(activator):
            raise TuneError("隔离 Swap 激活器必须是明确的可调用测试对象。")
        # mount/PID/network namespace 都不能隔离系统 Swap。测试必须显式
        # 注入假激活器，不能因为使用临时 root 就回落到真实系统调用。
        self.injected_activator = activator is not None
        self.activator = self._native_activate if activator is None else activator

    def _require_native(self):
        if (sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0 or
                self.paths.root != Path("/")):
            raise TuneError("真实 Swap 激活仅允许原生 Linux/root /；隔离测试必须注入假激活器。")

    def _native_activate(self, descriptor_path):
        self._require_native()
        # util-linux 的 swapon 会先 canonicalize 输入，将 /proc/PID/fd/N
        # 还原成原路径再打开；不能据此保证打开的仍是本轮持有的 inode。
        # glibc 的 swapon wrapper 直接传递原字符串给内核。内核沿 procfd
        # 取到已持有的 f_path；原文件若已 unlink，系统调用会失败而非打开
        # 同名替换文件。这里绝不使用 swapon CLI 作为失败后的回退。
        try:
            library = ctypes.CDLL(None, use_errno=True)
            activate = library.swapon
        except (OSError, AttributeError):
            raise TuneError("系统 libc 不提供原生 swapon，未启用新交换文件。") from None
        activate.argtypes = (ctypes.c_char_p, ctypes.c_int)
        activate.restype = ctypes.c_int
        if activate(os.fsencode(descriptor_path), 0) != 0:
            error = ctypes.get_errno()
            raise TuneError("原生 swapon 失败：errno " + str(error) + "（" +
                            os.strerror(error) + "）；保留活动状态核验与安全清理。")

    def apply(self, plan, session_id):
        amount = plan["add_bytes"]
        if not amount:
            return {"added_bytes": 0, "reason": plan["reason"]}
        if not self.injected_activator:
            self._require_native()
        integer(amount, "新增 Swap 字节", MiB, 2 * GiB)
        if not HEX32.fullmatch(session_id):
            raise TuneError("Swap 会话编号无效。")
        if any(ancestor.is_symlink() for ancestor in (*self.fstab.parents, self.fstab)) or not self.fstab.is_file():
            raise TuneError("fstab 不是安全的普通文件，未创建 Swap。")
        before, metadata, fingerprint = file_version(self.fstab)
        safe_directory(self.folder)
        filesystem = self.deployment.run(["findmnt", "-n", "-o", "FSTYPE", "--target", str(self.folder)],
                                         quiet=True).stdout.strip()
        if filesystem not in ("ext2", "ext3", "ext4", "xfs"):
            raise TuneError("Swap 目录文件系统不是受支持的 ext/XFS，未猜测创建方式。")
        free = shutil.disk_usage(self.folder).free
        if free < amount + max(2 * GiB, plan.get("effective_total", 0)):
            raise TuneError("Swap 创建前磁盘余量已变化，未占满系统盘。")
        current = native_swaps(self.paths.root)
        if sum(row["size_bytes"] for row in current) > plan["existing_bytes"] + MiB:
            raise TuneError("现有 Swap 已被其他操作新增，请重新测绘后计算差额。")
        path = self.folder / ("swap-" + session_id + ".swap")
        if path.exists() or path.is_symlink():
            raise TuneError("本轮 Swap 文件名已存在，未覆盖。")
        # 文件系统、磁盘、现有 Swap 与新文件名都通过预检后，在第一次
        # O_EXCL 分配之前落操作前备份；失败也保留该记录，不重发分配。
        begin_network_history(self.deployment)
        # O_EXCL 明确取得本轮文件所有权；清理时还会核实 inode 与活动状态。
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        created = os.fstat(fd)
        inode, device = created.st_ino, created.st_dev
        descriptor_path = "/proc/" + str(os.getpid()) + "/fd/" + str(fd)
        active = False
        def owns_path():
            if any(ancestor.is_symlink() for ancestor in (*path.parents, path)) or not path.exists():
                return False
            current, held = path.lstat(), os.fstat(fd)
            return (stat.S_ISREG(current.st_mode) and current.st_ino == inode and
                    current.st_dev == device and current.st_nlink == 1 and
                    held.st_ino == inode and held.st_dev == device and held.st_nlink == 1)

        def check_owned():
            if not owns_path():
                raise TuneError("Swap 路径所有权发生变化，停止所有格式化/启用操作。")

        def is_active():
            for row in native_swaps(self.paths.root):
                if row["path"] in (str(path), descriptor_path):
                    return True
                try:
                    current = os.stat(row["path"])
                    if (current.st_dev, current.st_ino) == (device, inode):
                        return True
                except OSError:
                    continue
            return False

        def drift_receipt():
            return {"added_bytes": amount, "path": str(path), "persistent": False,
                    "reason": "新 Swap 已活动，fstab 同时发生变化，保留文件等待人工核对。"}

        try:
            check_owned()
            # /proc/本进程/fd 保持指向已取得的 inode。即使路径在两个复核点
            # 之间被替换，原生命令也不能格式化管理员的另一个文件。
            self.deployment.run(["fallocate", "-l", str(amount), descriptor_path], quiet=True)
            check_owned()
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            else:  # 仅供 Windows 假命令回归；正式分配已限定 Linux。
                path.chmod(0o600)
            check_owned()
            self.deployment.run(["mkswap", "--label", "reality-tune", descriptor_path], quiet=True)
            check_owned()
            self.activator(descriptor_path)
            active = is_active()
            if not active:
                raise TuneError("新增 Swap 未在内核活动列表中出现。")
            check_owned()
            # 如果管理员同时改 fstab，宁可保留已经使用中的新文件，也不能
            # 删除活动交换文件或用旧 fstab 覆盖管理员设置。
            if file_version(self.fstab)[2] != fingerprint:
                return drift_receipt()
            backup = self.paths.at("/var/lib/reality-site/backups") / (
                datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-swap")
            new_native_backup(self.deployment, backup)
            atomic_bytes(backup / "fstab.backup", before)
            text = before.decode("utf-8")
            if text and not text.endswith("\n"):
                text += "\n"
            text += "\n# Managed by " + OWNER + "；保留原有全部交换区。\n"
            text += str(path) + " none swap sw 0 0\n"
            check_owned()
            if file_version(self.fstab)[2] != fingerprint:
                return drift_receipt()
            atomic_bytes(self.fstab, text.encode("utf-8"), mode=stat.S_IMODE(metadata.st_mode),
                         uid=metadata.st_uid, gid=metadata.st_gid)
            return {"added_bytes": amount, "path": str(path), "persistent": True,
                    "backup": str(backup), "reason": plan["reason"]}
        except BaseException:
            try:
                active = active or is_active()
            except (OSError, TuneError):
                active = True  # 活动状态无法确认时保留，绝不能删除可能正在使用的文件。
            if not active and owns_path():
                path.unlink()
            raise
        finally:
            os.close(fd)


class NetworkTuner:
    """与主菜单衔接；没有有效两端测量时不套固定值、不使用随机外部测速站。"""

    def __init__(self, deployment, host_module, *, backend_factory=NativeBackend,
                 transaction_factory=RuntimeTransaction):
        self.deployment, self.host = deployment, host_module
        # 正式管理器/独立 CLI 提供完整历史接口时挂载；普通隔离 fixture
        # 的 say/ask 不被推断成历史后端，也不改变它们的旧测试流程。
        if getattr(deployment, "history_host", None) is None and any(
                callable(getattr(host_module, name, None)) for name in
                ("prepare_network_operation", "begin_host_operation", "backup_module")):
            deployment.history_host = host_module
        self.paths = deployment.paths
        self.backend_factory, self.transaction_factory = backend_factory, transaction_factory
        self.case_number = 0
        self.controller = None
        self.backend = None
        self.address_map = {}
        self.seconds = 10
        self.capacities = {}

    def require_native(self):
        if sys.platform != "linux" or not hasattr(os, "geteuid") or os.geteuid() != 0:
            raise TuneError("正式测绘/调优必须在 Debian Linux 以 root 运行。")
        if self.paths.root != Path("/"):
            raise TuneError("非真实系统 root 仅允许隔离单元测试，不能执行正式网络调优。")
        # 共享宿主网络的容器可能把 sysctl 写入宿主机。此功能部署到原生 VPS，
        # 不猜测容器隔离权限；KVM 等虚拟机不受此检查影响。
        probe = self.deployment.run(["systemd-detect-virt", "--container"], check=False, quiet=True)
        if probe.returncode == 0:
            raise TuneError("检测到容器环境，请在 VPS 原生系统执行，未修改宿主机参数。")

    def dependencies(self, skip_compare):
        wanted = []
        for executable, package in (("iperf3", "iperf3"), ("ip", "iproute2"), ("ss", "iproute2"),
                                    ("tc", "iproute2"), ("sysctl", "procps"), ("findmnt", "util-linux")):
            if not shutil.which(executable) and package not in wanted:
                wanted.append(package)
        if not skip_compare and not (shutil.which("cc") or shutil.which("gcc")):
            wanted.extend(("gcc", "libc6-dev"))
        if wanted:
            self.host.say("安装缺少的 Debian 原生依赖：" + "、".join(wanted))
            self.deployment.run(["apt-get", "update"], quiet=True, timeout=240)
            self.deployment.run(["apt-get", "-y", "--no-install-recommends",
                                 "-o", "Dpkg::Options::=--force-confold", "install", *wanted],
                                quiet=True, timeout=600)

    @staticmethod
    def arg(args, name, default=None):
        value = getattr(args, name, None)
        return default if value is None else value

    def inputs(self, args, actual_addresses):
        previous = {}
        receipt = self.paths.at("/var/lib/reality-site/network-tune/latest.json")
        if receipt.is_file() and not receipt.is_symlink() and receipt.stat().st_size < 8 * MiB:
            try:
                previous = json.loads(receipt.read_text("utf-8")).get("capacities", {})
            except (ValueError, TypeError, AttributeError):
                previous = {}
        capacities = {}
        for name, default, prompt in (("vps_mbps", 1000, "VPS 套餐带宽 Mbps"),
                                      ("down_mbps", 1000, "家里联通下行带宽 Mbps"),
                                      ("up_mbps", 200, "家里联通上行带宽 Mbps")):
            value = getattr(args, "tune_" + name, None)
            if value is None:
                try:
                    default = finite(previous.get(name, default), name, 1, 100000)
                except TuneError:
                    pass
                try:
                    value = float(self.host.ask(prompt, default))
                except (TypeError, ValueError):
                    raise TuneError(prompt + " 必须是数字。") from None
            capacities[name] = finite(value, prompt, 1, 100000)
        devices = getattr(args, "tune_devices", None)
        if devices is None:
            try:
                devices = int(self.host.ask("预计同时使用的设备数（不是精确连接数）", 10))
            except (TypeError, ValueError):
                raise TuneError("设备数必须是整数。") from None
        integer(devices, "设备数", 1, 100)
        self.seconds = integer(self.arg(args, "tune_seconds", 10), "单项测试秒数", 5, 30)
        wait = integer(self.arg(args, "tune_join_timeout", 300), "加入等待秒数", 30, 900)
        for family in (4, 6):
            rows = [value for value in actual_addresses if ipaddress.ip_address(value).version == family]
            selected = getattr(args, "tune_address" + str(family), None)
            if selected is not None:
                try:
                    selected = str(ipaddress.ip_address(selected))
                except (TypeError, ValueError):
                    raise TuneError("手工测速地址必须是本机公网 IP。") from None
                if selected not in rows:
                    raise TuneError("指定 IPv" + str(family) + " 不属于本机可用公网地址。")
            elif len(rows) > 1:
                self.host.say("检测到本机多个 IPv" + str(family) + "：" + "、".join(rows))
                selected = self.host.ask("选择该家族的测速地址", rows[0])
                if selected not in rows:
                    raise TuneError("请选择已列出的本机地址。")
            elif rows:
                selected = rows[0]
            if selected:
                self.address_map[family] = selected
        if not self.address_map:
            raise TuneError("未发现本机公网 IPv4/IPv6，不能测试真实家里链路。")
        self.capacities = capacities
        return capacities, devices, wait

    def case(self, phase, kind, family, direction="download", *, streams=1,
             bitrate=0, payload=0, algorithm=""):
        self.case_number += 1
        return validate_case({"id": phase + "-" + str(self.case_number) + "-" + secrets.token_hex(4),
            "phase": phase, "kind": kind, "family": family, "address": self.address_map[family],
            "port": 30000, "direction": direction, "streams": streams,
            "seconds": 5 if kind == "ping" else self.seconds,
            "omit": 0 if kind == "ping" else min(2, self.seconds - 1),
            "count": 20 if kind == "ping" else 0, "bitrate_bps": bitrate,
            "payload_bytes": payload, "algorithm": algorithm})

    def matrix(self, phase):
        cases = []
        for family in self.address_map:
            for payload in (32, 1200):
                cases.append(self.case(phase, "ping", family, payload=payload))
            # 两轮固定维度，四流只能用于测量并行瓶颈，不能掩盖单流退化。
            for repeat in range(2):
                for direction in ("download", "upload"):
                    for streams in (1, 4):
                        cases.append(self.case(phase, "tcp", family, direction, streams=streams))
            for direction, limit in (("download", self.capacities["down_mbps"]),
                                     ("upload", self.capacities["up_mbps"])):
                link = min(limit, self.capacities["vps_mbps"]) * 1_000_000
                rates = sorted({int(max(100_000, min(2_000_000_000, link * part)))
                                for part in (0.02, 0.10)})
                for rate in rates:
                    cases.append(self.case(phase, "udp", family, direction, bitrate=rate, payload=1200))
        return cases

    def phase(self, label, cases):
        self.host.say(label + "：共 " + str(len(cases)) + " 项；逐项测速并采样内存。")
        start = len(self.backend.samples)
        failures = self.backend.sample_failures
        rows = self.controller.run_phase(cases, timeout=min(20 * 60,
                        max(120, len(cases) * (self.seconds + 35))))
        samples = copy.deepcopy(self.backend.samples[start:])
        return rows, samples, self.backend.sample_failures - failures

    def algorithm_candidate(self, baseline):
        available = baseline["available_algorithms"]
        current = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]
        if not {"bbr", "cubic"} <= set(available) or not self.backend.shim:
            return current, {"compared": False, "reason": "缺少原生 BBR/CUBIC 或可验证 socket hook。"}
        cases = []
        # ABBA 交错排列减少时间漂移；每种算法、家族、方向和流数各有两轮。
        for algorithm in ("bbr", "cubic", "cubic", "bbr"):
            for family in self.address_map:
                for direction in ("download", "upload"):
                    for streams in (1, 4):
                        cases.append(self.case("algorithm", "tcp", family, direction,
                                               streams=streams, algorithm=algorithm))
        rows, samples, failures = self.phase("原生 BBR/CUBIC 对比（不改全机默认）", cases)
        grouped = {algorithm: [row for row in rows if row["algorithm"] == algorithm]
                   for algorithm in ("bbr", "cubic")}
        evidence = {"compared": True, "results": rows}
        if failures or any(not row.get("algorithm_verified") for row in rows) or not all(
                stable_tcp(values) for values in grouped.values()):
            evidence["reason"] = "实际 socket 算法/重复吞吐/内存采样不可靠，保留原算法。"
            return current, evidence
        choose_bbr, reason_bbr = accepts_candidate(grouped["cubic"], grouped["bbr"])
        choose_cubic, reason_cubic = accepts_candidate(grouped["bbr"], grouped["cubic"])
        if choose_bbr:
            selected, reason = "bbr", reason_bbr
        elif choose_cubic:
            selected, reason = "cubic", reason_cubic
        else:
            selected, reason = current, "对比收益不足，保留当前默认算法；窗口候选仍单独完整复测。"
        evidence.update(selected=selected, reason=reason)
        return selected, evidence

    @staticmethod
    def fallback_candidate(baseline, plan, algorithm):
        # 只取参考脚本中可解释的起点，绝不复制 tcp_mem、百万队列/并发、
        # TIME_WAIT、keepalive、重传次数等没有测量依据的全局改动。
        cap = plan["memory_cap_bytes"]
        values = baseline["sysctl"]
        candidate = dict(plan["candidate"])
        originals = {key: parse_triplet(values[key]) for key in
                     ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem")}
        within_budget = max(row[2] for row in originals.values()) <= cap
        maximum = min(32 * MiB, cap)
        for key, original in originals.items():
            target = max(original[2], maximum) if within_budget else original[2]
            candidate[key] = " ".join(map(str, (*original[:2], target)))
        for key in ("net.core.rmem_max", "net.core.wmem_max"):
            candidate[key] = str(max(int(values[key]), maximum)) if within_budget else values[key]
        if not within_budget:
            candidate["net.ipv4.tcp_moderate_rcvbuf"] = values.get("net.ipv4.tcp_moderate_rcvbuf", "1")
        candidate["net.ipv4.tcp_congestion_control"] = algorithm
        return candidate

    def report(self, value):
        folder = safe_directory(self.paths.at("/var/lib/reality-site/network-tune"))
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        path = folder / (stamp + ".json")
        cleaned = self.report_value(value)
        private_json(path, cleaned)
        private_json(folder / "latest.json", cleaned)
        return str(path)

    @staticmethod
    def report_value(value):
        if isinstance(value, dict):
            return {key: NetworkTuner.report_value(item) for key, item in value.items()
                    if key not in ("session_id", "secret", "signature", "nonce", "bootstrap")}
        if isinstance(value, list):
            return [NetworkTuner.report_value(item) for item in value]
        return value

    def setup(self, settings, args):
        del settings  # 网络调优不从网站/S-UI 缓存补造环境。
        self.require_native()
        self.dependencies(bool(self.arg(args, "tune_skip_compare", False)))
        history = operation_history_host(self.deployment)
        if history is not None:
            # 这里只缓存有限原状态，不创建永久历史。必须早于本轮临时目录
            # 和 RuntimeTransaction，以免恢复预检把本轮账本当成并发事务。
            history.prepare_network_operation(self.deployment)
        run_folder = safe_directory(self.paths.at("/run/reality-site"))
        folder = Path(tempfile.mkdtemp(prefix="network-tune-", dir=run_folder))
        folder.chmod(0o700)
        servers, threads = [], []
        guard = None
        report = {"schema": 1, "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  "applied": False, "results": [], "swap": {"added_bytes": 0},
                  "scope": "家里联通↔本 VPS；Linux TCP 不改变 TUIC/Hysteria2 的应用 QUIC 算法。"}
        completed = False
        report_path = None
        try:
            self.backend = self.backend_factory(self.deployment, folder)
            initial = self.backend.call(["sysctl", "-n", "net.ipv4.tcp_available_congestion_control"]).stdout.split()
            loaded = False
            if "bbr" not in initial and shutil.which("modprobe"):
                # 注册当前内核已经提供的原生模块，绝不升级内核或改全局默认算法。
                probe = self.backend.call(["modprobe", "tcp_bbr"], check=False)
                loaded = probe.returncode == 0
            baseline = self.backend.baseline()
            baseline["initial_available_algorithms"] = initial
            baseline["native_bbr_module_load_requested"] = "bbr" not in initial
            baseline["native_bbr_module_loaded"] = loaded
            report["baseline"] = baseline
            capacities, devices, join_timeout = self.inputs(args, self.backend.addresses())
            report.update(capacities=capacities, devices=devices, addresses=self.address_map)
            persistence = SysctlPersistence(self.deployment).capture()
            guard = self.transaction_factory(self.backend, folder, baseline)
            self.backend.guard = guard
            self.backend.status = lambda case: self.host.say(
                "IPv" + str(case["family"]) + " " + case["kind"].upper() +
                " " + case["direction"] + " 临时入口 " + case["address"] + ":" + str(case["port"]))
            self.backend.expected_algorithm = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]
            if not self.arg(args, "tune_skip_compare", False):
                report["socket_hook_compiled"] = self.backend.compile_shim(baseline["available_algorithms"])
            self.controller = SessionController(self.backend)
            endpoints = []
            for family, address in self.address_map.items():
                server = ControlServer(family, 0, self.controller)
                servers.append(server)
                port = server.server_address[1]
                host = "[" + address + "]" if family == 6 else address
                endpoints.append({"family": family, "url": "http://" + host + ":" + str(port)})
                self.host.say("已创建本轮 IPv" + str(family) + " 控制入口：" + endpoints[-1]["url"])
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1},
                                          name="network-tune-http-" + str(family), daemon=True)
                thread.start()
                threads.append(thread)
            self.host.say("请在 Win11 配套 exe 中确认直连，并隐藏粘贴下面的一次性连接码；45 分钟后失效。")
            self.host.say("测速会产生真实双向流量。IPv4/IPv6、TCP 单流/四流、UDP 分级均会独立测试；"
                          "临时端口不自动修改防火墙，取消或失败时保留/恢复原参数。")
            self.host.say(self.controller.bootstrap(endpoints))
            deadline = time.monotonic() + join_timeout
            with self.controller.condition:
                while self.controller.client is None:
                    guard.ensure_active()
                    if self.controller.aborted or time.monotonic() > deadline:
                        raise TuneError("未等到有效 Win11 客户端，未应用固定调优值。")
                    self.controller.condition.wait(timeout=1)
            missing = [family for family in self.address_map
                       if not self.controller.client["ipv" + str(family)]]
            if missing:
                raise TuneError("Windows 缺少 IPv" + "、".join(map(str, missing)) +
                                " 能力；双栈测绘不完整，未跳过家族保存配置。")
            self.backend.begin_sampling()
            before, before_memory, before_failures = self.phase("基线双栈 TCP/UDP/RTT 测绘",
                                                               self.matrix("baseline"))
            report["results"].extend(before)
            report["baseline_memory_samples"] = before_memory
            if before_failures or not stable_tcp(before) or any(not row.get("success") for row in before):
                raise TuneError("基线存在失败、重复吞吐波动或内存采样缺失；不能以固定参数掩盖。")
            if any(row["kind"] == "tcp" and not row.get("algorithm_verified") for row in before):
                raise TuneError("没有核实 VPS 当前 TCP 算法，不能判断调优收益。")
            planner_baseline = copy.deepcopy(baseline)
            planner_baseline["memory"]["mem_available"] = min(
                row["mem_available"] for row in [baseline["memory"], *before_memory])
            plan = buffer_plan(planner_baseline, before, capacities, devices)
            report["buffer_plan"] = plan
            self.host.say("BDP = " + str(plan["bandwidth_bps"]) + " bit/s × " +
                          str(plan["rtt_p95_ms"]) + " ms ÷ 8000 = " +
                          str(plan["bdp_bytes"]) + " 字节；本轮缓冲预算 " +
                          str(plan["buffer_bytes"] // MiB) + " MiB。")
            if plan["memory_capped"]:
                self.host.say("物理内存/设备预算限制了窗口，不能承诺填满套餐带宽；Swap 不承担 socket RAM。")
            algorithm = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]
            if not self.arg(args, "tune_skip_compare", False):
                algorithm, evidence = self.algorithm_candidate(baseline)
                report["algorithm_comparison"] = evidence
                report["results"].extend(evidence.get("results", []))
            candidate = dict(plan["candidate"], **{"net.ipv4.tcp_congestion_control": algorithm})
            report["candidate"] = candidate
            if self.arg(args, "tune_dry_run", False):
                report["decision"] = "仅测绘和预算，未临时写全机 sysctl，未新增 Swap。"
            else:
                accepted = False
                candidates = [("candidate", candidate)]
                if not self.arg(args, "tune_no_fallback", False):
                    fallback = self.fallback_candidate(baseline, plan, algorithm)
                    if fallback != candidate:
                        candidates.append(("fallback", fallback))
                for phase, trial in candidates:
                    # 剩余时限不足时不启动不能完成的复测。
                    workload = self.matrix(phase)
                    estimate = sum(row["count"] * 2 + 5 if row["kind"] == "ping" else
                                   row["seconds"] + row["omit"] + 5 for row in workload)
                    if time.time() + estimate + 30 >= self.controller.auth.expires:
                        report["decision"] = "会话剩余时间不足，原参数保持；未启动额外候选。"
                        break
                    if all(trial[key] == baseline["sysctl"][key] for key in trial):
                        report["decision"] = "实测候选与现有原生参数一致，不重复写入。"
                        continue
                    guard.apply(trial)
                    self.backend.expected_algorithm = trial["net.ipv4.tcp_congestion_control"]
                    try:
                        after, after_memory, failures = self.phase(
                            "BDP 候选完整复测" if phase == "candidate" else "受内存约束的参考备选复测",
                            workload)
                        report["results"].extend(after)
                        report.setdefault("trial_memory_samples", {})[phase] = after_memory
                        network_ok, message = accepts_candidate(before, after)
                        memory_ok, memory_message = accepts_memory(before_memory, after_memory,
                                                                   read_failures=failures)
                        reliable = stable_tcp(after) and all(row.get("algorithm_verified", True)
                                                           for row in after if row["kind"] == "tcp")
                        report.setdefault("trials", []).append({"phase": phase, "values": trial,
                            "accepted": network_ok and memory_ok and reliable, "network": message,
                            "memory": memory_message, "repeat_reliable": reliable})
                        if network_ok and memory_ok and reliable:
                            guard.verify()
                            backup = persistence.write(trial, guard, "BDP " + str(plan["bdp_bytes"]) +
                                                       " 字节；socket 最大值受物理 RAM 约束。")
                            guard.commit()
                            report.update(applied=True, selected=trial, backup=backup, decision=message)
                            accepted = True
                            break
                    finally:
                        if not accepted:
                            report.setdefault("rollbacks", []).append(guard.rollback())
                            self.backend.expected_algorithm = baseline["sysctl"]["net.ipv4.tcp_congestion_control"]
                if not accepted and "decision" not in report:
                    report["decision"] = "候选没有达到收益/稳定性门槛，原配置已保留/恢复。"
                # Swap 独立于窗口收益，仅使用未临时改全机参数的基线证据。
                if not self.arg(args, "tune_no_swap", False):
                    if self.backend.sample_failures:
                        report["swap"]["reason"] = "内存读数存在失效，未自动新增 Swap。"
                    else:
                        disk = shutil.disk_usage(self.paths.root).free
                        swap = swap_plan(baseline, before_memory, disk)
                        swap["effective_total"] = baseline["memory"].get("effective_total",
                                                                        baseline["memory"]["mem_total"])
                        report["swap_plan"] = swap
                        report["swap"] = SwapAllocator(self.deployment).apply(swap, self.controller.session_id)
                else:
                    report["swap"]["reason"] = "用户参数要求不新增 Swap。"
            report["final_sysctl"] = {key: self.backend.get_sysctl(key) for key in SYSCTL_KEYS}
            report["completed_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            report_path = self.report(report)
            self.host.say(report["decision"])
            self.host.say("本轮报告：" + report_path)
            # 完成结果先交给客户端；等待它取走已签名摘要后再关闭 listener。
            self.controller.done({"applied": report["applied"], "decision": report["decision"],
                                  "algorithm": report["final_sysctl"]["net.ipv4.tcp_congestion_control"],
                                  "buffer_bytes": plan["buffer_bytes"],
                                  "swap_added_bytes": report["swap"]["added_bytes"]})
            completed = True
            delivered = getattr(self.controller, "done_delivered", None)
            report["client_done_delivered"] = bool(delivered and delivered.wait(timeout=15))
            return report
        except BaseException as error:
            if guard:
                report["rollbacks"] = [guard.rollback()]
            report["error"] = str(error) if isinstance(error, TuneError) else "测试或原生操作未完成，已进入恢复。"
            if report["applied"]:
                report["partial_completion"] = "网络候选已经验收并提交；后续独立操作失败不撤销该已提交结果。"
            report["failed_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            report_path = self.report(report)
            if self.controller:
                with self.controller.condition:
                    self.controller.failure = report["error"]
                    self.controller.condition.notify_all()
                time.sleep(1)
            self.host.say("本轮没有完成全部验收；报告：" + report_path)
            raise
        finally:
            active_exception = sys.exc_info()[0] is not None
            cleanup_errors = []
            if self.controller and not completed:
                try:
                    self.controller.abort()
                except Exception:
                    cleanup_errors.append("控制会话取消失败")
            for server in servers:
                for action in ("close_connections", "shutdown", "server_close"):
                    method = getattr(server, action, None)
                    if method:
                        try:
                            method()
                        except Exception:
                            cleanup_errors.append("控制监听 " + action + " 失败")
            for thread in threads:
                try:
                    thread.join(timeout=2)
                except Exception:
                    cleanup_errors.append("控制线程清理失败")
            if self.backend:
                try:
                    self.backend.close()
                except Exception:
                    cleanup_errors.append("测速进程清理失败")
            if guard:
                try:
                    guard.close()
                except Exception:
                    cleanup_errors.append("事务恢复/关闭失败")
            # 仅清理本轮目录。若原生恢复失败，看门狗仍在运行则保留其账本，
            # 不能为了「无痕」删除还承担恢复任务的文件，更不清系统日志。
            watcher = getattr(guard, "watcher", None)
            watcher_running = bool(watcher and watcher.poll() is None)
            pending = False
            if guard and getattr(guard, "journal", None) and guard.journal.is_file():
                try:
                    ledger = json.loads(guard.journal.read_text("utf-8"))
                    unresolved = any(row.get("attempted") for row in ledger.get("keys", {}).values()) or ledger.get("files")
                    pending = (ledger.get("status") == "recovery_pending" or
                               (unresolved and ledger.get("status") not in ("committed", "closed", "recovered")))
                    report["recovery_outcomes"] = ledger.get("recovery", [])
                except (OSError, ValueError, TypeError):
                    pending = True
            removed = False
            if not watcher_running and not pending and not cleanup_errors:
                if folder.parent.resolve() == run_folder.resolve() and not folder.is_symlink():
                    try:
                        shutil.rmtree(folder)
                        removed = True
                    except OSError:
                        cleanup_errors.append("本轮临时目录清理失败")
            report["cleanup"] = {"temporary_directory_removed": removed,
                                 "watchdog_running": watcher_running, "recovery_pending": bool(pending),
                                 "errors": cleanup_errors}
            if not removed:
                report["cleanup"]["retained_ledger_directory"] = str(folder)
            if report_path:
                try:
                    cleaned = self.report_value(report)
                    private_json(report_path, cleaned)
                    private_json(self.paths.at("/var/lib/reality-site/network-tune/latest.json"), cleaned)
                except Exception:
                    cleanup_errors.append("清理后的报告更新失败")
            if cleanup_errors and not active_exception:
                raise TuneError("本轮资源清理未全部完成，已保留恢复账本；请查看报告。")
