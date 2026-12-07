#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自然月与官方 API 约定的回归测试，不连接真实 S-UI 或使用真实令牌。"""

import copy
from datetime import datetime, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


SPEC = importlib.util.spec_from_file_location("sui_monthly_reset", Path(__file__).with_name("sui-monthly-reset.py"))
m = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = m
SPEC.loader.exec_module(m)
UTC = timezone.utc


def instant(text):
    return datetime.fromisoformat(text).astimezone(UTC)


def config(**changes):
    values = {"schema": 1, "service": "s-ui.service",
              "endpoint": {"scheme": "http", "host": "panel.example.com", "port": 2095,
                           "path": "/private-panel/", "connect": "127.0.0.1"},
              "first_reset": "2026-12-20T00:00:00", "anchor_day": 20, "anchor_time": "00:00:00",
              "timezone": "Asia/Shanghai", "client_ids": [1], "reenable_disabled": False}
    values.update(changes)
    return values


def client(client_id=1, **changes):
    values = {"id": client_id, "enable": True, "name": "user-" + str(client_id),
              "config": {"vless": {"uuid": "dummy-uuid-never-put-in-journal", "flow": "xtls-rprx-vision"},
                         "tuic": {"uuid": "dummy-tuic-uuid", "password": "dummy-password"}},
              "inbounds": [7, 9],
              "links": [{"type": "local", "remark": "node", "uri": "vless://dummy@files.example.com:443"},
                        {"type": "local", "remark": "tuic", "uri": "tuic://dummy:password@files.example.com:443"}],
              "volume": 2 * 1024 ** 4, "expiry": int(instant("2026-12-20T00:00:00+08:00").timestamp()),
              "up": 123456, "down": 654321, "desc": "description", "group": "private",
              "remark": "remark", "createdAt": 1700000000, "onlineAt": 1700001000,
              "autoReset": False, "delayStart": False, "resetDays": 30, "nextReset": 1797760000,
              "totalUp": 1000000, "totalDown": 2000000}
    values.update(changes)
    if "inbounds" in changes and "links" not in changes:
        tags = {7: "node", 9: "tuic"}
        selected_tags = {tags[value] for value in values["inbounds"] if value in tags}
        values["links"] = [item for item in values["links"] if item["remark"] in selected_tags]
    return values


class FakeAPI:
    """仿照已核对的 v1.6.10 保存行为，支持流量并发更新和网络故障注入。"""

    def __init__(self, clients=None):
        self.data = {item["id"]: copy.deepcopy(item) for item in (clients or [client()])}
        self.global_reset = ""
        self.saves = []
        self.reads = []
        self.settings_calls = 0
        self.behavior = {}
        self.read_failures = {}
        self.before_save = None
        self.after_save = None
        self.after_get = None
        self.inbound_data = {7: {"id": 7, "type": "vless", "tag": "node", "listen_port": 443,
                                 "addrs": [{"server": "files.example.com", "server_port": 443}]},
                             9: {"id": 9, "type": "tuic", "tag": "tuic", "listen_port": 443,
                                 "addrs": [{"server": "files.example.com", "server_port": 443}]}}

    def settings(self):
        self.settings_calls += 1
        return {"globalReset": self.global_reset, "subShowInfo": "false"}

    def clients(self, client_id=None):
        self.reads.append(client_id)
        if self.read_failures.get(client_id, 0):
            self.read_failures[client_id] -= 1
            raise m.APIError("模拟读取失败。")
        if client_id is None:
            # 模拟 GetAll 的精简字段；helper 的写路径不得调用此分支。
            return [{key: value for key, value in item.items() if key not in ("config", "links")}
                    for item in self.data.values()]
        result = [copy.deepcopy(self.data[client_id])] if client_id in self.data else []
        if self.after_get:
            self.after_get(client_id, result)
        return result

    def inbounds(self, inbound_id):
        return [copy.deepcopy(self.inbound_data[inbound_id])] if inbound_id in self.inbound_data else []

    def save_client(self, desired):
        self.saves.append(copy.deepcopy(desired))
        client_id = desired["id"]
        if self.before_save:
            self.before_save(desired)
        behavior = self.behavior.get(client_id, "commit")
        if behavior == "fail_before":
            raise m.APIError("模拟请求超时，不能证明服务器是否收到。")
        if behavior == "success_no_commit":
            return  # 复现 HTTP 200/success=true 但期望数据库状态没有提交的情况。
        existing = self.data[client_id]
        after = copy.deepcopy(desired)
        after["createdAt"], after["onlineAt"] = existing["createdAt"], existing["onlineAt"]
        if desired["up"] == 0 and desired["down"] == 0:
            after["totalUp"] = existing["totalUp"] + existing["up"]
            after["totalDown"] = existing["totalDown"] + existing["down"]
        else:
            for key in ("up", "down", "totalUp", "totalDown"):
                after[key] = existing[key]
        self.data[client_id] = after
        if self.after_save:
            self.after_save(after)
        if behavior == "commit_fail":
            raise m.APIError("模拟数据库已提交，但核心更新/返回响应失败。")
        if behavior == "commit_read_fail":
            self.read_failures[client_id] = 1
        if behavior == "crash_after_commit":
            raise SystemExit("模拟进程崩溃。")


class NativeLinkAPI(FakeAPI):
    """额外复现官方 edit/editbulk 的关键链接重建条件。

    这里不复制完整 LinkGenerator；只模拟已有 VLESS URI 的 server 来源，
    用来检测“本机 Host 覆盖公网服务器”这一会使订阅失效的真实风险。
    """

    def __init__(self, item, host="127.0.0.1", action="editbulk", addrs=None):
        super().__init__([item])
        self.host, self.action = host, action
        self.inbound_data[7]["addrs"] = [] if addrs is None else addrs
        self.rebuilds = 0

    def save_client(self, desired):
        # findInboundsChanges 比较的是提交时的数据库，不是先前 GET 的副本。
        # 将快照放在故障/并发注入钩子之后，复现原生 Job 突然禁用用户的情况。
        snapshots = []
        original_hook = self.before_save

        def capture(payload):
            if original_hook:
                original_hook(payload)
            snapshots.append(copy.deepcopy(self.data[payload["id"]]))

        self.before_save = capture
        try:
            super().save_client(desired)
        finally:
            self.before_save = original_hook
        before = snapshots[-1]
        after = self.data[desired["id"]]
        if self.action == "editbulk":
            # findInboundsChanges(fillOmitted=true) 从 DB 恢复旧 Config 和 Links。
            after["config"] = copy.deepcopy(before["config"])
            after["links"] = copy.deepcopy(before["links"])
        rebuild = (self.action == "edit" or desired["enable"] != before["enable"] or
                   desired["inbounds"] != before["inbounds"])
        if rebuild:
            self.rebuilds += 1
            addrs = self.inbound_data[7]["addrs"]
            server = addrs[0]["server"] if addrs else self.host
            for item in after["links"]:
                if item.get("type") == "local" and item.get("remark") == "node":
                    parsed = urlsplit(item["uri"])
                    credentials = parsed.netloc.split("@", 1)[0]
                    item["uri"] = parsed._replace(netloc=credentials + "@" + server + ":443").geturl()


