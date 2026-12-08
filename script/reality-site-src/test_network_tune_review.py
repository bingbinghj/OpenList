#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""网络调优独立审查：只在本机内存、假后端和临时目录做故障注入。

主体测试使用假后端，不连接 VPS，也不运行 sysctl、ip 或 Swap 命令。
两项 Linux 专属进程回归只在 loopback 启动临时 iperf，并只读调用 ss；
它们不会安装软件、修改防火墙或生产配置。协议和候选边界使用显式假
对象，避免把无效或不完整的测量当作调优收益。
"""

from __future__ import annotations

import copy
import ast
import importlib.util
import io
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock


SOURCE = Path(__file__).with_name("network-tune.py")
SPEC = importlib.util.spec_from_file_location("network_tune_review_target", SOURCE)
tune = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = tune
SPEC.loader.exec_module(tune)


def make_case(kind="tcp", *, family=4, direction="download", streams=1, task_id="review-case"):
    """按协议种类生成参数，不能让不适用字段要求互相矛盾。"""
    return {
        "id": task_id, "phase": "baseline", "kind": kind, "family": family,
        "address": "213.179.69.49" if family == 4 else "2602:f988:84:40b::2f7",
        "port": 30444, "direction": direction, "streams": streams,
        "seconds": 5 if kind == "ping" else 12,
        "omit": 0 if kind == "ping" else 2, "count": 20 if kind == "ping" else 0,
        "payload_bytes": 32 if kind == "ping" else 1200 if kind == "udp" else 0,
        "bitrate_bps": 8_000_000 if kind == "udp" else 0,
        "algorithm": "cubic" if kind == "tcp" else "",
    }


def make_result(case, *, session_id="a" * 32, bps=10_000_000, rtt=200):
    """结果内部算术一致；故障测试只改变正在验证的那一项。"""
    result = {
        "protocol": 1, "session_id": session_id, "id": case["id"],
        "kind": case["kind"], "family": case["family"], "direction": case["direction"],
        "success": True, "error": "", "streams": case["streams"],
        "bitrate_bps": case["bitrate_bps"], "phase": case["phase"],
    }
    if case["kind"] == "ping":
        result["ping"] = {
            "sent": case["count"], "received": case["count"], "loss_percent": 0,
            "min_ms": rtt, "mean_ms": rtt, "p95_ms": rtt, "max_ms": rtt,
            "samples_ms": [rtt] * case["count"],
        }
    else:
        result["iperf"] = {
            "protocol": "TCP" if case["kind"] == "tcp" else "UDP", "seconds": 12,
            "sender_bytes": int(bps * 12 / 8), "receiver_bytes": int(bps * 12 / 8),
            "sender_bps": bps, "receiver_bps": bps, "retransmits": 0,
            "max_rtt_us": rtt * 1000, "local_cpu_percent": 10, "remote_cpu_percent": 10,
        }
        if case["kind"] == "udp":
            result["iperf"].update(jitter_ms=1, lost_packets=0, packets=10000, loss_percent=0)
    return result


def full_results():
    rows = []
    for family in (4, 6):
        rows.append(make_result(make_case("ping", family=family)))
        for direction in ("upload", "download"):
            for streams in (1, 4):
                rows.append(make_result(make_case(family=family, direction=direction, streams=streams)))
            rows.append(make_result(make_case("udp", family=family, direction=direction), bps=8_000_000))
    return rows


def improved(rows, factor=1.3):
    after = copy.deepcopy(rows)
    for row in after:
        if row["kind"] == "tcp":
            for key in ("sender_bytes", "receiver_bytes", "sender_bps", "receiver_bps"):
                row["iperf"][key] = int(row["iperf"][key] * factor)
    return after


def baseline(memory=512 * tune.MiB, swap=256 * tune.MiB):
    return {
        "memory": {"mem_total": memory, "mem_available": int(memory * 0.7),
                   "swap_total": swap, "swap_free": swap, "psi_some_avg10": 0,
                   "psi_full_avg10": 0},
        "sysctl": {
            "net.ipv4.tcp_rmem": "4096 131072 6291456",
            "net.ipv4.tcp_wmem": "4096 16384 4194304",
            "net.core.rmem_max": "212992", "net.core.wmem_max": "212992",
        },
    }


class ProtocolReview(unittest.TestCase):
    def setUp(self):
        self.now = [1000]
        self.secret, self.session = b"s" * 32, "a" * 32
        self.auth = tune.Authenticator(self.secret, self.session, clock=lambda: self.now[0], lifetime=100)

    def headers(self, body=b"", *, nonce="b" * 32, method="GET", path="/api/v1/next", timestamp=1000):
        return {
            "X-RT-Session": self.session, "X-RT-Nonce": nonce, "X-RT-Time": str(timestamp),
            "X-RT-Signature": tune.request_signature(self.secret, method, path, self.session, timestamp, nonce, body),
        }

    def test_authenticated_request_cannot_be_replayed(self):
        headers = self.headers()
        self.auth.verify("GET", "/api/v1/next", headers, b"")
        with self.assertRaises(tune.TuneError):
            self.auth.verify("GET", "/api/v1/next", headers, b"")

    def test_invalid_signature_does_not_consume_legitimate_nonce(self):
        headers = self.headers()
        with self.assertRaises(tune.TuneError):
            self.auth.verify("GET", "/api/v1/next", headers, b"changed")
        self.auth.verify("GET", "/api/v1/next", headers, b"")

    def test_initial_join_clock_exception_does_not_apply_to_other_paths(self):
        headers = self.headers(timestamp=0)
        with self.assertRaises(tune.TuneError):
            self.auth.verify("GET", "/api/v1/next", headers, b"")

    def test_expired_session_is_rejected_even_with_valid_mac(self):
        self.now[0] = 1101
        headers = self.headers(timestamp=1101)
        with self.assertRaises(tune.TuneError):
            self.auth.verify("GET", "/api/v1/next", headers, b"")

    def test_query_string_is_not_a_valid_control_endpoint(self):
        path = "/api/v1/next?extra=1"
        with self.assertRaises(tune.TuneError):
            self.auth.verify("GET", path, self.headers(path=path), b"")

    def test_response_status_is_covered_by_signature(self):
        good = tune.response_signature(self.secret, "b" * 32, 200, 1000, b"{}")
        altered = tune.response_signature(self.secret, "b" * 32, 409, 1000, b"{}")
        self.assertNotEqual(good, altered)

    def test_tcp_case_accepts_zero_udp_payload(self):
        self.assertEqual(tune.validate_case(make_case())["payload_bytes"], 0)

    def test_ping_case_accepts_no_congestion_algorithm(self):
        self.assertEqual(tune.validate_case(make_case("ping"))["algorithm"], "")

    def test_udp_case_accepts_no_congestion_algorithm(self):
        self.assertEqual(tune.validate_case(make_case("udp"))["algorithm"], "")


class ResultReview(unittest.TestCase):
    def test_result_cannot_change_task_family(self):
        case = make_case()
        result = make_result(case)
        result["family"] = 6
        with self.assertRaises(tune.TuneError):
            tune.validate_result(result, case, "a" * 32)

    def test_inconsistent_receiver_bytes_and_bitrate_are_rejected(self):
        case = make_case()
        result = make_result(case)
        result["iperf"]["receiver_bytes"] = 1
        with self.assertRaises(tune.TuneError):
            tune.validate_result(result, case, "a" * 32)

    def test_zero_receiver_throughput_is_not_a_successful_measurement(self):
        case = make_case()
        result = make_result(case)
        result["iperf"]["receiver_bps"] = 0
        with self.assertRaises(tune.TuneError):
            tune.validate_result(result, case, "a" * 32)

    def test_ping_summary_cannot_contradict_its_samples(self):
        case = make_case("ping")
        result = make_result(case)
        result["ping"].update(min_ms=1, mean_ms=1, p95_ms=1, max_ms=1)
        try:
            accepted = tune.validate_result(result, case, "a" * 32)
        except tune.TuneError:
            return  # 拒绝或按原始样本重算都安全，不能继续使用伪造的汇总。
        self.assertEqual(accepted["ping"]["p95_ms"], 200)
        self.assertEqual(accepted["ping"]["mean_ms"], 200)

    def test_udp_loss_percentage_cannot_contradict_packet_counts(self):
        case = make_case("udp")
        result = make_result(case, bps=8_000_000)
        result["iperf"].update(lost_packets=1000, loss_percent=0)
        with self.assertRaises(tune.TuneError):
            tune.validate_result(result, case, "a" * 32)

    def test_client_cannot_override_server_phase_or_stream_count(self):
        backend = SimpleNamespace(complete=lambda value: value)
        controller = tune.SessionController(backend, clock=lambda: 1000)
        controller.active = make_case()
        result = make_result(controller.active, session_id=controller.session_id)
        result.update(phase="candidate", streams=4, algorithm="bbr", bitrate_bps=999)
        controller.submit(result)
        saved = controller.results["review-case"]
        self.assertEqual(saved["phase"], "baseline")
        self.assertEqual(saved["streams"], 1)
        self.assertEqual(saved["algorithm"], "cubic")
        self.assertEqual(saved["bitrate_bps"], 0)

    def test_identical_result_retry_does_not_repeat_backend_completion(self):
        completed = []
        backend = SimpleNamespace(complete=lambda value: completed.append(copy.deepcopy(value)) or value)
        controller = tune.SessionController(backend, clock=lambda: 1000)
        controller.active = make_case()
        result = make_result(controller.active, session_id=controller.session_id)
        controller.submit(result)
        self.assertTrue(controller.submit(copy.deepcopy(result))["duplicate"])
        self.assertEqual(len(completed), 1)

    def test_duplicate_task_with_different_metrics_is_rejected(self):
        controller = tune.SessionController(SimpleNamespace(complete=lambda value: value), clock=lambda: 1000)
        controller.active = make_case()
        result = make_result(controller.active, session_id=controller.session_id)
        controller.submit(result)
        result["iperf"]["receiver_bps"] += 1
        with self.assertRaises(tune.TuneError):
            controller.submit(result)


class CandidateReview(unittest.TestCase):
    def test_complete_candidate_with_measured_gain_can_be_accepted(self):
        before = full_results()
        self.assertTrue(tune.accepts_candidate(before, improved(before))[0])

    def test_missing_udp_or_ping_cannot_be_hidden_by_faster_tcp(self):
        before = full_results()
        after = [row for row in improved(before) if row["kind"] == "tcp"]
        self.assertFalse(tune.accepts_candidate(before, after)[0])

    def test_missing_ipv6_ping_is_incomplete_coverage(self):
        before = full_results()
        after = [row for row in improved(before) if not (row["kind"] == "ping" and row["family"] == 6)]
        self.assertFalse(tune.accepts_candidate(before, after)[0])

    def test_udp_at_different_rate_cannot_stand_in_for_original_rate(self):
        before = full_results()
        after = improved(before)
        for row in after:
            if row["kind"] == "udp":
                row["bitrate_bps"] //= 2
        self.assertFalse(tune.accepts_candidate(before, after)[0])

    def test_single_stream_regression_is_not_hidden_by_other_results(self):
        before = full_results()
        after = improved(before)
        after[1]["iperf"]["receiver_bps"] = int(before[1]["iperf"]["receiver_bps"] * 0.8)
        self.assertFalse(tune.accepts_candidate(before, after)[0])

    def test_zero_baseline_throughput_is_rejected_before_division(self):
        before = full_results()
        before[1]["iperf"]["receiver_bps"] = 0
        with self.assertRaises(tune.TuneError):
            tune.score(before)

    def test_more_devices_affect_memory_budget_on_a_long_fast_link(self):
        state = baseline(memory=tune.GiB)
        measurements = [make_result(make_case("ping"), rtt=223)]
        caps = {"vps_mbps": 1000, "down_mbps": 1000, "up_mbps": 200}
        one = tune.buffer_plan(state, measurements, caps, 1)
        ten = tune.buffer_plan(state, measurements, caps, 10)
        self.assertLess(ten["buffer_bytes"], one["buffer_bytes"])

    def test_swap_requires_actual_observations_beyond_baseline(self):
        with self.assertRaises(tune.TuneError):
            tune.swap_plan(baseline(), [], 10 * tune.GiB)

    def test_no_memory_pressure_keeps_existing_swap(self):
        state = baseline()
        samples = [copy.deepcopy(state["memory"]) for _ in range(4)]
        plan = tune.swap_plan(state, samples, 10 * tune.GiB)
        self.assertEqual(plan["add_bytes"], 0)
        self.assertEqual(plan["target_bytes"], state["memory"]["swap_total"])

    def test_swap_does_not_shrink_an_existing_larger_swap(self):
        state = baseline(swap=4 * tune.GiB)
        sample = copy.deepcopy(state["memory"])
        sample.update(mem_available=8 * tune.MiB, psi_some_avg10=5)
        plan = tune.swap_plan(state, [sample] * 4, 10 * tune.GiB)
        self.assertEqual(plan["target_bytes"], 4 * tune.GiB)
        self.assertEqual(plan["add_bytes"], 0)

    def test_low_disk_space_prevents_new_swap(self):
        state = baseline(swap=0)
        sample = copy.deepcopy(state["memory"])
        sample.update(mem_available=8 * tune.MiB, psi_some_avg10=5)
        with self.assertRaises(tune.TuneError):
            tune.swap_plan(state, [sample] * 4, 128 * tune.MiB)


class FakeProcess:
    pid = 12345

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0


def server_document(case, result, *, local_algorithm="bbr", remote_algorithm="cubic"):
    """独立服务端 JSON 的最小完整证据；两个端点各有自己的算法。"""
    metric = result["iperf"]
    sent = {"seconds": metric["seconds"], "bytes": metric["sender_bytes"],
            "bits_per_second": metric["sender_bps"]}
    received = {"seconds": metric["seconds"], "bytes": metric["receiver_bytes"],
                "bits_per_second": metric["receiver_bps"]}
    end = {"sum_sent": sent, "sum_received": received}
    local_key = "sender_tcp_congestion" if case["direction"] == "download" else "receiver_tcp_congestion"
    remote_key = "receiver_tcp_congestion" if case["direction"] == "download" else "sender_tcp_congestion"
    end.update({local_key: local_algorithm, remote_key: remote_algorithm})
    return {"start": {"test_start": {"protocol": metric["protocol"],
            "num_streams": case["streams"], "reverse": int(case["direction"] == "download"),
            "duration": case["seconds"], "omit": case["omit"]}}, "end": end}


class OneSampleEvent:
    """让采样线程恰好执行一次，不用真实睡眠或读取 Linux 状态。"""
    def __init__(self):
        self.calls = 0

    def clear(self):
        self.calls = 0

    def set(self):
        self.calls = 2

    def wait(self, timeout):
        self.calls += 1
        return self.calls > 1


class BackendReview(unittest.TestCase):
    def test_remote_windows_algorithm_does_not_invalidate_local_vps_algorithm(self):
        # iperf 官方 JSON 同时报告两个端点。我们调节 VPS，只能把它的
        # 本地 sender（下载）或 receiver（上传）算作本轮算法证据。
        for direction in ("download", "upload"):
            with self.subTest(direction=direction), tempfile.TemporaryDirectory() as folder:
                deployment = SimpleNamespace(paths=SimpleNamespace(root=Path(folder)))
                backend = tune.NativeBackend(deployment, folder)
                backend.current_case = make_case(direction=direction)
                backend.current_case["algorithm"] = "bbr"
                backend.process = FakeProcess()
                backend.algorithms = {"bbr"}
                backend.child_output = Path(folder) / "server.json"
                result = make_result(backend.current_case)
                backend.child_output.write_text(json.dumps(server_document(backend.current_case, result)), "utf-8")
                result = backend.complete(result)
                self.assertTrue(result["success"])
                self.assertTrue(result["algorithm_verified"])
                self.assertEqual(result["server_algorithms"], ["bbr"])

    def test_missing_private_server_measurement_cannot_trust_client_metrics(self):
        with tempfile.TemporaryDirectory() as folder:
            backend = tune.NativeBackend(SimpleNamespace(paths=SimpleNamespace(root=Path(folder))), folder)
            backend.current_case, backend.process = make_case(), FakeProcess()
            backend.child_output = Path(folder) / "not-created.json"
            result = backend.complete(make_result(backend.current_case))
            self.assertFalse(result["success"])

    def test_private_server_throughput_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            backend = tune.NativeBackend(SimpleNamespace(paths=SimpleNamespace(root=Path(folder))), folder)
            backend.current_case, backend.process = make_case(), FakeProcess()
            backend.child_output = Path(folder) / "server.json"
            result = make_result(backend.current_case)
            evidence = server_document(backend.current_case, result)
            evidence["end"]["sum_sent"]["bits_per_second"] *= 2
            backend.child_output.write_text(json.dumps(evidence), "utf-8")
            self.assertFalse(backend.complete(result)["success"])

    def test_download_zero_remote_placeholder_does_not_invalidate_local_sender(self):
        # iperf reverse 的服务端 JSON 可保留一个零值 sum_received 占位；
        # Windows 已拿到自己的真实接收统计，应核对 VPS 的本地 sum_sent。
        with tempfile.TemporaryDirectory() as folder:
            backend = tune.NativeBackend(SimpleNamespace(paths=SimpleNamespace(root=Path(folder))), folder)
            backend.current_case, backend.process = make_case(), FakeProcess()
            backend.child_output = Path(folder) / "server.json"
            result = make_result(backend.current_case)
            evidence = server_document(backend.current_case, result)
            evidence["end"]["sum_received"].update(seconds=0, bytes=0, bits_per_second=0)
            backend.child_output.write_text(json.dumps(evidence), "utf-8")
            verified = backend.complete(result)
            self.assertTrue(verified["success"])
            self.assertEqual(verified["server_local_role"], "sender")

    def test_sampler_does_not_credit_another_process_for_algorithm_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            output = 'ESTAB users:(("iperf3",pid=9999,fd=5))\n  bbr wscale:8,8 rtt:200\n'
            deployment = SimpleNamespace(paths=SimpleNamespace(root=Path(folder)),
                run=lambda *args, **kwargs: SimpleNamespace(stdout=output, returncode=0))
            backend = tune.NativeBackend(deployment, folder)
            backend.process, backend.current_case = FakeProcess(), make_case()
            backend.stop_sample = OneSampleEvent()
            with mock.patch.object(tune, "memory_stats", return_value=baseline()["memory"]):
                backend.begin_sampling()
                backend.sample_thread.join(timeout=2)
                self.assertFalse(backend.sample_thread.is_alive())
                self.assertEqual(backend.algorithms, set())
                backend.close()

    def test_failed_sampler_cannot_be_reported_as_measured_no_pressure(self):
        with tempfile.TemporaryDirectory() as folder:
            deployment = SimpleNamespace(paths=SimpleNamespace(root=Path(folder)))
            backend = tune.NativeBackend(deployment, folder)
            backend.stop_sample = OneSampleEvent()
            with mock.patch.object(tune, "memory_stats", side_effect=OSError("injected read failure")):
                backend.begin_sampling()
                backend.sample_thread.join(timeout=2)
                backend.close()
            with self.assertRaises(tune.TuneError):
                tune.swap_plan(baseline(), backend.samples, 10 * tune.GiB)


class HttpReview(unittest.TestCase):
    def fake_request(self, body, *, path="/api/v1/abort", content_length=None,
                     extra_headers=None, input_stream=None):
        """直接调用 handler 的内存流，不在本机或公网打开监听端口。"""
        controller = tune.SessionController(SimpleNamespace(), clock=lambda: 1000)
        headers = {
            "Content-Length": str(len(body) if content_length is None else content_length),
            "X-RT-Session": controller.session_id, "X-RT-Nonce": "b" * 32, "X-RT-Time": "1000",
            "X-RT-Signature": tune.request_signature(controller.secret, "POST", path, controller.session_id, 1000, "b" * 32, body),
        }
        if extra_headers:
            headers.update(extra_headers)
        handler = tune.ControlHandler.__new__(tune.ControlHandler)
        handler.server, handler.headers = SimpleNamespace(controller=controller), headers
        handler.command, handler.path, handler.client_address = "POST", path, ("127.0.0.1", 1)
        handler.rfile = io.BytesIO(body) if input_stream is None else input_stream
        handler.wfile = io.BytesIO()
        seen = {"headers": {}}
        handler.send_response = lambda status: seen.update(status=status)
        handler.send_header = lambda name, value: seen["headers"].update({name: value})
        handler.end_headers = lambda: None
        handler.handle_api()
        seen["body"] = json.loads(handler.wfile.getvalue())
        return controller, seen

    def test_oversized_body_is_rejected_before_controller_action(self):
        controller, response = self.fake_request(b"{}", content_length=tune.MAX_BODY + 1)
        self.assertGreaterEqual(response["status"], 400)
        self.assertFalse(controller.aborted)

    def test_chunked_body_is_rejected_before_controller_action(self):
        controller, response = self.fake_request(b"{}", extra_headers={"Transfer-Encoding": "chunked"})
        self.assertGreaterEqual(response["status"], 400)
        self.assertFalse(controller.aborted)

    def test_non_object_abort_json_is_cleanly_rejected(self):
        controller, response = self.fake_request(b"[]")
        self.assertGreaterEqual(response["status"], 400)
        self.assertLess(response["status"], 500)
        self.assertFalse(controller.aborted)

    def test_excessively_deep_json_is_cleanly_rejected(self):
        # 不同 Python 版本的 JSON C 解码器深度上限不同；10000 层仍远
        # 小于请求字节上限，同时能覆盖解析器的 RecursionError 路径。
        controller, response = self.fake_request(b"[" * 10000 + b"0" + b"]" * 10000)
        self.assertGreaterEqual(response["status"], 400)
        self.assertLess(response["status"], 500)
        self.assertFalse(controller.aborted)

    def test_trickling_body_has_an_overall_deadline(self):
        # 每次 read1 都只交付一个字节，模拟持续发送、但不能在总时限内
        # 完成的连接。时钟为注入值，本测试不会真实等待 10 秒。
        class Trickle(io.BytesIO):
            reads = 0

            def read1(self, size=-1):
                self.reads += 1
                return super().read(1)

        stream = Trickle(b"{}")
        with mock.patch.object(tune.time, "monotonic", side_effect=[1000, 1001, 1011]):
            controller, response = self.fake_request(b"{}", input_stream=stream)
        self.assertGreaterEqual(response["status"], 400)
        self.assertFalse(controller.aborted)
        self.assertEqual(stream.reads, 1)


class FakeKernel:
    """仅在字典中模拟 sysctl：注入失败时不触碰 Windows 或 VPS 内核。"""
    def __init__(self, root):
        self.root = root
        self.state = {
            **baseline()["sysctl"], "net.ipv4.tcp_congestion_control": "cubic",
            "net.core.default_qdisc": "fq_codel", "net.ipv4.tcp_moderate_rcvbuf": "1",
            "net.ipv4.tcp_slow_start_after_idle": "1", "vm.swappiness": "60",
        }
        self.writes = []
        self.fail_value = None
        self.after_write = None

    def get_sysctl(self, key):
        return self.state[key]

    def call(self, args, **kwargs):
        if args[:2] == ["sysctl", "-w"]:
            key, value = args[2].split("=", 1)
            if self.fail_value == (key, value):
                raise OSError("injected kernel write failure")
            self.state[key] = value
            self.writes.append((key, value))
            if self.after_write:
                self.after_write(key, value)
        elif args[:2] == ["sysctl", "-n"]:
            return SimpleNamespace(stdout=self.state[args[2]], returncode=0)
        else:
            raise AssertionError("假后端不得执行未约定命令")
        return SimpleNamespace(stdout="", returncode=0)


class TransactionReview(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="network-tune-review-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.folder = self.root / "run/reality-site/network-tune-review"
        self.folder.mkdir(parents=True)
        self.backend = FakeKernel(self.root)
        self.original = copy.deepcopy(self.backend.state)
        self.state = {"sysctl": self.original, "memory": baseline()["memory"]}
        self.paths = SimpleNamespace(root=self.root, at=lambda path: self.root / path.lstrip("/"))

        # 原子 rename/fsync 的 Linux 系统调用由 Linux 集成测试验证。
        # 本组测试关注事务状态、恢复顺序和故障传播，以可移植的文件写入
        # 假对象隔离 POSIX-only 属性，不启动看门狗或执行真实内核命令。
        def write_json(path, value):
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(tune.canonical(value) + b"\n")

        def write_bytes(path, value, **metadata):
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(value)
            return True

        self.write_json, self.write_bytes = write_json, write_bytes
        for name, implementation in (("private_json", write_json), ("atomic_bytes", write_bytes)):
            patcher = mock.patch.object(tune, name, side_effect=implementation)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.guard = tune.RuntimeTransaction(self.backend, self.folder, self.state, start_watchdog=False)
        # unittest 清理按 LIFO 执行：先关闭事务与实例锁，再撤销文件假对象，
        # 最后删除临时目录。恢复失败的断言仍在测试主体中先行检查，不能
        # 用最终清理掩盖未决恢复；这里仅补齐 fixture 持有资源的生命周期。
        self.addCleanup(self.guard.close)

    def register_config(self):
        path = self.paths.at("/etc/sysctl.d/99-bbr-direct.conf")
        path.parent.mkdir(parents=True, exist_ok=True)
        before, after = b"# original\n", b"# candidate\n"
        path.write_bytes(after)
        self.guard.register_file(path, before, after, {"mode": 0o644, "uid": None, "gid": None})
        return path, before, after

    def test_partial_sysctl_apply_failure_restores_successful_earlier_write(self):
        candidate = {"net.core.rmem_max": "2097152", "net.core.wmem_max": "2097152"}
        self.backend.fail_value = ("net.core.wmem_max", "2097152")
        with self.assertRaises(OSError):
            self.guard.apply(candidate)
        self.assertEqual(self.backend.state, self.original)

    def test_preexisting_admin_change_is_not_overwritten(self):
        self.backend.state["net.core.rmem_max"] = "1048576"
        with self.assertRaises(tune.TuneError):
            self.guard.apply({"net.core.rmem_max": "2097152"})
        self.assertEqual(self.backend.state["net.core.rmem_max"], "1048576")
        self.assertEqual(self.backend.writes, [])

    def test_rollback_preserves_admin_change_after_trial(self):
        self.guard.apply({"net.core.rmem_max": "2097152", "net.core.wmem_max": "2097152"})
        self.backend.state["net.core.rmem_max"] = "1048576"
        self.guard.rollback()
        self.assertEqual(self.backend.state["net.core.rmem_max"], "1048576")
        self.assertEqual(self.backend.state["net.core.wmem_max"], self.original["net.core.wmem_max"])

    def test_rollback_restores_original_file_and_kernel(self):
        self.guard.apply({"net.core.rmem_max": "2097152"})
        path, before, _ = self.register_config()
        self.guard.rollback()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.backend.state, self.original)

    def test_failed_file_restore_does_not_skip_kernel_restore(self):
        self.guard.apply({"net.core.rmem_max": "2097152"})
        path, _, _ = self.register_config()

        def failing_atomic(target, body, **metadata):
            if Path(target) == path:
                raise OSError("injected persistent restore failure")
            return self.write_bytes(target, body, **metadata)

        with mock.patch.object(tune, "atomic_bytes", side_effect=failing_atomic):
            self.guard.rollback()
        self.assertEqual(self.backend.state, self.original)
        journal = json.loads(self.guard.journal.read_text("utf-8"))
        self.assertNotEqual(journal["status"], "closed")
        self.assertTrue(journal["files"])

    def test_unresolved_file_only_rollback_keeps_watchdog_responsibility(self):
        path, _, _ = self.register_config()
        self.guard._update(lambda data: data.update(status="trial"))

        def failing_atomic(target, body, **metadata):
            if Path(target) == path:
                raise OSError("injected persistent restore failure")
            return self.write_bytes(target, body, **metadata)

        with mock.patch.object(tune, "atomic_bytes", side_effect=failing_atomic):
            self.guard.close()
        journal = json.loads(self.guard.journal.read_text("utf-8"))
        self.assertNotEqual(journal["status"], "closed")
        self.assertTrue(journal["files"])

    def test_recovered_transaction_stops_additional_candidate_writes(self):
        # 假看门狗在第一次写入后完成恢复。主循环不得在 recovered 之后
        # 又写第二个参数，否则这些后来写入的值不在已完成的恢复结果中。
        def recovered_after_first_write(key, value):
            self.backend.after_write = None
            self.backend.state[key] = self.original[key]
            journal = json.loads(self.guard.journal.read_text("utf-8"))
            journal.update(status="recovered", recovery=[{"key": key, "restored": True}])
            self.write_json(self.guard.journal, journal)

        self.backend.after_write = recovered_after_first_write
        with self.assertRaises(tune.TuneError):
            self.guard.apply({"net.core.rmem_max": "2097152", "net.core.wmem_max": "2097152"})
        self.assertEqual(self.backend.state, self.original)
        self.assertNotIn(("net.core.wmem_max", "2097152"), self.backend.writes)

    def test_persistence_refuses_concurrent_file_change(self):
        deployment = SimpleNamespace(paths=self.paths)
        persistence = tune.SysctlPersistence(deployment)
        persistence.path.parent.mkdir(parents=True, exist_ok=True)
        persistence.path.write_text("# original\n", "utf-8")
        persistence.capture()
        persistence.path.write_text("# administrator update\n", "utf-8")
        with self.assertRaises(tune.TuneError):
            persistence.write({"net.core.rmem_max": "2097152"}, self.guard)
        self.assertEqual(persistence.path.read_text("utf-8"), "# administrator update\n")

    def test_later_sysctl_glob_without_star_is_detected_as_conflict(self):
        deployment = SimpleNamespace(paths=self.paths)
        persistence = tune.SysctlPersistence(deployment)
        persistence.path.parent.mkdir(parents=True, exist_ok=True)
        later = persistence.path.parent / "zz-later.conf"
        later.write_text("net.core.rmem_ma? = 1048576\n", "utf-8")
        persistence.capture()
        with self.assertRaises(tune.TuneError):
            persistence.conflicts({"net.core.rmem_max": "2097152"})

    def test_merge_keeps_unrelated_chinese_comments_and_original_layout(self):
        original = "# 原有中文说明\r\n  net.core.rmem_max = 212992 # 旧上限\r\nvm.dirty_ratio = 20\r\n"
        result = tune.merge_sysctl_content(original, {"net.core.rmem_max": "2097152"})
        self.assertIn("# 原有中文说明\r\n", result)
        self.assertIn("  net.core.rmem_max = 2097152 # 旧上限\r\n", result)
        self.assertIn("vm.dirty_ratio = 20\r\n", result)

    def watchdog_recover(self):
        # 只提取公开看门狗代码的 recover 函数；不执行其顶层循环，也不
        # 导入 Windows 不支持的 flock。命令和 kill 同样为假对象。
        tree = ast.parse(tune.WATCHDOG_SOURCE)
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "recover")
        module = ast.Module(body=[function], type_ignores=[])
        kill = mock.Mock()
        namespace = {
            "root": self.root, "journal": self.guard.journal, "allowed": set(tune.SYSCTL_KEYS),
            "pathlib": tune.Path.__module__ and __import__("pathlib"), "hashlib": tune.hashlib,
            "base64": tune.base64, "json": tune.json, "re": tune.re,
            "subprocess": tune.subprocess,
            "signal": tune.signal, "time": tune.time, "os": SimpleNamespace(kill=kill),
            "atomic": self.write_bytes, "command": self.backend.call,
            "start": lambda pid: "different-process-start",
        }
        exec(compile(ast.fix_missing_locations(module), "<watchdog-review>", "exec"), namespace)
        return namespace, kill

    def test_watchdog_file_restore_failure_does_not_skip_kernel_restore(self):
        self.guard.apply({"net.core.rmem_max": "2097152"})
        path, _, _ = self.register_config()
        namespace, _ = self.watchdog_recover()

        def failing_atomic(target, body, *args, **kwargs):
            if Path(target) == path:
                raise OSError("injected watchdog persistent restore failure")
            return self.write_bytes(target, body)

        namespace["atomic"] = failing_atomic
        data = json.loads(self.guard.journal.read_text("utf-8"))
        namespace["recover"](data)
        self.assertEqual(self.backend.state, self.original)

    def test_watchdog_does_not_kill_a_reused_pid(self):
        namespace, kill = self.watchdog_recover()
        data = copy.deepcopy(self.guard.data)
        data.update(children=[{"pid": 12345, "start": "original-process-start"}])
        namespace["recover"](data)
        kill.assert_not_called()


LINUX_PROCESS_TOOLS = sys.platform == "linux" and shutil.which("iperf3") and shutil.which("ss")


def start_loopback_session(folder):
    """Linux 回归专用：持久协调线程准备服务，短命 HTTP 调用线程取任务。"""
    def readonly_command(command, **kwargs):
        if not command or command[0] != "ss":
            raise AssertionError("进程回归仅允许只读 ss 命令")
        return subprocess.run(command, capture_output=True, text=True,
                              check=kwargs.get("check", True), timeout=kwargs.get("timeout", 5))

    deployment = SimpleNamespace(paths=SimpleNamespace(root=Path("/")), run=readonly_command)
    backend = tune.NativeBackend(deployment, folder)
    controller = tune.SessionController(backend, lifetime=120)
    controller.client = {"platform": "windows"}
    case = make_case()
    case.update(address="127.0.0.1", seconds=5, omit=0, algorithm="")
    errors = []

    def coordinate():
        try:
            # 正式协议禁止私网地址；这个测试只注入自身 loopback Fixture，
            # 不给正式客户端增加允许私网或绕过公网限制的开关。
            with mock.patch.object(tune, "validate_case", side_effect=copy.deepcopy):
                controller.run_phase([case], timeout=30)
        except tune.TuneError as error:
            errors.append(error)

    worker = threading.Thread(target=coordinate, name="review-persistent-coordinator", daemon=True)
    worker.start()
    deadline = time.monotonic() + 8
    try:
        while time.monotonic() < deadline:
            reply = []
            request_thread = threading.Thread(target=lambda: reply.append(controller.next()),
                                              name="review-short-http-handler")
            request_thread.start()
            request_thread.join(timeout=2)
            if request_thread.is_alive():
                raise RuntimeError("短命 next 调用没有按期返回")
            if reply and reply[0]["state"] == "case":
                # 必须在请求线程退出后再检查，不以 prepare 时曾监听为证明。
                time.sleep(0.25)
                if not worker.is_alive() or not backend.process or backend.process.poll() is not None:
                    raise RuntimeError("请求线程退出错误触发了临时服务的 PDEATHSIG")
                return controller, backend, worker, reply[0]["case"]
            if errors:
                raise RuntimeError("持久协调线程未能建立临时 loopback 服务")
            time.sleep(0.05)
        raise RuntimeError("临时 loopback 服务未按期就绪")
    except BaseException:
        controller.abort()
        worker.join(timeout=3)
        backend.close()
        raise


def process_is_running(pid, birth):
    """已退出的 zombie 不算运行；身份变化时不得对复用 PID 做清理。"""
    if tune.process_start(pid) != birth:
        return False
    try:
        content = Path("/proc") / str(pid) / "stat"
        body = content.read_text("ascii")
        state = body[body.rfind(")") + 2:].split()[0]
        return state != "Z"
    except (OSError, IndexError):
        return False


@unittest.skipUnless(LINUX_PROCESS_TOOLS, "仅在已有 iperf3 和 ss 的 Linux 沙箱中做 loopback 进程回归")
class LinuxProcessReview(unittest.TestCase):
    def test_short_http_thread_exit_keeps_listener_alive(self):
        with tempfile.TemporaryDirectory(prefix="network-tune-loopback-review-") as folder:
            controller, backend, worker, plan = start_loopback_session(folder)
            try:
                self.assertTrue(worker.is_alive())
                self.assertIsNone(backend.process.poll())
                result = backend.call(["ss", "-H", "-lntp", "-4"], check=False)
                self.assertTrue(any(f"pid={backend.process.pid}," in line and
                                    f":{plan['port']} " in line for line in result.stdout.splitlines()))
            finally:
                controller.abort()
                worker.join(timeout=3)
                backend.close()

    def test_coordinator_process_death_terminates_owned_child(self):
        # 协调器放进独立 Python 进程。该进程被杀后，PDEATHSIG 必须让
        # 其 iperf 子进程退出；测试自身和已有业务进程绝不接受 kill 信号。
        driver_source = """
