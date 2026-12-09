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


def inline_plan(config=None, *, cn_previous=None, combined=False, youtube_exit="macau-proxy"):
    """旧版回执夹具：按当时实际保存格式构造，不用新版生成器。"""
    live = copy.deepcopy(config if config is not None else fixtures.original())
    start = youtube.insertion_index(live, TAGS, cn_previous=cn_previous)
    scope = {"inbound": list(TAGS)}
    routes = {"action": "route"}
    exact = ["youtubei.youtube.com", "youtubei.googleapis.com", "youtube.googleapis.com",
             "yt3.ggpht.com", "yt4.ggpht.com"]
    assets = ["googlevideo.com", "ytimg.com"]
    video = ["youtube.com", "youtu.be", "youtube-nocookie.com"]
    rules = [
        dict(scope, action="sniff", sniffer=["http", "tls", "quic"], timeout="700ms"),
        dict(scope, **routes, domain=["music.youtube.com"], outbound="existing-direct"),
    ]
    if combined:
        rules.append(dict(scope, **routes, domain=exact, domain_suffix=video + assets, outbound=youtube_exit))
    else:
        rules.extend([dict(scope, **routes, domain=exact, domain_suffix=assets, outbound="existing-direct"),
                      dict(scope, **routes, domain_suffix=video, outbound=youtube_exit)])
    managed = {"rules": rules, "rule_sets": [], "dns_servers": [], "rule_start": start,
               "prefix_hash": guard.fingerprint(live["route"]["rules"][:start])}
    if combined:
        managed["layout"] = "music-youtube-v2"
    live["route"]["rules"][start:start] = copy.deepcopy(rules)
    return {"config": live, "managed": managed,
            "parameters": {"inbound_tags": list(TAGS), "direct_outbound": "existing-direct",
                           "youtube_outbound": youtube_exit, "core_version": "1.14.7"}}