class CalendarTests(unittest.TestCase):
    def test_current_paid_boundary_is_not_advanced_during_setup(self):
        api = FakeAPI()
        before = copy.deepcopy(api.data)
        outcome = m.prepare_selected(config(), api, instant("2026-12-07T18:00:00+08:00"))
        self.assertEqual(api.data, before)
        self.assertEqual(outcome["changed"], [])
        self.assertEqual(outcome["first_reset"], "2026-12-20T00:00:00+08:00")
        self.assertEqual(outcome["next_expiry"], "2027-01-20T00:00:00+08:00")

    def test_first_boundary_does_not_fire_one_second_early(self):
        api = FakeAPI()
        state = {}
        result = m.run_due(config(), api, state, instant("2026-12-19T23:59:59+08:00"))
        self.assertIsNone(result["due"])
        self.assertEqual(api.settings_calls, 0)
        self.assertEqual(api.reads, [])
        self.assertEqual(api.saves, [])

    def test_at_boundary_extends_across_year(self):
        api = FakeAPI()
        result = m.run_due(config(), api, {}, instant("2026-12-20T00:00:00+08:00"))
        self.assertEqual(result["changed"], [1])
        self.assertEqual(api.data[1]["expiry"], int(instant("2027-01-20T00:00:00+08:00").timestamp()))

    def test_original_day_31_recovers_after_short_month(self):
        schedule = m.schedule_from_config(config(first_reset="2027-01-31T03:04:05", anchor_day=31,
                                                  anchor_time="03:04:05"))
        february = schedule.next_after(schedule.first)
        march = schedule.next_after(february)
        april = schedule.next_after(march)
        self.assertEqual((february.month, february.day), (2, 28))
        self.assertEqual((march.month, march.day), (3, 31))
        self.assertEqual((april.month, april.day), (4, 30))
        self.assertEqual((march.hour, march.minute, march.second), (3, 4, 5))

    def test_leap_month_uses_29_then_restores_31(self):
        schedule = m.schedule_from_config(config(first_reset="2028-01-31T00:00:00", anchor_day=31))
        february = schedule.next_after(schedule.first)
        self.assertEqual(february.day, 29)
        self.assertEqual(schedule.next_after(february).day, 31)

    def test_initial_short_month_can_keep_original_day_31(self):
        schedule = m.schedule_from_config(config(first_reset="2027-02-28T00:00:00", anchor_day=31))
        self.assertEqual(schedule.day, 31)
        self.assertEqual(schedule.next_after(schedule.first).day, 31)

    def test_downtime_crossing_months_resets_recent_cycle_once(self):
        api = FakeAPI()
        outcome = m.run_due(config(), api, {}, instant("2027-03-25T05:00:00+08:00"))
        self.assertEqual(outcome["due"], "2027-03-20T00:00:00+08:00")
        self.assertEqual(len(api.saves), 1)
        self.assertEqual(api.data[1]["expiry"], int(instant("2027-04-20T00:00:00+08:00").timestamp()))

    def test_timezone_not_execution_hosts_timezone(self):
        schedule = m.schedule_from_config(config())
        self.assertIsNone(schedule.due(instant("2026-12-19T15:59:59+00:00")))
        self.assertEqual(schedule.due(instant("2026-12-19T16:00:00+00:00")), schedule.first)

    def test_utc_offset_input_must_match_selected_zone_and_anchor(self):
        first = m.validate_config(config(first_reset="2026-12-20T00:00:00+08:00"))["first_reset"]
        self.assertEqual(first, "2026-12-20T00:00:00")
        with self.assertRaises(m.MonthlyError):
            m.validate_config(config(first_reset="2026-12-20T00:00:00+00:00"))

    def test_dst_gap_is_rejected_at_configuration_time(self):
        # 美国 2026-03-08 02:30 不存在；不会悄悄改为 03:30。
        with self.assertRaisesRegex(m.MonthlyError, "夏令时"):
            m.validate_config(config(first_reset="2026-01-08T02:30:00", anchor_day=8,
                                     anchor_time="02:30:00", timezone="America/New_York"))

    def test_invalid_calendar_fields(self):
        for changes in ({"anchor_day": 0}, {"anchor_day": 32}, {"anchor_day": True},
                        {"anchor_time": "24:00:00"}, {"timezone": "Missing/Zone"},
                        {"first_reset": "2026-12-19T00:00:00"},
                        {"first_reset": "2026-02-30T00:00:00"}):
            with self.subTest(changes=changes), self.assertRaises(m.MonthlyError):
                m.validate_config(config(**changes))

    def test_setup_rejects_past_or_current_boundary(self):
        api = FakeAPI()
        with self.assertRaises(m.MonthlyError):
            m.prepare_selected(config(), api, instant("2026-12-20T00:00:00+08:00"))
        self.assertEqual(api.saves, [])


class SetupTests(unittest.TestCase):
    def test_readonly_preflight_accepts_existing_past_anchor_without_writes(self):
        api = FakeAPI([client(autoReset=True, delayStart=True)])
        before = copy.deepcopy(api.data)
        selected = m.preflight_selected(config(first_reset="2025-12-20T00:00:00"), api)
        self.assertEqual(selected, [before[1]])
        self.assertEqual(api.data, before)
        self.assertEqual(api.saves, [])

    def test_reviewed_existing_plan_can_disable_flags_with_elapsed_first_without_reset(self):
        # 历史 first 仅作为既有计划的锚点。审核迁移只关原生开关，不能趁此
        # 清掉本月已产生的流量、推进到期或恢复旧额度/密码/名称。
        api = FakeAPI([client(autoReset=True, delayStart=True, name="current-user",
                              volume=1024 ** 4)])
        before = copy.deepcopy(api.data[1])
        cfg = config(first_reset="2025-12-20T00:00:00")
        outcome = m.prepare_selected(cfg, api, instant("2026-12-20T00:00:01+08:00"),
                                     allow_elapsed=True)
        self.assertEqual(outcome["changed"], [1])
        self.assertEqual(outcome["first_reset"], "2025-12-20T00:00:00+08:00")
        self.assertEqual(len(api.saves), 1)
        self.assertEqual((api.saves[0]["up"], api.saves[0]["down"]), (1, 0))
        for field in before:
            if field not in ("autoReset", "delayStart"):
                self.assertEqual(api.data[1][field], before[field], field)
        self.assertFalse(api.data[1]["autoReset"])
        self.assertFalse(api.data[1]["delayStart"])

    def test_elapsed_first_with_flags_already_off_does_not_post(self):
        api = FakeAPI()
        before = copy.deepcopy(api.data)
        outcome = m.prepare_selected(config(), api, instant("2026-12-20T00:00:00+08:00"),
                                     allow_elapsed=True)
        self.assertEqual(outcome["changed"], [])
        self.assertEqual(api.data, before)
        self.assertEqual(api.saves, [])

    def test_elapsed_override_must_be_explicit_boolean_and_does_not_weaken_initial_setup(self):
        for override in (False, "true", 1, None):
            with self.subTest(override=override):
                api = FakeAPI([client(autoReset=True)])
                before = copy.deepcopy(api.data)
                with self.assertRaises(m.MonthlyError):
                    m.prepare_selected(config(), api, instant("2026-12-20T00:00:00+08:00"),
                                       allow_elapsed=override)
                self.assertEqual(api.data, before)
                self.assertEqual(api.saves, [])

    def test_disable_selected_native_flags_preserves_quota_and_expiry(self):
        api = FakeAPI([client(1, autoReset=True, delayStart=True), client(2, autoReset=True)])
        before = copy.deepcopy(api.data)
        outcome = m.prepare_selected(config(), api, instant("2026-12-07T00:00:00+08:00"))
        self.assertEqual(outcome["changed"], [1])
        self.assertFalse(api.data[1]["autoReset"])
        self.assertFalse(api.data[1]["delayStart"])
        for field in before[1]:
            if field not in ("autoReset", "delayStart"):
                self.assertEqual(api.data[1][field], before[1][field], field)
        self.assertEqual(api.data[2], before[2])
        self.assertEqual((api.saves[0]["up"], api.saves[0]["down"]), (1, 0))

    def test_zero_snapshot_does_not_clear_concurrent_new_traffic(self):
        api = FakeAPI([client(up=0, down=0, autoReset=True)])

        def concurrent_traffic(_):
            api.data[1]["up"], api.data[1]["down"] = 100, 200

        api.before_save = concurrent_traffic
        m.prepare_selected(config(), api, instant("2026-12-07T00:00:00+08:00"))
        self.assertEqual((api.data[1]["up"], api.data[1]["down"]), (100, 200))
        self.assertEqual((api.data[1]["totalUp"], api.data[1]["totalDown"]), (1000000, 2000000))

    def test_global_cron_conflict_never_changes_all_users_or_cron(self):
        api = FakeAPI([client(1, autoReset=True), client(2)])
        api.global_reset = "0 0 20 * *"
        before = copy.deepcopy(api.data)
        with self.assertRaisesRegex(m.MonthlyError, "globalReset"):
            m.prepare_selected(config(), api, instant("2026-12-07T00:00:00+08:00"))
        self.assertEqual(api.data, before)
        self.assertEqual(api.global_reset, "0 0 20 * *")
        self.assertEqual(api.saves, [])

    def test_all_selected_ids_checked_before_flags_are_changed(self):
        api = FakeAPI([client(1, autoReset=True)])
        with self.assertRaises(m.MonthlyError):
            m.prepare_selected(config(client_ids=[1, 2]), api, instant("2026-12-07T00:00:00+08:00"))
        self.assertEqual(api.saves, [])

    def test_compact_response_cannot_overwrite_complete_identity(self):
        api = FakeAPI()
        del api.data[1]["config"]
        with self.assertRaises(m.MonthlyError):
            m.prepare_selected(config(), api, instant("2026-12-07T00:00:00+08:00"))
        self.assertEqual(api.saves, [])


