#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新路由和撤销回归；临时目录、假 API 与假 checker，不连接真实 VPS。"""
import copy
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import manager as host
import test_route_guard as fixtures


guard = host.route_guard_module()
youtube = host.youtube_module()
TAGS = ("vless-v4", "tuic-v6")


def cn_plan(config=None):
    return guard.build_plan(config if config is not None else fixtures.original(), TAGS,
                            "existing-direct", "1.14.7", initial_paths=fixtures.SEEDS)


def receipt(plan, *, feature="cn-route", **extra):
    result = {"owner": guard.OWNER, "schema": guard.SCHEMA, "status": "active", "feature": feature,
              "managed": copy.deepcopy(plan["managed"]), "parameters": copy.deepcopy(plan["parameters"]), **extra}
    if "former_managed" in plan:
        result["former_managed"] = copy.deepcopy(plan["former_managed"])
    return result


def yt_plan(config=None, *, previous=None, cn_previous=None, tags=TAGS):
    return youtube.build_plan(config if config is not None else fixtures.original(), tags,
                              "existing-direct", "macau-proxy", "1.14.7", previous=previous,
                              cn_previous=cn_previous)


def media_outbound(plan, domain):
    # 对计划中的域名路由做语义查询，确认页面和共享媒体的真实选择方向，
    # 不把 sniff/resolve 当作终结路由，也不模拟网络或宣称实测播放器行为。
    for rule in plan["managed"]["rules"]:
        if rule.get("action") != "route":
            continue
        exact = rule.get("domain", [])
        suffixes = rule.get("domain_suffix", [])
        if domain in exact or any(domain == suffix or domain.endswith("." + suffix) for suffix in suffixes):
            return rule["outbound"]
    return None


