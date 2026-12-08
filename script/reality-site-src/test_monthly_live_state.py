#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""月度菜单实时状态回归：模拟 S-UI、systemd 和操作者确认，不连接 VPS。

重点验证已保存计划与实际用户不一致时的同步，以及配置取消、读取失败、
确认期间竞争不会误清流量。文件和安装回滚使用真实临时目录；Windows
仅沿用安装夹具的 POSIX 权限兼容层，不替换正式日历或账本算法。
"""

import copy
import os
import unittest
from unittest.mock import patch

import manager as m
import test_monthly as monthly
import test_monthly_setup as fixtures


@unittest.skipUnless(os.name != "posix" or os.geteuid() == 0,
                     "Linux installation fixtures require root private files; run these with sudo in CI")
class MonthlyLiveStateTests(unittest.TestCase):
    # 复用安装环境的方法，不继承其中的测试类，避免完整发现时重复执行旧用例。
    setUp = fixtures.MonthlySetupTests.setUp
    answer = fixtures.MonthlySetupTests.answer
    lock = fixtures.MonthlySetupTests.lock
    api_factory = fixtures.MonthlySetupTests.api_factory
    runner = fixtures.MonthlySetupTests.runner
    install = fixtures.MonthlySetupTests.install
    clear_plan_args = fixtures.MonthlySetupTests.clear_plan_args
    seed = fixtures.MonthlySetupTests.seed
    due_state = fixtures.MonthlySetupTests.due_state
    catchups = fixtures.MonthlySetupTests.catchups

    def seed_plan(self, *, state=None, enabled=True, **changes):
        """建立有回执的旧计划；明确传入的完整账本不能被空账本替代。"""
        self.seed(enabled=enabled)
        config = self.module.validate_config(monthly.config(
            owner="reality-site-setup", service=self.service.unit, **changes))
        state = self.module.initial_state(config) if state is None else state
        m.save_json(self.paths.sui_monthly_config, config)
        m.save_json(self.paths.sui_monthly_state, state)
        receipt = m.read_json(self.paths.sui_monthly_receipt)
        receipt["endpoint"] = config["endpoint"]
        m.save_json(self.paths.sui_monthly_receipt, receipt)
        self.clear_plan_args()
        # 日历/账本用例明确保留所测的旧子集；真正测试“回车全选”的用例
        # 会显式设为 None，不能用旧夹具默认值掩盖新的交互选择语义。
        self.args.sui_client_ids = ",".join(map(str, config["client_ids"]))
        return config, state

    def files_before(self):
        """同时比较计划、令牌、账本、回执和 unit，不能只检查用户 POST。"""
        return {path: path.read_bytes() for path in (
            self.paths.sui_monthly_config, self.paths.sui_monthly_state,
            self.paths.sui_monthly_token, self.paths.sui_monthly_receipt,
            self.paths.sui_monthly_helper, self.paths.sui_monthly_service,
            self.paths.sui_monthly_timer)}

    def assert_no_write_or_catchup(self, previous):
        for path, content in previous.items():
            self.assertEqual(path.read_bytes(), content, str(path))
        self.assertEqual(self.api.saves, [])
        self.assertEqual(self.catchups(), [])

    def test_deleted_old_id_enter_selects_live_list_but_selection_alone_does_not_write(self):
        config, _ = self.seed_plan(anchor_day=26, first_reset="2026-12-26T00:00:00")
        self.api.data = {2: monthly.client(2, enable=False,
            expiry=int(monthly.instant("2026-12-07T00:00:00+08:00").timestamp()))}
        self.args.sui_client_ids = None
        previous = self.files_before()
        ids, selected = self.manager.current_selection(self.args, self.api, config)
        self.assertEqual(ids, [2])
        self.assertEqual([row["id"] for row in selected], [2])
        self.assert_no_write_or_catchup(previous)
        self.assertIn("旧计划用户已不在当前面板中：1", self.output.getvalue())
        self.assertIn("2: user-2", self.output.getvalue())
        selection = [default for prompt, default in self.prompts if prompt.startswith("选择用户 ID")]
        self.assertEqual(selection, ["2"])

    def test_enter_selects_all_current_users_including_new_user_and_explicit_subset_remains_valid(self):
        config, _ = self.seed_plan()
        self.api.data[3] = monthly.client(3, name="新用户")
        self.args.sui_client_ids = None
        previous = self.files_before()
        with patch.object(m, "ask", return_value=""):
            ids, selected = self.manager.current_selection(self.args, self.api, config)
        self.assertEqual(ids, [1, 2, 3])
        self.assertEqual([row["id"] for row in selected], [1, 2, 3])
        self.args.sui_client_ids = "3,1"
        ids, _ = self.manager.current_selection(self.args, self.api, config)
        self.assertEqual(ids, [1, 3])
        self.assert_no_write_or_catchup(previous)

    def test_explicit_new_id_repairs_today_boundary_and_catches_up_only_once(self):
        _, state = self.seed_plan(anchor_day=26, first_reset="2026-12-26T00:00:00",
                                  reenable_disabled=True)
        state["audit_extension"] = {"retain": "old complete ledger"}
        m.save_json(self.paths.sui_monthly_state, state)
        self.api.data = {2: monthly.client(2, name="当前用户", enable=False, volume=1024 ** 4,
            expiry=int(monthly.instant("2026-12-07T00:00:00+08:00").timestamp()))}
        self.args.sui_client_ids = "2"  # 财务计划的新用户必须由操作者明确选择。
        self.execute_catchup = True
        self.install()
        config = self.manager.existing()
        saved = self.manager.existing_state(config)
        self.assertEqual(config["client_ids"], [2])
        self.assertEqual(config["first_reset"], "2026-12-07T00:00:00")
        self.assertEqual(config["anchor_day"], 7)
        self.assertEqual(saved["audit_extension"], state["audit_extension"])
        self.assertEqual(saved["clients"]["2"]["status"], "complete")
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual((self.api.saves[0]["up"], self.api.saves[0]["down"]), (0, 0))
        self.assertEqual(self.api.data[2]["expiry"],
            int(monthly.instant("2027-01-07T00:00:00+08:00").timestamp()))
        self.assertTrue(self.api.data[2]["enable"])
        self.assertEqual(self.api.data[2]["volume"], 1024 ** 4)
        # 第二次配置读取最新名字、额度和已产生的新流量，完成账本阻止重复清零。
        self.api.data[2].update(name="再次修改后的用户", volume=2 * 1024 ** 4, up=321, down=654)
        current = copy.deepcopy(self.api.data[2])
        self.clear_plan_args()
        self.install()
        self.assertEqual(self.api.data[2], current)
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(len(self.catchups()), 2)
        self.assertEqual(self.manager.existing()["first_reset"], config["first_reset"])
        self.assertIn("再次修改后的用户", self.output.getvalue())
        self.assertIn("额度 2048 GiB", self.output.getvalue())
        self.assertNotIn(self.secret, self.output.getvalue())

    def test_verified_noop_keeps_all_files_and_backups_but_checks_after_unlock(self):
        self.install()
        self.clear_plan_args()
        self.args.sui_client_ids = "1"
        previous = self.files_before()
        backups = sorted(path.name for path in self.paths.backups.iterdir())
        self.api.saves.clear()
        self.calls.clear()
        with patch.object(m, "Snapshot", side_effect=AssertionError("无变化不建原生快照")), \
                patch.object(m, "begin_sui_operation", side_effect=AssertionError("无变化不建历史")):
            self.install()
        for path, content in previous.items():
            self.assertEqual(path.read_bytes(), content, str(path))
        self.assertEqual(sorted(path.name for path in self.paths.backups.iterdir()), backups)
        self.assertEqual(self.api.saves, [])
        self.assertEqual(len(self.catchups()), 1)
        self.assertTrue(self.enabled)
        self.assertFalse(any(args[:2] in (["systemctl", "enable"], ["systemctl", "disable"])
                             for args, _ in self.calls))

    def test_noop_review_drift_stops_without_history_write_or_catchup(self):
        self.install()
        self.clear_plan_args()
        self.args.sui_client_ids = "1"
        previous = self.files_before()
        self.api.saves.clear()
        self.calls.clear()

        def confirm(prompt):
            self.api.data[1]["expiry"] = int(monthly.instant("2027-01-21T00:00:00+08:00").timestamp())
            return True

        with patch.object(m, "confirm_yes_no", side_effect=confirm), \
                patch.object(m, "Snapshot", side_effect=AssertionError("漂移不建原生快照")), \
                patch.object(m, "begin_sui_operation", side_effect=AssertionError("漂移不建历史")):
            with self.assertRaisesRegex(RuntimeError, "确认期间用户实际到期或原生开关改变"):
                self.install()
        self.assert_no_write_or_catchup(previous)
        self.assertEqual(self.api.data[1]["expiry"],
                         int(monthly.instant("2027-01-21T00:00:00+08:00").timestamp()))

    def test_elapsed_repair_keeps_paused_timer_and_disabled_user(self):
        self.seed_plan(enabled=False, anchor_day=26, first_reset="2026-12-26T00:00:00",
                       reenable_disabled=True)
        self.api.data = {2: monthly.client(2, enable=False,
            expiry=int(monthly.instant("2026-12-07T00:00:00+08:00").timestamp()))}
        current = copy.deepcopy(self.api.data)
        self.args.sui_client_ids = "2"
        self.execute_catchup = True
        self.install()
        self.assertEqual(self.manager.existing()["anchor_day"], 7)
        self.assertFalse(self.enabled)
        self.assertEqual(self.catchups(), [])
        self.assertEqual(self.api.saves, [])
        self.assertEqual(self.api.data, current)

    def test_first_install_still_rejects_today_elapsed_boundary(self):
        self.clear_plan_args()
        self.args.sui_client_ids = "1"
        self.api.data[1]["expiry"] = int(monthly.instant("2026-12-07T00:00:00+08:00").timestamp())
        current = copy.deepcopy(self.api.data)
        with self.assertRaisesRegex(RuntimeError, "尚未来到"):
            self.install()
        self.assertEqual(self.api.data, current)
        self.assertEqual(self.api.saves, [])
        self.assertEqual(self.catchups(), [])
        self.assertFalse(self.paths.sui_monthly_config.exists())

    def test_first_install_crossing_boundary_during_confirmation_is_rejected(self):
        # 原生开关全关时也必须检查“仍在未来”，不能靠 prepare 的副作用分支检查。
        self.api.data[1].update(autoReset=False, delayStart=False)
        current = copy.deepcopy(self.api.data)

        def crossing(prompt, default=""):
            if "确认以上所选用户和账单计划" in prompt:
                self.now = monthly.instant("2026-12-20T00:00:00+08:00")
            return self.answer(prompt, default)

        with patch.object(m, "ask", side_effect=crossing):
            with self.assertRaisesRegex(RuntimeError, "尚未来到|首次.*边界|首次.*时间"):
                self.install()
        self.assertEqual(self.api.data, current)
        self.assertEqual(self.api.saves, [])
        self.assertEqual(self.catchups(), [])
        self.assertFalse(self.paths.sui_monthly_config.exists())

    def test_actual_expiry_day_and_current_name_quota_are_synchronized(self):
        old, _ = self.seed_plan()
        self.api.data[1].update(name="实时用户名", volume=1024 ** 4,
            expiry=int(monthly.instant("2026-12-25T00:00:00+08:00").timestamp()), up=321, down=654)
        current = copy.deepcopy(self.api.data)
        self.execute_catchup = True
        self.install()
        config = self.manager.existing()
        self.assertEqual(config["anchor_day"], 25)
        self.assertEqual(config["first_reset"], "2026-12-25T00:00:00")
        self.assertNotEqual(config["first_reset"], old["first_reset"])
        self.assertEqual(self.api.data, current)
        self.assertEqual(self.api.saves, [])
        self.assertIsNone(self.catchup_results[0]["due"])
        self.assertIn("实时用户名", self.output.getvalue())
        self.assertIn("额度 1024 GiB", self.output.getvalue())
        self.assertIn("当前下一账单边界：2026-12-25", self.output.getvalue())
        self.assertIn("检测到用户选择或实际日期变化", self.output.getvalue())

    def test_completed_month_is_not_reset_again_when_day_moves_later(self):
        old, state = self.seed_plan(first_reset="2026-11-20T00:00:00")
        self.module.run_due(old, self.api, state, now=monthly.instant("2026-12-20T00:00:00+08:00"))
        record = copy.deepcopy(state["clients"]["1"])
        m.save_json(self.paths.sui_monthly_state, state)
        self.api.saves.clear()
        self.api.data[1].update(expiry=int(monthly.instant("2026-12-25T00:00:00+08:00").timestamp()),
                                up=321, down=654)
        current = copy.deepcopy(self.api.data)
        self.now = monthly.instant("2026-12-26T12:00:00+08:00")
        self.execute_catchup = True
        self.install()
        config = self.manager.existing()
        saved = self.manager.existing_state(config)
        self.assertEqual(config["anchor_day"], 25)
        self.assertEqual(saved["clients"]["1"], record)
        self.assertEqual(saved["completion_floor"]["1"], "2026-12")
        self.assertEqual(self.catchup_results[0]["skipped"], [1])
        self.assertEqual(self.api.data, current)
        self.assertEqual(self.api.saves, [])

    def test_pending_request_blocks_deleted_user_and_calendar_migration(self):
        for replace_id in (False, True):
            with self.subTest(replace_id=replace_id):
                old, _ = self.seed_plan()
                state = self.due_state(old, pending=True)
                m.save_json(self.paths.sui_monthly_state, state)
                if replace_id:
                    self.api.data = {2: monthly.client(2,
                        expiry=int(monthly.instant("2026-12-25T00:00:00+08:00").timestamp()))}
                    self.args.sui_client_ids = "2"
                else:
                    self.api.data[1]["expiry"] = int(monthly.instant("2026-12-25T00:00:00+08:00").timestamp())
                previous = self.files_before()
                with self.assertRaisesRegex(self.module.MonthlyError, "未决"):
                    self.install()
                self.assert_no_write_or_catchup(previous)
                # 下一个子用例恢复完整数据；不能靠夹具丢弃当前未决记录来通过断言。
                self.api.data = {1: monthly.client(), 2: monthly.client(2)}
                self.clear_plan_args()

    def test_pending_request_blocks_flags_enabled_during_confirmation(self):
        old, _ = self.seed_plan()
        state = self.due_state(old, pending=True)
        m.save_json(self.paths.sui_monthly_state, state)
        previous = self.files_before()

        def enable_native(prompt, default=""):
            if "确认以上所选用户和账单计划" in prompt:
                self.api.data[1].update(autoReset=True, delayStart=True)
            return self.answer(prompt, default)

        with patch.object(m, "ask", side_effect=enable_native):
            with self.assertRaisesRegex(RuntimeError, "确认期间.*未决"):
                self.install()
        self.assert_no_write_or_catchup(previous)
        self.assertTrue(self.api.data[1]["autoReset"])
        self.assertTrue(self.api.data[1]["delayStart"])

    def test_expiry_changed_during_confirmation_does_not_save_old_calendar(self):
        self.seed_plan()
        previous = self.files_before()
        expiry = int(monthly.instant("2026-12-25T00:00:00+08:00").timestamp())

        def change_expiry(prompt, default=""):
            if "确认以上所选用户和账单计划" in prompt:
                self.api.data[1]["expiry"] = expiry
            return self.answer(prompt, default)

        with patch.object(m, "ask", side_effect=change_expiry):
            with self.assertRaisesRegex(RuntimeError, "确认期间.*到期"):
                self.install()
        self.assert_no_write_or_catchup(previous)
        self.assertEqual(self.api.data[1]["expiry"], expiry)

    def test_name_quota_changed_during_confirmation_are_preserved_in_latest_write(self):
        self.seed_plan()
        self.api.data[1].update(autoReset=True, delayStart=True)
        current = copy.deepcopy(self.api.data[1])

        def change_static(prompt, default=""):
            if "确认以上所选用户和账单计划" in prompt:
                self.api.data[1].update(name="确认期间的新名字", volume=1024 ** 4)
            return self.answer(prompt, default)

        with patch.object(m, "ask", side_effect=change_static):
            self.install()
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(self.api.saves[0]["name"], "确认期间的新名字")
        self.assertEqual(self.api.saves[0]["volume"], 1024 ** 4)
        self.assertEqual(self.api.data[1]["name"], "确认期间的新名字")
        self.assertEqual(self.api.data[1]["volume"], 1024 ** 4)
        for field in ("up", "down", "totalUp", "totalDown", "expiry", "config", "links", "enable"):
            self.assertEqual(self.api.data[1][field], current[field], field)
        self.assertFalse(self.api.data[1]["autoReset"])
        self.assertFalse(self.api.data[1]["delayStart"])

    def test_empty_or_incompatible_inventory_never_schedules_old_plan(self):
        self.seed_plan()
        previous = self.files_before()
        for response in ([], None, {"unexpected": []}, [{"id": True, "name": "invalid"}]):
            with self.subTest(response=response):
                with patch.object(self.api, "clients", return_value=response):
                    with self.assertRaises(RuntimeError):
                        self.install()
                self.assert_no_write_or_catchup(previous)

    def test_full_user_null_or_read_failure_never_schedules_old_plan(self):
        self.seed_plan()
        previous = self.files_before()
        original = self.api.clients
        for result in (None, []):
            with self.subTest(result=result):
                def detail(client_id=None):
                    return original() if client_id is None else result

                with patch.object(self.api, "clients", side_effect=detail):
                    with self.assertRaisesRegex(RuntimeError, "找不到|唯一读取"):
                        self.install()
                self.assert_no_write_or_catchup(previous)
        self.api.read_failures[None] = 1
        with self.assertRaises(self.module.APIError):
            self.install()
        self.assert_no_write_or_catchup(previous)

    def test_cancelled_elapsed_refresh_does_not_schedule_old_plan(self):
        self.seed_plan(first_reset="2026-11-20T00:00:00")
        self.now = monthly.instant("2026-12-25T12:00:00+08:00")
        previous = self.files_before()

        def cancel(prompt, default=""):
            return "n" if "确认以上所选用户和账单计划" in prompt else self.answer(prompt, default)

        with patch.object(m, "ask", side_effect=cancel):
            self.install()
        self.assert_no_write_or_catchup(previous)
        self.assertTrue(self.enabled)
        self.assertIn("已取消", self.output.getvalue())

    def test_normal_short_month_progress_preserves_original_thirty_one(self):
        for year, last_day in ((2027, 28), (2028, 29)):
            with self.subTest(year=year):
                config, state = self.seed_plan(anchor_day=31, first_reset="2026-12-31T00:00:00")
                self.api.data[1]["expiry"] = int(monthly.instant(f"{year}-01-31T00:00:00+08:00").timestamp())
                self.module.run_due(config, self.api, state,
                                    now=monthly.instant(f"{year}-01-31T00:00:00+08:00"))
                m.save_json(self.paths.sui_monthly_state, state)
                self.assertEqual(self.api.data[1]["expiry"],
                    int(monthly.instant(f"{year}-02-{last_day}T00:00:00+08:00").timestamp()))
                self.api.saves.clear()
                self.prompts.clear()
                self.now = monthly.instant(f"{year}-02-10T12:00:00+08:00")
                self.execute_catchup = True
                self.install()
                saved = self.manager.existing()
                self.assertEqual(saved["first_reset"], config["first_reset"])
                self.assertEqual(saved["anchor_day"], 31)
                self.assertEqual(self.manager.existing_state(saved), state)
                self.assertEqual(self.api.saves, [])
                self.assertFalse(any("账单时区" in prompt or "本期账单/重置时间" in prompt
                                     or "原始账单日号" in prompt for prompt, _ in self.prompts))
                schedule = self.module.schedule_from_config(saved)
                self.assertEqual(schedule.next_after(schedule.at(year, 2)).day, 31)

    def test_status_reports_deleted_selection_without_collecting_new_user(self):
        self.seed_plan()
        self.api.data = {2: monthly.client(2, name="当前唯一用户")}
        previous = self.files_before()
        with patch.object(self.manager, "current_selection", side_effect=AssertionError("status must not select users")), \
                patch.object(m, "ask", side_effect=AssertionError("status needs no selection confirmation")), \
                patch.object(self.module, "write_private_json", side_effect=AssertionError("status must be read only")):
            self.manager.status(self.args)
        self.assert_no_write_or_catchup(previous)
        self.assertEqual(self.api.reads, [None])  # 新用户只出现在库存，不能被自动纳入旧计划。
        self.assertIn("已保存的月度计划与账本（历史记录", self.output.getvalue())
        self.assertIn("当前 S-UI 用户库存（只读）", self.output.getvalue())
        self.assertIn("2: 当前唯一用户", self.output.getvalue())
        self.assertIn("旧计划所选用户已不存在：1", self.output.getvalue())
        self.assertEqual(self.manager.existing()["client_ids"], [1])

    def test_status_displays_current_expiry_name_quota_and_calendar_drift(self):
        self.seed_plan()
        self.api.data[1].update(name="当前面板用户名", volume=1024 ** 4,
            expiry=int(monthly.instant("2026-12-25T00:00:00+08:00").timestamp()))
        previous = self.files_before()
        current = copy.deepcopy(self.api.data)
        with patch.object(self.manager, "current_selection", side_effect=AssertionError("status must not select users")), \
                patch.object(m, "ask", side_effect=AssertionError("status needs no selection confirmation")), \
                patch.object(self.module, "write_private_json", side_effect=AssertionError("status must be read only")):
            self.manager.status(self.args)
        self.assert_no_write_or_catchup(previous)
        self.assertEqual(self.api.data, current)
        self.assertIn("当前面板用户名", self.output.getvalue())
        self.assertIn("当前到期 2026-12-25T00:00:00+08:00", self.output.getvalue())
        self.assertIn("额度 1024 GiB", self.output.getvalue())
        self.assertIn("实际到期日期已偏离保存的账单日历", self.output.getvalue())
        self.assertEqual(self.manager.existing()["anchor_day"], 20)
        self.assertNotIn(self.secret, self.output.getvalue())

    def test_status_uses_changed_native_port_path_and_ipv6_without_updating_plan(self):
        self.seed_plan(enabled=False)
        previous = self.files_before()
        self.args.sui_url = None
        self.args.sui_connect = None
        native = {"webDomain": "panel.example.com", "webPort": "3095", "webPath": "/changed-panel/",
                  "webListen": "::", "webCertFile": "", "webKeyFile": ""}
        actual = {"globalReset": "", "subShowInfo": "false", "webPort": "3095", "webPath": "/changed-panel/"}
        with patch.object(self.binder, "native_panel_settings", return_value=native), \
                patch.object(self.api, "settings", return_value=actual), \
                patch.object(self.manager, "current_selection", side_effect=AssertionError("status must not select users")), \
                patch.object(m, "ask", side_effect=AssertionError("complete native settings need no prompts")), \
                patch.object(self.module, "write_private_json", side_effect=AssertionError("status must be read only")):
            self.manager.status(self.args)
        self.assert_no_write_or_catchup(previous)
        self.assertEqual(self.factories[-1][0], {
            "scheme": "http", "host": "panel.example.com", "port": 3095,
            "path": "/changed-panel/", "connect": "::1"})
        self.assertIn("实际 API 入口已变化；本次仅展示", self.output.getvalue())
        self.assertEqual(self.manager.existing()["endpoint"]["port"], 2095)
        self.assertEqual(self.manager.existing()["endpoint"]["path"], "/private-panel/")
        self.assertFalse(self.enabled)


if __name__ == "__main__":
    unittest.main()