def media_outbound(plan, domain):
    # 已核对上游实际规则的代表性命中。这里仅验证候选的首匹配顺序；
    # 真实 SRS 解码/匹配另在隔离目录用 sing-box 验证。
    hits = {
        "music.youtube.com": {youtube.MUSIC_TAG, youtube.YOUTUBE_TAG},
        "www.youtube.com": {youtube.YOUTUBE_TAG},
        "youtu.be": {youtube.YOUTUBE_TAG},
        "www.youtube-nocookie.com": {youtube.YOUTUBE_TAG},
        "rr1.googlevideo.com": {youtube.YOUTUBE_TAG},
        "i.ytimg.com": {youtube.YOUTUBE_TAG},
        "youtubei.googleapis.com": {youtube.YOUTUBE_TAG},
        "i.ggpht.com": {youtube.YOUTUBE_TAG},
    }.get(domain, set())
    return next((rule["outbound"] for rule in plan["managed"]["rules"]
                 if rule.get("action") == "route" and hits.intersection(rule.get("rule_set", []))), None)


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

    def test_upstream_music_rule_wins_and_youtube_matches_its_media(self):
        plan = yt_plan()
        self.assertEqual(media_outbound(plan, "music.youtube.com"), "existing-direct")
        for domain in ("www.youtube.com", "youtu.be", "www.youtube-nocookie.com",
                       "youtubei.googleapis.com", "i.ytimg.com", "rr1.googlevideo.com", "i.ggpht.com"):
            with self.subTest(domain=domain):
                self.assertEqual(media_outbound(plan, domain), "macau-proxy")
        for domain in ("maps.googleapis.com", "fonts.gstatic.com", "www.google.com"):
            with self.subTest(domain=domain):
                self.assertIsNone(media_outbound(plan, domain))
        definitions = plan["config"]["route"]["rule_set"]
        self.assertEqual([item["url"] for item in definitions], [
            "https://raw.githubusercontent.com/senshinya/singbox_ruleset/main/rule/YouTubeMusic/YouTubeMusic.srs",
            "https://raw.githubusercontent.com/senshinya/singbox_ruleset/main/rule/YouTube/YouTube.srs",
        ])
        self.assertEqual([item["http_client"] for item in definitions], [{"detour": "existing-direct"}] * 2)
        self.assertEqual([item["action"] for item in plan["managed"]["rules"]], ["sniff", "route", "route"])

    def test_youtube_and_music_may_use_the_same_existing_direct(self):
        original = fixtures.original()
        frozen = copy.deepcopy(original)
        plan = youtube.build_plan(original, TAGS, "existing-direct", "existing-direct", "1.14.7")
        for domain in ("music.youtube.com", "youtubei.googleapis.com", "rr1.googlevideo.com", "www.youtube.com"):
            with self.subTest(domain=domain):
                self.assertEqual(media_outbound(plan, domain), "existing-direct")
        self.assertEqual(original, frozen)
        self.assertEqual(len(plan["managed"]["rules"]), 3)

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
        live["route"]["rules"][index + 2]["outbound"] = "new-macau"
        manual = {"domain": ["example.com"], "action": "route", "outbound": "manual-out"}
        live["route"]["rules"].append(manual)
        current = youtube.live_block(live, receipt(plan, feature="youtube"))
        self.assertEqual(current["rules"][2]["outbound"], "new-macau")
        cancelled = youtube.build_removal_plan(live, receipt(plan, feature="youtube"), "1.14.7")
        self.assertEqual(cancelled["config"]["route"]["rules"][-1], manual)

    def test_select_youtube_keeps_live_music_and_sniff_in_place(self):
        first = yt_plan()
        live = copy.deepcopy(first["config"])
        start = first["managed"]["rule_start"]
        live["route"]["rules"][start]["timeout"] = "700ms"
        live["route"]["rules"][start + 1]["outbound"] = "manual-music-direct"
        live["route"]["rules"].append({"domain": ["admin.example.com"], "action": "route", "outbound": "admin-exit"})
        live["log"]["level"] = "debug"
        frozen = copy.deepcopy(live)
        updated = youtube.build_app_update_plan(live, receipt(first, feature="youtube"),
                                                "youtube", "new-macau", "1.14.8")
        expected = copy.deepcopy(frozen)
        expected["route"]["rules"][start + 2]["outbound"] = "new-macau"
        self.assertEqual(live, frozen, "局部计划不得原地修改当前配置")
        self.assertEqual(updated["config"], expected)
        self.assertEqual(updated["parameters"]["direct_outbound"], "manual-music-direct")
        self.assertEqual(media_outbound(updated, "music.youtube.com"), "manual-music-direct")
        self.assertEqual(media_outbound(updated, "rr1.googlevideo.com"), "new-macau")
        self.assertEqual(media_outbound(updated, "www.youtube.com"), "new-macau")

    def test_select_music_keeps_live_youtube_and_its_media(self):
        first = yt_plan()
        live = copy.deepcopy(first["config"])
        start = first["managed"]["rule_start"]
        live["route"]["rules"][start + 2]["outbound"] = "admin-youtube-exit"
        frozen = copy.deepcopy(live)
        updated = youtube.build_app_update_plan(live, receipt(first, feature="youtube"),
                                                "music", "new-music-direct", "1.14.7")
        expected = copy.deepcopy(frozen)
        expected["route"]["rules"][start + 1]["outbound"] = "new-music-direct"
        self.assertEqual(updated["config"], expected)
        self.assertEqual(updated["parameters"]["youtube_outbound"], "admin-youtube-exit")
        self.assertEqual(media_outbound(updated, "rr1.googlevideo.com"), "admin-youtube-exit")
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
        self.assertEqual(updated["managed"]["rules"][:2], first["managed"]["rules"][:2])

    def test_each_old_layout_is_migrated_or_removed_without_touching_adjacent_rules(self):
        for combined in (False, True):
            with self.subTest(combined=combined):
                cn = cn_plan()
                cr = receipt(cn)
                old = inline_plan(cn["config"], cn_previous=cr, combined=combined)
                previous = receipt(old, feature="youtube")
                live = copy.deepcopy(old["config"])
                manual = {"domain": ["admin.example.com"], "action": "route", "outbound": "manual-out"}
                live["route"]["rules"].append(manual)
                upgraded = youtube.build_app_update_plan(live, previous, "music", "new-direct", "1.14.7",
                                                         cn_previous=cr)
                self.assertEqual(upgraded["config"]["route"]["rules"][:5], cn["managed"]["rules"])
                self.assertEqual(upgraded["config"]["route"]["rules"][-1], manual)
                self.assertEqual(upgraded["managed"]["rules"][0]["timeout"], "700ms")
                self.assertEqual(upgraded["managed"]["rules"][1]["outbound"], "new-direct")
                self.assertEqual(upgraded["managed"]["rules"][2]["outbound"], "macau-proxy")
                self.assertEqual(len(upgraded["managed"]["rules"]), 3)
                old_cancel = youtube.build_removal_plan(live, previous, "1.14.7")
                self.assertEqual(old_cancel["config"]["route"]["rules"], cn["config"]["route"]["rules"] + [manual])

    def test_cancel_retains_dns_and_route_borrowers_and_reenable_does_not_take_over_definition(self):
        plan = yt_plan()
        live = copy.deepcopy(plan["config"])
        live["dns"]["rules"] = [{"rule_set": [youtube.MUSIC_TAG], "action": "reject"}]
        foreign = {"inbound": list(TAGS), "rule_set": [youtube.YOUTUBE_TAG],
                   "action": "route", "outbound": "manual-out"}
        live["route"]["rules"].append(foreign)
        cancelled = youtube.build_removal_plan(live, receipt(plan, feature="youtube"), "1.14.7")
        self.assertEqual(cancelled["config"]["dns"], live["dns"])
        self.assertEqual(cancelled["config"]["route"]["rules"][-1], foreign)
        self.assertEqual(cancelled["managed"]["rule_sets"], plan["managed"]["rule_sets"])
        restored = youtube.build_plan(cancelled["config"], TAGS, "new-direct", "macau-proxy", "1.14.7",
                                      previous=receipt(cancelled, feature="youtube", status="removed"))
        self.assertEqual(restored["managed"]["rules"][1]["outbound"], "new-direct")
        self.assertEqual(restored["managed"]["rule_sets"], plan["managed"]["rule_sets"])

    def test_same_tag_without_receipt_and_replaced_owned_definition_stop(self):
        plan = yt_plan()
        live = copy.deepcopy(plan["config"])
        with self.assertRaisesRegex(RuntimeError, "已被其他配置占用"):
            yt_plan(live)
        live["route"]["rule_set"][0]["url"] = "https://example.com/changed.srs"
        with self.assertRaisesRegex(RuntimeError, "无法确认归属"):
            youtube.build_removal_plan(live, receipt(plan, feature="youtube"), "1.14.7")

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

    def assert_music_priority_and_foreign_config(self, configured, protected, music, ordinary_youtube):
        # 检查真实保存的顺序和域名首条匹配结果；只检查回执的参数无法发现
        # 普通 youtube.com 后缀抢先匹配 music.youtube.com 的顺序错误。
        live = self.api.config
        start = configured["managed"]["rule_start"]
        rules = live["route"]["rules"]
        self.assertEqual([rule.get("rule_set") for rule in rules[start:start + 3]],
                         [None, [youtube.MUSIC_TAG], [youtube.YOUTUBE_TAG]])
        query = {"managed": {"rules": rules}}
        self.assertEqual(media_outbound(query, "music.youtube.com"), music)
        for domain in ("www.youtube.com", "youtubei.googleapis.com", "rr1.googlevideo.com", "i.ytimg.com"):
            with self.subTest(domain=domain):
                self.assertEqual(media_outbound(query, domain), ordinary_youtube)
        without_managed = copy.deepcopy(live)
        del without_managed["route"]["rules"][start:start + 3]
        without_managed["route"]["rule_set"] = [item for item in without_managed["route"]["rule_set"]
                                                if item["tag"] not in youtube.RULE_URLS]
        self.assertEqual(without_managed, protected, "原拒绝、DNS、回国屏蔽及其他配置应逐项保持")


