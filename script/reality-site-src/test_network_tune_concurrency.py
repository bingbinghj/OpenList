"""网络调优的独立并发回归：验证管理员新值、恢复结果和 Swap 路径归属。

本文件只使用临时 fake root、字典内核和显式假 Swap 激活器。Linux 的
真实 unlink/硬链接用例仍只操作临时普通文件，不调用 libc.swapon，也不
启动看门狗或网络服务。复用主审的隔离 fixture，不重复收集它的测试类。
"""

import copy
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import test_network_tune_review as fixture


tune = fixture.tune


class TransactionConcurrencyReview(unittest.TestCase):
    def setUp(self):
        # 组合而非继承 TransactionReview，防止 unittest 重复运行主审用例。
        self.case = fixture.TransactionReview(methodName="runTest")
        self.case.setUp()
        # LIFO 保证先结束假事务，再撤销 mock 和删除临时目录。
        self.addCleanup(self.case.doCleanups)
        self.addCleanup(self.case.guard.close)

    def test_capture_rejects_administrator_edit_during_snapshot_read(self):
        path = self.case.paths.at("/etc/sysctl.d/99-bbr-direct.conf")
        path.parent.mkdir(parents=True)
        path.write_bytes(b"# original\nnet.core.rmem_max = 212992\n")
        administrator = (b"# administrator\nnet.core.rmem_max = 212992\n"
                         b"vm.dirty_ratio = 13\n")
        fdopen = tune.os.fdopen

        class ChangedReader:
            def __init__(self, source):
                self.source = source

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.source.close()

            def fileno(self):
                return self.source.fileno()

            def read(self, *args):
                original = self.source.read(*args)
                # 返回旧字节前注入新内容，覆盖“旧正文 + 新指纹”的竞态。
                path.write_bytes(administrator)
                return original

        with mock.patch.object(tune.os, "fdopen", side_effect=lambda *a, **k:
                               ChangedReader(fdopen(*a, **k))):
            with self.assertRaises(tune.TuneError):
                tune.SysctlPersistence(SimpleNamespace(paths=self.case.paths)).capture()
        self.assertEqual(path.read_bytes(), administrator)

    def test_failed_first_write_does_not_claim_unattempted_second_key(self):
        backend = self.case.backend
        original_call = backend.call

        def fail_first(args, **kwargs):
            if args == ["sysctl", "-w", "net.core.rmem_max=2097152"]:
                # 次键从未进入写调用；管理员恰好设成候选也不能被认领。
                backend.state["net.core.wmem_max"] = "2097152"
                raise OSError("injected first write failure")
            return original_call(args, **kwargs)

        backend.call = fail_first
        with self.assertRaises(OSError):
            self.case.guard.apply({"net.core.rmem_max": "2097152",
                                   "net.core.wmem_max": "2097152"})
        self.assertEqual(backend.state["net.core.wmem_max"], "2097152")
        self.assertEqual(backend.writes, [])

    def test_administrator_change_between_key_writes_is_preserved(self):
        backend = self.case.backend

        def change_next(key, value):
            if (key, value) == ("net.core.rmem_max", "2097152"):
                backend.state["net.core.wmem_max"] = "1048576"

        backend.after_write = change_next
        with self.assertRaises(tune.TuneError):
            self.case.guard.apply({"net.core.rmem_max": "2097152",
                                   "net.core.wmem_max": "2097152"})
        self.assertEqual(backend.state["net.core.wmem_max"], "1048576")
        self.assertFalse(any(key == "net.core.wmem_max" for key, _ in backend.writes))
        self.assertEqual(backend.state["net.core.rmem_max"],
                         self.case.original["net.core.rmem_max"])

    def test_watchdog_atomic_false_is_reported_as_unresolved(self):
        path, _, candidate = self.case.register_config()
        namespace, _ = self.case.watchdog_recover()

        def refuse_target(target, body, *args, **kwargs):
            if Path(target) == path:
                return False
            return self.case.write_bytes(target, body)

        namespace["atomic"] = refuse_target
        data = json.loads(self.case.guard.journal.read_text("utf-8"))
        outcomes = namespace["recover"](data)
        self.assertEqual(path.read_bytes(), candidate)
        self.assertTrue(any(row.get("file") == str(path) and
                            row.get("restored") is False for row in outcomes))

    def test_runtime_and_watchdog_refuse_simulated_ancestor_symlink(self):
        path, _, candidate = self.case.register_config()

        class ChangedAncestor(type(Path())):
            def is_symlink(self):
                # Windows 不要求创建 symlink 权限；明确模拟祖先类型变化。
                return self.name == "sysctl.d"

        with mock.patch.object(tune, "Path", ChangedAncestor):
            outcomes = self.case.guard.rollback()
        self.assertEqual(path.read_bytes(), candidate)
        self.assertTrue(any(row.get("file") == str(path) and
                            row.get("restored") is False for row in outcomes))

        namespace, _ = self.case.watchdog_recover()
        namespace["pathlib"] = SimpleNamespace(Path=ChangedAncestor)
        writer = mock.Mock(side_effect=self.case.write_bytes)
        namespace["atomic"] = writer
        data = json.loads(self.case.guard.journal.read_text("utf-8"))
        outcomes = namespace["recover"](data)
        self.assertEqual(path.read_bytes(), candidate)
        self.assertFalse(any(Path(call.args[0]) == path for call in writer.call_args_list))
        self.assertTrue(any(row.get("file") == str(path) and
                            row.get("restored") is False for row in outcomes))

    @unittest.skipUnless(sys.platform == "linux", "真实目录 symlink 行为由 Linux 临时目录验证")
    def test_runtime_and_watchdog_refuse_real_ancestor_symlink(self):
        path, _, candidate = self.case.register_config()
        directory = path.parent
        retained = directory.with_name("retained-original")
        external = self.case.root / "other-target"
        external.mkdir()
        other_file = external / path.name
        other_file.write_bytes(candidate)
        # 两个目标都必须位于本轮临时 root，不能跳到系统目录。
        for target in (directory, retained, external):
            self.assertTrue(target.resolve().is_relative_to(self.case.root.resolve()))
        directory.rename(retained)
        try:
            directory.symlink_to(external, target_is_directory=True)
            outcomes = self.case.guard.rollback()
            self.assertEqual(other_file.read_bytes(), candidate)
            self.assertTrue(any(row.get("restored") is False for row in outcomes))
            namespace, _ = self.case.watchdog_recover()
            outcomes = namespace["recover"](
                json.loads(self.case.guard.journal.read_text("utf-8")))
            self.assertEqual(other_file.read_bytes(), candidate)
            self.assertTrue(any(row.get("restored") is False for row in outcomes))
        finally:
            # 恢复本轮目录结构后再交给 fixture 清理；不用递归删除命令。
            if directory.is_symlink():
                directory.unlink()
            retained.rename(directory)