class RunnerTests(unittest.TestCase):
    NOW = instant("2026-12-20T00:00:01+08:00")

    def test_atomic_payload_clears_and_extends_preserves_other_fields(self):
        api = FakeAPI()
        before = copy.deepcopy(api.data[1])
        state = {}
        persisted = []
        result = m.run_due(config(), api, state, self.NOW, persist=lambda value: persisted.append(value))
        self.assertEqual(result["errors"], [])
        self.assertEqual((api.data[1]["up"], api.data[1]["down"]), (0, 0))
        self.assertEqual(api.data[1]["totalUp"], before["totalUp"] + before["up"])
        self.assertEqual(api.data[1]["totalDown"], before["totalDown"] + before["down"])
        for field in before:
            if field not in ("up", "down", "totalUp", "totalDown", "expiry"):
                self.assertEqual(api.data[1][field], before[field], field)
        self.assertEqual(persisted[0]["clients"]["1"]["status"], "pending")
        self.assertEqual(persisted[-1]["clients"]["1"]["status"], "complete")
        self.assertTrue(all(value is not state for value in persisted))
        serialized = json.dumps(state)
        for secret in ("dummy-uuid", "dummy-password", "vless://", "user-1"):
            self.assertNotIn(secret, serialized)
        self.assertNotIn(None, api.reads)

    def test_rerun_cannot_clear_new_period_traffic(self):
        api, state = FakeAPI(), {}
        m.run_due(config(), api, state, self.NOW)
        api.data[1]["up"], api.data[1]["down"] = 1111, 2222
        repeated = m.run_due(config(), api, state, self.NOW)
        self.assertEqual(repeated["changed"], [])
        self.assertEqual(repeated["skipped"], [1])
        self.assertEqual(len(api.saves), 1)
        self.assertEqual((api.data[1]["up"], api.data[1]["down"]), (1111, 2222))

    def test_next_month_fires_once_and_uses_same_anchor(self):
        api, state = FakeAPI(), {}
        m.run_due(config(), api, state, self.NOW)
        api.data[1]["down"] = 54321
        next_time = instant("2027-01-20T00:00:01+08:00")
        outcome = m.run_due(config(), api, state, next_time)
        self.assertEqual(outcome["changed"], [1])
        self.assertEqual(len(api.saves), 2)
        self.assertEqual(api.data[1]["expiry"], int(instant("2027-02-20T00:00:00+08:00").timestamp()))

    def test_disabled_user_only_reenabled_by_explicit_policy(self):
        for reenable in (False, True):
            with self.subTest(reenable=reenable):
                api = FakeAPI([client(enable=False)])
                m.run_due(config(reenable_disabled=reenable), api, {}, self.NOW)
                self.assertEqual(api.data[1]["enable"], reenable)

    def test_existing_later_expiry_is_never_shortened_or_cleared(self):
        api = FakeAPI([client(expiry=int(instant("2027-02-20T00:00:00+08:00").timestamp()))])
        before = copy.deepcopy(api.data)
        result = m.run_due(config(), api, {}, self.NOW)
        self.assertEqual(result["errors"][0]["code"], "preflight")
        self.assertEqual(api.data, before)
        self.assertEqual(api.saves, [])

    def test_native_reset_reenabled_is_not_silently_overridden(self):
        for flag in ("autoReset", "delayStart"):
            with self.subTest(flag=flag):
                api = FakeAPI([client(**{flag: True})])
                outcome = m.run_due(config(), api, {}, self.NOW)
                self.assertTrue(outcome["errors"])
                self.assertEqual(api.saves, [])

    def test_global_cron_conflict_blocks_runtime_without_changing_it(self):
        api = FakeAPI()
        api.global_reset = "@monthly"
        with self.assertRaises(m.MonthlyError):
            m.run_due(config(), api, {}, self.NOW)
        self.assertEqual(api.saves, [])
        self.assertEqual(api.global_reset, "@monthly")

    def test_real_time_traffic_after_reset_does_not_fail_verification(self):
        api = FakeAPI()
        api.after_save = lambda after: after.update(up=300, down=400, onlineAt=1700002000)
        outcome = m.run_due(config(), api, {}, self.NOW)
        self.assertEqual(outcome["errors"], [])
        self.assertEqual(outcome["changed"], [1])
        self.assertEqual((api.data[1]["up"], api.data[1]["down"]), (300, 400))

    def test_api_success_without_database_commit_is_not_accepted(self):
        api, state = FakeAPI(), {}
        api.behavior[1] = "success_no_commit"
        outcome = m.run_due(config(), api, state, self.NOW)
        self.assertTrue(outcome["errors"])
        self.assertEqual(state["clients"]["1"]["status"], "uncertain")
        m.run_due(config(), api, state, self.NOW)
        self.assertEqual(len(api.saves), 1)

    def test_lost_response_after_commit_never_repeats_reset(self):
        api, state = FakeAPI(), {}
        api.behavior[1] = "commit_fail"
        result = m.run_due(config(), api, state, self.NOW)
        self.assertEqual(result["verified"], [1])
        self.assertTrue(result["errors"])
        self.assertEqual(state["clients"]["1"]["status"], "committed_unconfirmed")
        api.data[1]["down"] = 3000
        m.run_due(config(), api, state, instant("2027-01-20T00:00:01+08:00"))
        self.assertEqual(len(api.saves), 1)
        self.assertEqual(api.data[1]["down"], 3000)

    def test_confirmed_write_with_failed_read_recovers_without_another_post(self):
        api, state = FakeAPI(), {}
        api.behavior[1] = "commit_read_fail"
        result = m.run_due(config(), api, state, self.NOW)
        self.assertTrue(result["errors"])
        self.assertTrue(state["clients"]["1"]["acknowledged"])
        api.data[1]["down"] = 1234
        recovered = m.run_due(config(), api, state, self.NOW)
        self.assertEqual(recovered["errors"], [])
        self.assertEqual(state["clients"]["1"]["status"], "complete")
        self.assertEqual(len(api.saves), 1)
        self.assertEqual(api.data[1]["down"], 1234)

    def test_recovered_old_cycle_can_then_process_current_cycle_once(self):
        api, state = FakeAPI(), {}
        api.behavior[1] = "commit_read_fail"
        m.run_due(config(), api, state, self.NOW)
        api.behavior[1] = "commit"
        api.data[1]["down"] = 9876
        recovered = m.run_due(config(), api, state, instant("2027-01-20T00:00:01+08:00"))
        self.assertEqual(recovered["errors"], [])
        self.assertEqual(recovered["changed"], [1])
        self.assertEqual(len(api.saves), 2)

    def test_failed_request_is_not_automatically_repeated(self):
        api, state = FakeAPI(), {}
        api.behavior[1] = "fail_before"
        m.run_due(config(), api, state, self.NOW)
        api.behavior[1] = "commit"
        m.run_due(config(), api, state, self.NOW)
        self.assertEqual(len(api.saves), 1)
        self.assertEqual(state["clients"]["1"]["status"], "uncertain")

    def test_partial_failure_does_not_rewrite_successful_other_user(self):
        api, state = FakeAPI([client(1), client(2), client(3)]), {}
        api.behavior[1] = "fail_before"
        outcome = m.run_due(config(client_ids=[1, 2]), api, state, self.NOW)
        self.assertEqual(outcome["changed"], [2])
        untouched = copy.deepcopy(api.data[3])
        api.data[2]["down"] = 777
        m.run_due(config(client_ids=[1, 2]), api, state, self.NOW)
        self.assertEqual([item["id"] for item in api.saves], [1, 2])
        self.assertEqual(api.data[2]["down"], 777)
        self.assertEqual(api.data[3], untouched)

    def test_persist_failure_before_post_prevents_network_write(self):
        api = FakeAPI()

        def failed(_):
            raise OSError("模拟磁盘写失败。")

        with self.assertRaises(OSError):
            m.run_due(config(), api, {}, self.NOW, persist=failed)
        self.assertEqual(api.saves, [])

    def test_crash_after_commit_recovers_persisted_intent_conservatively(self):
        api, state, writes = FakeAPI(), {}, []
        api.behavior[1] = "crash_after_commit"
        with self.assertRaises(SystemExit):
            m.run_due(config(), api, state, self.NOW, persist=lambda value: writes.append(value))
        disk_state = copy.deepcopy(writes[-1])
        self.assertEqual(disk_state["clients"]["1"]["status"], "pending")
        api.behavior[1] = "commit"
        api.data[1]["down"] = 4321
        outcome = m.run_due(config(), api, disk_state, self.NOW)
        self.assertTrue(outcome["errors"])
        self.assertEqual(disk_state["clients"]["1"]["status"], "committed_unconfirmed")
        self.assertEqual(len(api.saves), 1)
        self.assertEqual(api.data[1]["down"], 4321)

    def test_crash_after_success_before_final_persist_leaves_recoverable_intent(self):
        api, state, writes = FakeAPI(), {}, []

        def persistence(value):
            if writes:
                raise OSError("模拟第二次状态写入失败。")
            writes.append(value)

        with self.assertRaises(OSError):
            m.run_due(config(), api, state, self.NOW, persist=persistence)
        disk_state = copy.deepcopy(writes[0])
        outcome = m.run_due(config(), api, disk_state, self.NOW)
        self.assertTrue(outcome["errors"])
        self.assertEqual(len(api.saves), 1)

    def test_ambiguous_zero_traffic_and_matching_expiry_is_not_inferred_as_commit(self):
        target = int(instant("2027-01-20T00:00:00+08:00").timestamp())
        api, state = FakeAPI([client(up=0, down=0, expiry=target)]), {}
        api.behavior[1] = "commit_fail"
        m.run_due(config(), api, state, self.NOW)
        self.assertEqual(state["clients"]["1"]["status"], "uncertain")
        m.run_due(config(), api, state, self.NOW)
        self.assertEqual(len(api.saves), 1)

    def test_administrator_can_acknowledge_observed_commit_without_reset(self):
        api, state = FakeAPI(), {}
        api.behavior[1] = "commit_fail"
        m.run_due(config(), api, state, self.NOW)
        api.data[1]["down"] = 2000
        m.acknowledge_client(config(), state, api, 1)
        self.assertEqual(state["clients"]["1"]["status"], "complete")
        m.run_due(config(), api, state, self.NOW)
        self.assertEqual(len(api.saves), 1)
        self.assertEqual(api.data[1]["down"], 2000)

    def test_no_evidence_cannot_be_acknowledged_as_completed(self):
        api, state = FakeAPI(), {}
        api.behavior[1] = "fail_before"
        m.run_due(config(), api, state, self.NOW)
        with self.assertRaises(m.MonthlyError):
            m.acknowledge_client(config(), state, api, 1)
        self.assertEqual(len(api.saves), 1)

    def test_state_binding_prevents_retargeting_service_or_dates(self):
        api, state = FakeAPI(), {}
        m.run_due(config(), api, state, self.NOW)
        for changed in (config(service="other.service"), config(anchor_time="01:00:00", first_reset="2026-12-20T01:00:00"),
                        config(client_ids=[2])):
            with self.subTest(changed=changed), self.assertRaises(m.MonthlyError):
                m.run_due(changed, api, state, self.NOW)
        self.assertEqual(len(api.saves), 1)

    def test_corrupt_journal_is_not_silently_reinitialized(self):
        api, state = FakeAPI(), {}
        m.run_due(config(), api, state, self.NOW)
        state["clients"]["1"] = None
        with self.assertRaises(m.MonthlyError):
            m.run_due(config(), api, state, self.NOW)
        self.assertEqual(len(api.saves), 1)

    def test_clock_moving_backwards_does_not_reset_previously_completed_cycle(self):
        api, state = FakeAPI(), {}
        m.run_due(config(), api, state, instant("2027-01-20T00:00:00+08:00"))
        outcome = m.run_due(config(), api, state, self.NOW)
        self.assertEqual(outcome["skipped"], [1])
        self.assertEqual(len(api.saves), 1)


