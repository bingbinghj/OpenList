#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自动调优的故障注入与 Linux 隔离验收。

绝不写真实 /proc/sys、/etc/sysctl.d 或 /etc/fstab。通用测试使用明确假后端；
Linux 测试把 sysctl 命令映射到临时目录中的 JSON 数据库，独立看门狗也继承
这一测试 shim。/proc 仅只读 PID 身份。回环监听与本测试创建的进程在 finally
中清理，不安装依赖，不清理系统日志。
"""

from __future__ import annotations

import base64
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

SOURCE = Path(__file__).with_name("network-tune.py")
SPEC = importlib.util.spec_from_file_location("network_tune_unit_target", SOURCE)
t = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = t
SPEC.loader.exec_module(t)


def state(memory=t.GiB):
    values = {
        "net.ipv4.tcp_congestion_control": "cubic", "net.core.default_qdisc": "fq_codel",
        "net.ipv4.tcp_rmem": "4096 131072 6291456", "net.ipv4.tcp_wmem": "4096 16384 4194304",
        "net.core.rmem_max": "212992", "net.core.wmem_max": "212992",
        "net.ipv4.tcp_moderate_rcvbuf": "1", "net.ipv4.tcp_slow_start_after_idle": "1",
        "vm.swappiness": "60",
    }
    memory_info = {"mem_total": memory, "effective_total": memory, "mem_available": int(memory * .7),
                   "swap_total": 0, "swap_free": 0, "psi_some_avg10": 0, "psi_full_avg10": 0}
    return {"kernel": "6.12-test", "available_algorithms": ["reno", "cubic", "bbr"],
            "sysctl": values, "memory": memory_info, "actual_qdisc": [{"kind": "fq_codel"}]}


class Paths:
    def __init__(self, root):
        self.root = Path(root)

    def at(self, absolute):
        return self.root / absolute.lstrip("/")


class Backend:
    def __init__(self, deployment, folder):
        self.root = deployment.paths.root
        self.deployment, self.folder = deployment, Path(folder)
        self.info = state()
        self.values = copy.deepcopy(self.info["sysctl"])
        self.calls, self.samples = [], []
        self.sample_failures = 0
        self.expected_algorithm, self.shim, self.guard = "cubic", None, None
        self.fail_key = None
        self.on_write = None
        self.closed = False

    def call(self, command, **kwargs):
        self.calls.append(list(command))
        output = ""
        if command[0] == "sysctl" and command[1] == "-n":
            output = "reno cubic bbr" if command[2].endswith("available_congestion_control") else self.values[command[2]]
        elif command[0] == "sysctl" and command[1] == "-w":
            key, value = command[2].split("=", 1)
            if key == self.fail_key:
                self.fail_key = None
                raise RuntimeError("injected command error")
            self.values[key] = value
            if self.on_write:
                self.on_write(key)
        else:
            raise AssertionError("未模拟的命令，绝不回退执行：" + repr(command))
        return subprocess.CompletedProcess(command, 0, output, "")

    def get_sysctl(self, key):
        return self.call(["sysctl", "-n", key]).stdout

    def baseline(self):
        result = copy.deepcopy(self.info)
        result["sysctl"] = copy.deepcopy(self.values)
        return result

    def addresses(self):
        return ["213.179.69.49", "2602:f988:84:40b::2f7"]

    def compile_shim(self, available):
        self.shim = self.folder / "mock-shim"
        return True

    def begin_sampling(self):
        pass

    def close(self):
        self.closed = True


def fixture(root):
    paths = Paths(root)
    paths.at("/etc").mkdir(parents=True)
    paths.at("/etc/fstab").write_text("# 原有根文件系统，不能删除\n", "utf-8")
    paths.at("/proc").mkdir()
    paths.at("/proc/swaps").write_text("Filename Type Size Used Priority\n", "utf-8")
    deployment = SimpleNamespace(paths=paths, run=lambda *args, **kwargs:
                                  (_ for _ in ()).throw(AssertionError("不允许原生执行")))
    folder = paths.at("/run/reality-site/network-tune-tests")
    t.safe_directory(folder)
    backend = Backend(deployment, folder)
    return deployment, folder, backend


class TransactionTests(unittest.TestCase):
    def test_close_cleans_registered_child_even_when_rollback_raises(self):
        with tempfile.TemporaryDirectory() as root:
            _, folder, backend = fixture(root)
            guard = t.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
            identities = {1234567: "original", 1234568: "new-owner"}
            killed = []

            def stop_owned(pid, signum):
                killed.append((pid, signum))
                identities.pop(pid, None)

            with patch.object(t, "process_start", side_effect=lambda pid, root=None: identities.get(pid)), \
                    patch.object(t.os, "kill", side_effect=stop_owned), \
                    patch.object(t.os, "waitpid", return_value=(0, 0), create=True):
                guard.track_child(1234567)
                guard._update(lambda data: data["children"].append({"pid": 1234568, "start": "old-owner"}))
                with patch.object(guard, "rollback", side_effect=OSError("injected recovery read failure")):
                    with self.assertRaises(OSError):
                        guard.close()
            self.assertEqual(killed, [(1234567, signal.SIGTERM)])
            self.assertEqual(identities, {1234568: "new-owner"})
            self.assertTrue(guard.closed)
            self.assertTrue(guard.lease.closed)
            self.assertEqual(json.loads(guard.journal.read_text("utf-8"))["children"], [])

    def test_child_cleanup_failure_preserves_committed_network_and_ledger(self):
        with tempfile.TemporaryDirectory() as root:
            _, folder, backend = fixture(root)
            guard = t.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
            guard.apply({"net.core.rmem_max": str(8 * t.MiB)})
            guard.commit()
            with patch.object(t, "process_start", return_value="owned-child-start"), \
                    patch.object(t.os, "kill", side_effect=PermissionError("injected child cleanup failure")):
                guard.track_child(1234567)
                with self.assertRaises(t.TuneError):
                    guard.close()
            data = json.loads(guard.journal.read_text("utf-8"))
            self.assertEqual(data["status"], "recovery_pending")
            self.assertTrue(data["network_committed"])
            self.assertEqual(data["children"], [{"pid": 1234567, "start": "owned-child-start"}])
            self.assertEqual(backend.values["net.core.rmem_max"], str(8 * t.MiB))
            guard.rollback()
            self.assertEqual(backend.values["net.core.rmem_max"], str(8 * t.MiB))

    def test_failure_after_first_write_restores_every_owned_value(self):
        with tempfile.TemporaryDirectory() as root:
            _, folder, backend = fixture(root)
            original = copy.deepcopy(backend.values)
            guard = t.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
            backend.fail_key = "net.core.wmem_max"
            try:
                with self.assertRaises(RuntimeError):
                    guard.apply({"net.core.rmem_max": str(8 * t.MiB), "net.core.wmem_max": str(8 * t.MiB)})
                self.assertEqual(backend.values, original)
            finally:
                guard.close()

    def test_admin_change_before_trial_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as root:
            _, folder, backend = fixture(root)
            guard = t.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
            backend.values["net.core.rmem_max"] = str(9 * t.MiB)
            try:
                with self.assertRaises(t.TuneError):
                    guard.apply({"net.core.rmem_max": str(8 * t.MiB)})
                self.assertEqual(backend.values["net.core.rmem_max"], str(9 * t.MiB))
            finally:
                guard.close()

    def test_admin_change_during_trial_survives_rollback(self):
        with tempfile.TemporaryDirectory() as root:
            _, folder, backend = fixture(root)
            guard = t.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
            try:
                guard.apply({"net.core.rmem_max": str(8 * t.MiB)})
                backend.values["net.core.rmem_max"] = str(9 * t.MiB)
                outcomes = guard.rollback()
                self.assertEqual(backend.values["net.core.rmem_max"], str(9 * t.MiB))
                self.assertTrue(outcomes[0]["external_change"])
            finally:
                guard.close()

    def test_unchanged_candidate_key_is_still_verified_before_commit(self):
        with tempfile.TemporaryDirectory() as root:
            _, folder, backend = fixture(root)
            guard = t.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
            try:
                guard.apply({"net.core.rmem_max": str(8 * t.MiB),
                             "net.ipv4.tcp_congestion_control": "cubic"})
                backend.values["net.ipv4.tcp_congestion_control"] = "reno"
                with self.assertRaises(t.TuneError):
                    guard.commit()
                guard.rollback()
                self.assertEqual(backend.values["net.ipv4.tcp_congestion_control"], "reno")
            finally:
                guard.close()

    def test_commit_retains_only_verified_trial(self):
        with tempfile.TemporaryDirectory() as root:
            _, folder, backend = fixture(root)
            guard = t.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
            guard.apply({"net.core.rmem_max": str(8 * t.MiB)})
            guard.commit()
            guard.close()
            self.assertEqual(backend.values["net.core.rmem_max"], str(8 * t.MiB))

    def test_file_restore_error_does_not_skip_kernel_restore(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, folder, backend = fixture(root)
            path = deployment.paths.at("/etc/sysctl.d/99-bbr-direct.conf")
            path.parent.mkdir()
            path.write_bytes(b"candidate\n")
            guard = t.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
            try:
                guard.apply({"net.core.rmem_max": str(8 * t.MiB)})
                guard.register_file(path, b"original\n", b"candidate\n",
                                    {"mode": 0o644, "uid": None, "gid": None})
                with patch.object(t, "atomic_bytes", side_effect=OSError("injected disk error")):
                    outcomes = guard.rollback()
                self.assertEqual(backend.values["net.core.rmem_max"], state()["sysctl"]["net.core.rmem_max"])
                self.assertTrue(any(row.get("file") and not row.get("restored") for row in outcomes))
                guard.rollback()
            finally:
                guard.close()


class PersistenceTests(unittest.TestCase):
    def test_merge_preserves_comments_unrelated_values_spacing_and_crlf(self):
        before = ("# 原管理员的中文说明\r\nnet.ipv4.ip_forward = 1\r\n"
                  "  net.core.rmem_max  = 212992  # 接收缓冲说明\r\n")
        result = t.merge_sysctl_content(before, {"net.core.rmem_max": str(8 * t.MiB)})
        self.assertIn("# 原管理员的中文说明\r\nnet.ipv4.ip_forward = 1\r\n", result)
        self.assertIn("  net.core.rmem_max  = 8388608  # 接收缓冲说明\r\n", result)

    def test_duplicate_and_all_native_glob_spellings_are_rejected(self):
        examples = ("net.core.rmem_max=1\nnet.core.rmem_max=2\n",
                    "net.core.*=1\n", "net.core.rmem_ma?=1\n", "net.core.rmem_ma[x]=1\n",
                    "-net.core.rmem_max\n")
        for before in examples:
            with self.subTest(before=before), self.assertRaises(t.TuneError):
                t.merge_sysctl_content(before, {"net.core.rmem_max": str(8 * t.MiB)})

    def test_later_conflict_is_detected_while_earlier_default_is_preserved(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, _, _ = fixture(root)
            path = deployment.paths.at("/etc/sysctl.d/50-default.conf")
            path.parent.mkdir()
            path.write_text("net.core.rmem_max = 212992\n", "utf-8")
            persistence = t.SysctlPersistence(deployment).capture()
            values = {"net.core.rmem_max": str(8 * t.MiB)}
            persistence.conflicts(values)
            later = path.with_name("zz-admin.conf")
            later.write_text("net.core.rmem_max = 212992\n", "utf-8")
            with self.assertRaises(t.TuneError):
                persistence.conflicts(values)
            self.assertEqual(path.read_text("utf-8"), "net.core.rmem_max = 212992\n")
            self.assertEqual(later.read_text("utf-8"), "net.core.rmem_max = 212992\n")

    def test_external_config_edit_blocks_atomic_save(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, folder, backend = fixture(root)
            path = deployment.paths.at("/etc/sysctl.d/99-bbr-direct.conf")
            path.parent.mkdir()
            path.write_text("# 旧设置\nnet.core.rmem_max = 212992\n", "utf-8")
            persistence = t.SysctlPersistence(deployment).capture()
            path.write_text("# 管理员刚刚修改\nnet.core.rmem_max = 1048576\n", "utf-8")
            guard = t.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
            try:
                guard.apply({"net.core.rmem_max": str(8 * t.MiB)})
                with self.assertRaises(t.TuneError):
                    persistence.write({"net.core.rmem_max": str(8 * t.MiB)}, guard)
                self.assertIn("# 管理员刚刚修改", path.read_text("utf-8"))
            finally:
                guard.close()

    def test_runtime_and_persisted_file_are_both_restored_on_precommit_abort(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, folder, backend = fixture(root)
            path = deployment.paths.at("/etc/sysctl.d/99-bbr-direct.conf")
            path.parent.mkdir()
            original = b"# original\nnet.core.rmem_max = 212992\n"
            path.write_bytes(original)
            guard = t.RuntimeTransaction(backend, folder, backend.baseline(), start_watchdog=False)
            try:
                persistence = t.SysctlPersistence(deployment).capture()
                guard.apply({"net.core.rmem_max": str(8 * t.MiB)})
                persistence.write({"net.core.rmem_max": str(8 * t.MiB)}, guard)
                self.assertNotEqual(path.read_bytes(), original)
                guard.rollback()
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(backend.values["net.core.rmem_max"], "212992")
            finally:
                guard.close()


class BudgetTests(unittest.TestCase):
    def check_no_maxima_growth(self, baseline, candidate):
        for key in ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem", "net.core.rmem_max", "net.core.wmem_max"):
            self.assertEqual(candidate[key], baseline["sysctl"][key], key)

    def test_zero_socket_pool_preserves_all_four_buffer_maxima_in_both_candidates(self):
        baseline = state(memory=64 * t.MiB)
        baseline["memory"]["mem_available"] = 32 * t.MiB
        plan = t.buffer_plan(baseline, self.measurements(),
                             {"vps_mbps": 1000, "down_mbps": 1000, "up_mbps": 200}, 10)
        self.assertEqual(plan["socket_pool_budget_bytes"], 0)
        self.assertEqual(plan["memory_cap_bytes"], 0)
        self.check_no_maxima_growth(baseline, plan["candidate"])
        self.check_no_maxima_growth(baseline, t.NetworkTuner.fallback_candidate(baseline, plan, "bbr"))

    def test_one_old_tcp_limit_above_budget_does_not_expand_any_maximum(self):
        baseline = state()
        baseline["sysctl"]["net.ipv4.tcp_rmem"] = "4096 131072 67108864"
        baseline["sysctl"]["net.core.rmem_max"] = str(8 * t.MiB)
        baseline["sysctl"]["net.core.wmem_max"] = str(8 * t.MiB)
        plan = t.buffer_plan(baseline, self.measurements(),
                             {"vps_mbps": 1000, "down_mbps": 1000, "up_mbps": 200}, 10)
        self.assertLess(plan["memory_cap_bytes"], 64 * t.MiB)
        self.check_no_maxima_growth(baseline, plan["candidate"])
        self.check_no_maxima_growth(baseline, t.NetworkTuner.fallback_candidate(baseline, plan, "bbr"))

    def test_core_limit_growth_uses_new_target_instead_of_preserved_old_tcp_limit(self):
        baseline = state(memory=2 * t.GiB)
        baseline["sysctl"]["net.ipv4.tcp_rmem"] = "4096 131072 33554432"
        baseline["sysctl"]["net.ipv4.tcp_wmem"] = "4096 16384 33554432"
        rows = [{"kind": "ping", "family": 4, "success": True,
                 "ping": {"samples_ms": [10] * 4}}]
        plan = t.buffer_plan(baseline, rows,
                             {"vps_mbps": 1000, "down_mbps": 1000, "up_mbps": 200}, 10)
        self.assertEqual(plan["memory_cap_bytes"], 32 * t.MiB)
        self.assertEqual(plan["buffer_bytes"], 2 * t.MiB)
        self.assertEqual(plan["candidate"]["net.core.rmem_max"], str(2 * t.MiB))
        self.assertEqual(plan["candidate"]["net.core.wmem_max"], str(2 * t.MiB))
        self.assertEqual(plan["candidate"]["net.ipv4.tcp_rmem"], "4096 131072 33554432")

    def measurements(self):
        rows = []
        for family, latency in ((4, 100), (6, 250)):
            rows.append({"kind": "ping", "family": family, "success": True,
                         "ping": {"samples_ms": [latency] * (120 if family == 4 else 4)}})
        return rows

    def test_slower_ipv6_is_not_hidden_by_more_ipv4_samples(self):
        plan = t.buffer_plan(state(), self.measurements(),
                             {"vps_mbps": 2000, "down_mbps": 1000, "up_mbps": 200}, 10)
        self.assertEqual(plan["rtt_p95_ms"], 250)
        self.assertEqual(plan["bdp_bytes"], 31_250_000)
        self.assertEqual(plan["paths"]["6"]["upload_bdp_bytes"], 6_250_000)
        self.assertTrue(plan["memory_capped"])

    def test_large_existing_maximum_is_not_silently_shrunk(self):
        baseline = state()
        baseline["sysctl"]["net.ipv4.tcp_rmem"] = "4096 131072 67108864"
        plan = t.buffer_plan(baseline, self.measurements(),
                             {"vps_mbps": 2000, "down_mbps": 1000, "up_mbps": 200}, 10)
        self.assertEqual(plan["candidate"]["net.ipv4.tcp_rmem"], "4096 131072 67108864")

    def test_full_existing_swap_with_pressure_requires_new_headroom(self):
        baseline = state(memory=512 * t.MiB)
        baseline["memory"].update(swap_total=512 * t.MiB, swap_free=2 * t.MiB)
        pressure = copy.deepcopy(baseline["memory"])
        pressure.update(mem_available=24 * t.MiB, psi_some_avg10=2)
        plan = t.swap_plan(baseline, [pressure] * 4, 10 * t.GiB)
        self.assertGreater(plan["add_bytes"], 0)

    def test_cgroup_swap_ban_stops_allocation(self):
        baseline = state(memory=512 * t.MiB)
        baseline["memory"].update(cgroup_swap_max=0)
        pressure = copy.deepcopy(baseline["memory"])
        pressure.update(mem_available=24 * t.MiB, psi_some_avg10=2)
        with self.assertRaises(t.TuneError):
            t.swap_plan(baseline, [pressure] * 4, 10 * t.GiB)

    def test_memory_pressure_cannot_be_accepted_because_tcp_is_faster(self):
        before = [state()["memory"]] * 5
        after = [dict(state()["memory"], mem_available=8 * t.MiB)] * 5
        self.assertFalse(t.accepts_memory(before, after)[0])
        self.assertFalse(t.accepts_memory(before, before, read_failures=1)[0])


class SwapTests(unittest.TestCase):
    def fake_allocator(self, root, *, activate_error=None):
        deployment, _, _ = fixture(root)
        events = []
        session_id = "a" * 32
        path = deployment.paths.at("/var/lib/reality-site/swap/swap-" + session_id + ".swap")

        def run(command, **kwargs):
            events.append(list(command))
            if command[:5] == ["findmnt", "-n", "-o", "FSTYPE", "--target"]:
                return subprocess.CompletedProcess(command, 0, "ext4\n", "")
            if command[0] == "fallocate":
                # 使用本工具已持有的 fd；只扩本测试的临时文件，不执行命令。
                fd = int(command[-1].rsplit("/", 1)[1])
                os.ftruncate(fd, int(command[2]))
                return subprocess.CompletedProcess(command, 0, "", "")
            if command[0] == "mkswap":
                fd = int(command[-1].rsplit("/", 1)[1])
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b"fake-test-swap-header")
                return subprocess.CompletedProcess(command, 0, "", "")
            raise AssertionError("未模拟的 Swap 命令，绝不回落到原生执行：" + repr(command))

        def activate(descriptor_path):
            events.append(["fake-activator", descriptor_path])
            if activate_error:
                raise activate_error
            self.assertEqual(os.fstat(int(descriptor_path.rsplit("/", 1)[1])).st_ino, path.stat().st_ino)
            deployment.paths.at("/proc/swaps").write_text(
                "Filename Type Size Used Priority\n" + str(path) + " file 1024 0 -2\n", "utf-8")

        deployment.run = run
        allocator = t.SwapAllocator(deployment, activator=activate)
        native_apply = allocator.apply

        def apply_with_fixture_disk(plan, session_id):
            # 这个夹具的文件系统类型、命令、激活器和内存压力都是假对象；
            # 磁盘余量也必须明确模拟，不能依赖 CI/tmpfs/VPS 测试盘大小。
            # 真实写入仍只有本测试临时目录里的 1 MiB 文件。只在这一实例
            # 的 apply 调用内 patch，正常返回或抛错都会恢复，不影响其他测试
            # 的真实磁盘检查，也不删除或放宽产品原有的磁盘保护条件。
            disk = SimpleNamespace(total=10 * t.GiB, used=0, free=10 * t.GiB)
            with patch.object(t.shutil, "disk_usage", return_value=disk):
                return native_apply(plan, session_id)

        allocator.apply = apply_with_fixture_disk
        plan = {"add_bytes": t.MiB, "existing_bytes": 0, "effective_total": 64 * t.MiB,
                "reason": "explicit fake-memory-pressure"}
        return allocator, plan, session_id, path, events

    def test_libc_wrapper_passes_held_descriptor_path_without_cli_rewrite(self):
        # libc 本身也是显式假对象；这个测试从未调用真实 swapon。
        deployment = SimpleNamespace(paths=SimpleNamespace(root=Path("/"), at=Path))
        allocator = t.SwapAllocator(deployment)
        activate = Mock(return_value=0)
        with patch.object(allocator, "_require_native"), \
                patch.object(t.ctypes, "CDLL", return_value=SimpleNamespace(swapon=activate)) as library:
            allocator._native_activate("/proc/123/fd/45")
        library.assert_called_once_with(None, use_errno=True)
        activate.assert_called_once_with(b"/proc/123/fd/45", 0)
        self.assertEqual(activate.argtypes, (t.ctypes.c_char_p, t.ctypes.c_int))
        self.assertIs(activate.restype, t.ctypes.c_int)

    def test_libc_errno_failure_stops_without_native_command_fallback(self):
        deployment = SimpleNamespace(paths=SimpleNamespace(root=Path("/"), at=Path), run=Mock())
        allocator = t.SwapAllocator(deployment)
        with patch.object(allocator, "_require_native"), \
                patch.object(t.ctypes, "CDLL", return_value=SimpleNamespace(swapon=Mock(return_value=-1))), \
                patch.object(t.ctypes, "get_errno", return_value=22):
            with self.assertRaisesRegex(t.TuneError, "errno 22"):
                allocator._native_activate("/proc/123/fd/45")
        deployment.run.assert_not_called()

    def test_fake_swap_success_keeps_original_fstab_and_uses_held_fd_for_every_step(self):
        with tempfile.TemporaryDirectory() as root:
            allocator, plan, session_id, path, events = self.fake_allocator(root)
            original = allocator.fstab.read_bytes()
            native_disk_usage = t.shutil.disk_usage
            result = allocator.apply(plan, session_id)
            self.assertIs(t.shutil.disk_usage, native_disk_usage)
            self.assertTrue(result["persistent"])
            self.assertEqual(result["added_bytes"], t.MiB)
            self.assertEqual(path.stat().st_size, t.MiB)
            self.assertTrue(allocator.fstab.read_bytes().startswith(original))
            self.assertIn(str(path), allocator.fstab.read_text("utf-8"))
            descriptor_paths = [event[-1] for event in events if event[0] in
                                ("fallocate", "mkswap", "fake-activator")]
            self.assertEqual(len(descriptor_paths), 3)
            self.assertEqual(len(set(descriptor_paths)), 1)
            self.assertTrue(descriptor_paths[0].startswith("/proc/" + str(os.getpid()) + "/fd/"))
            self.assertEqual((Path(result["backup"]) / "fstab.backup").read_bytes(), original)

    @unittest.skipUnless(sys.platform == "linux", "Linux 允许 unlink 本测试持有 fd 的普通文件")
    def test_inactive_failed_swap_is_removed_without_touching_other_files(self):
        with tempfile.TemporaryDirectory() as root:
            allocator, plan, session_id, path, _ = self.fake_allocator(root, activate_error=t.TuneError("fake swapon failed"))
            original = allocator.fstab.read_bytes()
            victim = Path(root) / "other-file"
            victim.write_bytes(b"must remain")
            with self.assertRaises(t.TuneError):
                allocator.apply(plan, session_id)
            self.assertFalse(path.exists())
            self.assertEqual(victim.read_bytes(), b"must remain")
            self.assertEqual(allocator.fstab.read_bytes(), original)

    def test_unknown_activity_keeps_new_file_and_original_fstab(self):
        with tempfile.TemporaryDirectory() as root:
            allocator, plan, session_id, path, _ = self.fake_allocator(root, activate_error=t.TuneError("fake swapon failed"))
            original = allocator.fstab.read_bytes()
            readings = [[], t.TuneError("fake /proc/swaps read failure")]

            def read_swaps(root):
                reading = readings.pop(0)
                if isinstance(reading, Exception):
                    raise reading
                return reading

            with patch.object(t, "native_swaps", side_effect=read_swaps):
                native_disk_usage = t.shutil.disk_usage
                with self.assertRaises(t.TuneError):
                    allocator.apply(plan, session_id)
                self.assertIs(t.shutil.disk_usage, native_disk_usage)
            self.assertTrue(path.is_file())
            self.assertEqual(path.stat().st_size, t.MiB)
            self.assertEqual(allocator.fstab.read_bytes(), original)


class Controller:
    """给完整 setup 注入已认证客户端和有限、受控的结果；不打开网络连接。"""
    factor = 1.30
    ipv6 = True

    def __init__(self, backend):
        self.backend = backend
        self.condition = threading.Condition()
        self.client = {"ipv4": True, "ipv6": self.ipv6}
        self.aborted, self.failure = False, None
        self.auth = SimpleNamespace(expires=time.time() + t.MAX_SESSION_SECONDS)
        self.session_id = "f" * 32

    def bootstrap(self, endpoints):
        return "test-only-bootstrap"

    def run_phase(self, cases, timeout=None):
        rows = []
        for case in cases:
            row = {key: copy.deepcopy(case[key]) for key in
                   ("id", "kind", "family", "direction", "streams", "bitrate_bps", "payload_bytes", "phase", "algorithm")}
            row.update(protocol=1, session_id=self.session_id, success=True, algorithm_verified=True)
            if case["kind"] == "ping":
                row["ping"] = {"samples_ms": [200] * case["count"], "p95_ms": 200,
                               "mean_ms": 200, "min_ms": 200, "max_ms": 200,
                               "sent": case["count"], "received": case["count"], "loss_percent": 0}
            else:
                factor = 1
                if case["kind"] == "tcp":
                    if case["phase"] == "algorithm":
                        factor = self.factor if case["algorithm"] == "bbr" else 1
                    elif case["phase"] in ("candidate", "fallback"):
                        factor = self.factor
                amount = int((case["bitrate_bps"] or 50_000_000) * factor)
                row["iperf"] = {"protocol": "UDP" if case["kind"] == "udp" else "TCP",
                                "seconds": case["seconds"], "sender_bps": amount, "receiver_bps": amount,
                                "sender_bytes": amount * case["seconds"] // 8,
                                "receiver_bytes": amount * case["seconds"] // 8}
                if case["kind"] == "udp":
                    row["iperf"].update(loss_percent=0, lost_packets=0, packets=10000, jitter_ms=1)
            self.backend.samples.append(copy.deepcopy(self.backend.info["memory"]))
            rows.append(row)
        return rows

    def done(self, summary):
        self.summary = summary

    def abort(self):
        self.aborted = True


class Server:
    """只用线程 event 模拟 serve_forever，没有 bind，也没有公网 listener。"""
    def __init__(self, family, port, controller):
        self.server_address = ("::" if family == 6 else "0.0.0.0", 34000)
        self.stop = threading.Event()

    def serve_forever(self, poll_interval):
        self.stop.wait(5)

    def shutdown(self):
        self.stop.set()

    def server_close(self):
        pass


class WorkflowTests(unittest.TestCase):
    def run_setup(self, root, *, dry_run=False, factor=1.3, ipv6=True):
        deployment, _, _ = fixture(root)
        host = SimpleNamespace(say=lambda text: None, ask=lambda *args:
                               (_ for _ in ()).throw(AssertionError("显式参数不应再交互")))
        args = SimpleNamespace(tune_vps_mbps=1000, tune_down_mbps=1000, tune_up_mbps=200,
                               tune_devices=10, tune_seconds=5, tune_join_timeout=30,
                               tune_no_swap=True, tune_skip_compare=False, tune_dry_run=dry_run,
                               tune_no_fallback=False, tune_address4=None, tune_address6=None)
        factory = lambda backend, folder, baseline: t.RuntimeTransaction(backend, folder, baseline,
                                                                         start_watchdog=False)
        tuner = t.NetworkTuner(deployment, host, backend_factory=Backend, transaction_factory=factory)
        tuner.require_native = lambda: None
        tuner.dependencies = lambda skip: None
        with patch.object(t, "SessionController", Controller), patch.object(t, "ControlServer", Server), \
                patch.object(Controller, "factor", factor), patch.object(Controller, "ipv6", ipv6), \
                patch.object(t.time, "sleep", lambda seconds: None):
            report = tuner.setup(SimpleNamespace(), args)
        return tuner, report

    def test_success_saves_only_after_complete_dual_stack_retest_and_cleans_temporaries(self):
        with tempfile.TemporaryDirectory() as root:
            tuner, report = self.run_setup(root)
            self.assertTrue(report["applied"])
            self.assertEqual(report["selected"]["net.ipv4.tcp_congestion_control"], "bbr")
            kinds = {(row["phase"], row["family"], row["kind"]) for row in report["results"]}
            for phase in ("baseline", "algorithm", "candidate"):
                for family in (4, 6):
                    self.assertIn((phase, family, "tcp"), kinds)
            self.assertTrue(tuner.paths.at("/etc/sysctl.d/99-bbr-direct.conf").is_file())
            # fixture 创建的相邻目录属于别的测试实例，产品应只删本轮目录。
            self.assertEqual({item.name for item in tuner.paths.at("/run/reality-site").iterdir()},
                             {"network-tune-tests"})
            encoded = tuner.paths.at("/var/lib/reality-site/network-tune/latest.json").read_text("utf-8")
            self.assertNotIn("secret", encoded)
            self.assertNotIn("test-only-bootstrap", encoded)
            self.assertTrue(tuner.backend.closed)

    def test_dry_run_never_writes_runtime_or_persistent_sysctl(self):
        with tempfile.TemporaryDirectory() as root:
            tuner, report = self.run_setup(root, dry_run=True)
            self.assertFalse(report["applied"])
            self.assertEqual(tuner.backend.values, state()["sysctl"])
            self.assertFalse(any(command[:2] == ["sysctl", "-w"] for command in tuner.backend.calls))
            self.assertFalse(tuner.paths.at("/etc/sysctl.d/99-bbr-direct.conf").exists())

    def test_insufficient_gain_preserves_original_settings(self):
        with tempfile.TemporaryDirectory() as root:
            tuner, report = self.run_setup(root, factor=1.01)
            self.assertFalse(report["applied"])
            self.assertEqual(tuner.backend.values, state()["sysctl"])
            self.assertFalse(tuner.paths.at("/etc/sysctl.d/99-bbr-direct.conf").exists())

    def test_missing_client_ipv6_does_not_silently_skip_that_family(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(t.TuneError):
                self.run_setup(root, ipv6=False)
            receipt = Paths(root).at("/var/lib/reality-site/network-tune/latest.json")
            self.assertIn("Windows 缺少 IPv6", receipt.read_text("utf-8"))
            self.assertEqual({item.name for item in Paths(root).at("/run/reality-site").iterdir()},
                             {"network-tune-tests"})


SYSCTL_SHIM = r'''#!/usr/bin/env python3
import json,os,pathlib,sys
path=pathlib.Path(os.environ["REALITY_TUNE_TEST_DATABASE"])
values=json.loads(path.read_text("utf-8"))
if len(sys.argv)==3 and sys.argv[1]=="-n" and sys.argv[2] in values:
    print(values[sys.argv[2]])
elif len(sys.argv)==3 and sys.argv[1]=="-w" and "=" in sys.argv[2]:
    key,value=sys.argv[2].split("=",1)
    if key not in values:raise SystemExit(11)
    values[key]=value
    temporary=path.with_suffix(".tmp")
    temporary.write_text(json.dumps(values),"utf-8")
    temporary.replace(path)
    print(key+" = "+value)
else:raise SystemExit(12)
'''


def linux_fixture(root):
    deployment, folder, _ = fixture(root)
    # 仅只读真实进程身份；任何文件写入仍落在临时 root。watchdog 自己清理的
    # 子目录是 root/run/reality-site，不会递归操作这个只读 /proc 链接。
    shutil.rmtree(deployment.paths.at("/proc"))
    deployment.paths.at("/proc").symlink_to("/proc", target_is_directory=True)
    bin_dir = deployment.paths.at("/test-bin")
    bin_dir.mkdir()
    executable = bin_dir / "sysctl"
    executable.write_text(SYSCTL_SHIM, "utf-8")
    executable.chmod(0o700)
    database = deployment.paths.at("/sysctl-test.json")
    database.write_text(json.dumps(state()["sysctl"]), "utf-8")
    env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
               REALITY_TUNE_TEST_DATABASE=str(database))

    def run(command, **kwargs):
        if command[0] != "sysctl":
            raise AssertionError("此 Linux 事务测试仅允许临时 sysctl shim")
        result = subprocess.run([str(executable), *command[1:]], env=env, capture_output=True,
                                text=True, timeout=10)
        if kwargs.get("check", True) and result.returncode:
            raise RuntimeError("test sysctl shim failed")
        return result
    deployment.run = run
    return deployment, folder, env, database


@unittest.skipUnless(sys.platform == "linux", "Linux flock/进程身份隔离测试")
class LinuxNativeTests(unittest.TestCase):
    def test_guard_closes_own_real_child_after_backend_close_failure(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, folder, env, database = linux_fixture(root)
            backend = t.NativeBackend(deployment, folder)
            child = None
            with patch.dict(os.environ, env):
                guard = t.RuntimeTransaction(backend, folder, state(), start_watchdog=False)
                try:
                    child = subprocess.Popen([sys.executable, "-B", "-c", "import time;time.sleep(60)"],
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)
                    guard.track_child(child.pid)
                    with patch.object(backend, "close", side_effect=OSError("injected backend close failure")):
                        with self.assertRaises(OSError):
                            backend.close()
                    guard.close()
                    self.assertIsNone(t.process_start(child.pid))
                    self.assertIsNotNone(child.poll())
                    self.assertEqual(json.loads(database.read_text()), state()["sysctl"])
                    self.assertEqual(json.loads(guard.journal.read_text())["children"], [])
                finally:
                    if child and child.poll() is None:
                        child.kill()
                        child.wait(timeout=3)
                    guard.close()

    def test_swap_hardlink_replacement_after_fallocate_does_not_format_victim(self):
        with tempfile.TemporaryDirectory() as root:
            helper = SwapTests()
            allocator, plan, session_id, path, events = helper.fake_allocator(root)
            victim = Path(root) / "victim"
            victim.write_bytes(b"administrator file must remain")
            original_run = allocator.deployment.run

            def replace_after_fallocate(command, **kwargs):
                result = original_run(command, **kwargs)
                if command[0] == "fallocate":
                    path.unlink()
                    os.link(victim, path)
                return result

            allocator.deployment.run = replace_after_fallocate
            with self.assertRaises(t.TuneError):
                allocator.apply(plan, session_id)
            self.assertEqual(victim.read_bytes(), b"administrator file must remain")
            self.assertEqual(path.stat().st_ino, victim.stat().st_ino)
            self.assertFalse(any(event[0] in ("mkswap", "fake-activator") for event in events))

    def test_swap_replacement_during_mkswap_only_writes_original_held_inode(self):
        with tempfile.TemporaryDirectory() as root:
            helper = SwapTests()
            allocator, plan, session_id, path, events = helper.fake_allocator(root)
            victim = Path(root) / "victim"
            victim.write_bytes(b"administrator file must remain")
            original_run = allocator.deployment.run

            def replace_inside_mkswap(command, **kwargs):
                if command[0] == "mkswap":
                    # 模拟最后一次 owns_path 检查之后的竞争。假格式化器
                    # 只对 procfd 对应的已 unlink 原 inode 写头；victim 未被打开。
                    path.unlink()
                    os.link(victim, path)
                return original_run(command, **kwargs)

            allocator.deployment.run = replace_inside_mkswap
            with self.assertRaises(t.TuneError):
                allocator.apply(plan, session_id)
            self.assertEqual(victim.read_bytes(), b"administrator file must remain")
            self.assertEqual(path.stat().st_ino, victim.stat().st_ino)
            self.assertFalse(any(event[0] == "fake-activator" for event in events))

    def test_real_process_sysctl_calls_modify_only_temporary_database_and_rollback(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, folder, env, database = linux_fixture(root)
            backend = t.NativeBackend(deployment, folder)
            baseline = state()
            with patch.dict(os.environ, env):
                self.assertEqual(Path(shutil.which("sysctl")).resolve(), (Path(root) / "test-bin/sysctl").resolve())
                guard = t.RuntimeTransaction(backend, folder, baseline, start_watchdog=False)
                try:
                    guard.apply({"net.core.rmem_max": str(8 * t.MiB)})
                    self.assertEqual(json.loads(database.read_text())["net.core.rmem_max"], str(8 * t.MiB))
                    guard.rollback()
                    self.assertEqual(json.loads(database.read_text()), baseline["sysctl"])
                finally:
                    guard.close()

    @unittest.skipUnless(shutil.which("cc") or shutil.which("gcc"), "缺少 C 编译器，不安装软件")
    def test_c_socket_hook_compiles_and_changes_only_ordinary_process_socket(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, folder, _ = fixture(root)
            # 编译只写临时源码/so；Python self-check 的 socket 没有 connect/listen。
            deployment.run = lambda command, **kwargs: subprocess.run(command, capture_output=True,
                                                                       text=True, timeout=20)
            backend = t.NativeBackend(deployment, folder)
            before = Path("/proc/sys/net/ipv4/tcp_congestion_control").read_text()
            self.assertTrue(backend.compile_shim(["cubic"]))
            self.assertEqual(Path("/proc/sys/net/ipv4/tcp_congestion_control").read_text(), before)


@unittest.skipUnless(sys.platform == "linux", "Linux 独立看门狗进程隔离测试")
class LinuxWatchdogTests(unittest.TestCase):
    def test_parent_sigkill_restores_temporary_sysctl_database_and_cleans_only_own_folder(self):
        with tempfile.TemporaryDirectory() as root:
            deployment, folder, env, database = linux_fixture(root)
            ready = Path(root) / "parent-ready.json"
            script = Path(root) / "parent.py"
            script.write_text(
                "import importlib.util,json,pathlib,subprocess,sys,time\n"
                "from types import SimpleNamespace\n"
                "spec=importlib.util.spec_from_file_location('child_tune',sys.argv[1])\n"
                "t=importlib.util.module_from_spec(spec);sys.modules[spec.name]=t;spec.loader.exec_module(t)\n"
                "root=pathlib.Path(sys.argv[2]);folder=pathlib.Path(sys.argv[3])\n"
                "def run(command,**kwargs):\n"
                " result=subprocess.run(command,capture_output=True,text=True,timeout=10)\n"
                " if result.returncode:raise RuntimeError('test shim error')\n"
                " return result\n"
                "backend=t.NativeBackend(SimpleNamespace(paths=SimpleNamespace(root=root),run=run),folder)\n"
                "values=json.loads((root/'sysctl-test.json').read_text())\n"
                "guard=t.RuntimeTransaction(backend,folder,{'sysctl':values})\n"
                "guard.apply({'net.core.rmem_max':'8388608'})\n"
                "t.private_json(root/'parent-ready.json',{'watcher':guard.watcher.pid})\n"
                "time.sleep(60)\n", "utf-8")
            parent = subprocess.Popen([sys.executable, "-B", str(script), str(SOURCE),
                                       str(deployment.paths.root), str(folder)],
                                      env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            watcher = None
            try:
                deadline = time.monotonic() + 8
                while not ready.is_file():
                    if parent.poll() is not None:
                        self.fail(parent.stderr.read().decode("utf-8", "replace"))
                    if time.monotonic() > deadline:
                        self.fail("isolated parent startup timed out")
                    time.sleep(.05)
                watcher = json.loads(ready.read_text())["watcher"]
                birth = t.process_start(watcher)
                self.assertEqual(json.loads(database.read_text())["net.core.rmem_max"], "8388608")
                parent.kill()
                parent.wait(timeout=5)
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    restored = json.loads(database.read_text())["net.core.rmem_max"] == "212992"
                    if restored and not folder.exists():
                        break
                    time.sleep(.05)
                self.assertEqual(json.loads(database.read_text()), state()["sysctl"])
                self.assertFalse(folder.exists())
                self.assertTrue(deployment.paths.at("/etc/fstab").is_file())
                self.assertTrue(script.is_file())
            finally:
                if parent.poll() is None:
                    parent.kill()
                    parent.wait(timeout=5)
                if watcher and t.process_start(watcher) == birth:
                    try:
                        os.kill(watcher, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                if parent.stderr:
                    parent.stderr.close()


if __name__ == "__main__":
    unittest.main()