class SwapConcurrencyReview(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="swap-concurrency-review-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.paths = SimpleNamespace(root=self.root, at=self.at)
        self.fstab = self.at("/etc/fstab")
        self.fstab.parent.mkdir(parents=True)
        self.fstab.write_bytes(b"# original\nUUID=root / ext4 defaults 0 1\n")
        self.proc_swaps = self.at("/proc/swaps")
        self.proc_swaps.parent.mkdir()
        self.proc_swaps.write_text("Filename Type Size Used Priority\n", "utf-8")
        self.session = "a" * 32
        self.swap = self.at("/var/lib/reality-site/swap/swap-" + self.session + ".swap")
        self.victim = self.root / "dummy-victim"
        self.victim.write_bytes(b"DUMMY DATA MUST REMAIN")
        self.calls, self.activations = [], []
        self.identity = None
        self.after_fallocate = None
        self.plan = {"add_bytes": tune.MiB, "existing_bytes": 0,
                     "effective_total": 512 * tune.MiB, "reason": "fixture"}
        self.deployment = SimpleNamespace(paths=self.paths, run=self.run_fake)
        # 所有 Swap 用例均额外封锁 libc；即使激活器注入发生回归也不会
        # 进入真实 swapon。Linux 临时目录和 namespace 本身不隔离 Swap。
        for patcher in (
                mock.patch.object(tune.shutil, "disk_usage",
                                  return_value=SimpleNamespace(free=10 * tune.GiB)),
                mock.patch.object(tune.ctypes, "CDLL",
                                  side_effect=AssertionError("真实 libc 禁止调用"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def at(self, relative):
        target = self.root / relative.lstrip("/")
        self.assertTrue(target.resolve().is_relative_to(self.root.resolve()))
        return target

    def descriptor(self, text):
        prefix = "/proc/" + str(os.getpid()) + "/fd/"
        self.assertTrue(text.startswith(prefix))
        fd = int(text[len(prefix):])
        info = os.fstat(fd)
        if self.identity is None:
            own = self.swap.stat()
            self.assertEqual((info.st_dev, info.st_ino), (own.st_dev, own.st_ino))
            self.identity = (info.st_dev, info.st_ino)
        self.assertEqual((info.st_dev, info.st_ino), self.identity)
        return fd

    def run_fake(self, args, **kwargs):
        self.calls.append(args[0])
        if args[0] == "findmnt":
            return SimpleNamespace(stdout="ext4\n")
        # 绝不调用 subprocess 或真实文件格式化工具。fd 必须指向本轮临时文件。
        self.assertIn(args[0], ("fallocate", "mkswap"))
        fd = self.descriptor(args[-1])
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, b"0" * 1024 if args[0] == "fallocate" else b"FAKE SWAP SIGNATURE")
        if args[0] == "fallocate" and self.after_fallocate:
            self.after_fallocate()
        return SimpleNamespace(stdout="")

    def activate_fake(self, descriptor_path):
        # 用假 /proc/swaps 表示活动状态，连 Linux root 测试也不调用 libc.swapon。
        self.descriptor(descriptor_path)
        self.activations.append(descriptor_path)
        self.proc_swaps.write_text("Filename Type Size Used Priority\n" +
                                   descriptor_path + " file 1024 0 -2\n", "utf-8")

    def write_fake(self, path, body, **metadata):
        path = Path(path)
        self.assertTrue(path.resolve().is_relative_to(self.root.resolve()))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return True

    def allocator(self):
        return tune.SwapAllocator(self.deployment, activator=self.activate_fake)

    def test_fstab_edit_during_backup_is_preserved_with_active_swap(self):
        administrator = b"# administrator\nUUID=data /srv/data ext4 defaults 0 2\n"

        def change_during_backup(path, body, **metadata):
            if Path(path).name == "fstab.backup":
                self.fstab.write_bytes(administrator)
            return self.write_fake(path, body, **metadata)

        with mock.patch.object(tune, "atomic_bytes", side_effect=change_during_backup):
            receipt = self.allocator().apply(self.plan, self.session)
        self.assertIs(receipt["persistent"], False)
        self.assertEqual(self.fstab.read_bytes(), administrator)
        self.assertTrue(self.swap.is_file())
        self.assertEqual(len(self.activations), 1)

    def test_changed_inode_stops_formatting_and_preserves_foreign_file(self):
        victim_info = self.victim.stat()
        changed = [False]
        original_lstat = Path.lstat

        def changed_lstat(path, *args, **kwargs):
            if changed[0] and path == self.swap:
                return victim_info
            return original_lstat(path, *args, **kwargs)

        # Windows 禁止 unlink 仍持有 fd 的文件；跨平台明确模拟路径已换 inode。
        self.after_fallocate = lambda: changed.__setitem__(0, True)
        with mock.patch.object(Path, "lstat", new=changed_lstat):
            with self.assertRaises(tune.TuneError):
                self.allocator().apply(self.plan, self.session)
        self.assertEqual(self.victim.read_bytes(), b"DUMMY DATA MUST REMAIN")
        self.assertNotIn("mkswap", self.calls)
        self.assertEqual(self.activations, [])
        self.assertTrue(self.swap.exists())

    @unittest.skipUnless(sys.platform == "linux", "真实持 fd 的 unlink/硬链接替换由 Linux 验证")
    def test_real_replacement_after_fallocate_preserves_victim(self):
        def replace_with_hardlink():
            # 仅替换本轮临时路径；新目标也必须位于同一临时 root。
            self.assertTrue(self.swap.resolve().is_relative_to(self.root.resolve()))
            self.assertTrue(self.victim.resolve().is_relative_to(self.root.resolve()))
            self.swap.unlink()
            os.link(self.victim, self.swap)

        self.after_fallocate = replace_with_hardlink
        with self.assertRaises(tune.TuneError):
            self.allocator().apply(self.plan, self.session)
        self.assertEqual(self.victim.read_bytes(), b"DUMMY DATA MUST REMAIN")
        self.assertNotIn("mkswap", self.calls)
        self.assertEqual(self.activations, [])
        self.assertEqual(self.swap.stat().st_ino, self.victim.stat().st_ino)

    def test_default_activator_rejects_fake_root_before_any_creation(self):
        # 即使在 Linux/root 权限下，临时 root 也不能触发真实系统 Swap。
        # CDLL 被额外封锁，让测试回归失败时也不会调用到宿主机内核。
        with mock.patch.object(tune.sys, "platform", "linux"), \
                mock.patch.object(tune.os, "geteuid", return_value=0, create=True):
            with self.assertRaises(tune.TuneError):
                tune.SwapAllocator(self.deployment).apply(self.plan, self.session)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.swap.parent.exists())


class BufferBudgetConcurrencyReview(unittest.TestCase):
    def assert_maxima_preserved(self, state, plan):
        fallback = tune.NetworkTuner.fallback_candidate(state, plan, "cubic")
        for key in ("net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem", "net.core.rmem_max", "net.core.wmem_max"):
            with self.subTest(key=key):
                self.assertEqual(plan["candidate"][key], state["sysctl"][key])
                self.assertEqual(fallback[key], state["sysctl"][key])

    def make_plan(self, state):
        measurements = [fixture.make_result(fixture.make_case("ping"), rtt=223)]
        capacities = {"vps_mbps": 1000, "down_mbps": 1000, "up_mbps": 200}
        return tune.buffer_plan(state, measurements, capacities, 10)

    def test_zero_pool_does_not_expand_any_maximum_in_candidate_or_fallback(self):
        state = fixture.baseline(memory=128 * tune.MiB)
        state["memory"]["mem_available"] = 32 * tune.MiB
        state["sysctl"].update({"net.ipv4.tcp_rmem": "4096 131072 262144",
                                 "net.ipv4.tcp_wmem": "4096 16384 262144"})
        plan = self.make_plan(state)
        self.assertEqual(plan["socket_pool_budget_bytes"], 0)
        self.assertEqual(plan["memory_cap_bytes"], 0)
        self.assert_maxima_preserved(state, plan)

    def test_preserved_oversized_tcp_maximum_cannot_expand_core_maximum(self):
        # 保留旧 TCP 上限不是扩大 SO_RCVBUF/SO_SNDBUF 预算的依据；两种候选一致。
        for core_mib in (8, 128):
            with self.subTest(core_mib=core_mib):
                state = copy.deepcopy(fixture.baseline())
                state["sysctl"].update({"net.ipv4.tcp_rmem": "4096 131072 33554432",
                                         "net.ipv4.tcp_wmem": "4096 16384 67108864",
                                         "net.core.rmem_max": str(core_mib * tune.MiB),
                                         "net.core.wmem_max": str(core_mib * tune.MiB)})
                plan = self.make_plan(state)
                self.assertLess(plan["memory_cap_bytes"], 32 * tune.MiB)
                self.assert_maxima_preserved(state, plan)


if __name__ == "__main__":
    unittest.main()