class NativeLinkBehaviorTests(unittest.TestCase):
    def test_native_edit_would_rebuild_active_link_using_loopback_host(self):
        item = client(inbounds=[7])
        api = NativeLinkAPI(item, action="edit")
        api.save_client(copy.deepcopy(item))
        self.assertEqual(urlsplit(api.data[1]["links"][0]["uri"]).hostname, "127.0.0.1")
        self.assertEqual(api.rebuilds, 1)

    def test_bulk_only_stats_and_expiry_keep_links_when_native_state_does_not_change(self):
        item = client(inbounds=[7])
        api = NativeLinkAPI(item)
        before_links = copy.deepcopy(item["links"])
        desired = copy.deepcopy(item)
        desired.update(up=0, down=0, expiry=int(instant("2027-01-20T00:00:00+08:00").timestamp()))
        api.save_client(desired)
        self.assertEqual(api.data[1]["links"], before_links)
        self.assertEqual(api.rebuilds, 0)

    def test_prepare_rejects_wrong_host_before_any_native_flag_write(self):
        item = client(inbounds=[7], autoReset=True, delayStart=True)
        api = NativeLinkAPI(item)
        endpoint = config()["endpoint"]
        endpoint["host"] = "127.0.0.1"
        with self.assertRaises(m.MonthlyError):
            m.prepare_selected(config(endpoint=endpoint), api, instant("2026-12-07T00:00:00+08:00"))
        self.assertEqual(api.saves, [])
        self.assertEqual(api.data[1], item)
        self.assertEqual(api.rebuilds, 0)

    def test_native_job_between_get_and_post_can_trigger_bulk_link_rebuild(self):
        item = client(inbounds=[7])
        api = NativeLinkAPI(item)
        before = api.clients(1)[0]
        self.assertTrue(before["enable"])
        api.data[1]["enable"] = False  # 原生到期 Job 在 GET 后禁用。
        desired = copy.deepcopy(before)
        desired.update(up=0, down=0, expiry=int(instant("2027-01-20T00:00:00+08:00").timestamp()))
        api.save_client(desired)
        self.assertEqual(api.rebuilds, 1)
        self.assertEqual(urlsplit(api.data[1]["links"][0]["uri"]).hostname, "127.0.0.1")

    def test_all_write_guard_prevents_job_race_with_bad_host_even_without_reenable_policy(self):
        item = client(inbounds=[7])
        api = NativeLinkAPI(item)
        once = []

        def deplete(client_id, _):
            if client_id == 1 and not once:
                api.data[1]["enable"] = False
                once.append(True)

        api.after_get = deplete
        endpoint = config()["endpoint"]
        endpoint["host"] = "127.0.0.1"
        outcome = m.run_due(config(endpoint=endpoint, reenable_disabled=False), api, {}, RunnerTests.NOW)
        self.assertTrue(outcome["errors"])
        self.assertFalse(api.data[1]["enable"])
        self.assertEqual(api.saves, [])
        self.assertEqual(api.data[1]["links"], item["links"])
        self.assertEqual((api.data[1]["up"], api.data[1]["down"], api.data[1]["expiry"]),
                         (item["up"], item["down"], item["expiry"]))

    def test_reenable_with_empty_addrs_and_wrong_host_is_blocked_before_clear(self):
        item = client(inbounds=[7], enable=False)
        api = NativeLinkAPI(item)
        endpoint = config()["endpoint"]
        endpoint["host"] = "127.0.0.1"
        outcome = m.run_due(config(endpoint=endpoint, reenable_disabled=True), api, {}, RunnerTests.NOW)
        self.assertTrue(outcome["errors"])
        self.assertEqual(api.saves, [])
        self.assertEqual(api.data[1], item)

    def test_reenable_with_original_public_host_keeps_links(self):
        item = client(inbounds=[7], enable=False)
        api = NativeLinkAPI(item, host="files.example.com")
        endpoint = config()["endpoint"]
        endpoint["host"] = "files.example.com"
        outcome = m.run_due(config(endpoint=endpoint, reenable_disabled=True), api, {}, RunnerTests.NOW)
        self.assertEqual(outcome["errors"], [])
        self.assertTrue(api.data[1]["enable"])
        self.assertEqual(api.data[1]["links"], item["links"])
        self.assertEqual(api.rebuilds, 1)

    def test_reenable_with_explicit_addrs_does_not_depend_on_api_host(self):
        item = client(inbounds=[7], enable=False)
        api = NativeLinkAPI(item, addrs=[{"server": "files.example.com", "server_port": 443}])
        endpoint = config()["endpoint"]
        endpoint["host"] = "127.0.0.1"
        outcome = m.run_due(config(endpoint=endpoint, reenable_disabled=True), api, {}, RunnerTests.NOW)
        self.assertEqual(outcome["errors"], [])
        self.assertTrue(api.data[1]["enable"])
        self.assertEqual(api.data[1]["links"], item["links"])

    def test_explicit_addrs_server_mismatch_is_blocked_before_reenable_or_clear(self):
        item = client(inbounds=[7], enable=False)
        api = NativeLinkAPI(item, addrs=[{"server": "different.example.com", "server_port": 443}])
        outcome = m.run_due(config(reenable_disabled=True), api, {}, RunnerTests.NOW)
        self.assertTrue(outcome["errors"])
        self.assertEqual(api.saves, [])
        self.assertEqual(api.data[1], item)

    def test_setup_checks_future_reenable_before_changing_any_native_flags(self):
        item = client(inbounds=[7], autoReset=True, enable=True)
        api = NativeLinkAPI(item)
        endpoint = config()["endpoint"]
        endpoint["host"] = "127.0.0.1"
        with self.assertRaises(m.MonthlyError):
            m.prepare_selected(config(endpoint=endpoint, reenable_disabled=True), api,
                               instant("2026-12-07T00:00:00+08:00"))
        self.assertEqual(api.saves, [])
        self.assertTrue(api.data[1]["autoReset"])