@unittest.skipUnless(os.name != "posix" or os.geteuid() == 0, "Linux 私有文件夹具需 root")
class RouteOperationTests(InstallFixture, unittest.TestCase):
    def test_youtube_then_music_then_youtube_edits_always_keep_music_priority(self):
        self.china_manager.setup(self.settings, self.args)
        protected = copy.deepcopy(self.api.config)
        self.args.sui_youtube_app = "youtube"
        self.args.sui_music_outbound = None
        first = self.install()
        self.assert_music_priority_and_foreign_config(first, protected, "existing-direct", "normal-outbound")
        self.api.inventory["outbounds"] += [
            {"id": 3, "type": "direct", "tag": "second-music-direct"},
            {"id": 4, "type": "socks", "tag": "second-youtube-exit"}]
        self.args.sui_youtube_app = "music"
        self.args.sui_music_outbound = "second-music-direct"
        second = self.install()
        self.assertEqual(second["managed"]["rule_start"], first["managed"]["rule_start"])
        self.assert_music_priority_and_foreign_config(second, protected, "second-music-direct", "normal-outbound")
        self.args.sui_youtube_app = "youtube"
        self.args.sui_youtube_outbound = "second-youtube-exit"
        third = self.install()
        self.assertEqual(third["managed"]["rule_start"], first["managed"]["rule_start"])
        self.assert_music_priority_and_foreign_config(third, protected, "second-music-direct", "second-youtube-exit")
        self.assertEqual(len(self.api.saves), 4)

    def test_music_then_youtube_then_music_edits_always_keep_music_priority(self):
        self.china_manager.setup(self.settings, self.args)
        protected = copy.deepcopy(self.api.config)
        self.args.sui_youtube_app = "music"
        first = self.install()
        self.assert_music_priority_and_foreign_config(first, protected, "existing-direct", "normal-outbound")
        self.api.inventory["outbounds"] += [
            {"id": 3, "type": "direct", "tag": "second-music-direct"},
            {"id": 4, "type": "socks", "tag": "second-youtube-exit"}]
        self.args.sui_youtube_app = "youtube"
        self.args.sui_youtube_outbound = "second-youtube-exit"
        second = self.install()
        self.assertEqual(second["managed"]["rule_start"], first["managed"]["rule_start"])
        self.assert_music_priority_and_foreign_config(second, protected, "existing-direct", "second-youtube-exit")
        self.args.sui_youtube_app = "music"
        self.args.sui_music_outbound = "second-music-direct"
        third = self.install()
        self.assertEqual(third["managed"]["rule_start"], first["managed"]["rule_start"])
        self.assert_music_priority_and_foreign_config(third, protected, "second-music-direct", "second-youtube-exit")
        self.assertEqual(len(self.api.saves), 4)

    def test_youtube_submenu_update_keeps_existing_scope_when_live_inventory_grows(self):
        first = self.install()
        self.api.inventory["inbounds"].append({"id": 5, "type": "socks", "tag": "new-relay", "enable": True})
        self.api.inventory["outbounds"] += [
            {"id": 3, "type": "direct", "tag": "admin-music-direct"},
            {"id": 4, "type": "vless", "tag": "new-macau"}]
        start = first["managed"]["rule_start"]
        self.api.config["route"]["rules"][start + 1]["outbound"] = "admin-music-direct"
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
        expected["route"]["rules"][start + 2]["outbound"] = "new-macau"
        self.assertEqual(self.api.config, expected)
        self.assertEqual(updated["parameters"]["inbound_tags"], list(TAGS))
        self.assertEqual(len(self.api.saves), 2)
        self.assertEqual(keyboard.call_count, 2, "已有块的单应用更新只询问本应用出站及y/n确认")
        self.assertFalse(any("入站序号" in call.args[0] for call in keyboard.call_args_list))
        self.assertIn("保留另一应用的实时出站与现有入站范围", self.output.getvalue())

    def test_music_submenu_update_preserves_manual_live_youtube_value_instead_of_old_receipt(self):
        first = self.install()
        self.api.inventory["outbounds"] += [
            {"id": 3, "type": "direct", "tag": "new-music-direct"},
            {"id": 4, "type": "vless", "tag": "admin-youtube-exit"}]
        start = first["managed"]["rule_start"]
        self.api.config["route"]["rules"][start + 2]["outbound"] = "admin-youtube-exit"
        self.api.stamp += 1
        frozen = copy.deepcopy(self.api.config)
        self.args.sui_youtube_app = "music"
        self.args.sui_inbound_tags = None
        self.args.sui_youtube_outbound = "must-not-replace-youtube"
        self.args.sui_music_outbound = None
        with self.keyboard(["new-music-direct", "y"]) as keyboard:
            updated = self.install()
        expected = copy.deepcopy(frozen)
        expected["route"]["rules"][start + 1]["outbound"] = "new-music-direct"
        self.assertEqual(self.api.config, expected)
        self.assertEqual(updated["parameters"]["youtube_outbound"], "admin-youtube-exit")
        self.assertEqual(len(self.api.saves), 2)
        self.assertEqual(keyboard.call_count, 2)

    def test_single_app_noop_reads_live_other_routes_without_backup_or_rebuilding(self):
        self.install()
        self.api.inventory["outbounds"].append({"id": 3, "type": "direct", "tag": "admin-music-direct"})
        current = guard.private_read(self.manager.receipt_path)
        start = current["managed"]["rule_start"]
        self.api.config["route"]["rules"][start + 1]["outbound"] = "admin-music-direct"
        self.api.stamp += 1
        frozen = copy.deepcopy(self.api.config)
        count = len(self.backups)
        self.args.sui_youtube_app = "youtube"
        self.args.sui_inbound_tags = None
        self.args.sui_youtube_outbound = None
        with self.keyboard([""]) as keyboard:
            refreshed = self.install()
        self.assertEqual(self.api.config, frozen)
        self.assertEqual(refreshed["managed"]["rules"][1]["outbound"], "admin-music-direct")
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
        with self.assertRaisesRegex(ValueError, "保留两条规则的现有入站范围"):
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
        self.assertIn("Music 使用本轮唯一的 Direct：existing-direct（本台 VPS 直连）", self.output.getvalue())

    def test_first_youtube_configuration_requires_music_default_selection_when_multiple_directs_exist(self):
        self.api.inventory["outbounds"].append({"id": 3, "type": "direct", "tag": "second-direct"})
        self.args.sui_youtube_app = "youtube"
        self.args.sui_music_outbound = None
        self.args.sui_youtube_outbound = None
        with self.keyboard(["second-direct", "normal-outbound", "y"]) as keyboard:
            configured = self.install()
        self.assertEqual(configured["parameters"]["direct_outbound"], "second-direct")
        self.assertEqual(keyboard.call_count, 3)
        self.assertNotIn("本轮唯一的 Direct", self.output.getvalue())

    def test_first_youtube_configuration_numbers_direct_and_proxy_and_accepts_proxy_index(self):
        self.args.sui_youtube_app = "youtube"
        self.args.sui_music_outbound = None
        self.args.sui_youtube_outbound = None
        with self.keyboard(["2", "y"]) as keyboard:
            configured = self.install()
        self.assertEqual(configured["parameters"]["direct_outbound"], "existing-direct")
        self.assertEqual(configured["parameters"]["youtube_outbound"], "normal-outbound")
        self.assertEqual(keyboard.call_count, 2)
        self.assertIn("1: existing-direct / direct", self.output.getvalue())
        self.assertIn("2: normal-outbound / vless", self.output.getvalue())
        self.assertIn("选择出站序号或 tag", keyboard.call_args_list[0].args[0])

    def test_first_youtube_configuration_accepts_direct_index_without_forcing_a_proxy(self):
        self.args.sui_youtube_app = "youtube"
        self.args.sui_music_outbound = None
        self.args.sui_youtube_outbound = None
        with self.keyboard(["1", "y"]):
            configured = self.install()
        self.assertEqual(configured["parameters"]["youtube_outbound"], "existing-direct")
        self.assertEqual(configured["parameters"]["direct_outbound"], "existing-direct")
        self.assertIn("Direct 为本台 VPS 直连", self.output.getvalue())

    def test_sole_live_direct_is_enter_default_but_still_requires_save_confirmation(self):
        self.api.inventory["outbounds"] = self.api.inventory["outbounds"][:1]
        self.args.sui_youtube_app = "youtube"
        self.args.sui_music_outbound = None
        self.args.sui_youtube_outbound = None
        with self.keyboard(["", "y"]) as keyboard:
            configured = self.install()
        self.assertEqual(configured["parameters"]["youtube_outbound"], "existing-direct")
        self.assertEqual(len(self.api.saves), 1)
        self.assertIn("回车采用 existing-direct", keyboard.call_args_list[0].args[0])

    def test_youtube_index_outside_current_list_or_multiple_choices_never_saves(self):
        self.args.sui_youtube_app = "youtube"
        self.args.sui_music_outbound = None
        self.args.sui_youtube_outbound = None
        frozen = copy.deepcopy(self.api.config)
        for answer in ("0", "3", "1,2", "missing-tag", ""):
            with self.subTest(answer=answer), self.keyboard([answer]):
                with self.assertRaisesRegex(ValueError, "序号|明确选择"):
                    self.install()
            self.assertEqual(self.api.config, frozen)
            self.assertEqual(self.api.saves, [])
            self.assertEqual(self.backups, [])
            self.assertFalse(self.manager.receipt_path.exists())

    def test_cli_outbound_argument_stays_a_tag_and_does_not_accept_a_list_index(self):
        self.args.sui_youtube_outbound = "2"
        with self.assertRaisesRegex(ValueError, "现有出站 tag"):
            self.install()
        self.assertEqual(self.api.saves, [])

    def test_numeric_tag_uses_current_index_as_enter_default_after_inventory_reordering(self):
        self.api.inventory["outbounds"][1]["tag"] = "1"
        self.args.sui_youtube_outbound = "1"
        first = self.install()
        self.api.inventory["outbounds"].insert(0, {"id": 3, "type": "vless", "tag": "other-proxy"})
        self.args.sui_youtube_app = "youtube"
        self.args.sui_youtube_outbound = None
        frozen = copy.deepcopy(self.api.config)
        with self.keyboard([""]) as keyboard:
            unchanged = self.install()
        self.assertEqual(unchanged["parameters"]["youtube_outbound"], "1")
        self.assertEqual(self.api.config, frozen)
        self.assertEqual(len(self.api.saves), 1)
        self.assertIn("[3]", keyboard.call_args.args[0])
        self.assertEqual(unchanged["backup"], first["backup"])

    def test_music_update_keeps_a_live_direct_youtube_outbound(self):
        self.args.sui_youtube_outbound = "existing-direct"
        first = self.install()
        self.api.inventory["outbounds"].append({"id": 3, "type": "direct", "tag": "new-music-direct"})
        self.args.sui_youtube_app = "music"
        self.args.sui_music_outbound = None
        with self.keyboard(["2", "y"]):
            updated = self.install()
        self.assertEqual(updated["parameters"]["youtube_outbound"], "existing-direct")
        self.assertEqual(updated["parameters"]["direct_outbound"], "new-music-direct")
        start = first["managed"]["rule_start"]
        self.assertEqual(self.api.config["route"]["rules"][start + 2], first["managed"]["rules"][2])

    def test_no_live_direct_is_reported_without_guessing_or_creating_an_outbound(self):
        self.api.inventory["outbounds"] = self.api.inventory["outbounds"][1:]
        self.args.sui_youtube_app = "youtube"
        self.args.sui_music_outbound = None
        self.args.sui_youtube_outbound = None
        with self.keyboard([]) as keyboard:
            with self.assertRaisesRegex(RuntimeError, "在 S-UI 出站管理创建.*无 detour.*Direct"):
                self.install()
        self.assertEqual(keyboard.call_count, 0)
        self.assertEqual(self.api.saves, [])

    def test_first_music_configuration_explains_initial_youtube_default_and_uses_only_live_final(self):
        self.api.config["route"]["final"] = "normal-outbound"
        self.args.sui_youtube_app = "music"
        self.args.sui_youtube_outbound = None
        with self.keyboard(["", "y"]) as keyboard:
            configured = self.install()
        self.assertEqual(configured["parameters"]["youtube_outbound"], "normal-outbound")
        self.assertEqual(keyboard.call_count, 2)
        self.assertIn("首次建立两条规则，还需确认 YouTube 的出站", self.output.getvalue())
        self.assertIn("normal-outbound", keyboard.call_args_list[0].args[0])

    def test_first_music_configuration_can_keep_an_existing_direct_final_for_youtube(self):
        self.api.config["route"]["final"] = "existing-direct"
        self.args.sui_youtube_app = "music"
        self.args.sui_youtube_outbound = None
        with self.keyboard(["", "y"]) as keyboard:
            configured = self.install()
        self.assertEqual(configured["parameters"]["youtube_outbound"], "existing-direct")
        self.assertEqual(configured["parameters"]["direct_outbound"], "existing-direct")
        self.assertEqual(keyboard.call_count, 2)

    def test_disabled_or_detoured_direct_is_not_offered_as_youtube_vps_direct(self):
        self.api.inventory["outbounds"] += [
            {"id": 3, "type": "direct", "tag": "detoured-direct", "detour": "normal-outbound"},
            {"id": 4, "type": "direct", "tag": "disabled-direct", "enable": False}]
        for tag in ("detoured-direct", "disabled-direct"):
            self.args.sui_youtube_outbound = tag
            with self.subTest(tag=tag), self.assertRaisesRegex(ValueError, "现有出站 tag"):
                self.install()
            self.assertEqual(self.api.saves, [])
            self.assertNotIn(tag, self.output.getvalue())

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