class RouteOwnershipTests(unittest.TestCase):
    def test_cancel_china_keeps_later_youtube_and_all_manual_config(self):
        cn = cn_plan()
        cr = receipt(cn)
        yt = yt_plan(cn["config"], cn_previous=cr)
        live = copy.deepcopy(yt["config"])
        foreign = {"domain_suffix": ["private.example"], "action": "route", "outbound": "manual-out"}
        live["route"]["rules"].append(foreign)
        live["log"]["level"] = "info"
        frozen = copy.deepcopy(live)
        cancelled = guard.build_removal_plan(live, cr, "1.14.7")
        self.assertEqual(live, frozen, "撤销纯函数不能原地改变实时配置")
        self.assertEqual(cancelled["config"]["log"], live["log"])
        self.assertEqual(cancelled["config"]["route"]["rules"], live["route"]["rules"][5:])
        self.assertTrue(all(rule in cancelled["config"]["route"]["rules"] for rule in yt["managed"]["rules"]))
        self.assertEqual(cancelled["managed"], {"rules": [], "rule_sets": [], "dns_servers": []})
        self.assertEqual(cancelled["final_status"], "removed")

    def test_cancel_china_retains_rule_set_and_dns_with_foreign_references(self):
        first = cn_plan()
        live = copy.deepcopy(first["config"])
        foreign = {"rule_set": [guard.DOMAIN_TAG], "action": "route", "outbound": "manual-out"}
        live["route"]["rules"].append(foreign)
        live["route"]["default_domain_resolver"] = guard.DNS_TAG
        cancelled = guard.build_removal_plan(live, receipt(first), "1.14.7")
        self.assertEqual([item["tag"] for item in cancelled["config"]["route"]["rule_set"]], [guard.DOMAIN_TAG])
        self.assertEqual(cancelled["config"]["dns"]["servers"], first["managed"]["dns_servers"])
        self.assertEqual(cancelled["managed"]["rule_sets"], [first["managed"]["rule_sets"][0]])
        self.assertEqual(cancelled["config"]["route"]["rules"][-1], foreign)
        removed = receipt(cancelled, status="removed")
        reinstated = guard.build_plan(cancelled["config"], TAGS, "existing-direct", "1.14.7",
                                      previous=removed, initial_paths=fixtures.SEEDS)
        self.assertEqual(reinstated["config"], live, "重新启用不能把保留的共享依赖变为重复或悬空 tag")

    def test_dns_http_client_reference_is_retained(self):
        first = cn_plan()
        live = copy.deepcopy(first["config"])
        live["experimental"]["external_ui_download_http_client"] = {"domain_resolver": guard.DNS_TAG}
        cancelled = guard.build_removal_plan(live, receipt(first), "1.14.7")
        self.assertEqual(cancelled["config"]["dns"]["servers"], first["managed"]["dns_servers"])

    def test_reinstall_retained_local_dns_preserves_new_manual_dns_policy(self):
        first = cn_plan()
        live = copy.deepcopy(first["config"])
        live["experimental"]["external_ui_download_http_client"] = {"domain_resolver": guard.DNS_TAG}
        cancelled = guard.build_removal_plan(live, receipt(first), "1.14.7")
        current = copy.deepcopy(cancelled["config"])
        current["dns"]["servers"].append({"type": "https", "tag": "manual-doh", "server": "1.1.1.1"})
        current["dns"]["final"] = "manual-doh"
        current["dns"]["rules"] = [{"domain_suffix": ["example.com"], "action": "route", "server": "manual-doh"}]
        installed = guard.build_plan(current, TAGS, "existing-direct", "1.14.7",
                                     previous=receipt(cancelled, status="removed"), initial_paths=fixtures.SEEDS)
        self.assertNotIn("server", installed["managed"]["rules"][3])
        self.assertEqual(installed["config"]["dns"]["final"], "manual-doh")
        self.assertEqual(installed["config"]["dns"]["rules"], current["dns"]["rules"])
        self.assertEqual({item["tag"] for item in installed["config"]["dns"]["servers"]}, {guard.DNS_TAG, "manual-doh"})

    def test_cancel_china_keeps_foreign_set_that_reuses_initial_path(self):
        first = cn_plan()
        live = copy.deepcopy(first["config"])
        shared = dict(first["managed"]["rule_sets"][0], tag="manual-cn")
        live["route"]["rule_set"].append(shared)
        cancelled = guard.build_removal_plan(live, receipt(first), "1.14.7")
        self.assertEqual(cancelled["config"]["route"]["rule_set"], [shared])

    def test_ambiguous_or_interleaved_china_cancel_does_not_remove_foreign_rules(self):
        first = cn_plan()
        for duplicate in (True, False):
            live = copy.deepcopy(first["config"])
            if duplicate:
                live["route"]["rules"].extend(first["managed"]["rules"])
            else:
                live["route"]["rules"].insert(2, {"action": "sniff"})
            frozen = copy.deepcopy(live)
            with self.subTest(duplicate=duplicate), self.assertRaisesRegex(RuntimeError, "归属歧义"):
                guard.build_removal_plan(live, receipt(first), "1.14.7")
            self.assertEqual(live, frozen)

    def test_music_site_and_shared_video_are_direct_but_youtube_page_uses_macau(self):
        plan = yt_plan()
        for domain in ("music.youtube.com", "youtubei.googleapis.com", "i.ytimg.com", "rr1.googlevideo.com"):
            with self.subTest(domain=domain):
                self.assertEqual(media_outbound(plan, domain), "existing-direct")
        for domain in ("www.youtube.com", "youtu.be", "www.youtube-nocookie.com"):
            with self.subTest(domain=domain):
                self.assertEqual(media_outbound(plan, domain), "macau-proxy")
        for domain in ("maps.googleapis.com", "fonts.gstatic.com", "www.google.com", "photos.ggpht.com"):
            with self.subTest(domain=domain):
                self.assertIsNone(media_outbound(plan, domain), "不能把整个 Google 域名族强制改为直连")

    def test_youtube_insert_preserves_dns_rejects_and_china_precedence(self):
        original = fixtures.original()
        pre = {"port": [25], "action": "reject"}
        ordinary = {"action": "route", "outbound": "normal-outbound"}
        original["route"]["rules"].extend([pre, ordinary])
        cn = cn_plan(original)
        plan = yt_plan(cn["config"], cn_previous=receipt(cn))
        self.assertEqual(plan["config"]["route"]["rules"][:5], cn["managed"]["rules"])
        index = plan["managed"]["rule_start"]
        self.assertEqual(plan["config"]["route"]["rules"][5:index], original["route"]["rules"][:-1])
        self.assertEqual(plan["config"]["route"]["rules"][-1], ordinary)

    def test_front_catch_all_conflict_is_reported_without_bypassing_china(self):
        cn = cn_plan()
        live = copy.deepcopy(cn["config"])
        live["route"]["rules"].insert(0, {"action": "route", "outbound": "manual-out"})
        frozen = copy.deepcopy(live)
        with self.assertRaisesRegex(RuntimeError, "抢先匹配"):
            yt_plan(live, cn_previous=receipt(cn))
        self.assertEqual(live, frozen)

    def test_unrelated_route_before_private_ip_reject_does_not_bypass_protection(self):
        config = fixtures.original()
        unrelated = {"inbound": ["vless-v4"], "domain_suffix": ["example.com"],
                     "action": "route", "outbound": "existing-direct"}
        reject = {"inbound": ["vless-v4"], "ip_cidr": ["10.0.0.0/8"], "action": "reject"}
        catch_all = {"inbound": ["vless-v4"], "action": "route", "outbound": "existing-direct"}
        config["route"]["rules"] = [unrelated, reject, catch_all]
        plan = yt_plan(config)
        self.assertEqual(plan["managed"]["rule_start"], 2)
        self.assertEqual(plan["config"]["route"]["rules"][:2], [unrelated, reject])
        self.assertEqual(plan["config"]["route"]["rules"][-1], catch_all)

    def test_media_route_before_later_reject_is_a_conflict_not_a_bypass(self):
        config = fixtures.original()
        config["route"]["rules"] = [
            {"domain_suffix": ["youtube.com"], "action": "route", "outbound": "manual-out"},
            {"ip_cidr": ["10.0.0.0/8"], "action": "reject"},
            {"action": "route", "outbound": "normal-outbound"}]
        frozen = copy.deepcopy(config)
        with self.assertRaisesRegex(RuntimeError, "抢先匹配"):
            yt_plan(config)
        self.assertEqual(config, frozen)

    def test_youtube_noop_update_and_cancel_leave_china_unchanged(self):
        cn = cn_plan()
        cr = receipt(cn)
        plan = yt_plan(cn["config"], cn_previous=cr)
        yr = receipt(plan, feature="youtube")
        repeated = yt_plan(plan["config"], previous=yr, cn_previous=cr)
        self.assertEqual(repeated, plan)
        cancelled = youtube.build_removal_plan(plan["config"], yr, "1.14.7")
        self.assertEqual(cancelled["config"], cn["config"])

    def test_youtube_live_outbound_edit_is_used_and_foreign_suffix_is_preserved(self):
        plan = yt_plan()
        live = copy.deepcopy(plan["config"])
        index = plan["managed"]["rule_start"]
        live["route"]["rules"][index + 3]["outbound"] = "new-macau"
        manual = {"domain": ["example.com"], "action": "route", "outbound": "manual-out"}
        live["route"]["rules"].append(manual)
        current = youtube.live_block(live, receipt(plan, feature="youtube"))
        self.assertEqual(current["rules"][3]["outbound"], "new-macau")
        cancelled = youtube.build_removal_plan(live, receipt(plan, feature="youtube"), "1.14.7")
        self.assertEqual(cancelled["config"]["route"]["rules"][-1], manual)

    def test_select_youtube_keeps_live_music_shared_and_sniff_in_place(self):
        first = yt_plan()
        live = copy.deepcopy(first["config"])
        start = first["managed"]["rule_start"]
        live["route"]["rules"][start]["timeout"] = "700ms"
        live["route"]["rules"][start + 1]["outbound"] = "manual-music-direct"
        live["route"]["rules"][start + 2]["outbound"] = "manual-shared-direct"
        live["route"]["rules"].append({"domain": ["admin.example.com"], "action": "route", "outbound": "admin-exit"})
        live["log"]["level"] = "debug"
        frozen = copy.deepcopy(live)
        updated = youtube.build_app_update_plan(live, receipt(first, feature="youtube"),
                                                "youtube", "new-macau", "1.14.8")
        expected = copy.deepcopy(frozen)
        expected["route"]["rules"][start + 3]["outbound"] = "new-macau"
        self.assertEqual(live, frozen, "局部计划不得原地修改当前配置")
        self.assertEqual(updated["config"], expected)
        self.assertEqual(updated["parameters"]["direct_outbound"], "manual-music-direct")
        self.assertEqual(media_outbound(updated, "music.youtube.com"), "manual-music-direct")
        self.assertEqual(media_outbound(updated, "rr1.googlevideo.com"), "manual-shared-direct")
        self.assertEqual(media_outbound(updated, "www.youtube.com"), "new-macau")

    def test_select_music_keeps_live_youtube_and_updates_shared_media_with_music(self):
        first = yt_plan()
        live = copy.deepcopy(first["config"])
        start = first["managed"]["rule_start"]
        live["route"]["rules"][start + 3]["outbound"] = "admin-youtube-exit"
        frozen = copy.deepcopy(live)
        updated = youtube.build_app_update_plan(live, receipt(first, feature="youtube"),
                                                "music", "new-music-direct", "1.14.7")
        expected = copy.deepcopy(frozen)
        for index in (1, 2):
            expected["route"]["rules"][start + index]["outbound"] = "new-music-direct"
        self.assertEqual(updated["config"], expected)
        self.assertEqual(updated["parameters"]["youtube_outbound"], "admin-youtube-exit")
        self.assertEqual(media_outbound(updated, "rr1.googlevideo.com"), "new-music-direct")
        self.assertEqual(media_outbound(updated, "www.youtube.com"), "admin-youtube-exit")
        self.assertEqual(live, frozen)

    def test_select_one_app_preserves_complete_block_manually_moved_after_new_rule(self):
        first = yt_plan()
        live = copy.deepcopy(first["config"])
        manual = {"domain": ["admin.example.com"], "action": "route", "outbound": "admin-exit"}
        live["route"]["rules"].insert(0, manual)
        updated = youtube.build_app_update_plan(live, receipt(first, feature="youtube"),
                                                "youtube", "new-macau", "1.14.7")
        self.assertEqual(updated["managed"]["rule_start"], first["managed"]["rule_start"] + 1)
        self.assertEqual(updated["config"]["route"]["rules"][0], manual)
        self.assertEqual(updated["managed"]["rules"][:3], first["managed"]["rules"][:3])

    def test_single_app_update_rejects_unknown_application_without_changing_input(self):
        first = yt_plan()
        frozen = copy.deepcopy(first["config"])
        with self.assertRaisesRegex(ValueError, "youtube.*music"):
            youtube.build_app_update_plan(first["config"], receipt(first, feature="youtube"),
                                           "other", "new-macau", "1.14.7")
        self.assertEqual(first["config"], frozen)

    def test_interleaved_or_duplicate_youtube_blocks_are_not_guessed(self):
        plan = yt_plan()
        for duplicate in (True, False):
            live = copy.deepcopy(plan["config"])
            if duplicate:
                live["route"]["rules"].extend(plan["managed"]["rules"])
            else:
                live["route"]["rules"].insert(plan["managed"]["rule_start"] + 2, {"action": "sniff"})
            with self.subTest(duplicate=duplicate), self.assertRaisesRegex(RuntimeError, "归属"):
                youtube.build_removal_plan(live, receipt(plan, feature="youtube"), "1.14.7")

    def test_partial_restoration_after_cancel_stops_before_duplicate_install(self):
        first = cn_plan()
        cancelled = guard.build_removal_plan(first["config"], receipt(first), "1.14.7")
        live = copy.deepcopy(cancelled["config"])
        live["route"]["rules"].append(first["managed"]["rules"][2])
        with self.assertRaisesRegex(RuntimeError, "部分恢复"):
            guard.build_plan(live, TAGS, "existing-direct", "1.14.7",
                             previous=receipt(cancelled, status="removed"), initial_paths=fixtures.SEEDS)