class EndpointRebindingTests(unittest.TestCase):
    def test_rebind_transport_keeps_completed_journal_and_does_not_clear_again(self):
        api, state = FakeAPI(), {}
        old = m.validate_config(config())
        m.run_due(old, api, state, RunnerTests.NOW)
        completed = copy.deepcopy(state["clients"])
        endpoint = copy.deepcopy(old["endpoint"])
        endpoint.update(scheme="https", connect="::1", host="files.example.com")
        updated = m.rebind_endpoint(old, state, endpoint)
        self.assertEqual(state["clients"], completed)
        self.assertEqual(updated["endpoint"], endpoint)
        outcome = m.run_due(updated, api, state, RunnerTests.NOW)
        self.assertEqual(outcome["skipped"], [1])
        self.assertEqual(len(api.saves), 1)
        with self.assertRaises(m.MonthlyError):
            m.run_due(old, api, state, RunnerTests.NOW)

    def test_rebind_keeps_uncertain_journal_instead_of_resetting_it(self):
        api, state = FakeAPI(), {}
        old = m.validate_config(config())
        api.behavior[1] = "commit_fail"
        m.run_due(old, api, state, RunnerTests.NOW)
        pending = copy.deepcopy(state["clients"])
        endpoint = copy.deepcopy(old["endpoint"])
        endpoint["scheme"] = "https"
        updated = m.rebind_endpoint(old, state, endpoint)
        self.assertEqual(state["clients"], pending)
        m.run_due(updated, api, state, RunnerTests.NOW)
        self.assertEqual(len(api.saves), 1)


class PlanReconciliationTests(unittest.TestCase):
    def completed(self):
        old = m.validate_config(config())
        api, state = FakeAPI(), m.initial_state(old)
        outcome = m.run_due(old, api, state, RunnerTests.NOW)
        self.assertEqual(outcome["changed"], [1])
        return old, api, state

    def test_expiry_edited_from_twenty_to_twenty_five_blocks_old_timer_then_migrates(self):
        old = m.validate_config(config())
        expiry = int(instant("2026-12-25T00:00:00+08:00").timestamp())
        api = FakeAPI([client(expiry=expiry, volume=1024 ** 4)])
        state = m.initial_state(old)
        current = copy.deepcopy(api.data)
        outcome = m.run_due(old, api, state, RunnerTests.NOW)
        self.assertEqual(outcome["errors"][0]["code"], "schedule_drift")
        self.assertEqual(api.saves, [])
        self.assertEqual(api.data, current)
        self.assertEqual(state["clients"], {})
        candidate = config(anchor_day=25, first_reset="2026-12-25T00:00:00")
        updated = m.reconcile_plan(old, state, candidate)
        self.assertEqual(state["plan_hash"], m._plan_hash(updated))
        outcome = m.run_due(updated, api, state, instant("2026-12-25T00:00:00+08:00"))
        self.assertEqual(outcome["changed"], [1])
        self.assertEqual(api.data[1]["expiry"], int(instant("2027-01-25T00:00:00+08:00").timestamp()))
        self.assertEqual(api.data[1]["volume"], current[1]["volume"])
        self.assertEqual(api.data[1]["config"], current[1]["config"])
        with self.assertRaises(m.MonthlyError):
            m.run_due(old, api, state, instant("2026-12-25T00:00:00+08:00"))

    def test_completed_record_is_unchanged_and_floor_prevents_second_reset_same_month(self):
        old, api, state = self.completed()
        record = copy.deepcopy(state["clients"]["1"])
        state["audit_extension"] = {"retained": True}
        updated = m.reconcile_plan(old, state, config(anchor_day=25, first_reset="2026-12-25T00:00:00"))
        self.assertEqual(state["clients"]["1"], record)
        self.assertEqual(state["completion_floor"]["1"], "2026-12")
        self.assertEqual(state["audit_extension"], {"retained": True})
        api.data[1]["up"], api.data[1]["down"] = 321, 654
        protected = copy.deepcopy(api.data)
        outcome = m.run_due(updated, api, state, instant("2026-12-25T00:00:00+08:00"))
        self.assertEqual(outcome["skipped"], [1])
        self.assertEqual(api.data, protected)
        self.assertEqual(state["clients"]["1"], record)
        self.assertEqual(len(api.saves), 1)
        # 后一自然月正常执行，不把同月水位无限延长。
        api.data[1]["expiry"] = int(instant("2027-01-25T00:00:00+08:00").timestamp())
        outcome = m.run_due(updated, api, state, instant("2027-01-25T00:00:00+08:00"))
        self.assertEqual(outcome["changed"], [1])
        self.assertEqual(len(api.saves), 2)

    def test_removed_completed_user_is_archived_and_readded_with_same_history(self):
        old, api, state = self.completed()
        record = copy.deepcopy(state["clients"]["1"])
        without_one = m.reconcile_plan(old, state, config(client_ids=[2]))
        self.assertEqual(state["clients"], {})
        self.assertEqual(state["retired_clients"], {"1": record})
        self.assertEqual(state["completion_floor"]["1"], "2026-12")
        m._state_check(without_one, state)
        restored = m.reconcile_plan(without_one, state, config())
        self.assertEqual(state["clients"], {"1": record})
        self.assertEqual(state["retired_clients"], {})
        outcome = m.run_due(restored, api, state, RunnerTests.NOW)
        self.assertEqual(outcome["skipped"], [1])
        self.assertEqual(len(api.saves), 1)

    def test_pending_requests_block_calendar_selection_and_policy_migration_without_mutation(self):
        old = m.validate_config(config())
        schedule = m.schedule_from_config(old)
        for status in ("pending", "uncertain", "committed_unconfirmed"):
            for candidate in (config(anchor_day=25, first_reset="2026-12-25T00:00:00"),
                              config(client_ids=[2]), config(reenable_disabled=True)):
                with self.subTest(status=status, candidate_ids=candidate["client_ids"]):
                    state = m.initial_state(old)
                    entry = m._intent(client(), schedule.first, schedule.next_after(schedule.first), old)
                    entry.update(status=status, acknowledged=False, observed=False,
                                 audit_extension={"must_remain": True})
                    state["clients"]["1"] = entry
                    before = copy.deepcopy(state)
                    with self.assertRaisesRegex(m.MonthlyError, "未决"):
                        m.reconcile_plan(old, state, candidate)
                    self.assertEqual(state, before)

    def test_pending_endpoint_only_rebinding_preserves_every_intent_field(self):
        old = m.validate_config(config())
        schedule = m.schedule_from_config(old)
        for status in ("pending", "uncertain", "committed_unconfirmed"):
            with self.subTest(status=status):
                state = m.initial_state(old)
                entry = m._intent(client(), schedule.first, schedule.next_after(schedule.first), old)
                entry.update(status=status, acknowledged=False, observed=False,
                             audit_extension={"must_remain": True})
                state["clients"]["1"] = entry
                before = copy.deepcopy(state["clients"])
                endpoint = copy.deepcopy(old["endpoint"])
                endpoint.update(scheme="https", connect="::1", host="files.example.com")
                candidate = config(endpoint=endpoint)
                updated = m.reconcile_plan(old, state, candidate)
                self.assertEqual(updated["endpoint"], endpoint)
                self.assertEqual(state["clients"], before)
                self.assertEqual(state["plan_hash"], m._plan_hash(updated))
                self.assertNotIn("retired_clients", state)
                self.assertNotIn("completion_floor", state)

    def test_old_schema_without_optional_fields_is_read_without_reinitialization(self):
        old, _, state = self.completed()
        before = copy.deepcopy(state)
        m._state_check(old, state)
        self.assertEqual(state, before)
        self.assertEqual(state["schema"], 1)
        self.assertNotIn("retired_clients", state)
        self.assertNotIn("completion_floor", state)

    def test_corrupt_or_foreign_state_rejects_migration_without_discarding_it(self):
        old, _, state = self.completed()
        damaged = [dict(), {**state, "plan_hash": "0" * 64}, {**state, "schema": 0},
                   {**state, "completion_floor": {"1": "2026-13"}},
                   {**state, "completion_floor": {"7": "2026-12"}},
                   {**state, "retired_clients": {"1": state["clients"]["1"]}}]
        for current in damaged:
            with self.subTest(keys=list(current)):
                before = copy.deepcopy(current)
                with self.assertRaises(m.MonthlyError):
                    m.reconcile_plan(old, current, config(anchor_day=25, first_reset="2026-12-25T00:00:00"))
                self.assertEqual(current, before)
        before = copy.deepcopy(state)
        with self.assertRaises(m.MonthlyError):
            m.reconcile_plan(old, state, config(service="other.service"))
        self.assertEqual(state, before)

    def test_retired_archive_rejects_unresolved_requests(self):
        old, _, state = self.completed()
        record = copy.deepcopy(state["clients"]["1"])
        record["status"] = "uncertain"
        state["retired_clients"] = {"2": record}
        before = copy.deepcopy(state)
        with self.assertRaises(m.MonthlyError):
            m.reconcile_plan(old, state, config(anchor_day=25, first_reset="2026-12-25T00:00:00"))
        self.assertEqual(state, before)


