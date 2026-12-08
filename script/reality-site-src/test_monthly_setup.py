#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""月度安装与 S-UI 接线回归：真实本地文件、模拟 API/systemd，不连接 VPS。

Windows 仅模拟 POSIX 文件模式和目录 fsync；Linux root 则使用真实私有文件
写入器。日期/账本/用户更新逻辑在两种平台都执行同一份正式 helper。
"""

import contextlib
import copy
from dataclasses import asdict
import datetime
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import manager as m
import test_monthly as monthly


class PanelAPI(monthly.FakeAPI):
    def settings(self):
        return dict(super().settings(), webPort="2095", webPath="/private-panel/")


@unittest.skipUnless(os.name != "posix" or os.geteuid() == 0,
                     "Linux installation fixtures require root private files; run these with sudo in CI")
class MonthlySetupTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.temp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.paths = m.Paths(Path(self.temp))
        self.calls = []
        self.factories = []
        self.enabled = False
        self.locked = False
        self.fail_enable = False
        self.fail_disable = False
        self.execute_catchup = False
        self.catchup_results = []
        self.prompts = []
        self.now = monthly.instant("2026-12-07T18:00:00+08:00")
        self.secret = "monthly-test-token-not-a-production-secret"
        self.api = PanelAPI([monthly.client(autoReset=True, delayStart=True), monthly.client(2)])
        self.module = monthly.m
        binary = Path(self.temp) / "sui"
        binary.write_text("fixture, never executed", "utf-8")
        database = Path(self.temp) / "database" / "s-ui.db"
        database.parent.mkdir()
        database.write_text("fixture, never opened", "utf-8")
        self.service = m.SuiService("custom-sui.service", binary, database.parent, database, 77)
        m.write(self.paths.at("/usr/share/zoneinfo/UTC"), "fixture tzdata check")
        self.deployment = m.Deployment(self.paths, runner=self.runner)
        self.binder = m.SuiBinder(self.deployment)
        self.binder.discover_service = lambda value: self.service
        self.binder.local_addresses = lambda: {"127.0.0.1", "::1"}
        self.binder.listeners = lambda service, endpoints: None
        self.manager = m.SuiMonthlyManager(self.deployment, binder=self.binder,
                                            module=self.module, clock=lambda: self.now)
        self.manager.lock = self.lock
        self.args = SimpleNamespace(sui_service=None, sui_url="http://panel.example.com:2095/private-panel/",
            sui_connect="127.0.0.1", sui_token_file=None, sui_ca_file=None, sui_api_insecure=False,
            sui_client_ids="1", sui_first_reset="2026-12-20T00:00:00", sui_timezone="Asia/Shanghai",
            sui_anchor_day=20, sui_reenable="yes", sui_new_plan=False)
        self.settings = m.Settings(domain="files.example.com")
        self.output = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(patch.dict(os.environ, {"SUI_API_TOKEN": self.secret}))
        self.stack.enter_context(patch.object(m, "ask", side_effect=self.answer))
        self.stack.enter_context(patch.object(self.module, "API", self.api_factory))
        if os.name != "posix":
            original_private = m.SuiMonthlyManager.private

            def windows_private(path):
                # NTFS 不表达 POSIX 0600；只替换 mode 解释，保留类型、软链接、
                # 路径、所有权及硬链接检查。真实权限测试由 helper 的 Linux 用例覆盖。
                with patch.object(m.stat, "S_IMODE", return_value=0o600):
                    original_private(path)

            self.stack.enter_context(patch.object(m.SuiMonthlyManager, "private", staticmethod(windows_private)))
            self.stack.enter_context(patch.object(self.module, "write_private_json", m.save_json))
            self.stack.enter_context(patch.object(self.manager, "durable_token",
                side_effect=lambda value: m.write(self.paths.sui_monthly_token, value + "\n", 0o600)))

    def answer(self, prompt, default=""):
        # 只有最终 y/n 确认才回答 y；不能把 y 当成用户 ID、日期或时区。
        self.prompts.append((prompt, default))
        if "y/n" in prompt:
            return "y"
        return default

    @contextlib.contextmanager
    def lock(self):
        self.assertFalse(self.locked)
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def api_factory(self, endpoint, token, **kwargs):
        self.factories.append((copy.deepcopy(endpoint), token, kwargs))
        return self.api

    def runner(self, args, **kwargs):
        args = list(map(str, args))
        self.calls.append((args, self.locked))
        code = 0
        if args[:3] in (["systemctl", "is-enabled", "--quiet"], ["systemctl", "is-active", "--quiet"]):
            code = 0 if args[-1] == self.manager.TIMER and self.enabled else 3
        elif args[:3] == ["systemctl", "enable", "--now"]:
            self.enabled = True
            if self.fail_enable:
                self.fail_enable = False
                raise OSError("timer install response lost")
        elif args[:3] == ["systemctl", "disable", "--now"]:
            if self.fail_disable:
                raise OSError("systemctl unavailable")
            self.enabled = False
        elif args[:3] == ["systemctl", "start", "--no-block"]:
            self.assertFalse(self.locked, "catch-up must be scheduled after releasing flock")
            if self.execute_catchup:
                config = self.manager.existing()
                state = self.manager.existing_state(config)
                result = self.module.run_due(config, self.api, state, now=self.now,
                    persist=lambda value: m.save_json(self.paths.sui_monthly_state, value))
                self.catchup_results.append(result)
                self.assertFalse(result["errors"])
        if kwargs.get("check", True) and code:
            raise RuntimeError("simulated nonzero systemd command")
        return subprocess.CompletedProcess(args, code, "", "")

    def install(self):
        self.manager.setup(self.settings, self.args)

    def clear_plan_args(self):
        for key in ("sui_client_ids", "sui_first_reset", "sui_timezone", "sui_anchor_day", "sui_reenable"):
            setattr(self.args, key, None)

    def seed(self, *, state=None, enabled=True, ca=None):
        config = self.module.validate_config(monthly.config(owner="reality-site-setup", service=self.service.unit))
        if ca:
            config["endpoint"]["ca_file"] = ca
            config = self.module.validate_config(config)
        state = state or self.module.initial_state(config)
        m.save_json(self.paths.sui_monthly_config, config)
        m.save_json(self.paths.sui_monthly_state, state)
        m.save_json(self.paths.sui_monthly_receipt, {"owner": "reality-site-setup", "service": self.service.unit,
            "binary": str(self.service.binary), "db_folder": str(self.service.db_folder),
            "endpoint": config["endpoint"]})
        m.write(self.paths.sui_monthly_token, "old-test-token\n", 0o600)
        for path in (self.paths.sui_monthly_helper, self.paths.sui_monthly_service, self.paths.sui_monthly_timer):
            m.write(path, m.MARKER + "\nfixture owned file\n")
        self.enabled = enabled
        self.api.data[1].update(autoReset=False, delayStart=False)
        return config, state

    def due_state(self, config, *, pending=False):
        state = self.module.initial_state(config)
        self.api.data[1].update(autoReset=False, delayStart=False)
        if pending:
            self.api.behavior[1] = "fail_before"
        self.module.run_due(config, self.api, state,
                            now=monthly.instant("2026-12-20T00:00:00+08:00"))
        self.api.behavior.clear()
        self.api.saves.clear()
        return state

    def catchups(self):
        return [args for args, locked in self.calls if args[:3] == ["systemctl", "start", "--no-block"]]

    def test_fresh_install_preserves_expiry_counters_and_unselected_user(self):
        before = copy.deepcopy(self.api.data)
        self.execute_catchup = True  # 开机补查即使被立即调度，首日前仍不清零。
        self.install()
        self.assertEqual(self.api.data[2], before[2])
        for key in ("expiry", "up", "down", "totalUp", "totalDown", "enable", "config", "links", "volume"):
            self.assertEqual(self.api.data[1][key], before[1][key], key)
        self.assertFalse(self.api.data[1]["autoReset"])
        self.assertFalse(self.api.data[1]["delayStart"])
        self.assertEqual([(item["id"], item["up"], item["down"]) for item in self.api.saves], [(1, 1, 0)])
        self.assertEqual(self.paths.sui_monthly_token.read_text("utf-8"), self.secret + "\n")
        for path in (self.paths.sui_monthly_config, self.paths.sui_monthly_state,
                     self.paths.sui_monthly_receipt, self.paths.sui_monthly_service, self.paths.sui_monthly_timer):
            self.assertNotIn(self.secret, path.read_text("utf-8"))
        self.assertNotIn(self.secret, self.output.getvalue())
        self.assertTrue(self.enabled)
        self.assertEqual(len(self.catchups()), 1)
        self.assertEqual(len(self.catchup_results), 1)
        self.assertIsNone(self.catchup_results[0]["due"])
        self.assertEqual(self.catchup_results[0]["state"]["clients"], {})
        self.assertIn("已安排一次锁外账本补查", self.output.getvalue())
        self.assertTrue(any(args[:3] == ["systemctl", "enable", "--now"] and locked
                            for args, locked in self.calls))
        self.assertIn("--wait-lock 30", self.paths.sui_monthly_service.read_text("utf-8"))

    def test_expiry_zero_or_different_paid_boundary_fails_before_changes(self):
        for expiry in (0, self.api.data[1]["expiry"] + 86400):
            with self.subTest(expiry=expiry):
                self.api.data[1]["expiry"] = expiry
                with self.assertRaisesRegex(RuntimeError, "expiry"):
                    self.install()
                self.assertEqual(self.api.saves, [])
                self.assertFalse(self.paths.sui_monthly_config.exists())

    def test_past_first_boundary_is_not_retroactive_install(self):
        self.now = monthly.instant("2026-12-20T00:00:00+08:00")
        with self.assertRaisesRegex(RuntimeError, "尚未来到"):
            self.install()
        self.assertEqual(self.api.saves, [])

    def test_orphan_private_file_is_preserved_and_not_adopted(self):
        m.write(self.paths.sui_monthly_token, "unrelated-private-token", 0o600)
        with self.assertRaisesRegex(RuntimeError, "没有本脚本"):
            self.install()
        self.assertEqual(self.paths.sui_monthly_token.read_text("utf-8"), "unrelated-private-token")
        self.assertEqual(self.factories, [])

    def test_symlink_config_is_rejected_before_api(self):
        target = Path(self.temp) / "outside.json"
        target.write_text("{}", "utf-8")
        self.paths.sui_monthly_config.parent.mkdir(parents=True)
        try:
            self.paths.sui_monthly_config.symlink_to(target)
        except OSError:
            self.skipTest("platform does not grant symlink creation")
        with self.assertRaises(RuntimeError):
            self.install()
        self.assertEqual(self.factories, [])
        self.assertEqual(target.read_text("utf-8"), "{}")

    def test_existing_empty_ledger_is_never_initialized(self):
        config, state = self.seed()
        m.save_json(self.paths.sui_monthly_state, {})
        self.clear_plan_args()
        with self.assertRaisesRegex(RuntimeError, "账本为空"):
            self.install()
        self.assertEqual(m.read_json(self.paths.sui_monthly_state), {})
        self.assertEqual(self.factories, [])
        self.assertEqual(self.catchups(), [])

    def test_existing_missing_ledger_is_never_created(self):
        self.seed()
        self.paths.sui_monthly_state.unlink()
        self.clear_plan_args()
        with self.assertRaises(RuntimeError):
            self.install()
        self.assertFalse(self.paths.sui_monthly_state.exists())
        self.assertEqual(self.factories, [])

    def test_refresh_preserves_complete_and_pending_ledger(self):
        for pending in (False, True):
            with self.subTest(pending=pending):
                config, _ = self.seed()
                state = self.due_state(config, pending=pending)
                self.seed(state=state)
                before = copy.deepcopy(state)
                self.clear_plan_args()
                self.args.sui_client_ids = "1"  # 此用例只测试旧用户账本，显式选择旧子集。
                self.install()
                self.assertEqual(m.read_json(self.paths.sui_monthly_state), before)
                self.assertEqual(self.api.saves, [])
                self.assertEqual(m.read_json(self.paths.sui_monthly_config)["first_reset"], config["first_reset"])

    def test_pending_request_blocks_replacement_without_losing_ledger(self):
        config, _ = self.seed()
        state = self.due_state(config, pending=True)
        self.seed(state=state)
        self.args.sui_new_plan = True
        with self.assertRaisesRegex(RuntimeError, "未决"):
            self.install()
        self.assertEqual(m.read_json(self.paths.sui_monthly_state), state)
        self.assertEqual(self.api.saves, [])

    def test_paused_refresh_does_not_enable_or_catch_up(self):
        self.seed(enabled=False)
        self.clear_plan_args()
        self.install()
        self.assertFalse(self.enabled)
        self.assertEqual(self.catchups(), [])
        self.assertFalse(any(args[:2] == ["systemctl", "enable"] for args, locked in self.calls))
        self.assertIn("保留停用", self.output.getvalue())

    def test_replacement_preserves_paused_state_and_inherited_ca(self):
        config, state = self.seed(enabled=False, ca="/etc/s-ui/old-ca.pem")
        self.args.sui_new_plan = True
        # Windows 对 inherited Linux CA 仅模拟 Path.resolve，不改变其他真实文件。
        original_resolve = Path.resolve

        def resolve(path, *args, **kwargs):
            if path.as_posix() == "/etc/s-ui/old-ca.pem":
                from pathlib import PurePosixPath
                return PurePosixPath(path.as_posix())
            return original_resolve(path, *args, **kwargs)

        with patch.object(m, "ask", return_value="y"), patch.object(Path, "resolve", resolve):
            self.install()
        self.assertEqual(m.read_json(self.paths.sui_monthly_config)["endpoint"]["ca_file"], "/etc/s-ui/old-ca.pem")
        self.assertEqual(self.factories[0][2]["ca_file"], "/etc/s-ui/old-ca.pem")
        self.assertFalse(self.enabled)
        self.assertEqual(self.catchups(), [])

    def test_timer_install_failure_rolls_back_only_flags_and_preserves_concurrent_traffic(self):
        original = copy.deepcopy(self.api.data[1])

        def traffic(desired):
            self.api.data[1]["up"] += 10
            self.api.data[1]["down"] += 20

        self.api.before_save = traffic
        self.fail_enable = True
        with self.assertRaises(OSError):
            self.install()
        current = self.api.data[1]
        for key in ("autoReset", "delayStart", "expiry", "config", "links", "volume", "totalUp", "totalDown"):
            self.assertEqual(current[key], original[key], key)
        self.assertGreater(current["up"], original["up"])
        self.assertGreater(current["down"], original["down"])
        self.assertTrue(all(item["up"] == 1 and item["down"] == 0 for item in self.api.saves))
        self.assertFalse(self.paths.sui_monthly_config.exists())
        self.assertFalse(self.enabled)
        self.assertEqual(self.catchups(), [])

    def test_rollback_flags_checks_host_before_any_post(self):
        original = copy.deepcopy(self.api.data[1])
        self.api.data[1].update(autoReset=False, delayStart=False)
        self.api.inbound_data[7]["addrs"] = []
        config = self.module.validate_config(monthly.config(owner="reality-site-setup", service=self.service.unit))
        failed = self.manager.rollback_flags(self.api, [original], config)
        self.assertEqual(failed, [1])
        self.assertEqual(self.api.saves, [])

    def test_guard_schedules_once_after_lock_even_after_action_rollback(self):
        self.seed()
        with self.assertRaisesRegex(RuntimeError, "action failed"):
            with self.manager.guard_existing():
                self.assertTrue(self.locked)
                raise RuntimeError("action failed")
        self.assertEqual(len(self.catchups()), 1)

    def test_quiet_guard_executes_real_future_catchup_after_release_without_api_changes(self):
        config, state = self.seed()
        before = copy.deepcopy(self.api.data)
        self.execute_catchup = True
        # 不只 mock 调度：runner 实际读取正式计划和账本并执行 run_due，
        # 静默仍在释放锁后补查；首日前不得清零或延期任何用户。
        with self.manager.guard_existing(announce=False):
            self.assertTrue(self.locked)
            self.assertEqual(self.catchups(), [])
        self.assertFalse(self.locked)
        self.assertEqual(len(self.catchups()), 1)
        self.assertEqual(len(self.catchup_results), 1)
        self.assertIsNone(self.catchup_results[0]["due"])
        self.assertEqual(self.catchup_results[0]["changed"], [])
        self.assertEqual(self.catchup_results[0]["errors"], [])
        self.assertEqual(self.api.saves, [])
        self.assertEqual(self.api.data, before)
        self.assertEqual(self.manager.existing_state(config), state)
        self.assertEqual(self.output.getvalue(), "")

    def test_guard_preserves_already_paused_timer(self):
        self.seed(enabled=False)
        with self.manager.guard_existing():
            pass
        self.assertEqual(self.catchups(), [])
        self.assertFalse(self.enabled)

    def test_timer_stopped_during_guard_is_not_resumed_by_catchup(self):
        self.seed()
        with self.manager.guard_existing():
            self.enabled = False  # 模拟操作者在另一终端显式停用。
        self.assertEqual(self.catchups(), [])
        self.assertFalse(any(args[:2] == ["systemctl", "enable"] for args, locked in self.calls))

    def test_recovery_sync_failure_and_disable_oserror_never_escape_or_schedule(self):
        self.seed()
        self.fail_disable = True
        with self.manager.guard_existing(), patch.object(self.manager, "sync_endpoint", side_effect=OSError("disk error")):
            self.manager.sync_after_recovery(self.service,
                m.sui_url(self.args.sui_url, "127.0.0.1"), token=self.secret)
        self.assertEqual(self.catchups(), [])
        self.assertIn("未能停用", self.output.getvalue())
        self.assertTrue(self.deployment.sui_monthly_sync_failed)

    def test_inconsistent_receipt_blocks_post_lock_check_without_rolling_back(self):
        for announce in (True, False):
            with self.subTest(announce=announce):
                self.seed()
                previous_output = len(self.output.getvalue())
                with self.manager.guard_existing(announce=announce):
                    receipt = m.read_json(self.paths.sui_monthly_receipt)
                    receipt["endpoint"]["port"] = 4444
                    m.save_json(self.paths.sui_monthly_receipt, receipt)
                self.assertEqual(self.catchups(), [])
                output = self.output.getvalue()[previous_output:]
                if announce:
                    self.assertIn("未能安排", output)
                else:
                    self.assertEqual(output, "")

    def test_new_certificate_clears_old_ca_and_preserves_public_host_and_ledger(self):
        config, _ = self.seed(ca="/etc/s-ui/old-ca.pem")
        state = self.due_state(config, pending=True)
        self.seed(state=state, ca="/etc/s-ui/old-ca.pem")
        before = copy.deepcopy(self.api.data)
        with self.manager.guard_existing(announce=False):
            self.manager.sync_endpoint(self.service,
                m.sui_url("https://127.0.0.1:3095/next-panel/", "127.0.0.1"),
                token=self.secret, replace_ca=True, announce=False)
        updated = m.read_json(self.paths.sui_monthly_config)
        self.assertNotIn("ca_file", updated["endpoint"])
        self.assertEqual(updated["endpoint"]["host"], config["endpoint"]["host"])
        self.assertEqual(updated["endpoint"]["path"], "/next-panel/")
        updated_state = self.manager.existing_state(updated)
        self.assertEqual(updated_state["clients"], state["clients"])
        self.assertNotEqual(updated_state["plan_hash"], state["plan_hash"])
        self.assertEqual(updated["first_reset"], config["first_reset"])
        self.assertEqual(m.read_json(self.paths.sui_monthly_receipt)["endpoint"], updated["endpoint"])
        self.assertEqual(self.api.data, before)
        self.assertEqual(self.api.saves, [])
        self.assertEqual(len(self.catchups()), 1)
        self.assertEqual(self.output.getvalue(), "")

    def test_panel_endpoint_sync_preserves_ca_complete_ledger_and_paused_timer(self):
        config, _ = self.seed(enabled=False, ca="/etc/s-ui/old-ca.pem")
        state = self.due_state(config)
        self.seed(state=state, enabled=False, ca="/etc/s-ui/old-ca.pem")
        before = copy.deepcopy(self.api.data)
        with self.manager.guard_existing(announce=False):
            self.manager.sync_endpoint(self.service,
                m.sui_url("https://127.0.0.1:2095/private-panel/", "127.0.0.1"),
                token=self.secret, announce=False)
        updated = m.read_json(self.paths.sui_monthly_config)
        self.assertEqual(updated["endpoint"]["ca_file"], "/etc/s-ui/old-ca.pem")
        self.assertEqual(updated["endpoint"]["host"], config["endpoint"]["host"])
        updated_state = self.manager.existing_state(updated)
        self.assertEqual(updated_state["clients"], state["clients"])
        self.assertNotEqual(updated_state["plan_hash"], state["plan_hash"])
        self.assertEqual(updated["first_reset"], config["first_reset"])
        self.assertEqual(m.read_json(self.paths.sui_monthly_receipt)["endpoint"], updated["endpoint"])
        self.assertEqual(self.api.data, before)
        self.assertEqual(self.api.saves, [])
        self.assertEqual(self.catchups(), [])
        self.assertEqual(self.output.getvalue(), "")

    def test_token_refresh_catches_only_latest_period_once(self):
        config, _ = self.seed()
        self.clear_plan_args()
        self.args.sui_client_ids = "1"  # 不把令牌刷新用例变成扩展到第二个用户的计划。
        self.now = monthly.instant("2027-01-25T12:00:00+08:00")
        self.execute_catchup = True
        self.install()
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(self.api.saves[0]["expiry"],
                         int(monthly.instant("2027-02-20T00:00:00+08:00").timestamp()))
        self.assertEqual(self.api.saves[0]["up"], 0)
        self.assertEqual(self.api.saves[0]["down"], 0)
        self.install()
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(len(self.catchups()), 2)


@unittest.skipUnless(os.name == "posix" and shutil.which("systemd-analyze"),
                     "requires Linux systemd-analyze for real calendar parsing")
class NativeCalendarTests(unittest.TestCase):
    def test_short_month_calendar_runs_on_the_expected_local_boundary(self):
        # 真正调用 systemd 日历解析器，防止纯 Python 月末计算通过而 unit 语法错误。
        # 29/30 的两条 calendar 取最近事件，31 使用每月最后一天。
        for year in (2027, 2028):
            for zone in ("Asia/Shanghai", "UTC"):
                for day in (20, 29, 30, 31):
                    with self.subTest(year=year, zone=zone, day=day):
                        config = monthly.config(timezone=zone, anchor_day=day,
                            first_reset=f"2026-12-{day:02d}T00:00:00")
                        values = m.monthly_calendars(config, monthly.m)
                        observed = []
                        for value in values:
                            result = subprocess.run(["systemd-analyze", "calendar",
                                "--base-time=" + f"{year}-02-01 00:00:00 {zone}", value],
                                check=True, capture_output=True, text=True,
                                env=dict(os.environ, LC_ALL="C", TZ=zone), timeout=10)
                            match = re.search(r"Next elapse:\s+\w+\s+(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})",
                                              result.stdout)
                            self.assertIsNotNone(match, result.stdout)
                            observed.append(match.group(1) + "T" + match.group(2))
                        expected_day = min(day, 29 if year == 2028 else 28)
                        self.assertEqual(min(observed), f"{year}-02-{expected_day:02d}T00:00:00")


if __name__ == "__main__":
    unittest.main()