import json,sys,threading
sys.path.insert(0,sys.argv[1])
from test_network_tune_review import start_loopback_session
controller,backend,worker,plan=start_loopback_session(sys.argv[2])
print(json.dumps({'pid':backend.process.pid,'port':plan['port']}),flush=True)
threading.Event().wait(30)
controller.abort();worker.join(timeout=3);backend.close()
"""
        with tempfile.TemporaryDirectory(prefix="network-tune-parent-death-review-") as folder:
            process = subprocess.Popen([sys.executable, "-B", "-c", driver_source,
                                        str(SOURCE.parent), folder], stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            child_pid, birth = None, None
            try:
                ready, _, _ = select.select([process.stdout], [], [], 10)
                self.assertTrue(ready, "协调进程没有按期提供临时子进程身份")
                line = process.stdout.readline()
                self.assertTrue(line.strip(), "协调进程在建立临时服务前退出")
                identity = json.loads(line)
                child_pid = identity["pid"]
                birth = tune.process_start(child_pid)
                self.assertTrue(birth)
                self.assertTrue(process_is_running(child_pid, birth))
                process.kill()
                process.wait(timeout=3)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and process_is_running(child_pid, birth):
                    time.sleep(0.05)
                self.assertFalse(process_is_running(child_pid, birth), "协调进程死亡后临时 iperf 仍运行")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=3)
                if child_pid and birth and process_is_running(child_pid, birth):
                    os.kill(child_pid, tune.signal.SIGKILL)
                process.stdout.close()
                process.stderr.close()


class WorkflowCleanupReview(unittest.TestCase):
    def exercise_cleanup_failure(self, failed_resource):
        """在加入等待前失败；所有命令、监听和事务均为 fake 对象。"""
        with tempfile.TemporaryDirectory(prefix="network-tune-cleanup-review-") as folder:
            root = Path(folder)
            paths = SimpleNamespace(root=root, at=lambda path: root / path.lstrip("/"))
            deployment = SimpleNamespace(paths=paths)
            observed = {"guard_close": 0, "backend_close": 0, "server_close": 0}

            class Backend:
                def __init__(self, deployment, temporary_folder):
                    self.root, self.folder = deployment.paths.root, Path(temporary_folder)

                def call(self, command, **kwargs):
                    if command != ["sysctl", "-n", "net.ipv4.tcp_available_congestion_control"]:
                        raise AssertionError("工作流假后端不得执行其他命令")
                    return SimpleNamespace(stdout="cubic bbr", returncode=0)

                def baseline(self):
                    return {"sysctl": FakeKernel(root).state, "memory": baseline()["memory"],
                            "available_algorithms": ["cubic", "bbr"]}

                def addresses(self):
                    return ["213.179.69.49"]

                def close(self):
                    observed["backend_close"] += 1
                    if failed_resource == "backend":
                        raise RuntimeError("injected backend cleanup failure")

            class Guard:
                def __init__(self, *args):
                    self.watcher = None

                def ensure_active(self):
                    pass

                def rollback(self):
                    return []

                def close(self):
                    observed["guard_close"] += 1

            class Server:
                def __init__(self, *args):
                    self.server_address = ("127.0.0.1", 30444)

                def serve_forever(self, **kwargs):
                    pass

                def shutdown(self):
                    if failed_resource == "server":
                        raise RuntimeError("injected server shutdown failure")

                def server_close(self):
                    observed["server_close"] += 1

            host = SimpleNamespace(say=lambda message: None)
            tuner = tune.NetworkTuner(deployment, host, backend_factory=Backend, transaction_factory=Guard)
            tuner.require_native = lambda: None
            tuner.dependencies = lambda skip_compare: None

            def inputs(args, addresses):
                tuner.address_map = {4: addresses[0]}
                tuner.capacities = {"vps_mbps": 1000, "down_mbps": 1000, "up_mbps": 200}
                # 测试专用立即超时，避免真实等待/加入/测速。
                return tuner.capacities, 10, 0

            tuner.inputs = inputs
            # finally会更新已返回的报告路径；夹具必须指向自己的临时根，
            # 不能把报告正文落到维护工作目录的相对 "fake-report"。
            tuner.report = lambda report: str(root / "fake-report.json")
            with mock.patch.object(tune, "ControlServer", Server), mock.patch.object(tune.time, "sleep", return_value=None):
                with self.assertRaises((tune.TuneError, RuntimeError)):
                    tuner.setup({}, SimpleNamespace(tune_skip_compare=True))
            self.assertEqual(observed["guard_close"], 1, "前面资源清理失败仍须关闭心跳/保留恢复责任")
            self.assertEqual(observed["backend_close"], 1)
            self.assertEqual(observed["server_close"], 1)

    def test_backend_cleanup_failure_does_not_skip_guard_close(self):
        self.exercise_cleanup_failure("backend")

    def test_server_shutdown_failure_does_not_skip_other_cleanup(self):
        self.exercise_cleanup_failure("server")


class HistoryHost:
    """真实 BackupStore、明确假 host 边界；不用 manager 或任何系统命令。

    before 使用有限测试状态，网络 restore 自身的 schema 在独立测试验证。
    本组只验证临时试验不落永久历史、持久写前备份与新材料认领/轮换时序。
    """

    def __init__(self, deployment, initial, backup, *, store=None):
        self.deployment, self.initial, self.backup = deployment, initial, backup
        self.events, self.prepared = [], None
        self.scope = self.scope_context = None
        uid = os.getuid() if hasattr(os, "getuid") else 0
        self.store = store or backup.BackupStore(deployment.paths.at("/var/lib/reality-site/backup-history"),
            native_root=deployment.paths.at("/var/lib/reality-site/backups"), expected_uid=uid)

    def say(self, message):
        pass

    def ask(self, *args):
        raise AssertionError("历史测试使用明确参数，不能等待用户输入")

    def prepare_network_operation(self, deployment):
        self.events.append("prepare")
        # prepare 本身只缓存；store 构造和列表读取不会创建目录。
        fstab = deployment.paths.at("/etc/fstab").read_text("utf-8")
        self.prepared = {"kind": "network-history-test-before", "sysctl": copy.deepcopy(self.initial), "fstab": fstab}

    def begin_host_operation(self, paths):
        self.events.append("begin")
        if self.scope is None:
            if self.prepared is None:
                raise AssertionError("临时试验前应先捕获有限 before")
            record = self.store.create("network-tune", self.prepared, summary="网络修改前状态")
            self.scope_context = self.store.native_operation(record)
            self.scope = self.scope_context.__enter__()
        return self.scope.record

    def backup_module(self):
        def claim(folder):
            self.events.append("claim")
            if list(Path(folder).iterdir()):
                raise AssertionError("材料必须在新空目录时认领，不能先写备份后补标记")
            return self.backup.claim_current_artifact(folder)
        return SimpleNamespace(claim_current_artifact=claim)

    def finish(self, status="complete"):
        if self.scope is None:
            return None
        try:
            result = self.store.finish(self.scope.record, status=status, result={"verified": status == "complete"})
            if result["rotation_error"]:
                raise AssertionError(result["rotation_error"])
            return result["record"]
        finally:
            self.scope_context.__exit__(None, None, None)
            self.scope = self.scope_context = None


class HistoryReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 复用已存在的纯假双栈协议夹具；不修改原测试文件或其控制逻辑。
        import test_network_tune as fixtures
        cls.fixtures = fixtures
        spec = importlib.util.spec_from_file_location("network_history_review_backup", Path(__file__).with_name("backup-restore.py"))
        cls.backup = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.backup
        spec.loader.exec_module(cls.backup)

    def setup_workflow(self, root, *, factor=1.3, dry_run=False, ipv6=True):
        fixtures = self.fixtures
        deployment, _, _ = fixtures.fixture(root)
        host = HistoryHost(deployment, fixtures.state()["sysctl"], self.backup)
        # 不预先挂载，让 NetworkTuner 自己为完整 host 建立桥接。
        factory = lambda backend, folder, baseline: tune.RuntimeTransaction(backend, folder, baseline, start_watchdog=False)
        tuner = tune.NetworkTuner(deployment, host, backend_factory=fixtures.Backend, transaction_factory=factory)
        tuner.require_native = lambda: None
        tuner.dependencies = lambda skip: None
        args = SimpleNamespace(tune_vps_mbps=1000, tune_down_mbps=1000, tune_up_mbps=200,
            tune_devices=10, tune_seconds=5, tune_join_timeout=30, tune_no_swap=True,
            tune_skip_compare=False, tune_dry_run=dry_run, tune_no_fallback=False,
            tune_address4=None, tune_address6=None)
        try:
            with mock.patch.object(tune, "SessionController", fixtures.Controller), \
                    mock.patch.object(tune, "ControlServer", fixtures.Server), \
                    mock.patch.object(fixtures.Controller, "factor", factor), \
                    mock.patch.object(fixtures.Controller, "ipv6", ipv6), \
                    mock.patch.object(tune.time, "sleep", return_value=None):
                result = tuner.setup(SimpleNamespace(), args)
        except BaseException:
            host.finish("recovery_pending")
            self.assertEqual(host.store.list("network-tune"), [])
            raise
        host.finish()
        return tuner, result, host

    def persistence_fixture(self, root, *, store=None):
        deployment, folder, backend = self.fixtures.fixture(root)
        host = HistoryHost(deployment, backend.values, self.backup, store=store)
        deployment.history_host = host
        host.prepare_network_operation(deployment)
        persistence = tune.SysctlPersistence(deployment).capture()
        guard = tune.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
        return deployment, backend, host, persistence, guard

    def test_prepare_and_cancel_do_not_create_history_or_materials(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, _, host, _, guard = self.persistence_fixture(root)
            try:
                self.assertEqual(host.events, ["prepare"])
                self.assertEqual(host.store.list("network-tune"), [])
                self.assertFalse(deployment.paths.at("/var/lib/reality-site/backup-history").exists())
                self.assertFalse(deployment.paths.at("/var/lib/reality-site/backups").exists())
            finally:
                guard.close()

    def test_staged_candidate_and_failed_trial_never_make_permanent_backup(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, backend, host, _, guard = self.persistence_fixture(root)
            try:
                guard.apply({"vm.swappiness": "30"})
                self.assertEqual(backend.values["vm.swappiness"], "30")
                self.assertEqual(host.events, ["prepare"])
                self.assertFalse(deployment.paths.at("/var/lib/reality-site/backups").exists())
                guard.rollback()
                self.assertEqual(host.store.list("network-tune"), [])
            finally:
                guard.close()

    def test_persistence_noop_does_not_begin_or_claim(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, _, host, _, guard = self.persistence_fixture(root)
            path = deployment.paths.at("/etc/sysctl.d/99-bbr-direct.conf")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(tune.MARKER + "\nvm.swappiness = 60\n", "utf-8")
            persistence = tune.SysctlPersistence(deployment).capture()
            try:
                self.assertIsNone(persistence.write({"vm.swappiness": "60"}, guard))
                self.assertEqual(host.events, ["prepare"])
                self.assertEqual(host.store.list("network-tune"), [])
            finally:
                guard.close()

    def test_accepted_persistence_backs_up_original_before_and_claims_before_material_write(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, backend, host, persistence, guard = self.persistence_fixture(root)
            original = copy.deepcopy(backend.values)
            try:
                guard.apply({"vm.swappiness": "30"})
                folder = Path(persistence.write({"vm.swappiness": "30"}, guard))
                self.assertEqual(host.events, ["prepare", "begin", "claim"])
                self.assertEqual(host.scope.record.payload["sysctl"], original)
                self.assertTrue((folder / self.backup.NATIVE_MARKER).is_file())
                self.assertTrue((folder / "manifest.json").is_file())
                guard.commit()
            finally:
                guard.close()
            record = host.finish()
            self.assertEqual(record.manifest["status"], "complete")
            self.assertEqual(record.manifest["native_artifacts"][0]["state"], "sealed")
            self.assertEqual(deployment.paths.at("/etc/sysctl.d/99-bbr-direct.conf").read_text("utf-8").count("vm.swappiness = 30"), 1)

    def test_full_success_attaches_host_and_uses_one_backup_after_dual_stack_retest(self):
        with tempfile.TemporaryDirectory() as root:
            tuner, report, host = self.setup_workflow(root)
            self.assertTrue(report["applied"])
            self.assertIs(tuner.deployment.history_host, host)
            self.assertEqual(host.events, ["prepare", "begin", "claim"])
            self.assertEqual(len(host.store.list("network-tune")), 1)
            record = host.store.read(host.store.list("network-tune")[0].ref)
            self.assertEqual(record.payload["sysctl"]["net.ipv4.tcp_congestion_control"], "cubic")
            self.assertEqual(len(record.manifest["native_artifacts"]), 1)
            self.assertFalse(tuner.paths.at("/etc/modules-load.d/bbr-direct.conf").exists())

    def test_dry_run_and_rejected_candidate_keep_only_memory_preparation(self):
        for arguments in ({"dry_run": True}, {"factor": 1.01}):
            with self.subTest(arguments=arguments), tempfile.TemporaryDirectory() as root:
                _, report, host = self.setup_workflow(root, **arguments)
                self.assertFalse(report["applied"])
                self.assertEqual(host.events, ["prepare"])
                self.assertFalse(host.store.root.exists())

    def test_incomplete_client_has_no_permanent_operation_history(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(tune.TuneError):
                self.setup_workflow(root, ipv6=False)

    def test_six_real_persistence_operations_rotate_to_five_and_remove_owned_materials(self):
        with tempfile.TemporaryDirectory() as root:
            store = None
            artifacts = []
            deployment, folder, backend = self.fixtures.fixture(root)
            for number in range(6):
                host = HistoryHost(deployment, backend.values, self.backup, store=store)
                deployment.history_host = host
                host.prepare_network_operation(deployment)
                persistence = tune.SysctlPersistence(deployment).capture()
                guard = tune.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
                store = host.store
                target = "30" if number % 2 == 0 else "40"
                try:
                    guard.apply({"vm.swappiness": target})
                    artifacts.append(Path(persistence.write({"vm.swappiness": target}, guard)))
                    guard.commit()
                finally:
                    guard.close()
                host.finish()
            self.assertEqual(len(store.list("network-tune")), 5)
            self.assertFalse(artifacts[0].exists())
            self.assertTrue(all(folder.exists() for folder in artifacts[1:]))

    def test_missing_formal_history_interface_stops_before_persistent_mutation(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, _, _, persistence, guard = self.persistence_fixture(root)
            deployment.history_host = SimpleNamespace(begin_host_operation=lambda paths: None)
            try:
                with self.assertRaisesRegex(tune.TuneError, "历史接口不完整"):
                    persistence.write({"vm.swappiness": "30"}, guard)
                self.assertFalse(deployment.paths.at("/etc/sysctl.d/99-bbr-direct.conf").exists())
                self.assertFalse(deployment.paths.at("/var/lib/reality-site/backups").exists())
            finally:
                guard.close()

    def test_existing_empty_native_directory_is_not_claimed_as_new(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, _, host, _, guard = self.persistence_fixture(root)
            folder = deployment.paths.at("/var/lib/reality-site/backups/existing-empty")
            folder.mkdir(parents=True)
            try:
                with self.assertRaises(FileExistsError):
                    tune.new_native_backup(deployment, folder)
                self.assertEqual(host.events, ["prepare"])
                self.assertEqual(list(folder.iterdir()), [])
            finally:
                guard.close()

    def test_swap_noop_never_begins_history(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, _, host, _, guard = self.persistence_fixture(root)
            try:
                allocator = tune.SwapAllocator(deployment, activator=lambda path: None)
                self.assertEqual(allocator.apply({"add_bytes": 0, "reason": "无需新增"}, "a" * 32)["added_bytes"], 0)
                self.assertEqual(host.events, ["prepare"])
                self.assertFalse(deployment.paths.at("/var/lib/reality-site/swap").exists())
            finally:
                guard.close()

    def test_swap_backs_up_before_exclusive_creation_and_groups_sysctl_materials_in_one_record(self):
        with tempfile.TemporaryDirectory() as root:
            # 已有 Swap 夹具只在临时文件 fd 上模拟 fallocate/mkswap/swapon，
            # 它也明确模拟磁盘容量；这里不放宽任何产品预检或真实调用限制。
            allocator, plan, session, swap_file, _ = self.fixtures.SwapTests().fake_allocator(root)
            deployment = allocator.deployment
            host = HistoryHost(deployment, self.fixtures.state()["sysctl"], self.backup)
            deployment.history_host = host
            host.prepare_network_operation(deployment)
            fstab_before = deployment.paths.at("/etc/fstab").read_bytes()
            native_open, observed = os.open, []
            def checked_open(path, flags, *args, **kwargs):
                if str(path).endswith(".swap") and flags & os.O_EXCL:
                    self.assertIsNotNone(host.scope)
                    self.assertEqual(host.scope.record.manifest["status"], "pending")
                    observed.append("exclusive-swap-create-after-backup")
                return native_open(path, flags, *args, **kwargs)
            with mock.patch.object(os, "open", side_effect=checked_open):
                result = allocator.apply(plan, session)
            self.assertEqual(result["added_bytes"], tune.MiB)
            self.assertEqual(observed, ["exclusive-swap-create-after-backup"])
            self.assertTrue(swap_file.exists())
            swap_backup = Path(result["backup"])
            self.assertEqual((swap_backup / "fstab.backup").read_bytes(), fstab_before)
            self.assertTrue((swap_backup / self.backup.NATIVE_MARKER).is_file())
            # 第二个持久子修改复用同一 scope，不再创建独立历史额度。
            folder = deployment.paths.at("/run/reality-site/network-tune-history-guard")
            folder.mkdir(parents=True)
            backend = FakeKernel(deployment.paths.root)
            guard = tune.RuntimeTransaction(backend, folder, {"sysctl": copy.deepcopy(backend.state)}, start_watchdog=False)
            persistence = tune.SysctlPersistence(deployment).capture()
            try:
                guard.apply({"vm.swappiness": "30"})
                persistence.write({"vm.swappiness": "30"}, guard)
                guard.commit()
            finally:
                guard.close()
            record = host.finish()
            self.assertEqual(len(host.store.list("network-tune")), 1)
            self.assertEqual(len(record.manifest["native_artifacts"]), 2)
            self.assertEqual(host.events, ["prepare", "begin", "claim", "begin", "claim"])


if __name__ == "__main__":
    unittest.main()
