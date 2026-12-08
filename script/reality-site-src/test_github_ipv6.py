#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GitHub IPv6 的隔离回归：只有临时文件和模拟 HTTPS，无真实网络/系统写入。"""
from contextlib import nullcontext
import copy
import importlib.util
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


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


b = load("github_ipv6_backup_tests", "backup-restore.py")
g = load("github_ipv6_tests_module", "github-ipv6.py")
g.BACKUP_MODULE = b
FEATURES = tuple(b.FEATURES) + (() if any(row.key == g.FEATURE for row in b.FEATURES) else (
    b.Feature(g.FEATURE, "GitHub IPv6 解决或取消", ("22", "23")),))
ORIGINAL = ("# 保留原注释\n127.0.0.1 localhost\n127.0.1.1 example-vps\n"
            "192.0.2.10 api.github.com existing.internal # keep alias\n"
            "::1 ip6-localhost ip6-loopback\n")


class HTTPSModel:
    """未知 URL 或原生命令立即拒绝，确保测试不会意外访问外部。"""
    def __init__(self):
        self.calls = []
        self.bad_api = False
        self.bad_checksums = False
        self.failed = False
        self.redirect_host = "release-assets.githubusercontent.com"
        self.remote_ip = "2606:50c0:8000::133"
        self.http = "200"
        self.ssl = "0"
        self.no_trailer = False

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), dict(kwargs)))
        if args[:2] != ["curl", "-q"]:
            raise AssertionError("测试拒绝未经模拟的原生命令：" + repr(args))
        url = args[-1]
        if self.failed:
            return subprocess.CompletedProcess(args, 7, "", "simulated TLS failure")
        if url == g.API:
            body = (json.dumps({"message": "API rate limit exceeded"}) if self.bad_api else
                json.dumps({"tag_name": "v1.6.10", "assets": [{
                    "name": "SHA256SUMS", "browser_download_url":
                    "https://github.com/alireza0/s-ui/releases/download/v1.6.10/SHA256SUMS"}]}))
            effective, remote, count = url, "2a01:4f8:c010:d56::3", 0
        elif url == g.RAW:
            body = "#!/bin/bash\nurl=https://github.com/alireza0/s-ui/releases/download\n"
            effective, remote, count = url, "2606:50c0:8000::154", 0
        elif url == "https://github.com/alireza0/s-ui/releases/download/v1.6.10/SHA256SUMS":
            body = "bad file" if self.bad_checksums else "1" * 64 + "  s-ui-linux-amd64.tar.gz\n"
            # 模拟真实资产签名 query；helper 结果不得保留它。
            effective = "https://" + self.redirect_host + "/asset?signature=private-test-value"
            remote, count = self.remote_ip, 1
        else:
            raise AssertionError("未经模拟授权的 URL：" + url)
        trailer = "" if self.no_trailer else ("\n" + g.MARKER + self.http + "\t" +
            effective + "\t" + remote + "\t" + str(count) + "\t" + self.ssl)
        return subprocess.CompletedProcess(args, 0, body + trailer, "")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.paths = host.Paths(Path(self.temporary.name))
        host.write(self.paths.at("/etc/hosts"), ORIGINAL)
        host.write(self.paths.at("/etc/nsswitch.conf"), "passwd: files\nhosts: files dns\n")
        host.write(self.paths.at("/etc/machine-id"), "0123456789abcdef0123456789abcdef\n")
        host.write(self.paths.at("/etc/os-release"), "ID=debian\nVERSION_ID=13\n")
        self.model = HTTPSModel()
        self.messages = []
        self.answers = []
        self.native = SimpleNamespace(fcntl=None, say=self.messages.append,
            confirm_yes_no=lambda _: self.answers.pop(0) if self.answers else False)
        self.deployment = SimpleNamespace(paths=self.paths, run=self.model)
        self.store = b.BackupStore(self.paths.at("/var/lib/reality-site/backup-history"),
            features=FEATURES, native_root=self.paths.backups,
            strict_permissions=False, protector=lambda: set())
        self.manager = g.GitHubIPv6Manager(self.deployment, self.native, backup_store=self.store)
        self.manager.lock = nullcontext
        self.health_calls = []
        self.manager.health = lambda *, direct=True: (
            self.health_calls.append(direct) or {"tls_verified": True, "source_resolution": not direct})

    def histories(self):
        return self.store.list(g.FEATURE) if self.store.root.exists() else []

    def enable(self):
        self.answers.append(True)
        return self.manager.setup(enable=True)

    def cloud(self, option="true"):
        host.write(self.paths.at("/etc/cloud/cloud.cfg"), "system_info:\n  distro: debian\nmanage_etc_hosts: " + option + "\n")
        host.write(self.paths.at("/etc/cloud/templates/hosts.debian.tmpl"),
            "# cloud template\n127.0.1.1 {{fqdn}} {{hostname}}\n"
            "192.0.2.44 github.com manual-template-alias # preserve\n")


