#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""候选池回归：只使用临时文件和模拟 DNS/HTTPS，不联网、不安装依赖。"""
import copy
import json
import time
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from test_github_ipv6 import DynamicFixture, ORIGINAL, b, g, host


class PoolParsingTests(unittest.TestCase):
    def test_catalogue_saves_all_public_provider_addresses_and_runtime_subset(self):
        catalogue = g.candidate_catalogue()
        self.assertEqual(set(catalogue["dns64_servers"]), set(g.DNS64_SERVERS) | {
            "2001:67c:2b0::4", "2001:67c:2b0::6", "2001:67c:2960::64", "2001:67c:2960::6464",
            "2001:4860:4860::64", "2001:4860:4860::6464", "2606:4700:4700::6400", "2606:4700:4700::64"})
        self.assertEqual(len(catalogue["dns64_servers"]), 13)
        self.assertEqual(catalogue["fallback_dns64_servers"], list(g.DNS64_SERVERS))
        self.assertEqual(len(catalogue["static_nat64_prefixes"]), 5)
        self.assertIn("2001:67c:2960:6464::/96", catalogue["static_nat64_prefixes"])
        self.assertEqual(catalogue["domains"], list(g.DOMAINS))

    def test_dns_only_services_are_saved_with_explicit_gateway_requirement(self):
        services = {row["provider"]: row for row in g.candidate_catalogue()["provider_services"]}
        for name in ("Google", "Cloudflare"):
            self.assertTrue(services[name]["requires_own_nat64"])
            self.assertFalse(services[name]["public_nat64"])
            self.assertFalse(services[name]["fallback_enabled"])
            self.assertEqual(services[name]["nat64_prefixes"], ["64:ff9b::/96"])
            self.assertFalse(set(services[name]["dns64_addresses"]) & set(g.DNS64_SERVERS))
        self.assertFalse(g.approved_api_address("64:ff9b::808:808"))

    def test_unpublished_prefixes_and_official_names_are_saved_without_guessing(self):
        services = {row["provider"]: row for row in g.candidate_catalogue()["provider_services"]}
        self.assertEqual(services["Trex"]["nat64_prefixes"], [])
        self.assertEqual(services["Trex"]["nat64_scope"], "2001:67c:2b0::/48")
        self.assertTrue(services["Trex"]["dynamic_prefix"])
        self.assertEqual(services["ZTVI.org"]["dns64_hostnames"],
            ["dns64.fm2.ztvi.org", "dns64.abq.ztvi.org", "dns64.cmi.ztvil.org"])
        self.assertEqual(services["ZTVI.org"]["dns64_addresses"], [])
        self.assertEqual(services["ZTVI.org"]["nat64_prefixes"], [])
        self.assertFalse(services["ZTVI.org"]["fallback_enabled"])

    def test_complete_danwin_metadata_does_not_expand_hosts_modification(self):
        catalogue = g.candidate_catalogue()
        mappings = {row["address"]: row["hosts"] for row in catalogue["danwin_service_mappings"]}
        self.assertEqual(len(mappings), 8)
        self.assertEqual(mappings["2a01:4f8:c010:d56::4"], ["codeload.github.com"])
        self.assertEqual(mappings["2a01:4f8:c010:d56::6"], ["ghcr.io"])
        self.assertIn("npm.pkg.github.com", mappings["2a01:4f8:c010:d56::7"])
        self.assertIn("support.github.com", mappings["2606:50c0:8000::133"])
        self.assertIn("opengraph.githubassets.com", mappings["2606:50c0:8000::154"])
        self.assertEqual(catalogue["danwin_mappings"], g.enabled_entries())
        self.assertEqual(len(g.enabled_entries()), 3)

    def test_legacy_six_field_catalogue_remains_valid_without_automatic_normalization(self):
        current = g.candidate_catalogue()
        legacy = {key: copy.deepcopy(current[key]) for key in g.LEGACY_CATALOGUE_KEYS}
        legacy["sources"] = list(g.POOL_SOURCES[:3])
        legacy["dns64_servers"] = list(g.DNS64_SERVERS)
        legacy["static_nat64_prefixes"] = [str(value) for value in g.STATIC_NAT64_PREFIXES]
        self.assertEqual(g.validate_pool_catalogue(legacy), legacy)
        self.assertNotIn("provider_services", g.validate_pool_catalogue(legacy))

    def test_metadata_cannot_change_runtime_capabilities_or_add_unknown_services(self):
        catalogue = g.candidate_catalogue()
        altered = copy.deepcopy(catalogue)
        next(row for row in altered["provider_services"] if row["provider"] == "Google")["fallback_enabled"] = True
        with self.assertRaises(g.GitHubIPv6Error):
            g.validate_pool_catalogue(altered)
        altered = copy.deepcopy(catalogue)
        altered["fallback_dns64_servers"].append("2001:4860:4860::64")
        with self.assertRaises(g.GitHubIPv6Error):
            g.validate_pool_catalogue(altered)
        altered = copy.deepcopy(catalogue)
        altered["danwin_service_mappings"][0]["hosts"].append("arbitrary.example.com")
        with self.assertRaises(g.GitHubIPv6Error):
            g.validate_pool_catalogue(altered)

    def test_catalogue_returns_independent_metadata_not_mutable_global_tables(self):
        saved = g.candidate_catalogue()
        altered = g.candidate_catalogue()
        altered["provider_services"][0]["dns64_addresses"].clear()
        altered["danwin_service_mappings"][0]["hosts"].append("unexpected.example.com")
        self.assertEqual(g.candidate_catalogue(), saved)

    def test_provider_boolean_metadata_cannot_be_replaced_with_numeric_values(self):
        catalogue = g.candidate_catalogue()
        catalogue["provider_services"][0]["public_nat64"] = 1
        with self.assertRaises(g.GitHubIPv6Error):
            g.validate_pool_catalogue(catalogue)

    def test_dns_ttl_is_preserved_and_capped(self):
        address = "2a00:1098:2b::1:8c52:7206"
        self.assertEqual(g.dns64_answer("api.github.com. 25 IN AAAA " + address), [(address, 25)])
        self.assertEqual(g.dns64_answer("api.github.com. 99999 IN AAAA " + address), [(address, 300)])
        self.assertEqual(g.dns64_answer("api.github.com. 0 IN AAAA " + address), [])

    def test_only_a_bounded_cname_chain_can_supply_aaaa(self):
        address = "2a00:1098:2b::1:8c52:7206"
        response = ("api.github.com. 15 IN CNAME api.example.net.\n"
                    "unrelated.example.net. 20 IN AAAA " + address + "\n"
                    "api.example.net. 25 IN AAAA " + address)
        self.assertEqual(g.dns64_answer(response), [(address, 15)])
        self.assertEqual(g.dns64_answer("api.example.net. 25 IN AAAA " + address), [])

    def test_unknown_prefix_and_nonpublic_ipv4_cannot_enter_pool(self):
        for address in ("64:ff9b::808:808", "2a00:1098:2b::1:7f00:1", "2606:4700:4700::1111"):
            self.assertEqual(g.dns64_answer("api.github.com. 60 IN AAAA " + address), [])

    def test_old_and_static_prefixes_share_the_same_gateway_group(self):
        self.assertEqual(g.gateway_group("2a00:1098:2b::1:8c52:7206"),
                         g.gateway_group("2a00:1098:2b::8c52:7206"))
        self.assertEqual(g.gateway_group("2a00:1098:2c::5:8c52:7206"),
                         g.gateway_group("2a00:1098:2c:1::8c52:7206"))


