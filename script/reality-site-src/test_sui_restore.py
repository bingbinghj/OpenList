#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S-UI 有限恢复的隔离回归；仅模拟 API/命令和真实临时文件，不连接 VPS。

未知响应、CAS 漂移和完整当前账本都参与测试。Windows 的 UTC 日期测试
显式使用标准库 timezone.utc，不安装全局 tzdata、不改宿主时区或权限。
"""
import contextlib
import copy
import datetime
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import manager as host
import test_route_guard as route_fixture
import test_monthly as monthly_fixture
import test_backup_restore as backup_fixture
from test_youtube import inline_plan
from test_sui_access import linux_metadata


guard = host.route_guard_module()
youtube = host.youtube_module()
backup = backup_fixture.b
spec = importlib.util.spec_from_file_location("sui_restore_test_module", Path(__file__).with_name("sui-restore.py"))
restore = importlib.util.module_from_spec(spec)
restore.GUARD_MODULE, restore.YOUTUBE_MODULE, restore.BACKUP_MODULE = guard, youtube, backup
sys.modules[spec.name] = restore
spec.loader.exec_module(restore)


def receipt(service, native, feature="cn-route", status="active"):
    result = {"owner": restore.OWNER, "schema": 1, "feature": feature, "status": status,
              "service": service.unit, "binary": str(service.binary), "db_folder": str(service.db_folder),
              "managed": copy.deepcopy(native["managed"]), "parameters": copy.deepcopy(native["parameters"])}
    if "former_managed" in native:
        result["former_managed"] = copy.deepcopy(native["former_managed"])
    return result


class PayloadTests(unittest.TestCase):
    def setUp(self):
        self.service = host.SuiService("s-ui.service", Path("/fixture/sui"), Path("/fixture/db"),
                                      Path("/fixture/db/s-ui.db"), 7)

    def test_capture_uses_actual_outbound_and_preserves_custom_rule_options(self):
        native = route_fixture.plan()
        previous = receipt(self.service, native)
        native["config"]["route"]["rules"][0]["outbound"] = "actual-direct"
        native["config"]["route"]["rules"][1].update(sniffer=["tls"], timeout="3s")
        payload = restore.capture_payload("sui-cn-route", service=self.service, config=native["config"], receipt=previous)
        self.assertEqual(payload["state"]["rules"][0]["outbound"], "actual-direct")
        self.assertEqual(payload["state"]["rules"][1]["timeout"], "3s")
        self.assertNotIn("config", payload)
        self.assertNotIn("parameters", payload["state"])

    def test_custom_probe_names_are_valid_function_parameters(self):
        native = guard.build_plan(route_fixture.original(), ["vless-v4"], "existing-direct", "1.14.7",
                                  probe_domains=["probe.example.com"], initial_paths=route_fixture.SEEDS)
        payload = restore.capture_payload("sui-cn-route", service=self.service, config=native["config"],
                                          receipt=receipt(self.service, native))
        self.assertEqual(payload["state"]["rules"][0]["domain"], ["probe.example.com"])

    def test_foreign_schema_raw_base_secret_or_unsafe_seed_is_rejected(self):
        native = route_fixture.plan()
        payload = restore.capture_payload("sui-cn-route", service=self.service, config=native["config"],
                                          receipt=receipt(self.service, native))
        variants = []
        for key, value in (("owner", "foreign"), ("schema", True), ("schema", 9),
                           ("token", "never-production"), ("config", native["config"]), ("state_file", "/old/state")):
            changed = copy.deepcopy(payload)
            changed[key] = value
            variants.append(changed)
        changed = copy.deepcopy(payload)
        changed["state"]["seed_paths"][guard.DOMAIN_TAG] = "/root/.ssh/secret.srs"
        variants.append(changed)
        changed = copy.deepcopy(payload)
        changed["state"]["rules"][2]["domain_suffix"] = ["foreign.example"]
        variants.append(changed)
        for value in variants:
            with self.subTest(keys=list(value)), self.assertRaises(restore.RestoreError):
                restore.validate_payload(value)

    def test_pending_receipt_and_wrong_instance_cannot_create_payload(self):
        native = route_fixture.plan()
        for change in ({"status": "pending"}, {"binary": "/different/sui"}, {"db_folder": "/different/db"}):
            previous = dict(receipt(self.service, native), **change)
            with self.subTest(change=change), self.assertRaises(restore.RestoreError):
                restore.capture_payload("sui-cn-route", service=self.service, config=native["config"], receipt=previous)

    def test_no_receipt_does_not_adopt_matching_administrator_rules(self):
        payload = restore.capture_payload("sui-cn-route", service=self.service, config=route_fixture.plan()["config"])
        self.assertEqual(payload["state"], {"enabled": False})

    def test_monthly_payload_has_only_calendar_selection_and_timer(self):
        values = monthly_fixture.config(owner=restore.OWNER)
        payload = restore.capture_payload("sui-monthly", service=self.service, monthly_config=values, timer_enabled=True)
        self.assertEqual(set(payload["state"]["parameters"]), set(restore.MONTHLY_KEYS))
        encoded = backup.canonical(payload).decode()
        for word in ("endpoint", "token_file", "state_file", "up", "down", "expiry"):
            self.assertNotIn('"' + word + '"', encoded)


class RouteRestoreTests(unittest.TestCase):
    backup = route_fixture.InstallationTests.backup
    downloader = route_fixture.InstallationTests.downloader
    runner = route_fixture.InstallationTests.runner

    def setUp(self):
        route_fixture.InstallationTests.setUp(self)
        # 原生命令/网络一律由夹具替换；只有临时目录参与真实读写。
        self.stack.enter_context(patch.object(host.socket, "create_connection", side_effect=AssertionError("禁止真实网络")))
        self.stack.enter_context(patch.object(host.subprocess, "run", side_effect=AssertionError("禁止真实系统命令")))
        self.stack.enter_context(linux_metadata(self.paths.root))
        for value in route_fixture.SEEDS.values():
            host.write(self.paths.at(value), b"SRS\x01fixture-decoded-by-fake-checker", 0o600)
        self.api.inventory["outbounds"].extend([
            {"id": 8, "type": "direct", "tag": "new-direct"},
            {"id": 9, "type": "vless", "tag": "macao"},
            {"id": 10, "type": "socks", "tag": "new-macao"}])
        self.restorer = restore.SuiRestorer(self.deployment, host, self.args, binder=self.binder,
                                            monthly=self.lock, route_factory=self.make_router)

    def make_router(self, feature, runtime_host):
        cls = guard.RouteGuard if feature == "sui-cn-route" else youtube.YouTubeRouter
        return cls(self.deployment, runtime_host, binder=self.binder, monthly=self.lock,
                   checker=self.paths.at("/fixture/sing-box"), sleeper=self.clock.sleep,
                   clock=lambda: self.clock.now, monotonic=lambda: self.clock.elapsed,
                   downloader=self.downloader, boot_id=lambda: self.boot)

    def native(self, feature="sui-cn-route", *, cn=False):
        base = route_fixture.original()
        if cn:
            china = route_fixture.plan(base)
            base = china["config"]
            guard.private_json(self.paths.at("/var/lib/reality-site/s-ui-route-guard.json"), receipt(self.service, china))
        if feature == "sui-cn-route":
            native = route_fixture.plan(base)
            name, key = "s-ui-route-guard.json", "cn-route"
        else:
            china_receipt = guard.private_read(self.paths.at("/var/lib/reality-site/s-ui-route-guard.json")) if cn else None
            native = youtube.build_plan(base, ["vless-v4", "tuic-v6"], "existing-direct", "macao", "1.14.7",
                                        cn_previous=china_receipt)
            name, key = "s-ui-youtube.json", "youtube"
        self.api.config = copy.deepcopy(native["config"])
        previous = receipt(self.service, native, key)
        guard.private_json(self.paths.at("/var/lib/reality-site/" + name), previous)
        source = restore.capture_payload(feature, service=self.service, config=self.api.config, receipt=previous)
        return native, previous, source

    def apply(self, plan):
        with self.restorer.lock():
            result = self.restorer.apply_route(plan)
            self.assertTrue(self.restorer.verify_route(plan, result))
            return result

    def test_china_restore_uses_current_base_keeps_manual_settings_and_shared_dependencies(self):
        native, previous, source = self.native()
        self.api.config["route"]["rules"][0]["outbound"] = "new-direct"
        self.api.config["route"]["rules"][1]["timeout"] = "7s"
        self.api.config["log"]["level"] = "debug"
        foreign = {"inbound": ["other-inbound"], "domain": ["foreign.example.com"],
                   "action": "route", "outbound": "normal-outbound"}
        self.api.config["route"]["rules"].append(foreign)
        self.api.config["dns"]["final"] = guard.DNS_TAG
        plan = self.restorer.prepare_route(source, "sui-cn-route")
        self.assertEqual(plan.before["state"]["rules"][0]["outbound"], "new-direct")
        self.assertEqual(plan.before["state"]["rules"][1]["timeout"], "7s")
        self.apply(plan)
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(self.api.config["log"]["level"], "debug")
        self.assertEqual(self.api.config["route"]["rules"][-1], foreign)
        self.assertEqual(self.api.config["dns"]["final"], guard.DNS_TAG)
        self.assertEqual(self.api.config["route"]["rules"][0]["outbound"], "existing-direct")
        self.assertNotIn("timeout", self.api.config["route"]["rules"][1])
        self.assertEqual(self.lock.post_checks, [])

    def test_youtube_restore_keeps_china_block_and_unrelated_rules(self):
        native, previous, source = self.native("sui-youtube", cn=True)
        start = native["managed"]["rule_start"]
        china = copy.deepcopy(self.api.config["route"]["rules"][:5])
        self.api.config["route"]["rules"][start + 2]["outbound"] = "new-macao"
        self.api.config["log"]["level"] = "error"
        plan = self.restorer.prepare_route(source, "sui-youtube")
        self.assertEqual(plan.before["state"]["rules"][2]["outbound"], "new-macao")
        self.apply(plan)
        self.assertEqual(self.api.config["route"]["rules"][:5], china)
        self.assertEqual(self.api.config["log"]["level"], "error")
        self.assertEqual(self.api.config["route"]["rules"][start + 2]["outbound"], "macao")

    def test_legacy_youtube_backup_restores_as_two_rules_and_accepts_direct(self):
        _, _, _ = self.native("sui-youtube", cn=True)
        cname = self.paths.at("/var/lib/reality-site/s-ui-route-guard.json")
        cn = route_fixture.plan(route_fixture.original())
        old = inline_plan(cn["config"], cn_previous=guard.private_read(cname), youtube_exit="existing-direct")
        old_receipt = receipt(self.service, old, "youtube")
        source = restore.capture_payload("sui-youtube", service=self.service, config=old["config"], receipt=old_receipt)
        self.assertNotIn("rule_sets", source["state"])
        plan = self.restorer.prepare_route(source, "sui-youtube")
        self.assertEqual([rule.get("rule_set") for rule in plan.candidate["state"]["rules"]],
                         [None, [youtube.MUSIC_TAG], [youtube.YOUTUBE_TAG]])
        self.assertEqual(plan.candidate["state"]["rules"][0]["timeout"], "700ms")
        self.assertEqual(youtube.actual_outbounds(plan.candidate["state"]["rules"]),
                         ("existing-direct", "existing-direct"))
        self.apply(plan)
        self.assertEqual(self.api.config["route"]["rules"][:5], cn["managed"]["rules"])

    def test_youtube_cancel_and_restore_retains_rule_set_borrowed_by_dns(self):
        native, _, source = self.native("sui-youtube")
        dns_rule = {"rule_set": youtube.MUSIC_TAG, "action": "reject"}
        self.api.config["dns"]["rules"] = [dns_rule]
        off = restore.capture_payload("sui-youtube", service=self.service, config=route_fixture.original())
        self.apply(self.restorer.prepare_route(off, "sui-youtube"))
        self.assertEqual(self.api.config["route"]["rule_set"], native["managed"]["rule_sets"][:1])
        self.assertEqual(self.api.config["dns"]["rules"], [dns_rule])
        self.apply(self.restorer.prepare_route(source, "sui-youtube"))
        self.assertEqual(self.api.config["route"]["rule_set"], native["managed"]["rule_sets"])
        self.assertEqual(self.api.config["dns"]["rules"], [dns_rule])

    def test_cancel_china_removes_owned_rules_only_and_retains_referenced_dns(self):
        _, _, _ = self.native()
        self.api.config["dns"]["final"] = guard.DNS_TAG
        source = restore.capture_payload("sui-cn-route", service=self.service, config=route_fixture.original())
        plan = self.restorer.prepare_route(source, "sui-cn-route")
        self.apply(plan)
        self.assertEqual(self.api.config["route"]["rules"], route_fixture.original()["route"]["rules"])
        self.assertEqual(self.api.config["dns"]["servers"], [{"type": "local", "tag": guard.DNS_TAG}])

    def test_cancel_retains_rule_set_borrowed_by_a_current_administrator_rule(self):
        _, _, _ = self.native()
        foreign = {"inbound": ["other-inbound"], "rule_set": [guard.DOMAIN_TAG], "action": "reject"}
        self.api.config["route"]["rules"].append(foreign)
        source = restore.capture_payload("sui-cn-route", service=self.service, config=route_fixture.original())
        self.apply(self.restorer.prepare_route(source, "sui-cn-route"))
        self.assertEqual(self.api.config["route"]["rules"], route_fixture.original()["route"]["rules"] + [foreign])
        self.assertEqual([item["tag"] for item in self.api.config["route"]["rule_set"]], [guard.DOMAIN_TAG])

    def test_manual_edit_combined_with_ambiguous_borrowed_guard_tag_stops_without_deletion(self):
        _, _, source = self.native()
        self.api.config["route"]["rules"][0]["outbound"] = "new-direct"
        self.api.config["route"]["rules"].append({"inbound": ["other-inbound"], "rule_set": [guard.DOMAIN_TAG], "action": "reject"})
        actual = copy.deepcopy(self.api.config)
        with self.assertRaises(RuntimeError):
            self.restorer.prepare_route(source, "sui-cn-route")
        self.assertEqual(self.api.config, actual)
        self.assertEqual(self.api.saves, [])

    def test_deleted_or_wrong_type_outbound_stops_before_save(self):
        _, _, source = self.native("sui-youtube")
        self.api.inventory["outbounds"] = [row for row in self.api.inventory["outbounds"] if row["tag"] != "macao"]
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_route(source, "sui-youtube")
        self.assertEqual(self.api.saves, [])

    def test_missing_seed_and_foreign_instance_are_rejected(self):
        _, _, source = self.native()
        self.paths.at(route_fixture.SEEDS[guard.DOMAIN_TAG]).unlink()
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_route(source, "sui-cn-route")
        source["instance"]["binary"] = "/other/sui"
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_route(source, "sui-cn-route")
        self.assertEqual(self.api.saves, [])

    def test_lost_save_reply_with_confirmed_commit_is_not_repeated(self):
        _, _, source = self.native()
        self.api.config["route"]["rules"][0]["outbound"] = "new-direct"
        self.api.lose_reply = True
        self.apply(self.restorer.prepare_route(source, "sui-cn-route"))
        self.assertEqual(len(self.api.saves), 1)

    def test_unknown_save_or_stopped_core_has_no_second_save_and_keeps_pending(self):
        _, _, source = self.native()
        self.api.config["route"]["rules"][0]["outbound"] = "new-direct"
        self.api.lose_reply, self.api.commit = True, False
        plan = self.restorer.prepare_route(source, "sui-cn-route")
        with self.restorer.lock(), self.assertRaises(RuntimeError):
            self.restorer.apply_route(plan)
        self.assertEqual(len(self.api.saves), 1)
        pending = guard.private_read(self.paths.at("/var/lib/reality-site/s-ui-route-guard.json"))
        self.assertEqual(pending["status"], "pending")
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_route(source, "sui-cn-route")
        self.assertEqual(len(self.api.saves), 1)

    def test_core_stopped_does_not_use_native_automatic_rollback(self):
        _, _, source = self.native()
        self.api.config["route"]["rules"][0]["outbound"] = "new-direct"
        self.api.restart_mode = "fail-once"
        plan = self.restorer.prepare_route(source, "sui-cn-route")
        with self.restorer.lock(), self.assertRaises(restore.RestoreError):
            self.restorer.apply_route(plan)
        self.assertEqual(len(self.api.saves), 1)

    def test_coordinator_cancel_noop_and_confirmation_drift_create_no_new_backup(self):
        _, _, source = self.native()
        store = backup.BackupStore(self.paths.at("/var/lib/reality-site/backup-history"))
        record = store.finish(store.create("sui-cn-route", source, summary=("fixture",)))["record"]
        registry = backup.FeatureRegistry()
        registry.register("sui-cn-route", backup.RestoreHandler(
            lambda payload: self.restorer.prepare_route(payload, "sui-cn-route"),
            self.restorer.apply_route, self.restorer.verify_route, self.restorer.lock))
        coordinator = backup.RestoreCoordinator(store, registry)
        prepared = coordinator.prepare(record.ref)
        self.assertEqual(coordinator.restore(prepared, approved=False)["status"], "cancelled")
        self.assertEqual(coordinator.restore(prepared, approved=True)["status"], "unchanged")
        self.api.config["route"]["rules"][0]["outbound"] = "new-direct"
        prepared = coordinator.prepare(record.ref)
        self.api.config["log"]["level"] = "debug"
        with self.assertRaises(backup.BackupError):
            coordinator.restore(prepared, approved=True)
        self.assertEqual(len(store.list("sui-cn-route")), 1)
        self.assertEqual(self.api.saves, [])

    def test_coordinator_unknown_result_protects_source_and_current_snapshot(self):
        _, _, source = self.native()
        self.api.config["route"]["rules"][0]["outbound"] = "new-direct"
        self.api.commit = False
        store = backup.BackupStore(self.paths.at("/var/lib/reality-site/backup-history"), keep=1)
        record = store.finish(store.create("sui-cn-route", source, summary=("source",)))["record"]
        registry = backup.FeatureRegistry()
        registry.register("sui-cn-route", backup.RestoreHandler(
            lambda payload: self.restorer.prepare_route(payload, "sui-cn-route"),
            self.restorer.apply_route, self.restorer.verify_route, self.restorer.lock))
        coordinator = backup.RestoreCoordinator(store, registry)
        with self.assertRaises(RuntimeError):
            coordinator.restore(coordinator.prepare(record.ref), approved=True)
        records = store.list("sui-cn-route")
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual({item.manifest["status"] for item in records}, {"complete", "recovery_pending"})
        store.prune("sui-cn-route")
        self.assertEqual(len(store.list("sui-cn-route")), 2)


class PanelAPI:
    def __init__(self):
        self.values = {"webListen": "0.0.0.0", "webPort": "2095", "webPath": "/private/", "webDomain": "panel.example.com",
                       "webCertFile": "", "webKeyFile": "", "subListen": "::", "subPort": "2096", "subPath": "/sub/",
                       "subDomain": "sub.example.com", "subCertFile": "keep-cert", "subKeyFile": "keep-key",
                       "globalReset": "", "subShowInfo": "false"}
        self.saves, self.restarts = [], 0
        self.bound = self.values["webListen"]
        self.commit, self.lose_reply, self.restart_effective, self.lose_restart = True, False, True, False
        self.after_save = None

    def settings(self):
        return copy.deepcopy(self.values)

    def save_panel_listen(self, value):
        self.saves.append({"webListen": value})
        if self.commit:
            self.values["webListen"] = value
        if self.after_save:
            self.after_save(self.values)
        if self.lose_reply:
            raise OSError("fixture reply lost")

    def restart(self):
        self.restarts += 1
        if self.restart_effective:
            self.bound = self.values["webListen"]
        if self.lose_restart:
            raise OSError("fixture restart reply lost")


class NoMonthly(route_fixture.MonthlyLock):
    TIMER = "reality-site-s-ui-monthly.timer"

    def existing(self):
        return None

    def sync_endpoint(self, service, endpoint, **kwargs):
        self.synced = endpoint


class PanelRestoreTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.paths = host.Paths(self.root)
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(linux_metadata(self.root))
        self.stack.enter_context(patch.object(host.socket, "create_connection", side_effect=AssertionError("禁止真实网络")))
        self.stack.enter_context(patch.object(host.subprocess, "run", side_effect=AssertionError("禁止真实系统命令")))
        self.service = host.SuiService("s-ui.service", self.root / "sui", self.root / "db", self.root / "db/s-ui.db", 7)
        self.api = PanelAPI()
        self.monthly = NoMonthly()
        self.args = SimpleNamespace(sui_service=None, sui_ca_file=None, sui_api_insecure=False)
        self.deployment = host.Deployment(self.paths, runner=self.runner)
        self.binder = host.SuiBinder(self.deployment, api_factory=lambda *a, **kw: self.api, sleeper=lambda s: None)
        self.binder.discover_service = lambda name: self.service
        self.binder.local_addresses = lambda: {"127.0.0.1", "::1", "192.0.2.10"}
        self.binder.access_token = lambda *a: "restore-test-token"
        self.binder.panel_endpoint = lambda *a, **kw: self.binder.recovery_endpoint(
            self.api.settings(), host.SuiEndpoint("http", "panel.example.com", 2095, "/private/", "127.0.0.1"))
        self.binder.verify_panel_listener = self.listener
        self.binder.wait_api = self.wait_api
        self.binder.restore_database = lambda *a, **kw: self.fail("不得回放整库")
        self.restorer = restore.SuiRestorer(self.deployment, host, self.args, binder=self.binder, monthly=self.monthly)

    def runner(self, command, **kwargs):
        raise AssertionError("面板恢复不应执行未模拟的系统命令：" + repr(command))

    def listener(self, service, number, listen):
        if self.api.bound != listen or number != int(self.api.values["webPort"]):
            raise RuntimeError("fixture listener not yet applied")

    def wait_api(self, api, expected, *, keys=None, listener_check=None, **kwargs):
        host.SuiBinder.verify_values(api.settings(), expected, keys=keys)
        if listener_check:
            listener_check()
        return api.settings()

    def source(self, listen="127.0.0.1"):
        source = restore.capture_payload("sui-panel", service=self.service, panel_settings=self.api.settings())
        source["state"].update(listen=listen)
        return source

    def test_panel_updates_one_key_preserves_concurrent_settings_and_unknown_success_is_not_repeated(self):
        self.api.lose_reply, self.api.lose_restart = True, True
        self.api.after_save = lambda values: values.update(subPort="3000", webPath="/current/", webCertFile="new-cert", webKeyFile="new-key")
        plan = self.restorer.prepare_panel(self.source())
        with self.restorer.lock():
            result = self.restorer.apply_panel(plan)
            self.assertTrue(self.restorer.verify_panel(plan, result))
        self.assertEqual(self.api.saves, [{"webListen": "127.0.0.1"}])
        self.assertEqual(self.api.restarts, 1)
        self.assertEqual(self.api.values["subPort"], "3000")
        self.assertEqual(self.api.values["webPath"], "/current/")
        self.assertEqual(self.api.values["webCertFile"], "new-cert")
        self.assertEqual(self.monthly.post_checks, [])

    def test_panel_unknown_save_stops_without_retry_or_database_restore(self):
        self.api.lose_reply, self.api.commit = True, False
        plan = self.restorer.prepare_panel(self.source())
        with self.restorer.lock(), self.assertRaises(restore.RestoreError):
            self.restorer.apply_panel(plan)
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(self.api.restarts, 0)
        self.assertEqual(guard.private_read(self.paths.sui_panel)["restore_status"], "pending")
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_panel(self.source())

    def test_socket_must_be_verified_and_restart_is_not_repeated(self):
        self.api.restart_effective = False
        plan = self.restorer.prepare_panel(self.source())
        with self.restorer.lock(), self.assertRaises(RuntimeError):
            self.restorer.apply_panel(plan)
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(self.api.restarts, 1)

    def test_specific_historical_listen_ip_must_still_exist(self):
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_panel(self.source("192.0.2.99"))
        self.assertEqual(self.api.saves, [])
        self.assertFalse(self.paths.sui_panel.exists())

    def test_only_saved_baseline_change_does_not_save_or_restart_panel(self):
        self.api.values["webListen"] = self.api.bound = "127.0.0.1"
        source = self.source()
        source["state"]["previous_listen"] = "0.0.0.0"
        plan = self.restorer.prepare_panel(source)
        with self.restorer.lock():
            result = self.restorer.apply_panel(plan)
            self.assertTrue(self.restorer.verify_panel(plan, result))
        self.assertEqual(self.api.saves, [])
        self.assertEqual(self.api.restarts, 0)


class MonthlyRestoreTests(PanelRestoreTests):
    # 面板用例放在独立类；此类只运行月度新用例，父类夹具方法直接复用。
    test_panel_updates_one_key_preserves_concurrent_settings_and_unknown_success_is_not_repeated = None
    test_panel_unknown_save_stops_without_retry_or_database_restore = None
    test_socket_must_be_verified_and_restart_is_not_repeated = None
    test_specific_historical_listen_ip_must_still_exist = None
    test_only_saved_baseline_change_does_not_save_or_restart_panel = None

    def setUp(self):
        PanelRestoreTests.setUp(self)
        self.module = host.monthly_module()
        # 不依赖宿主缺失的 IANA 数据；测试仅使用明确的 UTC 日期。
        self.stack.enter_context(patch.object(self.module, "ZoneInfo", side_effect=lambda name:
            datetime.timezone.utc if name == "UTC" else (_ for _ in ()).throw(self.module.ZoneInfoNotFoundError(name))))
        self.lock_fixture = route_fixture.MonthlyLock()
        self.monthly = host.SuiMonthlyManager(self.deployment, binder=self.binder, module=self.module)
        self.monthly.lock = self.lock_fixture.lock
        self.monthly.clock = lambda: datetime.datetime(2026, 12, 21, tzinfo=datetime.timezone.utc)
        self.monthly_api = monthly_fixture.FakeAPI([
            monthly_fixture.client(1, expiry=int(datetime.datetime(2026, 12, 20, tzinfo=datetime.timezone.utc).timestamp())),
            monthly_fixture.client(2, expiry=int(datetime.datetime(2026, 12, 20, tzinfo=datetime.timezone.utc).timestamp()))])
        self.stack.enter_context(patch.object(self.module, "API", side_effect=lambda *a, **kw: self.monthly_api))
        # 平台适配仅限临时目录：Linux 继续使用原生私有原子写；Windows
        # 没有 fchmod/O_DIRECTORY 时使用路由模块的可移植私有原子写。
        # 完整账本迁移、文件内容、rename 和 fsync 文件均真实参与测试。
        self.stack.enter_context(patch.object(self.module, "require_linux_root", return_value=None))
        if os.name != "posix":
            self.stack.enter_context(patch.object(self.module, "write_private_json", side_effect=guard.private_json))
        self.timer_enabled = self.timer_active = True
        self.commands = []
        self.config = self.module.validate_config(monthly_fixture.config(owner=restore.OWNER, timezone="UTC", client_ids=[1, 2]))
        self.state = self.module.initial_state(self.config)
        # 创建真实完整完成记录；恢复测试开始前清空 fake API 写入日志。
        self.module.run_due(self.config, self.monthly_api, self.state,
                            now=datetime.datetime(2026, 12, 20, 0, 1, tzinfo=datetime.timezone.utc))
        self.monthly_api.saves.clear()
        self.state["extension_audit"] = {"keep": "current-only"}
        self.state.setdefault("completion_floor", {})["1"] = "2026-12"
        host.save_json(self.paths.sui_monthly_config, self.config)
        host.save_json(self.paths.sui_monthly_state, self.state)
        host.write(self.paths.sui_monthly_token, "monthly-restore-test-token\n", 0o600)
        host.save_json(self.paths.sui_monthly_receipt, {"owner": restore.OWNER, "service": self.service.unit,
                      "binary": str(self.service.binary), "db_folder": str(self.service.db_folder), "endpoint": self.config["endpoint"]})
        service_text, timer_text = self.monthly.units(self.config)
        host.write(self.paths.sui_monthly_service, service_text)
        host.write(self.paths.sui_monthly_timer, timer_text.replace("AccuracySec=1s", "AccuracySec=5s"))
        # Token 的 fstat 也要使用真实文件身份；在所有夹具文件建立后更新
        # 临时目录视图，而不是绕过生产中的打开前/打开后安全核对。
        self.stack.enter_context(linux_metadata(self.root))
        self.restorer = restore.SuiRestorer(self.deployment, host, self.args, binder=self.binder, monthly=self.monthly)

    def runner(self, command, **kwargs):
        args = list(map(str, command))
        self.commands.append(args)
        if args[:2] == ["systemctl", "is-enabled"]:
            return subprocess.CompletedProcess(args, 0 if self.timer_enabled else 1, "", "")
        if args[:2] == ["systemctl", "is-active"]:
            return subprocess.CompletedProcess(args, 0 if self.timer_active else 1, "", "")
        if args[:2] == ["systemctl", "show"]:
            text = "FragmentPath=" + str(self.paths.sui_monthly_timer) + "\nDropInPaths=\nNeedDaemonReload=no\n"
            return subprocess.CompletedProcess(args, 0, text, "")
        if args[:2] in (["systemctl", "enable"], ["systemctl", "disable"]):
            self.assertTrue(self.lock_fixture.locked)
            self.timer_enabled = self.timer_active = args[1] == "enable"
        elif args[:2] != ["systemctl", "daemon-reload"] and args[0] != "systemd-analyze":
            raise AssertionError("未模拟的命令：" + repr(args))
        return subprocess.CompletedProcess(args, 0, "", "")

    def monthly_source(self, *, ids=None, enabled=True):
        source = restore.capture_payload("sui-monthly", service=self.service, monthly_config=self.config, timer_enabled=enabled)
        if ids is not None:
            source["state"]["parameters"]["client_ids"] = ids
        return source

    def test_monthly_restore_keeps_current_completed_watermarks_retired_entries_and_all_user_values(self):
        source = self.monthly_source(ids=[1], enabled=False)
        users = copy.deepcopy(self.monthly_api.data)
        original_entry = copy.deepcopy(self.state["clients"]["1"])
        original_retired = copy.deepcopy(self.state["clients"]["2"])
        plan = self.restorer.prepare_monthly(source)
        with self.restorer.lock():
            result = self.restorer.apply_monthly(plan)
            self.assertTrue(self.restorer.verify_monthly(plan, result))
        current = host.read_json(self.paths.sui_monthly_state)
        self.assertEqual(current["clients"]["1"], original_entry)
        self.assertEqual(current["retired_clients"]["2"], original_retired)
        self.assertEqual(current["completion_floor"]["1"], "2026-12")
        self.assertEqual(current["extension_audit"], {"keep": "current-only"})
        self.assertEqual(self.monthly_api.data, users)
        self.assertEqual(self.monthly_api.saves, [])
        self.assertIn("AccuracySec=5s", self.paths.sui_monthly_timer.read_text("utf-8"))
        self.assertFalse(self.timer_enabled)
        self.assertFalse(any(args[:2] == ["systemctl", "start"] for args in self.commands))

    def test_recovering_unconfigured_source_stops_timer_without_deleting_current_plan_ledger_or_token(self):
        source = restore.capture_payload("sui-monthly", service=self.service, monthly_config=None, timer_enabled=False)
        token = self.paths.sui_monthly_token.read_bytes()
        plan = self.restorer.prepare_monthly(source)
        with self.restorer.lock():
            result = self.restorer.apply_monthly(plan)
            self.assertTrue(self.restorer.verify_monthly(plan, result))
        self.assertTrue(self.paths.sui_monthly_config.is_file())
        self.assertTrue(self.paths.sui_monthly_state.is_file())
        self.assertEqual(self.paths.sui_monthly_token.read_bytes(), token)
        self.assertFalse(self.timer_enabled)
        self.assertEqual(self.monthly_api.saves, [])

    def test_missing_current_ledger_never_initializes_or_restores_old_ledger(self):
        self.paths.sui_monthly_state.unlink()
        with self.assertRaises(RuntimeError), patch.object(self.module, "initial_state") as initializer:
            self.restorer.prepare_monthly(self.monthly_source())
        initializer.assert_not_called()
        self.assertFalse(self.paths.sui_monthly_state.exists())
        self.assertEqual(self.monthly_api.saves, [])

    def test_pending_client_request_refuses_user_calendar_migration(self):
        state = host.read_json(self.paths.sui_monthly_state)
        state["clients"]["1"]["status"] = "pending"
        host.save_json(self.paths.sui_monthly_state, state)
        with self.assertRaises(RuntimeError):
            self.restorer.prepare_monthly(self.monthly_source(ids=[1]))
        self.assertEqual(host.read_json(self.paths.sui_monthly_state), state)
        self.assertEqual(self.monthly_api.saves, [])

    def test_pending_request_can_keep_schedule_and_stop_timer_without_losing_any_intent_fields(self):
        state = host.read_json(self.paths.sui_monthly_state)
        state["clients"]["1"]["status"] = "committed_unconfirmed"
        state["clients"]["1"]["observed"] = False
        host.save_json(self.paths.sui_monthly_state, state)
        original = copy.deepcopy(state["clients"])
        plan = self.restorer.prepare_monthly(self.monthly_source(enabled=False))
        with self.restorer.lock():
            result = self.restorer.apply_monthly(plan)
            self.assertTrue(self.restorer.verify_monthly(plan, result))
        self.assertEqual(host.read_json(self.paths.sui_monthly_state)["clients"], original)
        self.assertEqual(self.monthly_api.saves, [])

    def test_partial_file_write_remains_pending_and_does_not_reset_or_initialize_users(self):
        plan = self.restorer.prepare_monthly(self.monthly_source(ids=[1], enabled=False))
        writer = self.module.write_private_json

        def fail_state(path, value):
            if Path(path) == self.paths.sui_monthly_state:
                raise OSError("fixture interruption between plan and ledger")
            return writer(path, value)

        with self.restorer.lock(), patch.object(self.module, "write_private_json", side_effect=fail_state), self.assertRaises(OSError):
            self.restorer.apply_monthly(plan)
        intent = guard.private_read(self.restorer.monthly_intent)
        self.assertEqual(intent["status"], "pending")
        folder = Path(intent["backup"])
        self.assertEqual(guard.private_read(folder / "current-ledger.json"), self.state)
        self.assertEqual(self.monthly_api.saves, [])
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_monthly(self.monthly_source(enabled=False))

    def test_timer_drop_in_or_unloaded_file_is_not_overwritten(self):
        normal = self.deployment.run

        def foreign_loaded(command, **kwargs):
            if list(map(str, command))[:2] == ["systemctl", "show"]:
                return subprocess.CompletedProcess(command, 0,
                    "FragmentPath=" + str(self.paths.sui_monthly_timer) + "\nDropInPaths=/etc/custom.conf\nNeedDaemonReload=no\n", "")
            return normal(command, **kwargs)

        original = self.paths.sui_monthly_timer.read_bytes()
        with patch.object(self.deployment, "run", side_effect=foreign_loaded), self.assertRaises(restore.RestoreError):
            self.restorer.prepare_monthly(self.monthly_source(enabled=False))
        self.assertEqual(self.paths.sui_monthly_timer.read_bytes(), original)
        self.assertEqual(self.monthly_api.saves, [])

    def test_restore_enable_rejects_unprocessed_latest_period_and_near_future_boundary(self):
        self.timer_enabled = self.timer_active = False
        state = host.read_json(self.paths.sui_monthly_state)
        state["clients"].pop("1")
        state["completion_floor"].pop("1")
        host.save_json(self.paths.sui_monthly_state, state)
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_monthly(self.monthly_source(enabled=True))
        host.save_json(self.paths.sui_monthly_state, self.state)
        self.monthly.clock = lambda: datetime.datetime(2027, 1, 19, 23, 59, 30, tzinfo=datetime.timezone.utc)
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_monthly(self.monthly_source(enabled=True))
        self.assertEqual(self.monthly_api.saves, [])
        self.assertFalse(any(args[:2] == ["systemctl", "enable"] for args in self.commands))

    def test_restore_enabled_timer_with_completed_latest_period_has_no_catchup_write(self):
        self.timer_enabled = self.timer_active = False
        source = self.monthly_source(enabled=True)
        plan = self.restorer.prepare_monthly(source)
        with self.restorer.lock():
            result = self.restorer.apply_monthly(plan)
            self.assertTrue(self.restorer.verify_monthly(plan, result))
        # 模拟 Persistent/OnBoot 在共享锁释放后补查。账期守卫保证它只
        # 跳过已完成周期，不能因恢复启用而立即发出一次清零 API 请求。
        config = self.monthly.existing()
        state = self.monthly.existing_state(config)
        outcome = self.module.run_due(config, self.monthly_api, state, now=self.monthly.clock())
        self.assertEqual(outcome["changed"], [])
        self.assertEqual(self.monthly_api.saves, [])

    def test_monthly_restore_native_artifact_is_claimed_in_the_same_operation_manifest(self):
        source = self.monthly_source(ids=[1], enabled=False)
        store = backup.BackupStore(self.paths.at("/var/lib/reality-site/backup-history"), native_root=self.paths.backups)
        record = store.finish(store.create("sui-monthly", source, summary=("source",)))["record"]

        def apply_and_refresh_metadata(plan):
            result = self.restorer.apply_monthly(plan)
            # Windows 的临时 Linux 视图在进入时建立 inode 到路径的映射。
            # 本次 apply 新建的原生材料也要加入该映射，使随后封存时的
            # path stat 和 fstat 都采用 0600 视图；真实 inode、mtime、
            # 长度、链接数和内容哈希继续由生产检查器核对，不绕过封存。
            if os.name != "posix":
                self.stack.enter_context(linux_metadata(self.root))
            return result

        registry = backup.FeatureRegistry()
        registry.register("sui-monthly", backup.RestoreHandler(self.restorer.prepare_monthly,
            apply_and_refresh_metadata, self.restorer.verify_monthly, self.restorer.lock))
        coordinator = backup.RestoreCoordinator(store, registry)
        outcome = coordinator.restore(coordinator.prepare(record.ref), approved=True)
        self.assertEqual(outcome["status"], "restored")
        current = store.read(outcome["backup"])
        artifacts = current.manifest["native_artifacts"]
        self.assertEqual(len(artifacts), 1)
        self.assertEqual(artifacts[0]["state"], "sealed", outcome["rotation_error"])
        folder = self.paths.backups / artifacts[0]["name"]
        owner = json.loads((folder / backup.NATIVE_MARKER).read_text("utf-8"))
        self.assertEqual(owner["identifier"], current.ref.identifier)
        self.assertEqual(owner["feature"], "sui-monthly")
        self.assertTrue((folder / "current-ledger.json").is_file())
        self.assertIsNone(outcome["rotation_error"])

    def test_live_expiry_native_flags_or_foreign_loaded_timer_stop_restore(self):
        source = self.monthly_source()
        current = self.monthly_api.data[1]
        current["expiry"] += 3600
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_monthly(source)
        current["expiry"] -= 3600
        current["autoReset"] = True
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_monthly(source)
        current["autoReset"] = False
        text = self.paths.sui_monthly_timer.read_text("utf-8")
        host.write(self.paths.sui_monthly_timer, text.replace("OnCalendar=", "OnCalendar=foreign ", 1))
        with self.assertRaises(restore.RestoreError):
            self.restorer.prepare_monthly(source)
        self.assertEqual(self.monthly_api.saves, [])


if __name__ == "__main__":
    unittest.main()
