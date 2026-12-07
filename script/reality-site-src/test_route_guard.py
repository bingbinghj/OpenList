#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中国目的地路由回归：临时文件和模拟 S-UI，不连接 VPS 或真实面板。"""
import contextlib
import copy
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import manager as host

guard = host.route_guard_module()
SEEDS = {guard.DOMAIN_TAG: "/usr/local/share/reality-site/rule-sets/cn-domain.srs",
         guard.IP_TAG: "/usr/local/share/reality-site/rule-sets/cn-ip.srs"}


def original():
    return {"log": {"level": "warn"}, "inbounds": [], "outbounds": [],
            "dns": {"servers": [], "rules": []},
            "route": {"rules": [{"action": "sniff"}, {"protocol": ["dns"], "action": "hijack-dns"}],
                      "final": "normal-outbound", "auto_detect_interface": True},
            "experimental": {"cache_file": {"enabled": True, "path": "existing.db"}}}


def plan(config=None, previous=None, tags=("vless-v4", "tuic-v6")):
    return guard.build_plan(config if config is not None else original(), tags, "existing-direct",
                            "1.14.7", previous=previous, initial_paths=SEEDS)


class RoutePlanTests(unittest.TestCase):
    def test_preserves_complete_original_config_and_original_route_order(self):
        before = original()
        frozen = copy.deepcopy(before)
        result = plan(before)
        self.assertEqual(before, frozen, "纯函数不能原地改动用户配置")
        for key in ("log", "inbounds", "outbounds", "experimental"):
            self.assertEqual(result["config"][key], before[key])
        self.assertEqual(result["config"]["route"]["rules"][5:], before["route"]["rules"])
        self.assertEqual(result["config"]["route"]["final"], "normal-outbound")
        self.assertEqual(result["config"]["dns"]["rules"], [])

    def test_detection_before_sniff_domain_before_resolve_ip_after_resolve(self):
        rules = plan()["managed"]["rules"]
        self.assertEqual([rule["action"] for rule in rules], ["route", "sniff", "reject", "resolve", "reject"])
        self.assertEqual(rules[0]["domain"], list(guard.PROBE_DOMAINS))
        self.assertEqual(rules[0]["port"], [80, 443])
        self.assertNotIn("domain_suffix", rules[0])
        self.assertEqual(rules[2]["rule_set"], [guard.DOMAIN_TAG])
        self.assertEqual(rules[4]["rule_set"], [guard.IP_TAG])
        for rule in rules:
            self.assertEqual(rule["inbound"], ["vless-v4", "tuic-v6"])
            self.assertNotIn("tag", rule, "route.rules 没有 tag 字段")
            self.assertNotIn("comment", rule)

    def test_empty_dns_gets_one_owned_local_resolver(self):
        result = plan()
        self.assertEqual(result["managed"]["dns_servers"], [{"type": "local", "tag": guard.DNS_TAG}])
        self.assertEqual(result["managed"]["rules"][3]["server"], guard.DNS_TAG)
        self.assertNotIn("final", result["config"]["dns"])

    def test_existing_dns_servers_rules_and_final_are_preserved(self):
        config = original()
        config["dns"] = {"servers": [{"type": "https", "tag": "my-doh", "server": "1.1.1.1"}],
                         "rules": [{"domain_suffix": ["example.net"], "server": "my-doh"}],
                         "final": "my-doh", "strategy": "prefer_ipv6"}
        result = plan(config)
        self.assertEqual(result["config"]["dns"], config["dns"])
        self.assertEqual(result["managed"]["dns_servers"], [])
        self.assertNotIn("server", result["managed"]["rules"][3])

    def test_existing_dns_policy_without_server_is_not_bypassed(self):
        config = original()
        config["dns"]["rules"] = [{"domain_suffix": ["example.net"], "action": "reject"}]
        with self.assertRaisesRegex(RuntimeError, "已有 DNS"):
            plan(config)

    def test_owned_update_is_idempotent_and_replaces_only_exact_prefix(self):
        first = plan()
        receipt = {"owner": guard.OWNER, "schema": guard.SCHEMA, "managed": first["managed"]}
        repeated = plan(first["config"], receipt)
        self.assertEqual(repeated, first)
        modified = plan(first["config"], receipt, ("tuic-v4",))
        self.assertEqual(len(modified["config"]["route"]["rules"]), 7)
        self.assertEqual(modified["config"]["route"]["rules"][5:], original()["route"]["rules"])
        self.assertEqual(modified["config"]["dns"]["servers"], first["config"]["dns"]["servers"])
        self.assertEqual(modified["managed"]["rules"][0]["inbound"], ["tuic-v4"])

    def test_modified_or_moved_managed_prefix_is_a_conflict(self):
        first = plan()
        receipt = {"owner": guard.OWNER, "schema": guard.SCHEMA, "managed": first["managed"]}
        for change in ("edit", "move"):
            config = copy.deepcopy(first["config"])
            if change == "edit":
                config["route"]["rules"][0]["port"] = [443]
            else:
                config["route"]["rules"].insert(0, {"action": "sniff"})
            with self.subTest(change=change), self.assertRaisesRegex(RuntimeError, "前缀"):
                plan(config, receipt)

    def test_nonowned_rule_set_and_dns_names_are_never_taken_over(self):
        config = original()
        config["route"]["rule_set"] = [{"type": "inline", "tag": ["mine", guard.IP_TAG], "rules": []}]
        with self.assertRaisesRegex(RuntimeError, "同名中国规则集"):
            plan(config)
        config = original()
        config["dns"]["servers"] = [{"type": "local", "tag": guard.DNS_TAG}]
        with self.assertRaisesRegex(RuntimeError, "同名 DNS"):
            plan(config)

    def test_new_reference_to_owned_dns_is_not_deleted(self):
        first = plan()
        receipt = {"owner": guard.OWNER, "schema": guard.SCHEMA, "managed": first["managed"]}
        config = copy.deepcopy(first["config"])
        config["dns"]["final"] = guard.DNS_TAG
        with self.assertRaisesRegex(RuntimeError, "引用了托管 DNS"):
            plan(config, receipt)

    def test_references_from_route_resolver_and_http_clients_are_not_deleted(self):
        first = plan()
        receipt = {"owner": guard.OWNER, "schema": guard.SCHEMA, "managed": first["managed"]}
        for place in ("route-resolver", "http-client"):
            config = copy.deepcopy(first["config"])
            if place == "route-resolver":
                config["route"]["default_domain_resolver"] = {"server": guard.DNS_TAG}
            else:
                config["http_clients"] = [{"tag": "my-client", "domain_resolver": {"server": guard.DNS_TAG}}]
            with self.subTest(place=place), self.assertRaisesRegex(RuntimeError, "引用了托管 DNS"):
                plan(config, receipt)

    def test_probe_domain_cannot_be_wildcard_ip_or_url(self):
        for value in ("*.google.com", "https://www.google.com/generate_204", "1.1.1.1", "google.com/path"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                guard.build_plan(original(), ["vless-v4"], "existing-direct", "1.14.7",
                                 probe_domains=[value], initial_paths=SEEDS)

    def test_fragment_has_only_added_rules_and_dummy_references(self):
        value = plan()
        fragment = guard.syntax_fragment(value)
        self.assertEqual(fragment["route"]["rules"], value["managed"]["rules"])
        self.assertNotIn("inbounds", fragment)
        self.assertNotIn("experimental", fragment)
        self.assertEqual(fragment["outbounds"], [{"type": "direct", "tag": "existing-direct"}])
        self.assertTrue(all("http_client" in item and "download_detour" not in item
                            for item in fragment["route"]["rule_set"]))

    def test_old_unknown_or_development_core_version_is_not_guessed(self):
        for value in ("1.13.0", "", "(devel)", "1.14.7-beta.1"):
            with self.subTest(version=value), self.assertRaises(RuntimeError):
                guard.parse_version(value)


class Clock:
    def __init__(self):
        self.now = datetime.datetime(2026, 12, 7, 12, 0, tzinfo=datetime.timezone.utc)
        self.elapsed = 0.0

    def sleep(self, seconds):
        self.now += datetime.timedelta(seconds=seconds)
        self.elapsed += seconds


class FakeAPI:
    """模拟原生 save、异步核心重建及响应丢失；不会接触真实账户。"""
    def __init__(self, clock):
        self.clock = clock
        self.config = original()
        self.inventory = {"inbounds": [
            {"id": 1, "type": "vless", "tag": "vless-v4", "enable": True},
            {"id": 2, "type": "tuic", "tag": "tuic-v6", "enable": True},
            {"id": 3, "type": "direct", "tag": "frp-service", "enable": True},
            {"id": 4, "type": "vless", "tag": "disabled", "enable": False}],
            "outbounds": [{"id": 1, "type": "direct", "tag": "existing-direct"},
                          {"id": 2, "type": "vless", "tag": "normal-outbound"}]}
        self.started = clock.now - datetime.timedelta(seconds=100)
        self.start_monotonic = clock.elapsed - 100
        self.running, self.maintenance = True, False
        self.stamp, self.supports_stamp = 1, True
        self.calls, self.saves = [], []
        self.restart_mode = "restart"
        self.lose_reply = False
        self.commit = True
        self.corrupt_after_save = False

    def request(self, name, form=None):
        self.calls.append((name, copy.deepcopy(form)))
        if name == "config":
            result = {"config": copy.deepcopy(self.config)}
            if self.supports_stamp:
                result["configStamp"] = str(self.stamp)
            return result
        if name in self.inventory:
            return {name: copy.deepcopy(self.inventory[name])}
        if name == "status?r=sys,sbd":
            uptime = max(0, int(self.clock.elapsed - self.start_monotonic)) if self.running else 0
            return {"sys": {"coreVersion": "1.14.7"}, "sbd": {"running": self.running,
                    "maintenance": self.maintenance, "stats": {"Uptime": uptime}}}
        if name == "save":
            self.saves.append(copy.deepcopy(form))
            if form["object"] != "config" or form["action"] != "set":
                raise AssertionError("必须使用原生 config/set")
            if self.supports_stamp and form.get("configBase") != str(self.stamp):
                raise RuntimeError("stale configBase")
            if self.commit:
                self.config = json.loads(form["data"])
                self.stamp += 1
                if self.restart_mode == "restart" or (self.restart_mode == "fail-once" and len(self.saves) > 1):
                    self.running = True
                    self.started = self.clock.now
                    self.start_monotonic = self.clock.elapsed
                elif self.restart_mode == "fail-once":
                    self.running = False
                if self.corrupt_after_save:
                    self.config["route"]["rules"].append({"action": "route", "outbound": "normal-outbound"})
            if self.lose_reply:
                raise OSError("reply lost")
            return None
        raise AssertionError("不得调用非原生或无关端点：" + name)


class MonthlyLock:
    def __init__(self):
        self.locked = False
        self.post_checks = []
        self.post_announcements = []

    @contextlib.contextmanager
    def lock(self):
        if self.locked:
            raise AssertionError("lock already held")
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def post_lock_check(self, allowed, *, announce=True):
        if self.locked:
            raise AssertionError("补查必须在锁外")
        self.post_checks.append(allowed)
        self.post_announcements.append(announce)


@unittest.skipUnless(os.name != "posix" or os.geteuid() == 0,
                     "Linux路由安装夹具需要root私有文件；普通CI跳过，sudo步骤执行")
class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.temp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.paths = host.Paths(Path(self.temp))
        self.clock = Clock()
        self.boot = "11111111-1111-1111-1111-111111111111"
        self.api = FakeAPI(self.clock)
        self.lock = MonthlyLock()
        self.calls, self.backups = [], []
        self.check_fail, self.decode_empty, self.seed_readable = False, False, True
        self.service = host.SuiService("s-ui.service", self.paths.at("/opt/s-ui/sui"),
            self.paths.at("/opt/s-ui/db"), self.paths.at("/opt/s-ui/db/s-ui.db"), 123, "root")
        self.binder = SimpleNamespace(discover_service=lambda requested: self.service,
            local_addresses=lambda: {"127.0.0.1", "::1"}, listeners=lambda service, endpoints: None,
            api_factory=lambda endpoint, token, **kwargs: self.api, official_backup=self.backup)
        self.deployment = host.Deployment(self.paths, runner=self.runner)
        # 使用真实共享发现/令牌逻辑，仅替换本机接口与监听系统边界；保持原有
        # 路由测试不联网，并让新增访问层也参与 Token 请求前的验证顺序。
        access = host.SuiBinder(self.deployment)
        access.local_addresses = self.binder.local_addresses
        access.listeners = self.binder.listeners
        self.binder.panel_endpoint = access.panel_endpoint
        self.binder.access_token = access.access_token
        self.manager = guard.RouteGuard(self.deployment, host, binder=self.binder,
            checker=self.paths.at("/fixture/sing-box"), sleeper=self.clock.sleep,
            clock=lambda: self.clock.now, monotonic=lambda: self.clock.elapsed,
            downloader=self.downloader, monthly=self.lock, boot_id=lambda: self.boot)
        self.args = SimpleNamespace(sui_url="http://panel.example.com:2095/8888/", sui_connect="127.0.0.1",
            sui_service=None, sui_token_file=None, sui_ca_file=None, sui_api_insecure=False,
            sui_inbound_tags="vless-v4,tuic-v6", sui_probe_outbound="existing-direct",
            sui_probe_domains="", sui_route_checker=None)
        self.settings = host.Settings(domain="files.example.com")
        self.output = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(patch.dict(os.environ, {"SUI_API_TOKEN": "route-fixture-token"}))
        self.real_ask = host.ask
        self.answer = self.stack.enter_context(patch.object(host, "ask", return_value="APPLY"))
        if os.name != "posix":
            # Windows NTFS没有0600语义；其余文件类型/链接/内容检查保留。
            self.stack.enter_context(patch.object(guard.stat, "S_IMODE", return_value=0o600))

    def backup(self, service, folder):
        self.assertTrue(self.lock.locked)
        self.backups.append((service, folder))
        host.write(folder / "s-ui-before.db", b"fixture official backup", 0o600)

    def downloader(self, url, limit, **kwargs):
        self.assertTrue(self.lock.locked)
        if url not in guard.RULE_URLS.values():
            raise AssertionError("测试只允许模拟固定规则来源")
        return b"SRS\x01fixture-only-decoded-by-fake-checker"

    def runner(self, command, **kwargs):
        self.assertTrue(self.lock.locked)
        command = [str(item) for item in command]
        self.calls.append(command)
        if "decompile" in command:
            output = Path(command[command.index("--output") + 1])
            host.save_json(output, {"version": 1, "rules": [] if self.decode_empty else [{"domain_suffix": ["cn"]}]})
        if "check" in command and self.check_fail:
            raise RuntimeError("fixture checker rejected route fragment")
        if command[:1] == ["runuser"]:
            return subprocess.CompletedProcess(command, 0 if self.seed_readable else 1, "", "")
        return subprocess.CompletedProcess(command, 0, "", "")

    def install(self):
        return self.manager.setup(self.settings, self.args)

    @contextlib.contextmanager
    def keyboard(self, answers):
        # 输入边界只模拟键盘；实际 ask 的去空白和回车取默认逻辑必须参与，
        # 避免直接 mock ask 返回默认值而漏掉真实终端回车不全选的问题。
        with patch.object(host, "ask", self.real_ask), \
             patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
             patch("builtins.input", side_effect=answers) as keyboard:
            yield keyboard

    def test_success_saves_only_native_base_config_under_shared_lock(self):
        before = copy.deepcopy(self.api.config)
        result = self.install()
        self.assertEqual(result["status"], "active")
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(self.api.saves[0]["object"], "config")
        self.assertEqual(self.api.saves[0]["configBase"], "1")
        self.assertEqual(self.api.config["route"]["rules"][5:], before["route"]["rules"])
        self.assertEqual(self.lock.post_checks, [False])
        self.assertEqual(self.lock.post_announcements, [False])
        self.assertFalse(self.lock.locked)
        self.assertEqual(len(self.backups), 1)
        self.assertEqual(len([call for call in self.calls if "decompile" in call]), 2)
        self.assertTrue(any("check" in call for call in self.calls))
        self.assertNotIn("route-fixture-token", self.output.getvalue())
        self.assertFalse(any(name in ("restartApp", "restartSb", "resetTraffic", "clients", "settings")
                             for name, form in self.api.calls))

    def test_legacy_without_stamp_is_checked_and_not_falsely_claimed_cas(self):
        self.api.supports_stamp = False
        self.install()
        self.assertNotIn("configBase", self.api.saves[0])
        self.assertIn("无法承诺", self.output.getvalue())

    def test_lost_success_reply_is_recovered_by_readback_without_resending(self):
        self.api.lose_reply = True
        result = self.install()
        self.assertEqual(result["status"], "active")
        self.assertEqual(len(self.api.saves), 1)
        self.assertIn("保存响应未收到", self.output.getvalue())

    def test_running_old_core_does_not_count_as_rebuilt_and_pending_retry_is_read_only(self):
        self.api.restart_mode = "skip"
        with self.assertRaisesRegex(RuntimeError, "未能确认"):
            self.install()
        receipt = guard.private_read(self.manager.receipt_path)
        self.assertEqual(receipt["status"], "pending")
        self.assertEqual(len(self.api.saves), 1)
        with self.assertRaisesRegex(RuntimeError, "未重发"):
            self.install()
        self.assertEqual(len(self.api.saves), 1)

    def test_pending_can_finish_after_late_core_restart_without_new_save(self):
        self.api.restart_mode = "skip"
        with self.assertRaises(RuntimeError):
            self.install()
        self.api.started = self.clock.now
        self.api.start_monotonic = self.clock.elapsed
        result = self.install()
        self.assertEqual(result["status"], "active")
        self.assertEqual(len(self.api.saves), 1)

    def test_lost_uncommitted_reply_is_kept_pending_and_never_blindly_retried(self):
        before = copy.deepcopy(self.api.config)
        self.api.commit, self.api.lose_reply = False, True
        with self.assertRaises(RuntimeError):
            self.install()
        self.assertEqual(self.api.config, before)
        with self.assertRaisesRegex(RuntimeError, "未重发"):
            self.install()
        self.assertEqual(len(self.api.saves), 1)

    def test_wall_clock_forward_jump_cannot_make_old_core_look_restarted(self):
        self.api.restart_mode = "skip"
        request = self.api.request
        def with_clock_jump(name, form=None):
            result = request(name, form)
            if name == "save":
                self.clock.now += datetime.timedelta(minutes=5)
            return result
        self.api.request = with_clock_jump
        with self.assertRaisesRegex(RuntimeError, "未能确认"):
            self.install()
        self.assertEqual(guard.private_read(self.manager.receipt_path)["status"], "pending")
        self.assertEqual(len(self.api.saves), 1)

    def test_reboot_changes_boot_id_and_pending_is_not_guessed_active(self):
        self.api.restart_mode = "skip"
        with self.assertRaises(RuntimeError):
            self.install()
        self.boot = "22222222-2222-2222-2222-222222222222"
        self.api.start_monotonic = self.clock.elapsed
        with self.assertRaisesRegex(RuntimeError, "未重发"):
            self.install()
        self.assertEqual(len(self.api.saves), 1)

    def test_delayed_status_response_without_core_restart_is_not_confirmed(self):
        self.api.restart_mode = "skip"
        request = self.api.request
        def delayed_status(name, form=None):
            result = request(name, form)
            if name == "status?r=sys,sbd" and self.api.saves:
                # 状态在服务器计算之后，回包/调度延迟3秒；Uptime值
                # 仍对应请求时的旧核心，不能把等待时间当成reset证据。
                self.clock.sleep(3)
            return result
        self.api.request = delayed_status
        with self.assertRaisesRegex(RuntimeError, "未能确认"):
            self.install()
        self.assertEqual(guard.private_read(self.manager.receipt_path)["status"], "pending")
        self.assertEqual(len(self.api.saves), 1)

    def test_definite_core_failure_rolls_back_only_this_base_config(self):
        before = copy.deepcopy(self.api.config)
        self.api.restart_mode = "fail-once"
        with self.assertRaisesRegex(RuntimeError, "已恢复本次修改前"):
            self.install()
        self.assertEqual(self.api.config, before)
        self.assertTrue(self.api.running)
        self.assertEqual(len(self.api.saves), 2)
        self.assertTrue(all(form["object"] == "config" for form in self.api.saves))
        self.assertFalse(self.manager.receipt_path.exists())

    def test_rollback_db_only_with_running_candidate_core_is_not_falsely_confirmed(self):
        receipt = self.install()
        self.api.restart_mode = "skip"
        # 模拟watchdog在回滚前把候选核心拉起；恢复POST仅改DB且没有再重建。
        # 真实基线必须是running/Uptime，不能硬编码false/0产生假阳性。
        with self.assertRaisesRegex(RuntimeError, "局部恢复结果未确认"):
            self.manager.rollback(self.api, receipt)
        self.assertTrue(self.api.running)
        pending = guard.private_read(self.manager.receipt_path)
        self.assertEqual(pending["status"], "rollback-unconfirmed")
        self.assertTrue(pending["rollback_baseline"]["running"])
        self.assertGreaterEqual(pending["rollback_baseline"]["uptime"], 3)
        count = len(self.api.saves)
        with self.assertRaisesRegex(RuntimeError, "未重发"):
            self.install()
        self.assertEqual(len(self.api.saves), count)

    def test_stale_stopped_status_followed_by_api_failures_does_not_trigger_rollback(self):
        receipt = self.install()
        status = {"running": False, "uptime": 0, "maintenance": False, "core_version": "1.14.7"}
        with patch.object(guard, "core_status", side_effect=[status, RuntimeError("offline"),
                                                            RuntimeError("offline"), RuntimeError("offline")]):
            observed = self.manager.observe(self.api, receipt, seconds=3)
        self.assertEqual(observed["kind"], "unknown")
        self.assertEqual(len(self.api.saves), 1)

    def test_concurrent_config_change_after_save_prevents_rollback(self):
        self.api.restart_mode = "fail-once"
        self.api.corrupt_after_save = True
        with self.assertRaisesRegex(RuntimeError, "未能确认"):
            self.install()
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(guard.private_read(self.manager.receipt_path)["status"], "pending")

    def test_concurrent_edit_during_confirmation_stops_before_post(self):
        def answer(prompt, default=""):
            self.api.config["log"]["level"] = "info"
            self.api.stamp += 1
            return "APPLY"
        self.answer.side_effect = answer
        with self.assertRaisesRegex(RuntimeError, "并发修改"):
            self.install()
        self.assertEqual(self.api.saves, [])
        self.assertFalse(self.manager.receipt_path.exists())

    def test_checker_failure_and_empty_srs_both_stop_before_post(self):
        self.check_fail = True
        with self.assertRaisesRegex(RuntimeError, "checker"):
            self.install()
        self.assertEqual(self.api.saves, [])
        self.check_fail, self.decode_empty = False, True
        with self.assertRaisesRegex(RuntimeError, "规则集为空"):
            self.install()
        self.assertEqual(self.api.saves, [])

    def test_cancelling_review_keeps_candidate_but_does_not_submit(self):
        self.answer.return_value = "0"
        self.assertIsNone(self.install())
        self.assertEqual(self.api.saves, [])
        self.assertEqual(len(list(self.paths.backups.glob("*/base-candidate.json"))), 1)
        self.assertFalse(self.manager.receipt_path.exists())

    def test_keyboard_enter_selects_every_enabled_proxy_type_and_excludes_other_inbounds(self):
        # 覆盖协议白名单中的每一种代理；混入非代理及停用入站，确保回车
        # 全选的是当前可选列表，不是数据库中的全部入站或固定的两个协议。
        extra_types = sorted(guard.PROXY_TYPES - {"vless", "tuic"})
        self.api.inventory["inbounds"].extend(
            {"id": index, "type": kind, "tag": kind + "-extra", "enable": True}
            for index, kind in enumerate(extra_types, 5))
        self.api.inventory["inbounds"].append(
            {"id": 99, "type": "tun", "tag": "unrelated-tun", "enable": True})
        self.args.sui_inbound_tags = None
        expected = ["vless-v4", "tuic-v6"] + [kind + "-extra" for kind in extra_types]
        with self.keyboard(["", "APPLY"]) as keyboard:
            result = self.install()
        self.assertEqual(result["parameters"]["inbound_tags"], expected)
        self.assertEqual(result["managed"]["rules"][0]["inbound"], expected)
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(keyboard.call_count, 2)
        prompt = keyboard.call_args_list[0].args[0]
        self.assertIn("回车全选", prompt)
        self.assertIn("[" + ",".join(map(str, range(1, len(expected) + 1))) + "]", prompt)
        for excluded in ("frp-service", "disabled", "unrelated-tun"):
            self.assertNotIn(excluded, result["parameters"]["inbound_tags"])

    def test_keyboard_enter_replaces_previous_subset_with_all_currently_selectable_inbounds(self):
        self.args.sui_inbound_tags = "vless-v4"
        first = self.install()
        self.assertEqual(first["parameters"]["inbound_tags"], ["vless-v4"])
        # 真实写入旧子集回执后重新安装；回车不能继承上次子集而漏掉 TUIC。
        self.args.sui_inbound_tags = None
        with self.keyboard(["", "APPLY"]):
            repeated = self.install()
        self.assertEqual(repeated["parameters"]["inbound_tags"], ["vless-v4", "tuic-v6"])
        self.assertEqual(guard.private_read(self.manager.receipt_path)["parameters"]["inbound_tags"],
                         ["vless-v4", "tuic-v6"])
        self.assertEqual(len(self.api.saves), 2)

    def test_keyboard_manual_subset_remains_selectable_and_deduplicated(self):
        self.args.sui_inbound_tags = None
        with self.keyboard([" 2, 2 ", "APPLY"]):
            result = self.install()
        self.assertEqual(result["parameters"]["inbound_tags"], ["tuic-v6"])
        self.assertEqual(result["managed"]["rules"][0]["inbound"], ["tuic-v6"])
        self.assertEqual(len(self.api.saves), 1)

    def test_keyboard_invalid_selection_stops_before_backup_review_or_post(self):
        self.args.sui_inbound_tags = None
        for value in ("0", "3", "-1", "1,a", "1,,2", "1.0"):
            with self.subTest(value=value), self.keyboard([value]) as keyboard:
                with self.assertRaisesRegex(ValueError, "有效的入站序号|超出列表"):
                    self.install()
                self.assertEqual(keyboard.call_count, 1, "无效选择不能进入 APPLY 确认")
            self.assertEqual(self.api.saves, [])
            self.assertEqual(self.backups, [])
            self.assertFalse(self.manager.receipt_path.exists())

    def test_explicit_valid_tag_subset_bypasses_only_the_index_prompt(self):
        self.args.sui_inbound_tags = "tuic-v6"
        result = self.install()
        self.assertEqual(result["parameters"]["inbound_tags"], ["tuic-v6"])
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(self.answer.call_count, 1, "显式 tag 仍需最终 APPLY 确认")
        self.assertNotIn("选择入站序号", self.answer.call_args.args[0])

    def test_nonproxy_disabled_or_unknown_inbound_cannot_be_selected(self):
        for tags in ("frp-service", "disabled", "unknown"):
            self.args.sui_inbound_tags = tags
            with self.subTest(tags=tags), self.assertRaisesRegex(ValueError, "不是已启用"):
                self.install()
        self.assertEqual(self.api.saves, [])

    def test_unknown_or_nondirect_probe_outbound_is_rejected(self):
        self.args.sui_probe_outbound = "normal-outbound"
        with self.assertRaisesRegex(ValueError, "existing direct|现有 direct"):
            self.install()
        self.assertEqual(self.api.saves, [])

    def test_identical_active_install_does_not_restart_again(self):
        first = self.install()
        self.clock.sleep(1)
        repeated = self.install()
        self.assertEqual(repeated["target_hash"], first["target_hash"])
        self.assertEqual(len(self.api.saves), 1)

    def test_nonroot_sui_seed_readability_is_checked_without_relaxing_private_files(self):
        self.service = host.SuiService(self.service.unit, self.service.binary, self.service.db_folder,
                                      self.service.database, self.service.pid, "sui-user")
        self.seed_readable = False
        with self.assertRaisesRegex(RuntimeError, "不能读取规则种子"):
            self.install()
        self.assertEqual(self.api.saves, [])
        self.assertTrue(str(self.manager.seed_folder).replace("\\", "/").endswith("usr/local/share/reality-site/rule-sets"))

    def checker_asset(self):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            member = tarfile.TarInfo("sing-box-1.14.7-linux-amd64/sing-box")
            content = b"fixture checker, never executed"
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
        payload = data.getvalue()
        url = "https://github.com/SagerNet/sing-box/releases/download/v1.14.7/sing-box-1.14.7-linux-amd64.tar.gz"
        release = {"tag_name": "v1.14.7", "draft": False, "prerelease": False, "assets": [{
            "name": "sing-box-1.14.7-linux-amd64.tar.gz", "size": len(payload),
            "digest": "sha256:" + hashlib.sha256(payload).hexdigest(), "browser_download_url": url}]}
        return release, payload

    def test_official_checker_digest_failure_stops_before_execution_or_save(self):
        release, payload = self.checker_asset()
        release["assets"][0]["digest"] = "sha256:" + "0" * 64
        self.manager.checker = None
        self.manager.download = lambda url, limit, **kwargs: json.dumps(release).encode() if "api.github.com" in url else payload
        with patch.object(guard.platform, "system", return_value="Linux"), \
             patch.object(guard.platform, "machine", return_value="x86_64"), \
             patch.object(guard.shutil, "which", return_value=None), \
             patch.object(self.manager, "checker_version", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "SHA256 校验失败"):
                with self.manager.matching_checker(self.args, "1.14.7"):
                    self.fail("未校验资产不能交给执行器")
        self.assertEqual(self.api.saves, [])

    def test_verified_official_checker_is_temporary_and_removed_after_use(self):
        release, payload = self.checker_asset()
        self.manager.checker = None
        self.manager.download = lambda url, limit, **kwargs: json.dumps(release).encode() if "api.github.com" in url else payload
        version = lambda binary, expected: "reality-route-check-" in str(binary)
        with patch.object(guard.platform, "system", return_value="Linux"), \
             patch.object(guard.platform, "machine", return_value="x86_64"), \
             patch.object(guard.shutil, "which", return_value=None), \
             patch.object(self.manager, "checker_version", side_effect=version):
            with self.manager.matching_checker(self.args, "1.14.7") as binary:
                self.assertTrue(binary.is_file())
                self.assertEqual(binary.read_bytes(), b"fixture checker, never executed")
                temporary = binary.parent
            self.assertFalse(temporary.exists(), "临时checker不能留下安装到系统的核心")
        self.assertEqual(self.api.saves, [])


@unittest.skipUnless(os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0,
                     "真实POSIX权限/umask回归只在Linux root步骤执行")
class PrivateFileTests(unittest.TestCase):
    def test_umask077_new_share_directories_and_seed_are_readable_and_private_receipt_is_not(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old = os.umask(0o077)
            try:
                folder = root / "share" / "reality-site" / "rule-sets"
                seed, digest = guard.install_seed(folder, guard.IP_TAG, b"SRS\x01fixture-seed")
                guard.private_json(root / "private-receipt.json", {"owner": guard.OWNER})
            finally:
                os.umask(old)
            self.assertEqual(guard.stat.S_IMODE(seed.stat().st_mode), 0o644)
            for directory in (folder, folder.parent, folder.parent.parent):
                self.assertEqual(guard.stat.S_IMODE(directory.stat().st_mode), 0o755)
            self.assertEqual(guard.stat.S_IMODE((root / "private-receipt.json").stat().st_mode), 0o600)

    def test_existing_restricted_share_directory_is_not_silently_relaxed(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "owned-existing"
            folder.mkdir(mode=0o700)
            guard.install_seed(folder, guard.IP_TAG, b"SRS\x01fixture-seed")
            self.assertEqual(guard.stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_private_receipt_rejects_symlink_hardlink_and_other_user_permissions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            receipt = root / "receipt.json"
            guard.private_json(receipt, {"owner": guard.OWNER})
            linked = root / "linked.json"
            linked.symlink_to(receipt)
            with self.assertRaises(RuntimeError):
                guard.private_read(linked)
            linked.unlink()
            os.link(receipt, linked)
            with self.assertRaises(RuntimeError):
                guard.private_read(receipt)
            linked.unlink()
            receipt.chmod(0o644)
            with self.assertRaises(RuntimeError):
                guard.private_read(receipt)


if __name__ == "__main__":
    unittest.main()