class PureHosts(unittest.TestCase):
    def test_projection_only_captures_three_domains(self):
        self.assertEqual(g.projection(ORIGINAL),
            [{"address": "192.0.2.10", "hosts": ["api.github.com"]}])

    def test_shared_alias_and_comment_are_kept(self):
        candidate = g.patch_projection(ORIGINAL, g.enabled_entries())
        self.assertIn("192.0.2.10 existing.internal # keep alias\n", candidate)
        self.assertIn("127.0.1.1 example-vps\n", candidate)
        self.assertIn("::1 ip6-localhost ip6-loopback\n", candidate)
        self.assertEqual(g.projection(candidate), g.enabled_entries())

    def test_case_trailing_dot_and_duplicate_old_mappings_restore_semantics(self):
        old = "192.0.2.1 API.GITHUB.COM. # a\n192.0.2.2 api.github.com Github.com\n"
        projection = g.projection(old)
        self.assertEqual(projection[0]["hosts"], ["api.github.com"])
        candidate = g.patch_projection(old, g.enabled_entries())
        restored = g.patch_projection(candidate + "198.51.100.3 later.internal\n", projection)
        self.assertEqual(g.projection(restored), projection)
        self.assertIn("later.internal", restored)
        self.assertIn("# a", restored)

    def test_only_managed_line_keeps_comment(self):
        actual = g.patch_projection("192.0.2.1 github.com # preserve this\n", [])
        self.assertEqual(actual, "# preserve this\n")

    def test_no_final_newline_and_noop_preserve_bytes(self):
        candidate = g.patch_projection("127.0.0.1 localhost", g.enabled_entries())
        self.assertIn("localhost\n", candidate)
        self.assertEqual(g.patch_projection(candidate, g.enabled_entries()), candidate)

    def test_unrelated_invalid_line_is_untouched(self):
        text = "bad-address unrelated.internal # keep\n"
        self.assertIn(text, g.patch_projection(text, g.enabled_entries()))
        with self.assertRaises(g.GitHubIPv6Error):
            g.projection("bad-address api.github.com\n")

    def test_payload_entries_cannot_expand_host_whitelist(self):
        for row in ({"address": "192.0.2.1", "hosts": ["evil.internal"]},
                    {"address": "curl -k", "hosts": ["github.com"]},
                    {"address": "192.0.2.1", "hosts": ["github.com"], "command": "rm"}):
            with self.subTest(row=row), self.assertRaises(g.GitHubIPv6Error):
                g.validate_entries([row])

    def test_cloud_root_option_rejects_hidden_or_ambiguous_values(self):
        self.assertIs(g._cloud_option("'manage_etc_hosts' : true\n"), True)
        self.assertEqual(g._cloud_option('manage_etc_hosts: "localhost"\n'), "localhost")
        for text in ("manage_etc_hosts: *alias\n", "manage_etc_hosts: 'false'\n",
                     "{manage_etc_hosts: true}\n", "manage_etc_hosts: true\nmanage_etc_hosts: false\n",
                     "<<: *defaults\n", "child:\n  manage_etc_hosts: true\n"):
            with self.subTest(text=text), self.assertRaises(g.GitHubIPv6Error):
                g._cloud_option(text)