class PoolOperationTests(DynamicFixture):
    def test_enable_saves_catalogue_and_untried_candidates_with_real_ttl(self):
        self.quota()
        before = int(time.time())
        self.enable()
        pool = json.loads(self.manager.pool_path.read_text("utf-8"))
        self.assertEqual(pool["catalogue"], g.candidate_catalogue())
        self.assertEqual(pool["last_success"], self.model.dns_answers[0])
        self.assertEqual(len(pool["candidates"]), 7)
        self.assertTrue(all(before < row["expires_at"] <= int(time.time()) + self.model.dns_ttl
                            for row in pool["candidates"]))
        self.assertEqual(self.dns_providers(), [g.DNS64_SERVERS[0]])
        self.assertEqual(len(self.histories()), 1)
        self.assertNotIn("private-test", self.manager.pool_path.read_text("utf-8"))

    def test_cached_fallback_uses_next_exit_without_dns_query_or_testing_all_exits(self):
        self.quota()
        self.enable()
        first, second = self.model.dns_answers[:2]
        self.model.calls.clear()
        self.quota(address=first)
        self.enable()
        self.assertEqual(self.dns_providers(), [])
        self.assertEqual(self.api_targets()[:2], [first, second])
        self.assertNotIn(self.model.dns_answers[2], self.api_targets())
        self.assertEqual(json.loads(self.manager.receipt.read_text("utf-8"))["state"]["active"][0]["address"], second)

    def test_expired_cache_is_not_used_and_triggers_fresh_dns(self):
        self.quota()
        self.enable()
        first = self.model.dns_answers[0]
        pool = json.loads(self.manager.pool_path.read_text("utf-8"))
        for row in pool["candidates"]:
            row["expires_at"] = int(time.time()) - 1
        # 模拟管理员修改私有缓存时也保留 0600，避免测试先触发权限拒绝。
        host.write(self.manager.pool_path, json.dumps(pool), mode=0o600)
        self.model.calls.clear()
        self.quota(address=first)
        self.enable()
        self.assertEqual(self.dns_providers(), [g.DNS64_SERVERS[0]])
        self.assertEqual(self.api_targets()[:2], [first, self.model.dns_answers[1]])

    def test_cooling_down_cache_skips_an_entire_known_shared_gateway(self):
        self.quota()
        self.enable()
        first = self.model.dns_answers[0]
        pool = json.loads(self.manager.pool_path.read_text("utf-8"))
        old_address = self.model.dns_answers[1]
        pool["failures"][old_address] = {"retry_at": int(time.time()) + 120,
            "http_status": 403, "curl_status": 22, "ssl_verify_result": 0}
        host.write(self.manager.pool_path, json.dumps(pool), mode=0o600)
        self.model.calls.clear()
        self.quota(address=first)
        self.enable()
        self.assertEqual(self.dns_providers(), [])
        self.assertEqual(self.api_targets()[:2], [first, self.model.dns_answers[2]])
        self.assertTrue(all(g.gateway_group(value) != g.gateway_group(old_address)
                            for value in self.api_targets() if value is not None))

    def test_confirm_cancel_does_not_write_candidate_file_or_hosts(self):
        self.quota()
        self.answers.append(False)
        self.manager.setup(enable=True)
        self.assertFalse(self.manager.pool_path.exists())
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)
        self.assertEqual(self.histories(), [])

    def test_invalid_pool_catalogue_is_rejected_without_querying_unknown_dns(self):
        self.quota()
        pool = copy.deepcopy(self.manager.candidate_pool())
        pool["catalogue"]["dns64_servers"].append("2001:db8::1")
        host.write(self.manager.pool_path, json.dumps(pool), mode=0o600)
        self.manager.pool_work = None
        with self.assertRaisesRegex(g.GitHubIPv6Error, "固定服务目录"):
            self.manager.health(direct=True, allow_fallback=True)
        self.assertEqual(self.dns_providers(), [])
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)

    def test_concurrent_pool_edit_is_preserved_after_successful_hosts_change(self):
        self.quota()
        expected = None
        def confirm(prompt):
            nonlocal expected
            self.prompts.append(prompt)
            pool = copy.deepcopy(self.manager.candidate_pool())
            pool["last_success"] = g.MAPPINGS[0][1]
            host.write(self.manager.pool_path, json.dumps(pool), mode=0o600)
            expected = self.manager.pool_path.read_bytes()
            return True
        self.native.confirm_yes_no = confirm
        result = self.manager.setup(enable=True)
        self.assertEqual(result["status"], "active")
        self.assertEqual(self.manager.pool_path.read_bytes(), expected)
        self.assertTrue(any("候选缓存未保存" in message for message in self.messages))

    def test_noop_keeps_cache_bytes_and_original_operation_backup_count(self):
        self.quota()
        self.enable()
        saved = self.manager.pool_path.read_bytes()
        identity = g.read_source(self.manager.pool_path, private=True)[1]
        self.model.calls.clear()
        self.assertEqual(self.manager.setup(enable=True)["status"], "unchanged")
        self.assertEqual(self.manager.pool_path.read_bytes(), saved)
        self.assertEqual(g.read_source(self.manager.pool_path, private=True)[1], identity)
        self.assertEqual(len(self.histories()), 1)
        self.assertEqual(self.dns_providers(), [])