class InstallFixture:
    backup = fixtures.InstallationTests.backup
    downloader = fixtures.InstallationTests.downloader
    runner = fixtures.InstallationTests.runner
    keyboard = fixtures.InstallationTests.keyboard

    def setUp(self):
        fixtures.InstallationTests.setUp(self)
        self.china_manager = self.manager
        self.manager = youtube.YouTubeRouter(self.deployment, host, binder=self.binder,
            checker=self.paths.at("/fixture/sing-box"), sleeper=self.clock.sleep,
            clock=lambda: self.clock.now, monotonic=lambda: self.clock.elapsed,
            downloader=self.downloader, monthly=self.lock, boot_id=lambda: self.boot)
        self.args.sui_music_outbound = "existing-direct"
        self.args.sui_youtube_outbound = "normal-outbound"

    def install(self, *, remove=False):
        return self.manager.setup(self.settings, self.args, remove=remove)


@unittest.skipUnless(os.name != "posix" or os.geteuid() == 0, "Linux 私有文件夹具需 root")
class RouteOperationTests(InstallFixture, unittest.TestCase):
    def test_youtube_submenu_update_keeps_existing_scope_when_live_inventory_grows(self):
        first = self.install()
        self.api.inventory["inbounds"].append({"id": 5, "type": "socks", "tag": "new-relay", "enable": True})
        self.api.inventory["outbounds"] += [
            {"id": 3, "type": "direct", "tag": "admin-shared-direct"},
            {"id": 4, "type": "vless", "tag": "new-macau"}]
        start = first["managed"]["rule_start"]
        self.api.config["route"]["rules"][start + 2]["outbound"] = "admin-shared-direct"
        self.api.config["route"]["rules"][start]["timeout"] = "700ms"
        self.api.config["log"]["level"] = "debug"
        self.api.stamp += 1
        frozen = copy.deepcopy(self.api.config)
        self.args.sui_youtube_app = "youtube"
        self.args.sui_inbound_tags = None
        self.args.sui_youtube_outbound = None
        self.args.sui_music_outbound = "must-not-replace-music"
        with self.keyboard(["new-macau", "y"]) as keyboard:
            updated = self.install()
        expected = copy.deepcopy(frozen)
        expected["route"]["rules"][start + 3]["outbound"] = "new-macau"
        self.assertEqual(self.api.config, expected)
        self.assertEqual(updated["parameters"]["inbound_tags"], list(TAGS))
        self.assertEqual(len(self.api.saves), 2)
        self.assertEqual(keyboard.call_count, 2, "已有块的单应用更新只询问本应用出站及y/n确认")
        self.assertFalse(any("入站序号" in call.args[0] for call in keyboard.call_args_list))
        self.assertIn("本次仅修改 YouTube 出站", self.output.getvalue())

    def test_music_submenu_update_preserves_manual_live_youtube_value_instead_of_old_receipt(self):
        first = self.install()
        self.api.inventory["outbounds"] += [
            {"id": 3, "type": "direct", "tag": "new-music-direct"},
            {"id": 4, "type": "vless", "tag": "admin-youtube-exit"}]
        start = first["managed"]["rule_start"]
        self.api.config["route"]["rules"][start + 3]["outbound"] = "admin-youtube-exit"
        self.api.stamp += 1
        frozen = copy.deepcopy(self.api.config)
        self.args.sui_youtube_app = "music"
        self.args.sui_inbound_tags = None
        self.args.sui_youtube_outbound = "must-not-replace-youtube"
        self.args.sui_music_outbound = None
        with self.keyboard(["new-music-direct", "y"]) as keyboard:
            updated = self.install()
        expected = copy.deepcopy(frozen)
        for index in (1, 2):
            expected["route"]["rules"][start + index]["outbound"] = "new-music-direct"
        self.assertEqual(self.api.config, expected)
        self.assertEqual(updated["parameters"]["youtube_outbound"], "admin-youtube-exit")
        self.assertEqual(len(self.api.saves), 2)
        self.assertEqual(keyboard.call_count, 2)

    def test_single_app_noop_reads_live_other_routes_without_backup_or_rebuilding(self):
        self.install()
        self.api.inventory["outbounds"].append({"id": 3, "type": "direct", "tag": "admin-shared-direct"})
        current = guard.private_read(self.manager.receipt_path)
        start = current["managed"]["rule_start"]
        self.api.config["route"]["rules"][start + 2]["outbound"] = "admin-shared-direct"
        self.api.stamp += 1
        frozen = copy.deepcopy(self.api.config)
        count = len(self.backups)
        self.args.sui_youtube_app = "youtube"
        self.args.sui_inbound_tags = None
        self.args.sui_youtube_outbound = None
        with self.keyboard([""]) as keyboard:
            refreshed = self.install()
        self.assertEqual(self.api.config, frozen)
        self.assertEqual(refreshed["managed"]["rules"][2]["outbound"], "admin-shared-direct")
        self.assertEqual(refreshed["backup"], current["backup"])
        self.assertEqual(len(self.backups), count)
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(keyboard.call_count, 1)

    def test_single_app_confirmation_enter_cancels_without_changing_other_routes_or_receipt(self):
        self.install()
        self.api.inventory["outbounds"].append({"id": 3, "type": "vless", "tag": "new-macau"})
        self.args.sui_youtube_app = "youtube"
        self.args.sui_youtube_outbound = "new-macau"
        frozen = copy.deepcopy(self.api.config)
        saved_receipt = self.manager.receipt_path.read_bytes()
        with self.keyboard([""]):
            self.assertIsNone(self.install())
        self.assertEqual(self.api.config, frozen)
        self.assertEqual(self.manager.receipt_path.read_bytes(), saved_receipt)
        self.assertEqual(len(self.api.saves), 1)

    def test_single_app_update_stops_when_other_application_live_outbound_is_no_longer_valid(self):
        first = self.install()
        self.args.sui_youtube_app = "music"
        self.api.inventory["outbounds"] = [row for row in self.api.inventory["outbounds"]
                                           if row["tag"] != "normal-outbound"]
        frozen = copy.deepcopy(self.api.config)
        old_receipt = self.manager.receipt_path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "另一应用 YouTube.*失效"):
            self.install()
        self.assertEqual(self.api.config, frozen)
        self.assertEqual(self.manager.receipt_path.read_bytes(), old_receipt)
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(first["status"], "active")

    def test_youtube_single_update_stops_when_music_direct_acquires_detour(self):
        self.install()
        self.api.inventory["outbounds"][0]["detour"] = "normal-outbound"
        self.args.sui_youtube_app = "youtube"
        frozen = copy.deepcopy(self.api.config)
        with self.assertRaisesRegex(RuntimeError, "另一应用 Music.*失效"):
            self.install()
        self.assertEqual(self.api.config, frozen)
        self.assertEqual(len(self.api.saves), 1)

    def test_single_app_update_does_not_apply_explicit_new_scope_to_other_application(self):
        self.install()
        self.args.sui_youtube_app = "youtube"
        self.args.sui_inbound_tags = "vless-v4"
        with self.assertRaisesRegex(ValueError, "另一应用.*入站范围"):
            self.install()
        self.assertEqual(len(self.api.saves), 1)

    def test_first_youtube_configuration_uses_unique_live_direct_without_asking_for_music(self):
        self.args.sui_youtube_app = "youtube"
        self.args.sui_music_outbound = None
        self.args.sui_youtube_outbound = None
        with self.keyboard(["normal-outbound", "y"]) as keyboard:
            configured = self.install()
        self.assertEqual(configured["parameters"]["direct_outbound"], "existing-direct")
        self.assertEqual(configured["parameters"]["youtube_outbound"], "normal-outbound")
        self.assertEqual(keyboard.call_count, 2)
        self.assertIn("本轮唯一无 detour 的 Direct", self.output.getvalue())

    def test_first_youtube_configuration_requires_music_default_selection_when_multiple_directs_exist(self):
        self.api.inventory["outbounds"].append({"id": 3, "type": "direct", "tag": "second-direct"})
        self.args.sui_youtube_app = "youtube"
        self.args.sui_music_outbound = None
        self.args.sui_youtube_outbound = None
        with self.keyboard(["second-direct", "normal-outbound", "y"]) as keyboard:
            configured = self.install()
        self.assertEqual(configured["parameters"]["direct_outbound"], "second-direct")
        self.assertEqual(keyboard.call_count, 3)
        self.assertNotIn("本轮唯一无 detour 的 Direct", self.output.getvalue())

    def test_first_music_configuration_explains_initial_youtube_default_and_uses_only_live_final(self):
        self.api.config["route"]["final"] = "normal-outbound"
        self.args.sui_youtube_app = "music"
        self.args.sui_youtube_outbound = None
        with self.keyboard(["", "y"]) as keyboard:
            configured = self.install()
        self.assertEqual(configured["parameters"]["youtube_outbound"], "normal-outbound")
        self.assertEqual(keyboard.call_count, 2)
        self.assertIn("YouTube 首次默认需要选择一个实际现有出站", self.output.getvalue())
        self.assertIn("normal-outbound", keyboard.call_args_list[0].args[0])

    def test_first_music_configuration_never_guesses_missing_youtube_default_or_macau_label(self):
        self.api.inventory["outbounds"][1]["tag"] = "澳门自动标签"
        self.api.config["route"]["final"] = "missing-default"
        self.args.sui_youtube_app = "music"
        self.args.sui_youtube_outbound = None
        with self.keyboard([""]):
            with self.assertRaisesRegex(ValueError, "明确选择"):
                self.install()
        self.assertEqual(self.api.saves, [])
        self.assertFalse(self.manager.receipt_path.exists())

    def test_unknown_application_is_rejected_before_remote_api(self):
        self.args.sui_youtube_app = "other"
        with self.assertRaisesRegex(ValueError, "youtube.*music"):
            self.install()
        self.assertEqual(self.api.calls, [])

    def test_youtube_success_and_cancel_use_separate_receipts_and_keep_china(self):
        cr = self.china_manager.setup(self.settings, self.args)
        cn_config = copy.deepcopy(self.api.config)
        installed = self.install()
        self.assertEqual(installed["feature"], "youtube")
        self.assertEqual(installed["status"], "active")
        cancelled = self.install(remove=True)
        self.assertEqual(cancelled["status"], "removed")
        self.assertEqual(self.api.config, cn_config)
        self.assertEqual(guard.private_read(self.china_manager.receipt_path), cr)
        self.assertEqual(len(self.api.saves), 3)
        self.assertEqual(self.lock.post_announcements, [False, False, False])

    def test_cancel_china_preserves_youtube_and_can_be_reenabled(self):
        self.china_manager.setup(self.settings, self.args)
        yr = self.install()
        cancelled = self.china_manager.remove(self.settings, self.args)
        self.assertEqual(cancelled["status"], "removed")
        self.assertEqual(guard.private_read(self.manager.receipt_path), yr)
        self.assertTrue(all(rule in self.api.config["route"]["rules"] for rule in yr["managed"]["rules"]))
        reinstated = self.china_manager.setup(self.settings, self.args)
        self.assertEqual(reinstated["status"], "active")
        self.assertEqual(self.api.config["route"]["rules"][:5], reinstated["managed"]["rules"])

    def test_enter_and_n_cancel_without_save_while_invalid_keyword_raises(self):
        for answer in ("", "n", "N", "APPLY"):
            with self.subTest(answer=answer), self.keyboard([answer]):
                if answer == "APPLY":
                    with self.assertRaisesRegex(ValueError, "y.*n"):
                        self.install()
                else:
                    self.assertIsNone(self.install())
            self.assertEqual(self.api.saves, [])
            self.assertFalse(self.manager.receipt_path.exists())

    def test_live_enter_selects_all_new_enabled_inbounds_and_manual_subset_is_respected(self):
        self.args.sui_inbound_tags = "vless-v4"
        self.install()
        self.api.inventory["inbounds"].append({"id": 5, "type": "socks", "tag": "relay-socks", "enable": True})
        self.args.sui_inbound_tags = None
        with self.keyboard(["", "y"]):
            result = self.install()
        self.assertEqual(result["parameters"]["inbound_tags"], ["vless-v4", "tuic-v6", "relay-socks"])
        with self.keyboard(["2", "y"]):
            subset = self.install()
        self.assertEqual(subset["parameters"]["inbound_tags"], ["tuic-v6"])

    def test_nonempty_detour_cannot_be_called_vps_direct(self):
        self.api.inventory["outbounds"][0]["detour"] = "normal-outbound"
        with self.assertRaisesRegex(RuntimeError, "无 detour"):
            self.install()
        self.assertEqual(self.api.saves, [])

    def test_explicit_proxy_choice_is_required_even_if_name_contains_macau(self):
        self.api.inventory["outbounds"][1]["tag"] = "澳门自动标签"
        self.args.sui_youtube_outbound = None
        self.answer.return_value = ""
        with self.assertRaisesRegex(ValueError, "明确选择"):
            self.install()
        self.assertEqual(self.api.saves, [])

    def test_lost_reply_recovery_and_pending_retry_do_not_resend(self):
        self.api.lose_reply = True
        active = self.install()
        self.assertEqual(active["status"], "active")
        self.assertEqual(len(self.api.saves), 1)
        self.api.restart_mode = "skip"
        with self.assertRaisesRegex(RuntimeError, "pending"):
            self.install(remove=True)
        count = len(self.api.saves)
        with self.assertRaisesRegex(RuntimeError, "未重发"):
            self.install(remove=True)
        self.assertEqual(len(self.api.saves), count)

    def test_other_pending_route_blocks_new_save(self):
        self.api.restart_mode = "skip"
        with self.assertRaisesRegex(RuntimeError, "pending"):
            self.china_manager.setup(self.settings, self.args)
        with self.assertRaisesRegex(RuntimeError, "另一路由功能仍有未决"):
            self.install()
        self.assertEqual(len(self.api.saves), 1)

    def test_removed_noop_uses_live_config_and_preserves_manual_changes(self):
        self.install()
        removed = self.install(remove=True)
        self.api.config["log"]["level"] = "info"
        self.api.stamp += 1
        again = self.install(remove=True)
        self.assertEqual(again["status"], "removed")
        self.assertNotEqual(again["target_hash"], removed["target_hash"])
        self.assertEqual(self.api.config["log"]["level"], "info")
        self.assertEqual(len(self.api.saves), 2)

    def test_removed_youtube_receipt_detects_manual_full_restoration_and_can_cancel_again(self):
        self.install()
        original_installed = copy.deepcopy(self.api.config)
        self.install(remove=True)
        self.api.config = original_installed
        self.api.stamp += 1
        cancelled = self.install(remove=True)
        self.assertEqual(cancelled["status"], "removed")
        self.assertEqual(self.api.config, fixtures.original())
        self.assertEqual(len(self.api.saves), 3)

    def test_manual_restored_youtube_install_updates_receipt_without_duplicating_or_saving(self):
        self.install()
        original_installed = copy.deepcopy(self.api.config)
        self.install(remove=True)
        self.api.config = original_installed
        self.api.stamp += 1
        active = self.install()
        self.assertEqual(active["status"], "active")
        self.assertEqual(self.api.config, original_installed)
        self.assertEqual(len(self.api.saves), 2)

    def test_manual_restored_china_install_updates_receipt_without_duplicate_rules(self):
        self.china_manager.setup(self.settings, self.args)
        original_installed = copy.deepcopy(self.api.config)
        self.china_manager.remove(self.settings, self.args)
        self.api.config = original_installed
        self.api.stamp += 1
        active = self.china_manager.setup(self.settings, self.args)
        self.assertEqual(active["status"], "active")
        self.assertEqual(self.api.config, original_installed)
        self.assertEqual(len(self.api.saves), 2)

    def test_concurrent_change_at_confirm_does_not_save_old_plan(self):
        def answer(prompt, default=""):
            self.api.config["log"]["level"] = "info"
            self.api.stamp += 1
            return "y"
        self.answer.side_effect = answer
        with self.assertRaisesRegex(RuntimeError, "并发修改"):
            self.install()
        self.assertEqual(self.api.saves, [])
        self.assertFalse(self.manager.receipt_path.exists())


if __name__ == "__main__":
    unittest.main()