class OperationTests(Fixture):
    def test_enable_and_cancel_use_real_current_source(self):
        result = self.enable()
        self.assertEqual(result["status"], "active")
        self.assertEqual(len(self.histories()), 1)
        current = self.paths.at("/etc/hosts").read_text("utf-8")
        host.write(self.paths.at("/etc/hosts"), current + "203.0.113.3 later.internal\n")
        self.answers.append(True)
        result = self.manager.setup(enable=False)
        restored = self.paths.at("/etc/hosts").read_text("utf-8")
        self.assertEqual(result["status"], "disabled")
        self.assertEqual(g.projection(restored), g.projection(ORIGINAL))
        self.assertIn("later.internal", restored)
        self.assertIn("example-vps", restored)
        self.assertEqual(len(self.histories()), 2)

    def test_default_confirmation_cancels_without_material(self):
        result = self.manager.setup(enable=True)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)
        self.assertFalse(self.manager.receipt.exists())
        self.assertEqual(self.histories(), [])

    def test_disabled_noop_has_no_confirmation_or_backup(self):
        result = self.manager.setup(enable=False)
        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(self.health_calls, [])
        self.assertFalse(self.manager.receipt.exists())

    def test_enable_noop_does_not_touch_receipt_or_history(self):
        self.enable()
        identity = g.read_source(self.manager.receipt, private=True)[1]
        current = self.paths.at("/etc/hosts").read_bytes()
        result = self.manager.setup(enable=True)
        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(g.read_source(self.manager.receipt, private=True)[1], identity)
        self.assertEqual(self.paths.at("/etc/hosts").read_bytes(), current)
        self.assertEqual(len(self.histories()), 1)
        self.assertEqual(self.health_calls[-1], False)

    def test_explicit_boolean_required_for_apply(self):
        plan = self.manager.prepare(enable=True)
        for answer in (False, None, "y", "n", 1):
            self.assertEqual(self.manager.apply(plan, approved=answer)["status"], "cancelled")
        self.assertEqual(self.histories(), [])

    def test_preflight_failure_keeps_sources_and_no_backup(self):
        self.manager.health = lambda **_: (_ for _ in ()).throw(g.GitHubIPv6Error("fake unavailable"))
        with self.assertRaises(g.GitHubIPv6Error):
            self.enable()
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)
        self.assertFalse(self.manager.receipt.exists())
        self.assertEqual(self.histories(), [])

    def test_prepare_confirmation_source_cas_rejects_new_edit(self):
        plan = self.manager.prepare(enable=True)
        host.write(self.paths.at("/etc/hosts"), ORIGINAL + "203.0.113.4 concurrent.internal\n")
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.apply(plan, approved=True)
        self.assertIn("concurrent.internal", self.paths.at("/etc/hosts").read_text("utf-8"))
        self.assertEqual(self.histories(), [])

    def test_new_cloud_cfg_between_prepare_and_apply_rejects(self):
        plan = self.manager.prepare(enable=True)
        host.write(self.paths.at("/etc/cloud/cloud.cfg.d/90-new.cfg"), "manage_etc_hosts: localhost\n")
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.apply(plan, approved=True)
        self.assertEqual(self.histories(), [])

    def test_live_mapping_drift_cancel_preserves_administrators_value(self):
        self.enable()
        current = self.paths.at("/etc/hosts").read_text("utf-8")
        current = g.patch_projection(current, [{"address": "192.0.2.66", "hosts": ["github.com"]}])
        host.write(self.paths.at("/etc/hosts"), current)
        self.answers.append(True)
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.setup(enable=False)
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), current)
        self.assertEqual(len(self.histories()), 1)

    def test_live_mapping_drift_reenable_has_new_cancel_baseline(self):
        self.enable()
        manual = [{"address": "192.0.2.66", "hosts": ["github.com"]}]
        host.write(self.paths.at("/etc/hosts"), g.patch_projection(
            self.paths.at("/etc/hosts").read_text("utf-8"), manual))
        self.enable()
        self.answers.append(True)
        self.manager.setup(enable=False)
        self.assertEqual(g.projection(self.paths.at("/etc/hosts").read_text("utf-8")), manual)

    def test_cloud_template_and_hosts_each_restore_their_original_projection(self):
        self.cloud()
        template = self.paths.at("/etc/cloud/templates/hosts.debian.tmpl")
        old_template = g.projection(template.read_text("utf-8"))
        self.enable()
        self.assertEqual(g.projection(template.read_text("utf-8")), g.enabled_entries())
        self.assertIn("{{fqdn}} {{hostname}}", template.read_text("utf-8"))
        self.assertIn("manual-template-alias", template.read_text("utf-8"))
        self.answers.append(True)
        self.manager.setup(enable=False)
        self.assertEqual(g.projection(template.read_text("utf-8")), old_template)
        self.assertEqual(g.projection(self.paths.at("/etc/hosts").read_text("utf-8")), g.projection(ORIGINAL))

    def test_quoted_cloud_option_uses_authoritative_template(self):
        self.cloud()
        host.write(self.paths.at("/etc/cloud/cloud.cfg"), "'manage_etc_hosts' : true\n")
        plan = self.manager.prepare(enable=True)
        self.assertEqual(plan.before["roles"], ["hosts", "cloud-template"])

    def test_cloud_generated_without_config_is_not_runtime_only(self):
        host.write(self.paths.at("/etc/hosts"), "# generated by cloud-init\n" + ORIGINAL)
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.prepare(enable=True)

    def test_custom_template_or_distro_refuses_default_source(self):
        self.cloud()
        for config in ("manage_etc_hosts: true\nhosts_template: /etc/custom\n",
                       "system_info:\n  distro: ubuntu\nmanage_etc_hosts: true\n"):
            host.write(self.paths.at("/etc/cloud/cloud.cfg"), config)
            with self.subTest(config=config), self.assertRaises(g.GitHubIPv6Error):
                self.manager.prepare(enable=True)

    def test_distro_declared_before_later_enable_is_still_rejected(self):
        self.cloud()
        host.write(self.paths.at("/etc/cloud/cloud.cfg"),
            "system_info:\n  distro: ubuntu\nmanage_etc_hosts: false\n")
        host.write(self.paths.at("/etc/cloud/cloud.cfg.d/99-hosts.cfg"),
            "manage_etc_hosts: true\n")
        with self.assertRaisesRegex(g.GitHubIPv6Error, "distro"):
            self.manager.prepare(enable=True)

    def test_nss_without_files_first_refuses_change(self):
        host.write(self.paths.at("/etc/nsswitch.conf"), "hosts: dns files\n")
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.setup(enable=True)
        self.assertEqual(self.histories(), [])

    def test_pending_receipt_never_replays_unknown_operation(self):
        self.enable()
        value = json.loads(self.manager.receipt.read_text("utf-8"))
        value["status"] = "pending"
        host.save_json(self.manager.receipt, value)
        before = self.paths.at("/etc/hosts").read_bytes()
        with self.assertRaisesRegex(g.GitHubIPv6Error, "仍未决"):
            self.manager.setup(enable=False)
        self.assertEqual(self.paths.at("/etc/hosts").read_bytes(), before)
        self.assertEqual(len(self.histories()), 1)

    def test_foreign_machine_payload_and_receipt_are_rejected(self):
        before = self.manager.prepare(enable=True).before
        host.write(self.paths.at("/etc/machine-id"), "fedcba9876543210fedcba9876543210\n")
        with self.assertRaisesRegex(g.GitHubIPv6Error, "machine-id"):
            self.manager.prepare(restore=before)

    def test_receipt_from_another_machine_is_not_a_cancel_source(self):
        self.enable()
        host.write(self.paths.at("/etc/machine-id"), "fedcba9876543210fedcba9876543210\n")
        with self.assertRaisesRegex(g.GitHubIPv6Error, "machine-id"):
            self.manager.prepare(enable=False)

    def test_receipt_cas_rejects_concurrent_change(self):
        self.enable()
        expected = g.read_source(self.manager.receipt, private=True)[1]
        value = json.loads(self.manager.receipt.read_text("utf-8"))
        value["created_at"] = "administrator changed it"
        host.save_json(self.manager.receipt, value)
        with self.assertRaisesRegex(g.GitHubIPv6Error, "回执"):
            self.manager.save_receipt(value["state"], "disabled", expected=expected)
        self.assertEqual(json.loads(self.manager.receipt.read_text("utf-8"))["created_at"], "administrator changed it")

    def test_receipt_replaced_after_commit_is_not_adopted_as_expected(self):
        self.enable()
        expected = g.read_source(self.manager.receipt, private=True)[1]
        state = json.loads(self.manager.receipt.read_text("utf-8"))["state"]
        original_replace = g.os.replace
        def replacement(source, target):
            original_replace(source, target)
            if Path(target) == self.manager.receipt:
                value = json.loads(self.manager.receipt.read_text("utf-8"))
                value["created_at"] = "external replacement"
                self.manager.receipt.write_text(json.dumps(value) + "\n", encoding="utf-8")
        with patch.object(g.os, "replace", side_effect=replacement):
            with self.assertRaisesRegex(g.GitHubIPv6Error, "提交后改变"):
                self.manager.save_receipt(state, "active", expected=expected)
        self.assertEqual(json.loads(self.manager.receipt.read_text("utf-8"))["created_at"], "external replacement")

    def test_source_replaced_after_commit_is_not_adopted_as_written(self):
        path = self.paths.at("/etc/hosts")
        expected = g.read_source(path)[1]
        original_replace = g.os.replace
        def replacement(source, target):
            original_replace(source, target)
            if Path(target) == path:
                path.write_text("203.0.113.8 github.com external.internal\n", encoding="utf-8")
        with patch.object(g.os, "replace", side_effect=replacement):
            with self.assertRaisesRegex(g.GitHubIPv6Error, "提交后改变"):
                self.manager.write_source(path, g.patch_projection(ORIGINAL, g.enabled_entries()), expected)
        self.assertIn("external.internal", path.read_text("utf-8"))

    def test_runtime_tls_failure_rolls_back_locally_and_records_failed(self):
        def health(*, direct=True):
            if not direct:
                raise g.GitHubIPv6Error("post-source TLS failed")
            return {"tls_verified": True}
        self.manager.health = health
        with self.assertRaises(g.GitHubIPv6Error):
            self.enable()
        self.assertEqual(g.projection(self.paths.at("/etc/hosts").read_text("utf-8")), g.projection(ORIGINAL))
        record = self.store.read(self.histories()[0].ref)
        self.assertEqual(record.manifest["status"], "failed")

    def test_runtime_admin_edit_is_preserved_and_marks_pending(self):
        def health(*, direct=True):
            if not direct:
                path = self.paths.at("/etc/hosts")
                host.write(path, g.patch_projection(path.read_text("utf-8"),
                    [{"address": "192.0.2.77", "hosts": ["github.com"]}]))
            return {"tls_verified": True}
        self.manager.health = health
        with self.assertRaises(g.GitHubIPv6Error):
            self.enable()
        self.assertEqual(g.projection(self.paths.at("/etc/hosts").read_text("utf-8")),
            [{"address": "192.0.2.77", "hosts": ["github.com"]}])
        self.assertEqual(json.loads(self.manager.receipt.read_text("utf-8"))["status"], "pending")
        record = self.store.read(self.histories()[0].ref)
        self.assertEqual(record.manifest["status"], "recovery_pending")

    def test_source_migration_between_template_and_hosts_stops_runtime_write(self):
        self.cloud()
        original_write = self.manager.write_source
        def concurrent(path, text, identity):
            result = original_write(path, text, identity)
            if path.name == "hosts.debian.tmpl":
                host.write(self.paths.at("/etc/hosts"), ORIGINAL + "203.0.113.88 concurrent.internal\n")
            return result
        self.manager.write_source = concurrent
        with self.assertRaises(g.GitHubIPv6Error):
            self.enable()
        self.assertEqual(g.projection(self.paths.at("/etc/hosts").read_text("utf-8")), g.projection(ORIGINAL))
        self.assertIn("concurrent.internal", self.paths.at("/etc/hosts").read_text("utf-8"))

    def test_operation_history_rotates_to_five(self):
        for _ in range(4):
            self.enable()
            self.answers.append(True)
            self.manager.setup(enable=False)
        self.assertEqual(len(self.histories()), 5)

    @unittest.skipUnless(os.name != "nt", "Linux 文件权限约束")
    def test_group_writable_source_is_rejected(self):
        self.paths.at("/etc/hosts").chmod(0o666)
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.prepare(enable=True)


