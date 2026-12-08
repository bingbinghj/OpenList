#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""网络恢复故障注入：只用临时目录和明确假原生命令，绝不修改真实系统。

测试验证用户确认、修改前备份、实时 CAS 和未知结果保留的业务边界。
Windows 的 inode/字节使用真实临时文件，Swap 权限/标签使用显式假探测器；
原生 swapon、modprobe、sysctl、tc 都不会执行，也不安装依赖或连接 VPS。
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


b = load("network_restore_test_backup", "backup-restore.py")
t = load("network_restore_test_tune", "network-tune.py")
n = load("network_restore_test_target", "network-restore.py")
n.BACKUP_MODULE, n.TUNE_MODULE = b, t


class Paths:
    def __init__(self, root):
        self.root = Path(root)

    def at(self, absolute):
        return self.root / absolute.lstrip("/")


class FakeNative:
    """遇到未明确模拟的命令立即失败，不能回落到 subprocess 执行。"""

    def __init__(self, paths):
        self.paths = paths
        self.values = {
            "net.ipv4.tcp_congestion_control": "cubic", "net.core.default_qdisc": "fq_codel",
            "net.ipv4.tcp_rmem": "4096 131072 6291456", "net.ipv4.tcp_wmem": "4096 16384 4194304",
            "net.core.rmem_max": "212992", "net.core.wmem_max": "212992",
            "net.ipv4.tcp_moderate_rcvbuf": "1", "net.ipv4.tcp_slow_start_after_idle": "1",
            "vm.swappiness": "60",
        }
        self.available = ["reno", "cubic", "bbr"]
        self.kernel = "6.12-test"
        self.queues = [{"kind": "fq_codel", "dev": "eth0", "handle": "0:", "root": True, "drops": 0}]
        self.calls, self.mutations = [], []
        self.fail_key = None
        self.unknown_result = False
        self.write_hook = None
        self.label, self.swap_type = "reality-tune", "swap"
        self.modprobe_available = True
        self.swapon_failure = None

    def run(self, command, **kwargs):
        del kwargs
        self.calls.append(list(command))
        output, code = "", 0
        if command[:2] == ["sysctl", "-n"]:
            key = command[2]
            output = " ".join(self.available) if key == "net.ipv4.tcp_available_congestion_control" else self.values[key]
        elif command[:2] == ["sysctl", "-w"]:
            key, value = command[2].split("=", 1)
            self.mutations.append(("sysctl", key))
            if self.fail_key == key:
                if self.unknown_result:
                    self.values[key] = value
                raise TimeoutError("模拟响应未知，绝不执行真实命令")
            self.values[key] = value
            if self.write_hook:
                self.write_hook(key)
        elif command == ["uname", "-r"]:
            output = self.kernel
        elif command == ["tc", "-j", "qdisc", "show"]:
            output = json.dumps(self.queues)
        elif command == ["modprobe", "-n", "-q", "tcp_bbr"]:
            code = 0 if self.modprobe_available else 1
        elif command == ["modprobe", "tcp_bbr"]:
            self.mutations.append(("modprobe", "tcp_bbr"))
            self.available.append("bbr")
        elif command[:4] == ["blkid", "-p", "-o", "export"]:
            output = "TYPE=" + self.swap_type + "\nLABEL=" + self.label + "\nUUID=test\n"
        else:
            raise AssertionError("未模拟命令，禁止执行：" + repr(command))
        return subprocess.CompletedProcess(command, code, output, "")

    def probe(self, name):
        path = self.paths.at(n.SWAP_DIRECTORY) / name
        if not path.exists():
            return None
        info = path.stat()
        with path.open("rb") as stream:
            header = stream.read(4096)
        return {"device": info.st_dev, "inode": info.st_ino, "bytes": info.st_size,
                "uid": os.getuid() if hasattr(os, "getuid") else 0, "gid": 0, "mode": 0o600,
                "header_sha256": hashlib.sha256(header).hexdigest()}

    def activate(self, descriptor_path):
        # procfd 由 handler 当场构造，测试不按其路径操作真实 /proc。
        self.mutations.append(("swapon", descriptor_path))
        candidates = sorted(self.paths.at(n.SWAP_DIRECTORY).glob("swap-*.swap"))
        if len(candidates) != 1:
            raise AssertionError("测试仅为明确单个自有文件模拟激活")
        file = candidates[0]
        raw = self.paths.at("/proc/swaps").read_text("utf-8")
        raw += n.SWAP_DIRECTORY + "/" + file.name + " file " + str((file.stat().st_size - 4096) // 1024) + " 0 -2\n"
        self.paths.at("/proc/swaps").write_text(raw, "utf-8")
        if self.swapon_failure:
            raise self.swapon_failure


class Fixture(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.paths = Paths(self.directory.name)
        self.uid = os.getuid() if hasattr(os, "getuid") else 0
        self.write("/etc/fstab", "# 原有挂载与交换区必须保留\nUUID=base / ext4 defaults 0 1\n/swapfile none swap sw 0 0\n")
        self.write("/etc/machine-id", "0123456789abcdef0123456789abcdef\n")
        self.write("/proc/sys/kernel/random/boot_id", "00000000-1111-2222-3333-444444444444\n")
        self.write("/proc/swaps", "Filename Type Size Used Priority\n")
        self.native = FakeNative(self.paths)
        self.deployment = SimpleNamespace(paths=self.paths, run=self.native.run)
        self.handler = n.NetworkRestore(self.deployment, native_guard=lambda: None,
            activator=self.native.activate, swap_probe=self.native.probe)
        self.store = b.BackupStore(self.paths.at("/var/lib/reality-site/backup-history"), expected_uid=self.uid)
        self.registry = b.FeatureRegistry()
        self.registry.register(n.FEATURE, b.RestoreHandler(self.handler.prepare, self.handler.apply,
                                                       self.handler.verify, self.handler.lock))
        self.coordinator = b.RestoreCoordinator(self.store, self.registry)

    def write(self, path, body):
        target = self.paths.at(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, "utf-8")
        target.chmod(0o600 if path.startswith("/proc") else 0o644)
        return target

    def source(self, payload=None):
        record = self.store.create(n.FEATURE, self.handler.capture() if payload is None else payload, summary="修改前状态")
        return self.store.finish(record, status="complete", result={"verified": True})["record"]

    def tuned(self):
        self.native.values["net.ipv4.tcp_congestion_control"] = "bbr"
        self.native.values["net.core.default_qdisc"] = "fq"
        self.native.values["net.ipv4.tcp_rmem"] = "4096 131072 33554432"
        self.native.values["net.ipv4.tcp_wmem"] = "4096 16384 33554432"
        self.native.values["net.core.rmem_max"] = "33554432"
        self.native.values["net.core.wmem_max"] = "33554432"
        text = "# 管理员自己的中文注释\nnet.ipv4.tcp_tw_reuse = 0\n" + n.MARKER + "\n"
        text += "".join(key + " = " + value + " # 保留注释\n" for key, value in self.native.values.items())
        self.write(n.FILE_PATHS["sysctl"], text)

    def swap(self, *, active=True, persistent=True, used_kib=0):
        name = "swap-" + "a" * 32 + ".swap"
        path = self.paths.at(n.SWAP_DIRECTORY) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as stream:
            stream.write(b"test-owned-swap-header" + b"\0" * (4096 - 22))
            stream.truncate(2 * 1024 * 1024)
        path.chmod(0o600)
        if persistent:
            fstab = self.paths.at("/etc/fstab")
            with fstab.open("a", encoding="utf-8") as stream:
                stream.write(n.MARKER + "；保留原有全部交换区。\n" + n.SWAP_DIRECTORY + "/" + name + " none swap sw 0 0\n")
        if active:
            self.set_active(name, used_kib)
        return name, path

    def set_active(self, name=None, used_kib=0):
        body = "Filename Type Size Used Priority\n"
        if name is not None:
            body += n.SWAP_DIRECTORY + "/" + name + " file 2044 " + str(used_kib) + " -2\n"
        self.write("/proc/swaps", body)


class SchemaTests(Fixture):
    def test_capture_is_stable_complete_and_creates_no_files(self):
        before_files = sorted(str(path) for path in self.paths.root.rglob("*"))
        first, second = self.handler.capture(), self.handler.capture()
        self.assertEqual(first, second)
        self.assertEqual(first["kind"], n.KIND)
        self.assertEqual(set(first["sysctl"]), set(n.SYSCTL_KEYS))
        self.assertEqual(before_files, sorted(str(path) for path in self.paths.root.rglob("*")))
        self.assertEqual(self.native.mutations, [])

    def test_rejects_unknown_schema_keys_paths_commands_and_nonfinite_values(self):
        source = self.handler.capture()
        changes = [
            lambda value: value.update(command="rm -rf /"),
            lambda value: value.update(schema=True),
            lambda value: value["files"].update(schema=True),
            lambda value: value["sysctl"].update({"net.ipv4.tcp_tw_reuse": "1"}),
            lambda value: value["sysctl"].update({"net.ipv4.tcp_congestion_control": "bbr; reboot"}),
            lambda value: value["sysctl"].update({"vm.swappiness": "201"}),
            lambda value: value["sysctl"].update({"net.ipv4.tcp_rmem": "4096 8192 nan"}),
            lambda value: value["files"]["files"].update({"shadow": {"kind": "absent"}}),
            lambda value: value["machine"].update(root_ino=float("nan")),
        ]
        for mutate in changes:
            with self.subTest(mutation=mutate):
                value = copy.deepcopy(source)
                mutate(value)
                with self.assertRaises((n.NetworkRestoreError, b.BackupError)):
                    self.handler.prepare(value)
        self.assertEqual(self.native.mutations, [])

    def test_duplicate_complex_sysctl_and_module_are_rejected(self):
        payload = self.handler.capture()
        for text in ("net.ipv4.tcp_rmem = 1 2 3\nnet.ipv4.tcp_rmem = 1 2 3\n", "net.ipv4.tcp_* = 1\n"):
            self.write(n.FILE_PATHS["sysctl"], text)
            with self.assertRaises(n.NetworkRestoreError):
                self.handler.prepare(payload)
        self.paths.at(n.FILE_PATHS["sysctl"]).unlink()
        self.write(n.FILE_PATHS["bbr_module"], "tcp_bbr # 未知语法\n")
        with self.assertRaises(n.NetworkRestoreError):
            self.handler.capture()

    def test_symlink_and_hardlinked_write_targets_are_rejected(self):
        target = self.paths.at(n.FILE_PATHS["sysctl"])
        target.parent.mkdir(parents=True)
        outside = self.write("/outside", "foreign data")
        try:
            target.symlink_to(outside)
        except OSError:
            self.skipTest("测试系统不允许创建符号链接")
        with self.assertRaises(b.BackupError):
            self.handler.capture()
        target.unlink()
        os.link(outside, target)
        with self.assertRaises(b.BackupError):
            self.handler.capture()

    def test_feature_registration_and_capture_contract(self):
        registry = b.FeatureRegistry()
        handler = n.register_handlers(registry, self.deployment, None, None)
        self.assertIn(n.FEATURE, registry.handlers)
        self.assertEqual(n.capture_payload(n.FEATURE, self.deployment, None, None), handler.capture())
        with self.assertRaises(n.NetworkRestoreError):
            n.capture_payload("dns", self.deployment, None, None)

    def test_real_native_guard_rejects_a_temporary_root_even_with_fake_commands(self):
        source = self.handler.capture()
        self.tuned()
        plan = self.handler.prepare(source)
        production = n.NetworkRestore(self.deployment)
        with self.assertRaisesRegex(n.NetworkRestoreError, "原生 Linux"):
            production.apply(plan)
        self.assertEqual(self.native.mutations, [])


class CoordinatorTests(Fixture):
    def test_cancel_unchanged_and_prepare_never_write_or_create_backup(self):
        source = self.source()
        self.tuned()
        count = len(self.store.list(n.FEATURE))
        prepared = self.coordinator.prepare(source.ref)
        self.assertFalse(self.paths.at("/run/lock/reality-site-network-tune.lock").exists())
        for approved in (False, "y", "n", 1, None):
            self.assertEqual(self.coordinator.restore(prepared, approved=approved)["status"], "cancelled")
        self.assertEqual(len(self.store.list(n.FEATURE)), count)
        self.assertEqual(self.native.mutations, [])
        unchanged_source = self.source()
        result = self.coordinator.restore(self.coordinator.prepare(unchanged_source.ref), approved=True)
        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(len(self.store.list(n.FEATURE)), count + 1)

    def test_backup_precedes_native_writes_and_retains_complete_before_schema(self):
        source = self.source()
        original = copy.deepcopy(source.payload["sysctl"])
        self.tuned()
        before = self.handler.capture()
        prepared = self.coordinator.prepare(source.ref)
        create = self.store.create
        order = []
        def backup(*args, **kwargs):
            order.append("backup")
            return create(*args, **kwargs)
        self.native.write_hook = lambda key: order.append("write")
        with patch.object(self.store, "create", side_effect=backup):
            result = self.coordinator.restore(prepared, approved=True)
        self.assertEqual(result["status"], "restored")
        self.assertEqual(order[0], "backup")
        self.assertEqual(self.native.values, original)
        saved = self.store.read(result["backup"])
        self.assertEqual(saved.payload, before)
        self.assertEqual(saved.payload["kind"], n.KIND)
        self.assertIsInstance(self.handler.prepare(saved.payload), b.RestorePlan)
        text = self.paths.at(n.FILE_PATHS["sysctl"]).read_text("utf-8")
        self.assertIn("net.ipv4.tcp_tw_reuse = 0", text)
        self.assertIn("# 管理员自己的中文注释", text)
        self.assertIn("# 保留注释", text)
        self.assertEqual(self.native.queues[0]["kind"], "fq_codel")
        self.assertFalse(any(command[:2] == ["sysctl", "--system"] for command in self.native.calls))

    def test_confirmation_cas_rejects_runtime_files_dependencies_kernel_and_boot_drift(self):
        changes = (
            lambda: self.native.values.update({"vm.swappiness": "25"}),
            lambda: self.write("/etc/fstab", "# 管理员新挂载\n"),
            lambda: self.write("/etc/sysctl.d/50-native.conf", "# 外来文件新增\n"),
            lambda: setattr(self.native, "kernel", "6.13-test"),
            lambda: self.write("/proc/sys/kernel/random/boot_id", "11111111-1111-2222-3333-444444444444\n"),
            lambda: self.native.queues[0].update(kind="cake"),
        )
        for change in changes:
            with self.subTest(change=change):
                source = self.source()
                self.tuned()
                prepared = self.coordinator.prepare(source.ref)
                count = len(self.store.list(n.FEATURE))
                change()
                with self.assertRaises((n.NetworkRestoreError, b.BackupError)):
                    self.coordinator.restore(prepared, approved=True)
                self.assertEqual(len(self.store.list(n.FEATURE)), count)
                self.assertEqual(self.native.mutations, [])

    def test_same_ip_or_hostname_does_not_override_machine_identity(self):
        source = self.source()
        self.write("/etc/machine-id", "abcdef0123456789abcdef0123456789\n")
        with self.assertRaises(n.NetworkRestoreError):
            self.handler.prepare(source.payload)
        self.assertEqual(self.native.mutations, [])

    def test_queue_counters_and_swap_usage_do_not_create_false_cas_drift(self):
        name, _ = self.swap()
        source = self.source()
        prepared = self.coordinator.prepare(source.ref)
        self.native.queues[0]["drops"] = 321
        self.set_active(name, used_kib=1024)
        result = self.coordinator.restore(prepared, approved=True)
        self.assertEqual(result["status"], "unchanged")

    def test_unknown_native_result_is_not_retried_or_rolled_back(self):
        source = self.source()
        self.tuned()
        prepared = self.coordinator.prepare(source.ref)
        key = "net.ipv4.tcp_congestion_control"
        self.native.fail_key, self.native.unknown_result = key, True
        with self.assertRaises(TimeoutError):
            self.coordinator.restore(prepared, approved=True)
        self.assertEqual(self.native.mutations, [("sysctl", key)])
        self.assertEqual(self.native.values[key], source.payload["sysctl"][key])
        pending = self.store.list(n.FEATURE)[0]
        self.assertEqual(pending.manifest["status"], "recovery_pending")
        self.assertEqual(self.store.read(pending.ref).payload["kind"], n.KIND)
        self.assertTrue(source.directory.exists())

    def test_partial_file_failure_preserves_before_and_never_replays_files(self):
        source = self.source()
        self.tuned()
        self.write(n.FILE_PATHS["bbr_module"], n.MARKER + "\ntcp_bbr\n")
        before = self.handler.capture()
        prepared = self.coordinator.prepare(source.ref)
        replace = b.replace_files
        calls = []
        def fail_after_first(snapshot, paths, *, expected, expected_uid):
            name = next(iter(paths))
            subset = lambda value: {"schema": 1, "kind": "files", "files": {name: value["files"][name]}}
            calls.append(name)
            replace(subset(snapshot), {name: paths[name]}, expected=subset(expected), expected_uid=expected_uid)
            raise TimeoutError("第一个文件已写入，后续结果未知")
        with patch.object(b, "replace_files", side_effect=fail_after_first):
            with self.assertRaises(TimeoutError):
                self.coordinator.restore(prepared, approved=True)
        self.assertEqual(calls, ["sysctl"])
        self.assertEqual(self.native.mutations, [])
        pending = self.store.list(n.FEATURE)[0]
        self.assertEqual(pending.manifest["status"], "recovery_pending")
        self.assertEqual(self.store.read(pending.ref).payload, before)
        self.assertIn("tcp_bbr", self.paths.at(n.FILE_PATHS["bbr_module"]).read_text("utf-8"))

    def test_final_queue_change_keeps_recovery_pending_without_replacing_queue(self):
        source = self.source()
        self.tuned()
        self.native.write_hook = lambda key: self.native.queues[0].update(kind="cake")
        with self.assertRaises(b.BackupError):
            self.coordinator.restore(self.coordinator.prepare(source.ref), approved=True)
        self.assertEqual(self.store.list(n.FEATURE)[0].manifest["status"], "recovery_pending")
        self.assertFalse(any(command[0] == "tc" and command[2:3] != ["qdisc"] for command in self.native.calls))

    def test_later_persistent_conflict_is_rejected_and_foreign_file_survives(self):
        self.write(n.FILE_PATHS["sysctl"], "vm.swappiness = 60\n")
        source = self.source()
        self.write("/etc/sysctl.d/zz-admin.conf", "vm.swappiness = 5\n")
        self.native.values["vm.swappiness"] = "5"
        before = self.paths.at("/etc/sysctl.d/zz-admin.conf").read_bytes()
        with self.assertRaises(n.NetworkRestoreError):
            self.handler.prepare(source.payload)
        self.assertEqual(self.paths.at("/etc/sysctl.d/zz-admin.conf").read_bytes(), before)

    def test_native_bbr_load_is_fixed_and_only_after_backup(self):
        self.native.values["net.ipv4.tcp_congestion_control"] = "bbr"
        self.write(n.FILE_PATHS["bbr_module"], n.MARKER + "\ntcp_bbr\n")
        source = self.source()
        self.native.values["net.ipv4.tcp_congestion_control"] = "cubic"
        self.native.available = ["reno", "cubic"]
        self.write(n.FILE_PATHS["bbr_module"], "# 外来模块保留\nloop\n")
        prepared = self.coordinator.prepare(source.ref)
        self.assertEqual(self.native.mutations, [])
        result = self.coordinator.restore(prepared, approved=True)
        self.assertEqual(result["status"], "restored")
        self.assertEqual(self.native.mutations[0], ("modprobe", "tcp_bbr"))
        module = self.paths.at(n.FILE_PATHS["bbr_module"]).read_text("utf-8")
        self.assertIn("loop\n", module)
        self.assertIn("tcp_bbr\n", module)
        self.assertFalse(any(command[:2] == ["modprobe", "-r"] for command in self.native.calls))

    def test_missing_bbr_module_stops_before_any_write(self):
        self.native.values["net.ipv4.tcp_congestion_control"] = "bbr"
        source = self.source()
        self.native.values["net.ipv4.tcp_congestion_control"] = "cubic"
        self.native.available = ["reno", "cubic"]
        self.native.modprobe_available = False
        with self.assertRaises(n.NetworkRestoreError):
            self.handler.prepare(source.payload)
        self.assertEqual(self.native.mutations, [])

    def test_foreign_module_assignment_is_never_deleted(self):
        source = self.source()
        path = self.write(n.FILE_PATHS["bbr_module"], "# 原生管理员配置\ntcp_bbr\n")
        original = path.read_bytes()
        with self.assertRaisesRegex(n.NetworkRestoreError, "外来配置"):
            self.handler.prepare(source.payload)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.native.mutations, [])

    def test_qdisc_option_drift_is_included_in_confirmation_cas(self):
        self.native.queues[0]["options"] = {"limit": 10000}
        source = self.source()
        self.tuned()
        prepared = self.coordinator.prepare(source.ref)
        self.native.queues[0]["options"]["limit"] = 5000
        with self.assertRaises(b.BackupError):
            self.coordinator.restore(prepared, approved=True)
        self.assertEqual(len(self.store.list(n.FEATURE)), 1)
        self.assertEqual(self.native.mutations, [])


class SwapTests(Fixture):
    def test_active_swap_shrink_even_with_zero_used_stops_before_any_write(self):
        source = self.source()
        name, file = self.swap(active=True, used_kib=0)
        fstab = self.paths.at("/etc/fstab").read_bytes()
        self.write("/proc/meminfo", "MemTotal: 1024000 kB\nMemAvailable: 0 kB\n")
        with self.assertRaisesRegex(n.NetworkRestoreError, "缩小或停用"):
            self.handler.prepare(source.payload)
        self.assertEqual(self.paths.at("/etc/fstab").read_bytes(), fstab)
        self.assertTrue(file.exists())
        self.assertIn(name, self.paths.at("/proc/swaps").read_text("utf-8"))
        self.assertEqual(self.native.mutations, [])

    def test_inactive_owned_fstab_target_can_be_removed_without_deleting_file(self):
        source = self.source()
        name, file = self.swap(active=False)
        result = self.coordinator.restore(self.coordinator.prepare(source.ref), approved=True)
        self.assertEqual(result["status"], "restored")
        self.assertTrue(file.exists())
        fstab = self.paths.at("/etc/fstab").read_text("utf-8")
        self.assertNotIn(name, fstab)
        self.assertIn("/swapfile none swap sw 0 0", fstab)
        self.assertEqual(self.native.mutations, [])

    def test_same_inode_active_swap_persistence_can_be_restored_without_swapon(self):
        name, _ = self.swap(active=True, persistent=False)
        source = self.source()
        fstab = self.paths.at("/etc/fstab")
        fstab.write_text(fstab.read_text("utf-8") + n.MARKER + "\n" + n.SWAP_DIRECTORY + "/" + name + " none swap sw 0 0\n", "utf-8")
        result = self.coordinator.restore(self.coordinator.prepare(source.ref), approved=True)
        self.assertEqual(result["status"], "restored")
        self.assertNotIn(name, fstab.read_text("utf-8"))
        self.assertIn(name, self.paths.at("/proc/swaps").read_text("utf-8"))
        self.assertEqual(self.native.mutations, [])

    def test_reactivation_uses_same_inode_and_preserves_foreign_swap(self):
        name, file = self.swap()
        source = self.source()
        self.set_active()
        foreign = self.write("/swapfile", "外来交换区仅供 stat，不做格式化")
        with self.paths.at("/proc/swaps").open("a", encoding="utf-8") as stream:
            stream.write("/swapfile file 1024 0 -3\n")
        inode = file.stat().st_ino
        result = self.coordinator.restore(self.coordinator.prepare(source.ref), approved=True)
        self.assertEqual(result["status"], "restored")
        self.assertEqual(file.stat().st_ino, inode)
        self.assertTrue(foreign.exists())
        self.assertIn(name, self.paths.at("/proc/swaps").read_text("utf-8"))
        self.assertIn("/swapfile file 1024", self.paths.at("/proc/swaps").read_text("utf-8"))
        self.assertEqual(len([event for event in self.native.mutations if event[0] == "swapon"]), 1)

    def test_replaced_missing_or_forged_inode_is_rejected_before_modification(self):
        name, file = self.swap()
        source = self.source()
        self.set_active()
        replacement = file.with_suffix(".replacement")
        replacement.write_bytes(file.read_bytes())
        os.replace(replacement, file)
        with self.assertRaisesRegex(n.NetworkRestoreError, "inode"):
            self.handler.prepare(source.payload)
        file.unlink()
        with self.assertRaises(n.NetworkRestoreError):
            self.handler.prepare(source.payload)
        value = copy.deepcopy(source.payload)
        value["swap"]["managed"][0]["name"] = "../../etc/shadow"
        with self.assertRaises(n.NetworkRestoreError):
            self.handler.prepare(value)
        self.assertEqual(self.native.mutations, [])

    def test_unknown_swap_label_and_active_list_stop_before_modification(self):
        _, _ = self.swap()
        source = self.source()
        self.set_active()
        self.native.label = "belongs-to-someone-else"
        with self.assertRaisesRegex(n.NetworkRestoreError, "工具标签"):
            self.handler.prepare(source.payload)
        self.write("/proc/swaps", "Filename Type Size Used Priority\nunknown\n")
        with self.assertRaises(n.NetworkRestoreError):
            self.handler.prepare(source.payload)
        self.assertEqual(self.native.mutations, [])

    def test_swapon_unknown_result_is_not_retried_and_file_remains(self):
        _, file = self.swap()
        source = self.source()
        self.set_active()
        self.native.swapon_failure = TimeoutError("已模拟激活但结果未知")
        with self.assertRaises(TimeoutError):
            self.coordinator.restore(self.coordinator.prepare(source.ref), approved=True)
        self.assertEqual(len([event for event in self.native.mutations if event[0] == "swapon"]), 1)
        self.assertTrue(file.exists())
        self.assertEqual(self.store.list(n.FEATURE)[0].manifest["status"], "recovery_pending")

    def test_foreign_active_alias_of_owned_inode_is_not_reactivated(self):
        _, file = self.swap()
        source = self.source()
        self.set_active()
        alias = self.paths.at("/swapfile")
        os.link(file, alias)
        with self.paths.at("/proc/swaps").open("a", encoding="utf-8") as stream:
            stream.write("/swapfile file 2044 0 -2\n")
        with self.assertRaisesRegex(n.NetworkRestoreError, "其他活动路径"):
            self.handler.prepare(source.payload)
        self.assertEqual(self.native.mutations, [])


class ProtectionTests(Fixture):
    def test_pending_and_unknown_transaction_or_active_watchdog_block_restore(self):
        payload = self.handler.capture()
        for status in ("measuring", "trial", "recovery_pending", "unknown", None):
            with self.subTest(status=status):
                self.write("/run/reality-site/network-tune-test/transaction.json", json.dumps({"schema": 1, "status": status}))
                with self.assertRaisesRegex(n.NetworkRestoreError, "事务"):
                    self.handler.prepare(payload)
        self.paths.at("/run/reality-site/network-tune-test/transaction.json").write_text(json.dumps({"schema": 1, "status": "closed"}), "utf-8")
        self.write("/var/lib/reality-site/network-tune/latest.json", json.dumps({"cleanup": {"watchdog_running": True}}))
        with self.assertRaisesRegex(n.NetworkRestoreError, "看门狗"):
            self.handler.prepare(payload)
        self.assertEqual(self.native.mutations, [])

    def test_current_receipt_and_pending_ledger_references_protect_history(self):
        source = self.source()
        ref = {"feature": source.ref.feature, "identifier": source.ref.identifier}
        self.write("/var/lib/reality-site/network-tune/latest.json", json.dumps({"operation_backup": ref}))
        self.write("/run/reality-site/network-tune-test/transaction.json", json.dumps({"schema": 1, "status": "recovery_pending", "backup": str(source.directory)}))
        self.assertEqual(n.current_references(self.deployment), {source.ref})
        self.paths.at("/run/reality-site/network-tune-test/transaction.json").write_text("broken", "utf-8")
        with self.assertRaises(n.NetworkRestoreError):
            n.current_references(self.deployment)

    @unittest.skipUnless(n.fcntl is not None, "原生 flock 只在 Linux 可验证")
    def test_existing_native_business_lock_blocks_prepare(self):
        source = self.handler.capture()
        lease = self.write("/run/lock/reality-site-network-tune.lock", "")
        with lease.open("a+b") as handle:
            n.fcntl.flock(handle, n.fcntl.LOCK_EX | n.fcntl.LOCK_NB)
            with self.assertRaisesRegex(n.NetworkRestoreError, "业务锁"):
                self.handler.prepare(source)


if __name__ == "__main__":
    unittest.main()