class ScheduleDriftTests(unittest.TestCase):
    def test_unlimited_or_changed_expiry_does_not_create_intent_or_post(self):
        for expiry in (0, int(instant("2026-12-25T00:00:00+08:00").timestamp()),
                       int(instant("2026-12-20T00:00:01+08:00").timestamp()),
                       int(instant("2026-12-20T08:00:00+08:00").timestamp())):
            with self.subTest(expiry=expiry):
                api, state = FakeAPI([client(expiry=expiry)]), {}
                before = copy.deepcopy(api.data)
                outcome = m.run_due(config(), api, state, RunnerTests.NOW)
                self.assertEqual(outcome["errors"][0]["code"], "schedule_drift")
                self.assertEqual(outcome["changed"], [])
                self.assertEqual(state["clients"], {})
                self.assertEqual(api.data, before)
                self.assertEqual(api.saves, [])

    def test_original_day_thirty_one_accepts_short_month_end_and_restores_march(self):
        for year, last_day in ((2027, 28), (2028, 29)):
            with self.subTest(year=year):
                first = f"{year}-02-{last_day}T03:04:05"
                cfg = config(anchor_day=31, anchor_time="03:04:05", first_reset=first)
                api = FakeAPI([client(expiry=int(instant(first + "+08:00").timestamp()))])
                outcome = m.run_due(cfg, api, {}, instant(first + "+08:00"))
                self.assertEqual(outcome["errors"], [])
                self.assertEqual(outcome["changed"], [1])
                self.assertEqual(api.data[1]["expiry"], int(instant(f"{year}-03-31T03:04:05+08:00").timestamp()))

    def test_expiry_changed_during_preflight_is_read_again_and_not_overwritten(self):
        api, state, edits = FakeAPI(), {}, []
        changed_expiry = int(instant("2026-12-25T00:00:00+08:00").timestamp())
        def edit_after_first_read(client_id, _):
            if client_id == 1 and not edits:
                api.data[1]["expiry"] = changed_expiry
                edits.append(True)
        api.after_get = edit_after_first_read
        outcome = m.run_due(config(), api, state, RunnerTests.NOW)
        self.assertEqual(api.reads, [1, 1])
        self.assertEqual(outcome["errors"][0]["code"], "schedule_drift")
        self.assertEqual(api.data[1]["expiry"], changed_expiry)
        self.assertEqual(state["clients"], {})
        self.assertEqual(api.saves, [])

    def test_latest_quota_credentials_and_name_are_retained_before_reset_post(self):
        api, edits = FakeAPI(), []
        def edit_after_first_read(client_id, _):
            if client_id == 1 and not edits:
                api.data[1].update(name="current-name", volume=1024 ** 4)
                api.data[1]["config"]["vless"]["uuid"] = "new-dummy-uuid"
                api.data[1]["config"]["tuic"]["password"] = "new-dummy-password"
                edits.append(True)
        api.after_get = edit_after_first_read
        outcome = m.run_due(config(), api, {}, RunnerTests.NOW)
        self.assertEqual(outcome["errors"], [])
        self.assertEqual(outcome["changed"], [1])
        saved = api.saves[0]
        self.assertEqual(saved["name"], "current-name")
        self.assertEqual(saved["volume"], 1024 ** 4)
        self.assertEqual(saved["config"]["vless"]["uuid"], "new-dummy-uuid")
        self.assertEqual(saved["config"]["tuic"]["password"], "new-dummy-password")
        self.assertEqual(api.data[1]["config"], saved["config"])