class HealthTests(Fixture):
    def setUp(self):
        super().setUp()
        self.manager.health = g.GitHubIPv6Manager.health.__get__(self.manager)

    def test_complete_official_chain_preserves_tls_and_redacts_asset_query(self):
        result = self.manager.health(direct=True)
        self.assertTrue(result["tls_verified"])
        self.assertEqual(result["release_tag"], "v1.6.10")
        self.assertNotIn("private-test-value", json.dumps(result))
        self.assertEqual(len(self.model.calls), 3)
        for command, kwargs in self.model.calls:
            self.assertEqual(command[:3], ["curl", "-q", "-6"])
            self.assertIn("--cacert", command)
            self.assertNotIn("-k", command)
            self.assertNotIn("--insecure", command)
            self.assertEqual(command[command.index("--proxy") + 1], "")
            self.assertTrue(kwargs["quiet"])
        self.assertNotIn("--location", self.model.calls[0][0])
        self.assertIn("--location", self.model.calls[1][0])

    def test_actual_source_verification_has_no_resolve_override(self):
        self.manager.health(direct=False)
        for command, _ in self.model.calls:
            self.assertNotIn("--resolve", command)

    def test_api_limit_json_is_not_used_as_release_tag(self):
        self.model.bad_api = True
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.health(direct=True)
        self.assertEqual(len(self.model.calls), 1)

    def test_foreign_redirect_never_becomes_success(self):
        self.model.redirect_host = "foreign.invalid"
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.health(direct=True)

    def test_ipv4_response_or_non_200_never_becomes_ipv6_success(self):
        for ip, code in (("192.0.2.4", "200"), ("2606:50c0:8000::133", "403")):
            self.model.remote_ip, self.model.http = ip, code
            with self.subTest(ip=ip, code=code), self.assertRaises(g.GitHubIPv6Error):
                self.manager.health(direct=True)

    def test_missing_receipt_or_malformed_checksum_is_not_success(self):
        for bad_trailer, bad_checksums in ((True, False), (False, True)):
            self.model.no_trailer, self.model.bad_checksums = bad_trailer, bad_checksums
            with self.subTest(trailer=bad_trailer), self.assertRaises(g.GitHubIPv6Error):
                self.manager.health(direct=True)

    def test_curl_failure_does_not_leak_raw_output(self):
        self.model.failed = True
        with self.assertRaises(g.GitHubIPv6Error) as raised:
            self.manager.health(direct=True)
        self.assertNotIn("simulated TLS", str(raised.exception))

    def test_nonzero_ssl_verify_result_never_becomes_success(self):
        self.model.ssl = "20"
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.health(direct=True)