class PoolCatalogueOperationTests(DynamicFixture):
    """目录本身的真实变更独立确认/备份，受管 hosts 与取消状态保持。"""

    def protected_sources(self):
        paths = [self.paths.at("/etc/hosts"), self.paths.at("/etc/nsswitch.conf"), self.manager.receipt]
        template = self.paths.at("/etc/cloud/templates/hosts.debian.tmpl")
        if template.exists():
            paths.append(template)
        return {str(path): g.read_source(path, private=path == self.manager.receipt) for path in paths}

    def established_without_catalogue(self):
        self.enable()
        self.manager.pool_path.unlink()
        self.model.calls.clear()
        self.prompts.clear()
        return self.protected_sources()

    def old_catalogue(self):
        pool = json.loads(self.manager.pool_path.read_text("utf-8"))
        pool["catalogue"] = {key: value for key, value in pool["catalogue"].items()
                             if key in g.LEGACY_CATALOGUE_KEYS}
        pool["catalogue"]["sources"] = list(g.POOL_SOURCES[:3])
        pool["catalogue"]["dns64_servers"] = list(g.DNS64_SERVERS[:3])
        pool["catalogue"]["static_nat64_prefixes"] = []
        pool["catalogue"]["accepted_nat64_prefixes"] = [str(value) for value in g.NAT64_PREFIXES[:3]]
        pool["candidates"] = [{"address": self.model.dns_answers[0], "provider": g.DNS64_SERVERS[0],
                               "expires_at": int(time.time()) - 1}]
        host.write(self.manager.pool_path, json.dumps(pool), mode=0o600)
        return pool

    def catalogue_ref(self):
        return next(row.ref for row in self.histories()
                    if self.store.read(row.ref).payload.get("kind") == g.POOL_BACKUP_KIND)

    def coordinator(self):
        registry = b.FeatureRegistry(self.store.features.values())
        g.register_handlers(registry, self.deployment, self.native)
        return b.RestoreCoordinator(self.store, registry)

    def test_explicit_enable_builds_missing_directory_without_rewriting_valid_hosts(self):
        sources = self.established_without_catalogue()
        result = self.enable()
        pool = json.loads(self.manager.pool_path.read_text("utf-8"))
        self.assertEqual(result["status"], "active")
        self.assertEqual(pool["catalogue"], g.candidate_catalogue())
        self.assertEqual(pool["candidates"], [])
        self.assertEqual(pool["last_success"], g.MAPPINGS[0][1])
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(self.dns_providers(), [])
        self.assertEqual(len(self.histories()), 2)
        self.assertIsNone(self.store.read(self.catalogue_ref()).payload["pool"])
        self.assertTrue(any("候选目录" in prompt for prompt in self.prompts))

    def test_cancel_missing_directory_leaves_every_source_and_history_unchanged(self):
        sources = self.established_without_catalogue()
        result = self.manager.setup(enable=True)
        self.assertEqual(result["status"], "cancelled")
        self.assertFalse(self.manager.pool_path.exists())
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(len(self.histories()), 1)
        self.assertEqual(self.dns_providers(), [])

    def test_old_directory_is_upgraded_and_backed_up_without_refreshing_expired_ttl(self):
        self.enable()
        old = self.old_catalogue()
        sources = self.protected_sources()
        self.model.calls.clear()
        self.enable()
        current = json.loads(self.manager.pool_path.read_text("utf-8"))
        self.assertEqual(current["catalogue"], g.candidate_catalogue())
        self.assertEqual(current["candidates"], old["candidates"])
        self.assertEqual(self.store.read(self.catalogue_ref()).payload["pool"], old)
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(self.dns_providers(), [])

    def test_cancel_old_directory_preserves_original_bytes_without_new_backup(self):
        self.enable()
        self.old_catalogue()
        before = g.read_source(self.manager.pool_path, private=True)
        result = self.manager.setup(enable=True)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(g.read_source(self.manager.pool_path, private=True), before)
        self.assertEqual(len(self.histories()), 1)

    def test_complete_directory_noop_does_not_rewrite_last_success_or_runtime_cache(self):
        self.enable()
        pool = json.loads(self.manager.pool_path.read_text("utf-8"))
        pool["last_success"] = self.model.dns_answers[0]
        host.write(self.manager.pool_path, json.dumps(pool, indent=2), mode=0o600)
        before = g.read_source(self.manager.pool_path, private=True)
        sources = self.protected_sources()
        self.prompts.clear()
        result = self.manager.setup(enable=True)
        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(g.read_source(self.manager.pool_path, private=True), before)
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(self.prompts, [])
        self.assertEqual(len(self.histories()), 1)

    def test_second_enable_after_directory_creation_is_idempotent(self):
        self.established_without_catalogue()
        self.enable()
        before = g.read_source(self.manager.pool_path, private=True)
        self.prompts.clear()
        self.assertEqual(self.manager.setup(enable=True)["status"], "unchanged")
        self.assertEqual(g.read_source(self.manager.pool_path, private=True), before)
        self.assertEqual(self.prompts, [])
        self.assertEqual(len(self.histories()), 2)

    def test_complete_directory_noop_rejects_deletion_during_https_check(self):
        self.enable()
        sources = self.protected_sources()
        self.prompts.clear()
        original_health = self.manager.health
        def health(*args, **kwargs):
            result = original_health(*args, **kwargs)
            if kwargs.get("direct") is False:
                self.manager.pool_path.unlink()
            return result
        # 管理员在只读 HTTPS 期间删除目录；不得按旧快照补写或报告无变化。
        with patch.object(self.manager, "health", side_effect=health):
            with self.assertRaises(g.GitHubIPv6Error):
                self.manager.setup(enable=True)
        self.assertFalse(self.manager.pool_path.exists())
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(self.prompts, [])
        self.assertEqual(len(self.histories()), 1)

    def test_complete_directory_noop_rejects_valid_replacement_during_https_check(self):
        self.enable()
        sources = self.protected_sources()
        self.prompts.clear()
        original_health = self.manager.health
        replacement = None
        def health(*args, **kwargs):
            nonlocal replacement
            result = original_health(*args, **kwargs)
            if kwargs.get("direct") is False:
                pool = json.loads(self.manager.pool_path.read_text("utf-8"))
                pool["last_success"] = self.model.dns_answers[0]
                host.write(self.manager.pool_path, json.dumps(pool), mode=0o600)
                replacement = g.read_source(self.manager.pool_path, private=True)
            return result
        # 替换内容本身仍有效，也必须停止并保留管理员的新文件和原有历史。
        with patch.object(self.manager, "health", side_effect=health):
            with self.assertRaises(g.GitHubIPv6Error):
                self.manager.setup(enable=True)
        self.assertIsNotNone(replacement)
        self.assertEqual(g.read_source(self.manager.pool_path, private=True), replacement)
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(self.prompts, [])
        self.assertEqual(len(self.histories()), 1)

    def test_https_preflight_failure_does_not_create_directory_or_backup(self):
        sources = self.established_without_catalogue()
        self.model.http_by_url[g.RAW] = "503"
        self.model.returncode_by_url[g.RAW] = 22
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.setup(enable=True)
        self.assertFalse(self.manager.pool_path.exists())
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(self.prompts, [])
        self.assertEqual(len(self.histories()), 1)

    def test_confirmation_pool_edit_is_preserved_without_new_backup(self):
        sources = self.established_without_catalogue()
        expected = None
        def confirm(prompt):
            nonlocal expected
            pool = copy.deepcopy(self.manager.candidate_pool())
            pool["last_success"] = self.model.dns_answers[0]
            host.write(self.manager.pool_path, json.dumps(pool), mode=0o600)
            expected = g.read_source(self.manager.pool_path, private=True)
            return True
        self.native.confirm_yes_no = confirm
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.setup(enable=True)
        self.assertEqual(g.read_source(self.manager.pool_path, private=True), expected)
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(len(self.histories()), 1)

    def test_confirmation_hosts_edit_stops_directory_write_before_backup(self):
        self.established_without_catalogue()
        path = self.paths.at("/etc/hosts")
        def confirm(prompt):
            host.write(path, path.read_text("utf-8") + "203.0.113.75 administrator.example\n")
            return True
        self.native.confirm_yes_no = confirm
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.setup(enable=True)
        self.assertFalse(self.manager.pool_path.exists())
        self.assertIn("administrator.example", path.read_text("utf-8"))
        self.assertEqual(len(self.histories()), 1)

    def test_confirmed_health_failure_leaves_missing_directory_and_history_untouched(self):
        sources = self.established_without_catalogue()
        def confirm(prompt):
            self.model.http_by_url[g.RAW] = "503"
            self.model.returncode_by_url[g.RAW] = 22
            return True
        self.native.confirm_yes_no = confirm
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.setup(enable=True)
        self.assertFalse(self.manager.pool_path.exists())
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(len(self.histories()), 1)

    def test_postwrite_verification_failure_rolls_back_only_candidate_file(self):
        sources = self.established_without_catalogue()
        with patch.object(self.manager, "verify_pool", side_effect=g.GitHubIPv6Error("fixture verify failure")):
            with self.assertRaises(g.GitHubIPv6Error):
                self.enable()
        self.assertFalse(self.manager.pool_path.exists())
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(self.histories()[0].manifest["status"], "failed")

    def test_directory_update_keeps_cloud_init_template_and_runtime_identities(self):
        self.cloud()
        sources = self.established_without_catalogue()
        self.enable()
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(self.dns_providers(), [])

    def test_candidate_backup_restore_deletes_only_previously_absent_file(self):
        sources = self.established_without_catalogue()
        self.enable()
        ref = self.catalogue_ref()
        self.model.calls.clear()
        with patch.object(g.GitHubIPv6Manager, "lock", new=lambda _: nullcontext()):
            coordinator = self.coordinator()
            result = coordinator.restore(coordinator.prepare(ref), approved=True)
        self.assertEqual(result["status"], "restored")
        self.assertFalse(self.manager.pool_path.exists())
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(len(self.histories()), 3)
        self.assertEqual(self.model.calls, [])

    def test_candidate_backup_restore_preserves_old_directory_and_expired_ttl(self):
        self.enable()
        old = self.old_catalogue()
        self.enable()
        sources = self.protected_sources()
        ref = self.catalogue_ref()
        self.model.calls.clear()
        with patch.object(g.GitHubIPv6Manager, "lock", new=lambda _: nullcontext()):
            coordinator = self.coordinator()
            coordinator.restore(coordinator.prepare(ref), approved=True)
        self.assertEqual(json.loads(self.manager.pool_path.read_text("utf-8")), old)
        self.assertEqual(self.protected_sources(), sources)
        self.assertEqual(self.model.calls, [])

    def test_candidate_restore_cas_rejects_external_edit_without_second_backup(self):
        self.established_without_catalogue()
        self.enable()
        ref = self.catalogue_ref()
        with patch.object(g.GitHubIPv6Manager, "lock", new=lambda _: nullcontext()):
            coordinator = self.coordinator()
            prepared = coordinator.prepare(ref)
            pool = json.loads(self.manager.pool_path.read_text("utf-8"))
            pool["last_success"] = self.model.dns_answers[0]
            host.write(self.manager.pool_path, json.dumps(pool), mode=0o600)
            before = g.read_source(self.manager.pool_path, private=True)
            with self.assertRaises(b.BackupError):
                coordinator.restore(prepared, approved=True)
        self.assertEqual(g.read_source(self.manager.pool_path, private=True), before)
        self.assertEqual(len(self.histories()), 2)

    def test_candidate_restore_rejects_unknown_path_kind_service_and_machine(self):
        self.enable()
        payload = self.manager.capture_pool()[0]
        mutations = []
        for key, value in (("path", "/etc/passwd"), ("kind", "arbitrary-file"), ("machine", "f" * 64)):
            candidate = copy.deepcopy(payload)
            candidate[key] = value
            mutations.append(candidate)
        candidate = copy.deepcopy(payload)
        candidate["pool"]["catalogue"]["dns64_servers"].append("2001:db8::1")
        mutations.append(candidate)
        for candidate in mutations:
            with self.subTest(candidate=candidate), self.assertRaises(g.GitHubIPv6Error):
                self.manager.prepare_pool_restore(candidate)
        self.assertEqual(len(self.histories()), 1)

    def test_repeated_real_directory_updates_retain_only_latest_five_related_backups(self):
        self.enable()
        for _ in range(6):
            self.old_catalogue()
            self.enable()
        self.assertEqual(len(self.histories()), 5)
        self.assertTrue(all(self.store.read(row.ref).payload["kind"] == g.POOL_BACKUP_KIND
                            for row in self.histories()))


if __name__ == "__main__":
    unittest.main()