class OfficialAPIShapeTests(unittest.TestCase):
    """通过真实本机 HTTP 连接核对 v1.6.10 路径、头、表单与返回结构。

    依据 apiV2Handler.getHandler：settings 调 GetSettings，obj 是直接 map；
    clients 调 LoadPartialData，obj 是 {clients:[完整对象]}。不调用真实面板。
    """

    def setUp(self):
        self.received = []
        self.response_override = None
        self.full = client()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, payload, status=200):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                owner.received.append(("GET", self.path, dict(self.headers), None))
                if owner.response_override is not None:
                    self.reply(owner.response_override)
                elif self.path == "/private-panel/apiv2/settings":
                    self.reply({"success": True, "obj": {"globalReset": "", "subShowInfo": "false"}})
                elif self.path == "/private-panel/apiv2/clients?id=1":
                    self.reply({"success": True, "obj": {"clients": [owner.full]}})
                elif self.path == "/private-panel/apiv2/inbounds?id=7":
                    self.reply({"success": True, "obj": {"inbounds": [
                        {"id": 7, "type": "vless", "tag": "node", "addrs": []}]}})
                else:
                    self.reply({"success": False, "msg": "unexpected path"})

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                form = parse_qs(body.decode("utf-8"))
                owner.received.append(("POST", self.path, dict(self.headers), form))
                # 官方保存成功时返回的数据可以是精简列表，助手不能把它当完整回读。
                self.reply({"success": True, "obj": {"clients": [{"id": 1, "name": "user-1"}]}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        endpoint = config()["endpoint"]
        endpoint["port"] = self.server.server_port
        self.api = m.API(endpoint, "dummy-api-token")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(timeout=3)

    def test_settings_direct_map_clients_wrapped_array_and_form_editbulk(self):
        self.assertEqual(self.api.settings(), {"globalReset": "", "subShowInfo": "false"})
        self.assertEqual(self.api.clients(1), [self.full])
        self.api.save_client(self.full)
        self.assertEqual([item[:2] for item in self.received], [
            ("GET", "/private-panel/apiv2/settings"),
            ("GET", "/private-panel/apiv2/clients?id=1"),
            ("POST", "/private-panel/apiv2/save")])
        for _, _, headers, _ in self.received:
            self.assertEqual(headers["Token"], "dummy-api-token")
            self.assertEqual(headers["Host"], "panel.example.com:" + str(self.server.server_port))
        form = self.received[-1][3]
        self.assertEqual(form["object"], ["clients"])
        self.assertEqual(form["action"], ["editbulk"])
        self.assertEqual(json.loads(form["data"][0]), [self.full])

    def test_inbounds_by_id_returns_complete_addrs_shape(self):
        self.assertEqual(self.api.inbounds(7), [{"id": 7, "type": "vless", "tag": "node", "addrs": []}])
        self.assertEqual(self.received[-1][:2], ("GET", "/private-panel/apiv2/inbounds?id=7"))

    def test_clients_normalizes_known_collection_and_complete_single_object_shapes(self):
        # 不同原生/兼容端点可能在 success.obj 内返回集合或完整单对象。
        # 每种外壳都必须保留用户的所有字段，不能从摘要补出虚假的协议配置。
        for result in ({"clients": [self.full]}, [self.full],
                       {"clients": self.full}, self.full):
            with self.subTest(result_type=type(result).__name__):
                self.response_override = {"success": True, "obj": result}
                self.assertEqual(self.api.clients(1), [self.full])

    def test_nil_native_client_slice_is_empty_inventory_or_deleted_user(self):
        # Go 的 nil []model.Client 会编码为 null：它表示没有用户，
        # 而不是未知格式，更不能因此恢复回上次缓存的用户。
        for result in ({"clients": None}, {"clients": []}, []):
            with self.subTest(result=result):
                self.response_override = {"success": True, "obj": result}
                self.assertEqual(self.api.clients(), [])
                self.assertEqual(self.api.clients(1), [])
                with self.assertRaisesRegex(m.MonthlyError, "无法唯一读取用户"):
                    m._get_client(self.api, 1)
        self.assertFalse(any(method == "POST" for method, *_ in self.received))

    def test_client_inventory_accepts_native_summaries_but_id_read_requires_full_fields(self):
        summary = {key: self.full[key] for key in ("id", "enable", "name", "volume", "expiry")}
        self.response_override = {"success": True, "obj": {"clients": [summary]}}
        self.assertEqual(self.api.clients(), [summary])
        for result in ({"clients": [summary]}, [summary], {"clients": summary}, summary):
            with self.subTest(result_type=type(result).__name__):
                self.response_override = {"success": True, "obj": result}
                with self.assertRaises(m.MonthlyError):
                    m._get_client(self.api, 1)
        self.assertFalse(any(method == "POST" for method, *_ in self.received))

    def test_client_shapes_reject_unknown_envelopes_bad_rows_duplicate_and_wrong_ids(self):
        for result in (None, {}, {"data": [self.full]}, {"clients": "[]"},
                       {"clients": {"1": self.full}}, {"clients": [None]},
                       {"clients": ["dummy-password"]}, {"clients": [{"id": True}]},
                       {"clients": [{"id": "1"}]}, {"clients": [self.full, self.full]},
                       {"clients": [client(2)]}):
            with self.subTest(result_type=type(result).__name__):
                self.response_override = {"success": True, "obj": result}
                with self.assertRaises(m.MonthlyError) as raised:
                    self.api.clients(1)
                self.assertNotIn("dummy-password", str(raised.exception))
                self.assertNotIn("dummy-api-token", str(raised.exception))

    def test_clients_reloads_current_api_values_and_preserves_unrelated_fields(self):
        # 第二次调用必须重新发 GET；不能缓存旧流量、名称、到期或新增字段。
        before = copy.deepcopy(self.full)
        after = client(name="current-name", volume=1024 ** 4,
                       expiry=self.full["expiry"] + 86400,
                       externalField={"retained": True})
        self.response_override = {"success": True, "obj": {"clients": [before]}}
        self.assertEqual(self.api.clients(1), [before])
        self.response_override = {"success": True, "obj": {"clients": after}}
        self.assertEqual(self.api.clients(1), [after])
        self.assertEqual([item[:2] for item in self.received], [
            ("GET", "/private-panel/apiv2/clients?id=1"),
            ("GET", "/private-panel/apiv2/clients?id=1")])

    def test_nil_native_inbound_slice_is_empty_and_single_object_is_normalized(self):
        full = {"id": 7, "type": "vless", "tag": "node", "addrs": []}
        for result, expected in (({"inbounds": None}, []), ({"inbounds": []}, []),
                                 ([], []), ({"inbounds": full}, [full]), (full, [full]),
                                 ([full], [full])):
            with self.subTest(result_type=type(result).__name__):
                self.response_override = {"success": True, "obj": result}
                self.assertEqual(self.api.inbounds(7), expected)

    def test_wrapped_settings_shape_is_rejected(self):
        self.response_override = {"success": True, "obj": {"settings": {"globalReset": ""}}}
        with self.assertRaises(m.APIError):
            self.api.settings()

    def test_http_200_api_failure_does_not_leak_body_or_token(self):
        self.response_override = {"success": False, "msg": "dummy-api-token dummy-password"}
        with self.assertRaises(m.APIError) as raised:
            self.api.settings()
        self.assertNotIn("dummy-api-token", str(raised.exception))
        self.assertNotIn("dummy-password", str(raised.exception))

    def test_api_ignores_proxy_environment_and_uses_verified_local_connect(self):
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"}):
            self.assertEqual(self.api.clients(1), [self.full])


class ValidationTests(unittest.TestCase):
    def test_empty_runtime_journal_is_not_reinitialized(self):
        with mock.patch.object(m.Path, "exists", return_value=True), \
                mock.patch.object(m, "read_private", return_value="{}"), \
                mock.patch.object(m, "initial_state") as create:
            with self.assertRaisesRegex(m.MonthlyError, "账本为空"):
                m._load_state(m.validate_config(config()))
            create.assert_not_called()

    def test_cli_lock_wait_rejects_values_outside_zero_to_sixty_before_files_or_api(self):
        for seconds in ("-1", "61"):
            with self.subTest(seconds=seconds), mock.patch.object(m, "read_private") as reader, \
                    mock.patch.object(m, "API") as api, mock.patch.object(sys, "stderr", io.StringIO()):
                self.assertEqual(m.main(["--wait-lock", seconds]), 1)
                reader.assert_not_called()
                api.assert_not_called()

    def test_missing_runtime_journal_is_not_reinitialized(self):
        with mock.patch.object(m.Path, "exists", return_value=False), \
                mock.patch.object(m.Path, "is_symlink", return_value=False), \
                mock.patch.object(m, "read_private") as reader, \
                mock.patch.object(m, "initial_state") as create:
            with self.assertRaisesRegex(m.MonthlyError, "账本缺失"):
                m._load_state(m.validate_config(config()))
            reader.assert_not_called()
            create.assert_not_called()

    def test_config_rejects_inline_token_duplicate_ids_and_file_aliasing(self):
        for changes in ({"token": "dummy-api-token"}, {"client_ids": [1, 1]},
                        {"client_ids": [True]}, {"client_ids": []},
                        {"state_file": "/etc/reality-site/s-ui-monthly.token"},
                        {"token_file": "/etc/reality-site/../token"}):
            with self.subTest(changes=changes), self.assertRaises(m.MonthlyError):
                m.validate_config(config(**changes))

    def test_endpoint_rejects_insecure_or_non_ip_connection(self):
        for changes in ({"connect": "panel.example.com"}, {"connect": "0.0.0.0"},
                        {"insecure": True}, {"path": "/app/?token=secret"},
                        {"host": "other@example.com"}, {"host": "x\nToken: secret"}):
            values = config()["endpoint"]
            values.update(changes)
            with self.subTest(changes=changes), self.assertRaises(m.MonthlyError):
                m.validate_endpoint(values)

    def test_non_local_connection_refused_before_token_transmission(self):
        endpoint = config()["endpoint"]
        endpoint["connect"] = "203.0.113.9"
        fake = mock.Mock(stdout=json.dumps([{"addr_info": [{"local": "192.0.2.8"}]}]))
        with mock.patch.object(m.subprocess, "run", return_value=fake), self.assertRaises(m.MonthlyError):
            m.API(endpoint, "dummy-api-token")

    def test_counter_overflow_is_rejected_before_reset(self):
        api = FakeAPI([client(totalUp=m.MAX_COUNTER, up=1)])
        result = m.run_due(config(), api, {}, RunnerTests.NOW)
        self.assertTrue(result["errors"])
        self.assertEqual(api.saves, [])

    def test_json_rawmessage_formatting_does_not_change_static_hash(self):
        raw, structured = client(), client()
        for field in m.JSON_FIELDS:
            raw[field] = json.dumps(raw[field], indent=2)
        self.assertEqual(m._static_hash(raw), m._static_hash(structured))


@unittest.skipUnless(sys.platform == "linux" and hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root 文件权限与 flock 需要在 Linux root 环境验证")
class PrivateFileTests(unittest.TestCase):
    def test_real_main_empty_journal_never_calls_api_or_recreates_state(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            values = config(token_file=str(folder / "absent-token"), state_file=str(folder / "empty-state.json"),
                            lock_file=str(folder / "monthly.lock"))
            config_file = folder / "config.json"
            m.write_private_json(config_file, values)
            m.write_private_json(values["state_file"], {})
            with mock.patch.object(m, "API") as api, mock.patch.object(sys, "stderr", io.StringIO()) as output:
                self.assertEqual(m.main(["--config", str(config_file)]), 1)
                api.assert_not_called()
                self.assertIn("账本为空", output.getvalue())
            self.assertEqual(json.loads(m.read_private(values["state_file"])), {})
            self.assertFalse(Path(values["token_file"]).exists())

    def test_real_main_waits_for_lock_then_reads_new_config_and_new_token(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            config_file = folder / "config.json"
            values = config(token_file=str(folder / "old-token"), state_file=str(folder / "state.json"),
                            lock_file=str(folder / "monthly.lock"))
            old_token = Path(values["token_file"])
            old_token.write_text("old-dummy-token\n", encoding="utf-8")
            old_token.chmod(0o600)
            m.write_private_json(config_file, values)
            m.write_private_json(values["state_file"], m.initial_state(values))
            fresh = copy.deepcopy(values)
            fresh["endpoint"]["host"] = "fresh.example.com"
            fresh["token_file"] = str(folder / "new-token")
            fd = os.open(values["lock_file"], os.O_RDWR | os.O_CREAT, 0o600)
            original_flock, original_reader = m.fcntl.flock, m.read_private
            original_flock(fd, m.fcntl.LOCK_EX | m.fcntl.LOCK_NB)
            blocked, released = threading.Event(), threading.Event()
            errors, reads = [], []

            def tracked_flock(descriptor, operation):
                try:
                    return original_flock(descriptor, operation)
                except BlockingIOError:
                    blocked.set()  # 只有真实 flock 已被另一个描述符阻塞时才放行更新线程。
                    raise

            def tracked_read(path, limit=m.MAX_RESPONSE):
                reads.append(str(path))
                if str(path) == fresh["token_file"]:
                    self.assertTrue(released.is_set())
                return original_reader(path, limit)

            def update_under_held_lock():
                try:
                    if not blocked.wait(3):
                        raise AssertionError("主函数没有尝试真实月度锁。")
                    time.sleep(0.12)
                    new_token = Path(fresh["token_file"])
                    new_token.write_text("fresh-dummy-token\n", encoding="utf-8")
                    new_token.chmod(0o600)
                    m.write_private_json(values["state_file"], m.initial_state(fresh))
                    m.write_private_json(config_file, fresh)
                except BaseException as error:
                    errors.append(error)
                finally:
                    released.set()
                    original_flock(fd, m.fcntl.LOCK_UN)

            worker = threading.Thread(target=update_under_held_lock, daemon=True)
            worker.start()
            outcome = {"due": None, "changed": [], "verified": [], "skipped": [], "errors": []}
            try:
                with mock.patch.object(m.fcntl, "flock", side_effect=tracked_flock), \
                        mock.patch.object(m, "read_private", side_effect=tracked_read), \
                        mock.patch.object(m, "API") as api, \
                        mock.patch.object(m, "run_due", return_value=outcome) as runner, \
                        mock.patch.object(sys, "stdout", io.StringIO()) as output:
                    self.assertEqual(m.main(["--config", str(config_file), "--wait-lock", "2"]), 0)
                    self.assertTrue(blocked.is_set())
                    self.assertEqual(api.call_args.args[0]["host"], "fresh.example.com")
                    self.assertEqual(api.call_args.args[1], "fresh-dummy-token")
                    self.assertEqual(runner.call_args.args[0]["endpoint"]["host"], "fresh.example.com")
                    self.assertNotIn("fresh-dummy-token", output.getvalue())
                    self.assertNotIn(str(old_token), reads)
                    self.assertEqual(reads[:2], [str(config_file), str(config_file)])
                worker.join(timeout=3)
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
            finally:
                original_flock(fd, m.fcntl.LOCK_UN)
                os.close(fd)

    def test_real_main_refuses_changed_lock_path_after_waiting(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            config_file = folder / "config.json"
            values = config(token_file=str(folder / "absent-token"), state_file=str(folder / "state.json"),
                            lock_file=str(folder / "original.lock"))
            m.write_private_json(config_file, values)
            m.write_private_json(values["state_file"], m.initial_state(values))
            fd = os.open(values["lock_file"], os.O_RDWR | os.O_CREAT, 0o600)
            original_flock = m.fcntl.flock
            original_flock(fd, m.fcntl.LOCK_EX | m.fcntl.LOCK_NB)
            blocked = threading.Event()
            errors = []

            def tracked_flock(descriptor, operation):
                try:
                    return original_flock(descriptor, operation)
                except BlockingIOError:
                    blocked.set()
                    raise

            def change_lock_path():
                try:
                    if not blocked.wait(3):
                        raise AssertionError("主函数没有尝试真实月度锁。")
                    changed = copy.deepcopy(values)
                    changed["lock_file"] = str(folder / "different.lock")
                    m.write_private_json(config_file, changed)
                except BaseException as error:
                    errors.append(error)
                finally:
                    original_flock(fd, m.fcntl.LOCK_UN)

            worker = threading.Thread(target=change_lock_path, daemon=True)
            worker.start()
            try:
                with mock.patch.object(m.fcntl, "flock", side_effect=tracked_flock), \
                        mock.patch.object(m, "API") as api, mock.patch.object(sys, "stderr", io.StringIO()) as output:
                    self.assertEqual(m.main(["--config", str(config_file), "--wait-lock", "2"]), 1)
                    api.assert_not_called()
                    self.assertIn("锁路径已改变", output.getvalue())
                worker.join(timeout=3)
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
            finally:
                original_flock(fd, m.fcntl.LOCK_UN)
                os.close(fd)

    def test_real_main_lock_wait_timeout_returns_failure_without_api(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            config_file = folder / "config.json"
            values = config(token_file=str(folder / "absent-token"), state_file=str(folder / "state.json"),
                            lock_file=str(folder / "monthly.lock"))
            m.write_private_json(config_file, values)
            fd = os.open(values["lock_file"], os.O_RDWR | os.O_CREAT, 0o600)
            m.fcntl.flock(fd, m.fcntl.LOCK_EX | m.fcntl.LOCK_NB)
            try:
                with mock.patch.object(m, "API") as api, mock.patch.object(sys, "stderr", io.StringIO()) as output:
                    self.assertEqual(m.main(["--config", str(config_file), "--wait-lock", "1"]), 1)
                    api.assert_not_called()
                    self.assertIn("等待月度锁超时", output.getvalue())
            finally:
                os.close(fd)

    def test_real_main_missing_journal_never_reads_token_or_calls_api(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            values = config(token_file=str(folder / "absent-token"), state_file=str(folder / "absent-state"),
                            lock_file=str(folder / "monthly.lock"))
            config_file = folder / "config.json"
            m.write_private_json(config_file, values)
            with mock.patch.object(m, "API") as api, mock.patch.object(sys, "stderr", io.StringIO()) as output:
                self.assertEqual(m.main(["--config", str(config_file)]), 1)
                api.assert_not_called()
                self.assertIn("账本缺失", output.getvalue())
            self.assertFalse(Path(values["token_file"]).exists())
            self.assertFalse(Path(values["state_file"]).exists())

    def test_state_file_is_private_atomic_json_and_can_be_read(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            m.write_private_json(path, {"value": "中文"})
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(json.loads(m.read_private(path)), {"value": "中文"})
            m.write_private_json(path, {"value": "更新"})
            self.assertEqual(json.loads(m.read_private(path)), {"value": "更新"})

    def test_symlink_and_public_token_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            real = Path(directory) / "real"
            real.write_text("secret", encoding="utf-8")
            real.chmod(0o644)
            with self.assertRaises(m.MonthlyError):
                m.read_private(real)
            real.chmod(0o600)
            link = Path(directory) / "link"
            link.symlink_to(real)
            with self.assertRaises(m.MonthlyError):
                m.read_private(link)
            with self.assertRaises(m.MonthlyError):
                m.write_private_json(link, {})

    def test_real_main_exits_without_api_or_token_when_lock_is_already_held(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            values = config(token_file=str(folder / "absent-token"), state_file=str(folder / "state.json"),
                            lock_file=str(folder / "monthly.lock"))
            config_file = folder / "config.json"
            m.write_private_json(config_file, values)
            fd = os.open(values["lock_file"], os.O_RDWR | os.O_CREAT, 0o600)
            try:
                m.fcntl.flock(fd, m.fcntl.LOCK_EX | m.fcntl.LOCK_NB)
                with mock.patch.object(m, "API") as api, mock.patch.object(sys, "stdout", io.StringIO()) as output:
                    self.assertEqual(m.main(["--config", str(config_file)]), 0)
                    api.assert_not_called()
                    self.assertIn("已有月度任务运行", output.getvalue())
                self.assertFalse(Path(values["token_file"]).exists())
            finally:
                os.close(fd)


if __name__ == "__main__":
    unittest.main()