class RestoreTests(Fixture):
    def registry(self):
        registry = b.FeatureRegistry(FEATURES)
        with patch.object(g.GitHubIPv6Manager, "lock", new=lambda _: nullcontext()), \
             patch.object(g.GitHubIPv6Manager, "health",
                          new=lambda _, **__: {"tls_verified": True}):
            g.register_handlers(registry, self.deployment, self.native)
        return registry

    def test_typed_restore_keeps_later_admin_domain_and_creates_one_before_record(self):
        self.enable()
        source = self.histories()[0].ref
        path = self.paths.at("/etc/hosts")
        host.write(path, path.read_text("utf-8") + "203.0.113.99 later.internal\n")
        with patch.object(g.GitHubIPv6Manager, "lock", new=lambda _: nullcontext()), \
             patch.object(g.GitHubIPv6Manager, "health",
                          new=lambda _, **__: {"tls_verified": True}):
            registry = b.FeatureRegistry(FEATURES)
            g.register_handlers(registry, self.deployment, self.native)
            coordinator = b.RestoreCoordinator(self.store, registry)
            prepared = coordinator.prepare(source)
            result = coordinator.restore(prepared, approved=True)
        self.assertEqual(result["status"], "restored")
        self.assertEqual(len(self.histories()), 2)
        self.assertEqual(g.projection(path.read_text("utf-8")), g.projection(ORIGINAL))
        self.assertIn("later.internal", path.read_text("utf-8"))

    def test_restore_confirmation_cas_rejects_live_source_edit(self):
        self.enable()
        source = self.histories()[0].ref
        with patch.object(g.GitHubIPv6Manager, "lock", new=lambda _: nullcontext()), \
             patch.object(g.GitHubIPv6Manager, "health",
                          new=lambda _, **__: {"tls_verified": True}):
            registry = b.FeatureRegistry(FEATURES)
            g.register_handlers(registry, self.deployment, self.native)
            coordinator = b.RestoreCoordinator(self.store, registry)
            prepared = coordinator.prepare(source)
            path = self.paths.at("/etc/hosts")
            host.write(path, path.read_text("utf-8") + "192.0.2.7 changed.internal\n")
            with self.assertRaises(b.BackupError):
                coordinator.restore(prepared, approved=True)
        self.assertEqual(len(self.histories()), 1)
        self.assertIn("changed.internal", path.read_text("utf-8"))

    def test_restore_noop_does_not_create_backup(self):
        before = self.manager.prepare(enable=True).before
        record = self.store.create(g.FEATURE, before, summary=("fixture original",))
        self.store.finish(record, status="complete", result={"verified": True})
        with patch.object(g.GitHubIPv6Manager, "lock", new=lambda _: nullcontext()):
            registry = b.FeatureRegistry(FEATURES)
            g.register_handlers(registry, self.deployment, self.native)
            coordinator = b.RestoreCoordinator(self.store, registry)
            prepared = coordinator.prepare(record.ref)
            result = coordinator.restore(prepared, approved=True)
        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(len(self.histories()), 1)

    def test_restore_rejects_unknown_paths_or_domains(self):
        payload = self.manager.prepare(enable=True).before
        for key, value in (("roles", ["hosts", "/etc/passwd"]),
                           ("kind", "arbitrary-files"),
                           ("command", "echo malicious")):
            candidate = copy.deepcopy(payload)
            candidate[key] = value
            with self.subTest(key=key), self.assertRaises(g.GitHubIPv6Error):
                self.manager.prepare(restore=candidate)


if __name__ == "__main__":
    unittest.main()
