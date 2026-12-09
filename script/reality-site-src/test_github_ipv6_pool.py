#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""候选池回归：只使用临时文件和模拟 DNS/HTTPS，不联网、不安装依赖。"""
import copy
import json
import time
import unittest
from unittest.mock import patch

from test_github_ipv6 import DynamicFixture, ORIGINAL, g, host


class PoolParsingTests(unittest.TestCase):
    def test_catalogue_has_all_five_official_resolvers_and_four_static_prefixes(self):
        catalogue = g.candidate_catalogue()
        self.assertEqual(len(catalogue["dns64_servers"]), 5)
        self.assertEqual(len(set(catalogue["dns64_servers"])), 5)
        self.assertEqual(len(catalogue["static_nat64_prefixes"]), 4)
        self.assertEqual(catalogue["domains"], list(g.DOMAINS))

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


if __name__ == "__main__":
    unittest.main()
