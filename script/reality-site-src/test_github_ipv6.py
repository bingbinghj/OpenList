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
        self.http_by_url = {}
        self.headers_by_url = {}
        self.returncode_by_url = {}
        self.http_by_address = {}
        self.returncode_by_address = {}
        self.ssl_by_address = {}
        self.bad_api_addresses = set()
        self.system_api_address = "2a01:4f8:c010:d56::3"
        self.system_api_lookup = None
        self.reported_api_address = None
        self.dns_answers = ["2a00:1098:2c::5:8c52:7206", "2a00:1098:2b::1:8c52:7206",
                            "2a01:4f8:c2c:123f:64:5:8c52:7206"]
        self.dns_answers_by_provider = {}
        self.dns_timeout_providers = set()
        self.dig_missing = False
        self.dns_ttl = 120

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), dict(kwargs)))
        if args[0] == "dig":
            if self.dig_missing:
                raise FileNotFoundError("simulated missing dig")
            if (args[2] not in ["@" + value for value in g.DNS64_SERVERS] or
                    args != ["dig", "-6", args[2], "api.github.com", "AAAA",
                             "+time=2", "+tries=1", "+noall", "+answer"]):
                raise AssertionError("未经模拟授权的 DNS 查询")
            provider = args[2][1:]
            if provider in self.dns_timeout_providers:
                raise subprocess.TimeoutExpired(args, 8)
            answers = self.dns_answers_by_provider.get(provider, self.dns_answers)
            return subprocess.CompletedProcess(args, 0, "\n".join(
                "api.github.com. " + str(self.dns_ttl) + " IN AAAA " + value for value in answers) + "\n", "")
        if args[:2] != ["curl", "-q"]:
            raise AssertionError("测试拒绝未经模拟的原生命令：" + repr(args))
        url = args[-1]
        if self.failed:
            return subprocess.CompletedProcess(args, 7, "", "simulated TLS failure")
        if url == g.API:
            remote = self.system_api_lookup() if self.system_api_lookup else self.system_api_address
            for index, item in enumerate(args):
                if item == "--resolve" and args[index + 1].startswith("api.github.com:443:["):
                    remote = args[index + 1][len("api.github.com:443:["):-1]
            body = (json.dumps({"message": "API rate limit exceeded"}) if
                (self.bad_api or remote in self.bad_api_addresses) else
                json.dumps({"tag_name": "v1.6.10", "assets": [{
                    "name": "SHA256SUMS", "browser_download_url":
                    "https://github.com/alireza0/s-ui/releases/download/v1.6.10/SHA256SUMS"}]}))
            effective, count = url, 0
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
        http = self.http_by_address.get(remote, self.http_by_url.get(url, self.http))
        ssl = self.ssl_by_address.get(remote, self.ssl)
        headers = self.headers_by_url.get(url, {})
        if http == "000":
            # 连接失败的 curl 回执可以包含 000，但并不存在 HTTP 状态行；
            # 模型不能虚构 HTTP/2 000，否则会掩盖无响应分支的真实行为。
            header, body = "", ""
        else:
            header = "HTTP/2 " + http + "\r\n"
            header += "".join(name + ": " + value + "\r\n" for name, value in headers.items())
            header += "\r\n"
        if count:
            header = ("HTTP/2 302\r\nLocation: https://release-assets.githubusercontent.com/asset?"
                      "signature=private-test-value\r\nSet-Cookie: private-test-cookie\r\n\r\n") + header
        reported = self.reported_api_address if url == g.API and self.reported_api_address else remote
        trailer = "" if self.no_trailer else ("\n" + g.MARKER + http + "\t" +
            effective + "\t" + reported + "\t" + str(count) + "\t" + ssl)
        return subprocess.CompletedProcess(args, self.returncode_by_address.get(remote,
            self.returncode_by_url.get(url, 0)), header + body + trailer, "")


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
        self.prompts = []
        def confirm(prompt):
            self.prompts.append(prompt)
            return self.answers.pop(0) if self.answers else False
        self.native = SimpleNamespace(fcntl=None, say=self.messages.append,
            confirm_yes_no=confirm)
        self.deployment = SimpleNamespace(paths=self.paths, run=self.model)
        self.store = b.BackupStore(self.paths.at("/var/lib/reality-site/backup-history"),
            features=FEATURES, native_root=self.paths.backups,
            strict_permissions=False, protector=lambda: set())
        self.manager = g.GitHubIPv6Manager(self.deployment, self.native, backup_store=self.store)
        self.manager.lock = nullcontext
        self.health_calls = []
        self.manager.health = lambda *, direct=True, **kwargs: (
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


class DynamicFixture(Fixture):
    """运行真实健康检查，NSS 返回临时 hosts 的当前投影；仍无真实网络。"""
    def setUp(self):
        super().setUp()
        self.manager.health = g.GitHubIPv6Manager.health.__get__(self.manager)
        def actual_api():
            rows = g.projection(self.paths.at("/etc/hosts").read_text("utf-8"))
            return next((row["address"] for row in rows if "api.github.com" in row["hosts"]),
                        self.model.system_api_address)
        self.model.system_api_lookup = actual_api
        self.package_calls = []

    def quota(self, *, address=None, status="403"):
        address = address or g.MAPPINGS[0][1]
        self.model.http_by_address[address] = status
        self.model.returncode_by_address[address] = 22
        self.model.headers_by_url[g.API] = {"x-ratelimit-remaining": "0",
                                          "x-github-request-id": "AB12:CD34:EF"}

    def api_targets(self):
        targets = []
        for command, _ in self.model.calls:
            if command[0] != "curl" or command[-1] != g.API:
                continue
            target = None
            for index, part in enumerate(command):
                if part == "--resolve" and command[index + 1].startswith("api.github.com:443:["):
                    target = command[index + 1][len("api.github.com:443:["):-1]
            targets.append(target)
        return targets

    def dns_providers(self):
        return [command[2][1:] for command, _ in self.model.calls if command[0] == "dig"]

    def installable_dig(self, after_install=None):
        def packages(names):
            self.assertEqual(names, ["dnsutils"])
            self.package_calls.append(list(names))
            self.model.dig_missing = False
            if after_install:
                after_install()
        self.deployment.packages = packages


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
        def health(*, direct=True, **kwargs):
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
        def health(*, direct=True, **kwargs):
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

    def test_api_http_failure_reports_stage_and_public_quota_headers(self):
        self.model.http_by_url[g.API] = "403"
        self.model.returncode_by_url[g.API] = 22
        self.model.headers_by_url[g.API] = {
            "x-ratelimit-limit": "60", "x-ratelimit-remaining": "0",
            "x-ratelimit-reset": "1796766000", "x-github-request-id": "AB12:CD34:EF",
            "set-cookie": "secret-cookie", "location": "https://private.invalid/?signature=secret",
        }
        with self.assertRaises(g.GitHubIPv6Error) as raised:
            self.manager.health(direct=True)
        error = raised.exception
        self.assertEqual(error.diagnostic["stage"], "api")
        self.assertEqual(error.diagnostic["http_status"], 403)
        self.assertEqual(error.diagnostic["curl_status"], 22)
        self.assertIn("API 剩余额度：0", str(error))
        self.assertIn("额度已耗尽", str(error))
        self.assertNotIn("secret", str(error))
        self.assertNotIn("secret", json.dumps(error.diagnostic))
        self.assertEqual(len(self.model.calls), 1)

    def test_checksum_404_is_distinct_from_api_failure_without_signed_url(self):
        url = "https://github.com/alireza0/s-ui/releases/download/v1.6.10/SHA256SUMS"
        self.model.http_by_url[url] = "404"
        self.model.returncode_by_url[url] = 22
        with self.assertRaises(g.GitHubIPv6Error) as raised:
            self.manager.health(direct=True)
        self.assertEqual(raised.exception.diagnostic["stage"], "checksum")
        self.assertEqual(raised.exception.diagnostic["http_status"], 404)
        self.assertIn("发布校验和下载", str(raised.exception))
        self.assertNotIn("private-test-value", str(raised.exception))
        self.assertNotIn("private-test-cookie", json.dumps(raised.exception.diagnostic))
        self.assertEqual(len(self.model.calls), 2)

    def test_raw_failure_identifies_last_stage(self):
        self.model.http_by_url[g.RAW] = "503"
        self.model.returncode_by_url[g.RAW] = 22
        with self.assertRaises(g.GitHubIPv6Error) as raised:
            self.manager.health(direct=True)
        self.assertEqual(raised.exception.diagnostic["stage"], "raw")
        self.assertEqual(raised.exception.diagnostic["http_status"], 503)
        self.assertEqual(len(self.model.calls), 3)

    def test_connection_error_has_no_invented_http_status(self):
        self.model.failed = True
        with self.assertRaises(g.GitHubIPv6Error) as raised:
            self.manager.health(direct=True)
        self.assertIsNone(raised.exception.diagnostic["http_status"])
        self.assertEqual(raised.exception.diagnostic["curl_status"], 7)

    def test_header_parser_keeps_only_final_public_metadata(self):
        output = ("HTTP/1.1 302 Found\r\nLocation: https://private.invalid/?signature=private\r\n"
                  "x-github-request-id: OLD\r\n\r\n"
                  "HTTP/2 403\r\nx-github-request-id: NEW:123\r\n"
                  "x-ratelimit-remaining: 0\r\nSet-Cookie: private-cookie\r\n\r\n"
                  '{"message":"API rate limit exceeded"}')
        body, status, headers = g.http_parts(output)
        self.assertEqual(status, 403)
        self.assertEqual(headers, {"x-github-request-id": "NEW:123", "x-ratelimit-remaining": "0"})
        self.assertIn("API rate limit", body)
        self.assertNotIn("private", json.dumps(headers))

    def test_http_failed_preflight_never_modifies_hosts_or_history(self):
        self.model.http_by_url[g.API] = "403"
        self.model.returncode_by_url[g.API] = 22
        self.answers.append(True)
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.setup(enable=True)
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)
        self.assertFalse(self.manager.receipt.exists())
        self.assertEqual(self.histories(), [])

    def test_command_timeout_has_stage_and_no_claimed_http_response(self):
        self.manager.run = lambda *args, **kwargs: (_ for _ in ()).throw(
            subprocess.TimeoutExpired("curl", 30))
        with self.assertRaises(g.GitHubIPv6Error) as raised:
            self.manager.health(direct=True)
        self.assertEqual(raised.exception.diagnostic["stage"], "api")
        self.assertIsNone(raised.exception.diagnostic["http_status"])


class DynamicHealthTests(DynamicFixture):
    def test_quota_fallback_validates_full_chain_and_only_replaces_api(self):
        self.quota()
        result = self.manager.health(direct=True, allow_fallback=True)
        self.assertEqual(self.api_targets(), [g.MAPPINGS[0][1], self.model.dns_answers[0]])
        self.assertEqual(self.dns_providers(), [g.DNS64_SERVERS[0]])
        self.assertEqual(result["active"][0]["address"], self.model.dns_answers[0])
        self.assertEqual(result["active"][1:], g.enabled_entries()[1:])
        self.assertTrue(result["tls_verified"])
        self.assertEqual(result["dns64_provider"], g.DNS64_SERVERS[0])
        for command, _ in self.model.calls:
            if command[0] == "curl":
                self.assertIn("--cacert", command)
                self.assertNotIn("-k", command)
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)
        self.assertEqual(self.histories(), [])

    def test_429_with_verified_tls_can_select_another_api_exit(self):
        self.quota(status="429")
        result = self.manager.health(direct=True, allow_fallback=True)
        self.assertEqual(result["active"][0]["address"], self.model.dns_answers[0])

    def test_no_http_connection_failure_can_select_verified_candidate(self):
        primary = g.MAPPINGS[0][1]
        self.model.http_by_address[primary] = "000"
        self.model.returncode_by_address[primary] = 7
        result = self.manager.health(direct=True, allow_fallback=True)
        self.assertEqual(result["active"][0]["address"], self.model.dns_answers[0])
        self.assertEqual(len(self.api_targets()), 2)

    def test_nonzero_tls_never_triggers_dns64_even_without_http_receipt(self):
        primary = g.MAPPINGS[0][1]
        for http, code in (("403", 22), ("000", 35), ("000", 60), ("200", 0)):
            self.model.calls.clear()
            self.model.http_by_address[primary] = http
            self.model.returncode_by_address[primary] = code
            self.model.ssl_by_address[primary] = "20"
            with self.subTest(http=http, code=code), self.assertRaises(g.GitHubIPv6Error):
                self.manager.health(direct=True, allow_fallback=True)
            self.assertEqual(self.dns_providers(), [])
            self.assertEqual(len(self.api_targets()), 1)

    def test_primary_invalid_release_json_does_not_start_dns64(self):
        self.model.bad_api = True
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.health(direct=True, allow_fallback=True)
        self.assertEqual(self.dns_providers(), [])
        self.assertEqual(len(self.api_targets()), 1)

    def test_alternate_invalid_json_is_rejected_before_next_candidate(self):
        self.quota()
        self.model.bad_api_addresses.add(self.model.dns_answers[0])
        result = self.manager.health(direct=True, allow_fallback=True)
        self.assertEqual(result["active"][0]["address"], self.model.dns_answers[1])
        self.assertEqual(self.api_targets(), [g.MAPPINGS[0][1], *self.model.dns_answers[:2]])

    def test_all_candidates_invalid_keep_sources_receipt_and_history_unchanged(self):
        self.quota()
        self.model.bad_api_addresses.update(self.model.dns_answers)
        ipv4 = int(g.ipaddress.IPv6Address(self.model.dns_answers[0])) & 0xffffffff
        static = [str(g.ipaddress.IPv6Address(int(prefix.network_address) | ipv4))
                  for prefix in g.STATIC_NAT64_PREFIXES]
        self.model.bad_api_addresses.update(static)
        self.answers.append(True)
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.setup(enable=True)
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)
        self.assertFalse(self.manager.receipt.exists())
        self.assertEqual(self.histories(), [])
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.api_targets(), [g.MAPPINGS[0][1], *self.model.dns_answers, static[-1]])
        self.assertFalse(self.manager.pool_path.exists())

    def test_checksum_and_raw_failures_do_not_query_dns64(self):
        checksum = "https://github.com/alireza0/s-ui/releases/download/v1.6.10/SHA256SUMS"
        for url in (checksum, g.RAW):
            self.model.calls.clear()
            self.model.http_by_url = {url: "503"}
            self.model.returncode_by_url = {url: 22}
            with self.subTest(url=url), self.assertRaises(g.GitHubIPv6Error):
                self.manager.health(direct=True, allow_fallback=True)
            self.assertEqual(self.dns_providers(), [])
            self.assertEqual(self.api_targets(), [g.MAPPINGS[0][1]])

    def test_download_failure_after_api_selection_does_not_pick_another_api(self):
        self.quota()
        checksum = "https://github.com/alireza0/s-ui/releases/download/v1.6.10/SHA256SUMS"
        self.model.http_by_url[checksum] = "404"
        self.model.returncode_by_url[checksum] = 22
        with self.assertRaises(g.GitHubIPv6Error) as raised:
            self.manager.health(direct=True, allow_fallback=True)
        self.assertEqual(raised.exception.diagnostic["stage"], "checksum")
        self.assertEqual(self.api_targets(), [g.MAPPINGS[0][1], self.model.dns_answers[0]])
        self.assertEqual(self.dns_providers(), [g.DNS64_SERVERS[0]])

    def test_unknown_prefix_and_private_embedded_ipv4_never_become_candidates(self):
        self.quota()
        for address in ("2606:4700:4700::1111", "2a00:1098:2c::5:7f00:1",
                        "2a00:1098:2c::5:c000:201", "8.8.8.8"):
            self.model.calls.clear()
            self.model.dns_answers = [address]
            with self.subTest(address=address), self.assertRaises(g.GitHubIPv6Error):
                self.manager.health(direct=True, allow_fallback=True)
            self.assertEqual(self.api_targets(), [g.MAPPINGS[0][1]])
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)
        self.assertEqual(self.histories(), [])

    def test_shared_gateway_failures_are_deduplicated_and_attempts_bounded(self):
        self.quota()
        addresses = ["2a00:1098:2c::5:808:" + format(value, "x") for value in range(1, 13)]
        self.model.dns_answers = addresses
        for address in addresses:
            self.quota(address=address)
        for address in addresses:
            ipv4 = int(g.ipaddress.IPv6Address(address)) & 0xffffffff
            for prefix in g.STATIC_NAT64_PREFIXES:
                self.quota(address=str(g.ipaddress.IPv6Address(int(prefix.network_address) | ipv4)))
        with patch.object(g, "MAX_FALLBACK_ATTEMPTS", 2), \
                self.assertRaisesRegex(g.GitHubIPv6Error, "备用尝试 2 次"):
            self.manager.health(direct=True, allow_fallback=True)
        self.assertEqual(len(self.api_targets()), 3)
        self.assertEqual(len({g.gateway_group(value) for value in self.api_targets()[1:]}), 2)
        self.assertEqual(self.dns_providers(), [g.DNS64_SERVERS[0]])
        self.assertEqual(sum("正在验证 API 备用地址" in value for value in self.messages), 2)

    def test_failed_active_candidate_is_not_requested_twice(self):
        current, next_address = self.model.dns_answers[:2]
        active = g.enabled_entries()
        active[0]["address"] = current
        self.quota(address=current)
        result = self.manager.health(direct=True, active=active, allow_fallback=True)
        self.assertEqual(self.api_targets(), [current, next_address])
        self.assertEqual(result["active"][0]["address"], next_address)

    def test_actual_nss_verification_cannot_choose_another_address(self):
        active = g.enabled_entries()
        active[0]["address"] = self.model.dns_answers[0]
        # 临时 NSS 当前投影仍是原先的 IPv4；不能声称新 IPv6 映射已生效。
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.health(direct=False, active=active)
        self.assertEqual(self.dns_providers(), [])
        self.assertTrue(all("--resolve" not in command for command, _ in self.model.calls))
        self.model.calls.clear()
        with self.assertRaisesRegex(g.GitHubIPv6Error, "不得重新选择"):
            self.manager.health(direct=False, active=active, allow_fallback=True)
        self.assertEqual(self.model.calls, [])

    def test_response_from_another_approved_ip_is_still_rejected(self):
        self.model.reported_api_address = self.model.dns_answers[0]
        with self.assertRaisesRegex(g.GitHubIPv6Error, "响应地址与计划安装地址不一致"):
            self.manager.health(direct=True, allow_fallback=True)
        self.assertEqual(self.dns_providers(), [])

    def test_missing_dig_default_cancel_does_not_install_or_create_material(self):
        self.quota()
        self.model.dig_missing = True
        self.installable_dig()
        with self.assertRaisesRegex(g.GitHubIPv6Error, "已取消依赖安装"):
            self.manager.setup(enable=True)
        self.assertEqual(self.package_calls, [])
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)
        self.assertFalse(self.manager.receipt.exists())
        self.assertEqual(self.histories(), [])

    def test_dependency_approval_does_not_approve_final_mapping_changes(self):
        self.quota()
        self.model.dig_missing = True
        self.installable_dig()
        self.answers.extend((True, False))
        result = self.manager.setup(enable=True)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.package_calls, [["dnsutils"]])
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)
        self.assertFalse(self.manager.receipt.exists())
        self.assertEqual(self.histories(), [])

    def test_installed_dependency_still_missing_has_controlled_error(self):
        self.quota()
        self.model.dig_missing = True
        self.deployment.packages = lambda names: self.package_calls.append(list(names))
        self.answers.append(True)
        with self.assertRaisesRegex(g.GitHubIPv6Error, "需要 Debian 原生 dnsutils"):
            self.manager.setup(enable=True)
        self.assertEqual(self.package_calls, [["dnsutils"]])
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)
        self.assertFalse(self.manager.receipt.exists())
        self.assertEqual(self.histories(), [])

    def test_query_timeout_after_install_continues_to_next_fixed_provider(self):
        self.quota()
        self.model.dig_missing = True
        self.model.dns_timeout_providers.add(g.DNS64_SERVERS[0])
        self.installable_dig()
        self.answers.extend((True, True))
        result = self.manager.setup(enable=True)
        self.assertEqual(result["status"], "active")
        self.assertEqual(self.dns_providers(),
                         [g.DNS64_SERVERS[0], g.DNS64_SERVERS[0], g.DNS64_SERVERS[1]])
        self.assertEqual(self.package_calls, [["dnsutils"]])
        self.assertEqual(len(self.histories()), 1)


class DynamicOperationTests(DynamicFixture):
    def test_dynamic_enable_persists_active_and_cancel_restores_original_baseline(self):
        self.quota()
        self.enable()
        receipt = json.loads(self.manager.receipt.read_text("utf-8"))
        self.assertEqual(receipt["schema"], 2)
        self.assertEqual(receipt["state"]["active"][0]["address"], self.model.dns_answers[0])
        self.assertEqual(receipt["state"]["before"]["hosts"], g.projection(ORIGINAL))
        path = self.paths.at("/etc/hosts")
        host.write(path, path.read_text("utf-8") + "203.0.113.4 later.internal\n")
        self.answers.append(True)
        self.manager.setup(enable=False)
        self.assertEqual(g.projection(path.read_text("utf-8")), g.projection(ORIGINAL))
        self.assertIn("later.internal", path.read_text("utf-8"))
        self.assertEqual(len(self.histories()), 2)

    def test_owned_refresh_preserves_first_baseline_and_five_record_rotation(self):
        self.quota()
        self.enable()
        first, second = self.model.dns_answers[:2]
        self.quota(address=first)
        self.enable()
        receipt = json.loads(self.manager.receipt.read_text("utf-8"))
        self.assertEqual(receipt["state"]["active"][0]["address"], second)
        self.assertEqual(receipt["state"]["before"]["hosts"], g.projection(ORIGINAL))
        self.answers.append(True)
        self.manager.setup(enable=False)
        self.assertEqual(g.projection(self.paths.at("/etc/hosts").read_text("utf-8")), g.projection(ORIGINAL))
        for _ in range(2):
            self.enable()
            self.answers.append(True)
            self.manager.setup(enable=False)
        self.assertEqual(len(self.histories()), 5)

    def test_dynamic_noop_does_not_rewrite_receipt_sources_or_backups(self):
        self.quota()
        self.enable()
        receipt_bytes = self.manager.receipt.read_bytes()
        receipt_identity = g.read_source(self.manager.receipt, private=True)[1]
        hosts_bytes = self.paths.at("/etc/hosts").read_bytes()
        prompt_count = len(self.prompts)
        self.model.calls.clear()
        result = self.manager.setup(enable=True)
        self.assertEqual(result["status"], "unchanged")
        self.assertEqual(self.manager.receipt.read_bytes(), receipt_bytes)
        self.assertEqual(g.read_source(self.manager.receipt, private=True)[1], receipt_identity)
        self.assertEqual(self.paths.at("/etc/hosts").read_bytes(), hosts_bytes)
        self.assertEqual(len(self.histories()), 1)
        self.assertEqual(len(self.prompts), prompt_count)
        self.assertEqual(self.dns_providers(), [])

    def test_confirmed_candidate_failure_does_not_choose_new_address(self):
        self.quota()
        candidate = self.model.dns_answers[0]
        def confirm(prompt):
            self.prompts.append(prompt)
            # 模拟用户确认时该出口突然耗尽额度；另一个出口仍可用。
            self.quota(address=candidate)
            return True
        self.native.confirm_yes_no = confirm
        with self.assertRaises(g.GitHubIPv6Error):
            self.manager.setup(enable=True)
        self.assertEqual(self.api_targets(), [g.MAPPINGS[0][1], candidate, candidate])
        self.assertEqual(self.dns_providers(), [g.DNS64_SERVERS[0]])
        self.assertEqual(self.paths.at("/etc/hosts").read_text("utf-8"), ORIGINAL)
        self.assertFalse(self.manager.receipt.exists())
        self.assertEqual(self.histories(), [])

    def test_runtime_nss_mismatch_rolls_back_without_fallback(self):
        self.quota()
        actual_run = self.manager.run
        def run(command, **kwargs):
            if command[0] == "curl" and command[-1] == g.API and "--resolve" not in command:
                with patch.object(self.model, "system_api_lookup",
                                  new=lambda: self.model.dns_answers[1]):
                    return actual_run(command, **kwargs)
            return actual_run(command, **kwargs)
        self.manager.run = run
        with self.assertRaisesRegex(g.GitHubIPv6Error, "响应地址与计划安装地址不一致"):
            self.enable()
        self.assertEqual(g.projection(self.paths.at("/etc/hosts").read_text("utf-8")), g.projection(ORIGINAL))
        self.assertEqual(self.dns_providers(), [g.DNS64_SERVERS[0]])
        self.assertEqual(self.store.read(self.histories()[0].ref).manifest["status"], "failed")
        self.assertFalse(json.loads(self.manager.receipt.read_text("utf-8"))["state"]["enabled"])

    def test_dependency_install_recaptures_current_cancel_baseline(self):
        self.quota()
        self.model.dig_missing = True
        new_baseline = [{"address": "192.0.2.99", "hosts": ["api.github.com"]}]
        def after_install():
            path = self.paths.at("/etc/hosts")
            host.write(path, g.patch_projection(path.read_text("utf-8"), new_baseline) +
                       "203.0.113.9 installed-later.internal\n")
        self.installable_dig(after_install)
        self.answers.extend((True, True))
        self.manager.setup(enable=True)
        self.assertEqual(json.loads(self.manager.receipt.read_text("utf-8"))["state"]["before"]["hosts"],
                         new_baseline)
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(self.package_calls, [["dnsutils"]])
        self.answers.append(True)
        self.manager.setup(enable=False)
        self.assertEqual(g.projection(self.paths.at("/etc/hosts").read_text("utf-8")), new_baseline)
        self.assertIn("installed-later.internal", self.paths.at("/etc/hosts").read_text("utf-8"))

    def test_cas_after_dependency_recapture_preserves_final_concurrent_edit(self):
        self.quota()
        self.model.dig_missing = True
        self.installable_dig()
        def confirm(prompt):
            self.prompts.append(prompt)
            if len(self.prompts) == 2:
                path = self.paths.at("/etc/hosts")
                host.write(path, path.read_text("utf-8") + "203.0.113.21 concurrent.internal\n")
            return True
        self.native.confirm_yes_no = confirm
        with self.assertRaisesRegex(g.GitHubIPv6Error, "确认期间"):
            self.manager.setup(enable=True)
        self.assertEqual(self.package_calls, [["dnsutils"]])
        self.assertIn("concurrent.internal", self.paths.at("/etc/hosts").read_text("utf-8"))
        self.assertFalse(self.manager.receipt.exists())
        self.assertEqual(self.histories(), [])


class SchemaMigrationTests(Fixture):
    def legacy_receipt(self):
        self.enable()
        value = json.loads(self.manager.receipt.read_text("utf-8"))
        value["schema"] = 1
        value["state"].pop("active")
        host.save_json(self.manager.receipt, value)
        return value

    def test_schema1_noop_is_normalized_in_memory_without_rewriting_receipt(self):
        self.legacy_receipt()
        raw = self.manager.receipt.read_bytes()
        identity = g.read_source(self.manager.receipt, private=True)[1]
        result = self.manager.setup(enable=True)
        self.assertEqual(result["status"], "unchanged")
        captured = self.manager.capture()[0]
        self.assertEqual(captured["schema"], 2)
        self.assertEqual(captured["state"]["active"], g.enabled_entries())
        self.assertEqual(self.manager.receipt.read_bytes(), raw)
        self.assertEqual(g.read_source(self.manager.receipt, private=True)[1], identity)
        self.assertEqual(len(self.histories()), 1)

    def test_schema1_cancel_restores_original_baseline_and_writes_schema2(self):
        self.legacy_receipt()
        self.answers.append(True)
        self.manager.setup(enable=False)
        self.assertEqual(g.projection(self.paths.at("/etc/hosts").read_text("utf-8")), g.projection(ORIGINAL))
        value = json.loads(self.manager.receipt.read_text("utf-8"))
        self.assertEqual(value["schema"], 2)
        self.assertEqual(value["state"], {"enabled": False, "before": None, "active": None})

    def test_schema1_cannot_adopt_unknown_live_mapping_as_owned(self):
        self.legacy_receipt()
        unknown = g.enabled_entries()
        unknown[0]["address"] = self.model.dns_answers[0]
        path = self.paths.at("/etc/hosts")
        host.write(path, g.patch_projection(path.read_text("utf-8"), unknown))
        with self.assertRaisesRegex(g.GitHubIPv6Error, "已被修改"):
            self.manager.prepare(enable=False)
        plan = self.manager.prepare(enable=True)
        self.assertEqual(plan.before["state"]["active"], g.enabled_entries())
        self.assertEqual(plan.candidate["state"]["before"]["hosts"], unknown)
        self.assertEqual(g.projection(path.read_text("utf-8")), unknown)

    def test_schema1_typed_payload_normalizes_without_mutating_legacy_material(self):
        self.legacy_receipt()
        legacy = self.manager.capture()[0]
        legacy["schema"] = 1
        legacy["state"].pop("active")
        untouched = copy.deepcopy(legacy)
        result = self.manager.validate_payload(legacy)
        self.assertEqual(result["schema"], 2)
        self.assertEqual(result["state"]["active"], g.enabled_entries())
        self.assertEqual(legacy, untouched)

    def test_boolean_schema_is_rejected_for_receipt_and_typed_payload(self):
        self.enable()
        receipt = json.loads(self.manager.receipt.read_text("utf-8"))
        payload = self.manager.capture()[0]
        for schema in (True, False):
            bad_receipt = copy.deepcopy(receipt)
            bad_receipt["schema"] = schema
            host.save_json(self.manager.receipt, bad_receipt)
            with self.subTest(kind="receipt", schema=schema), self.assertRaises(g.GitHubIPv6Error):
                self.manager.capture()
            bad_payload = copy.deepcopy(payload)
            bad_payload["schema"] = schema
            with self.subTest(kind="payload", schema=schema), self.assertRaises(g.GitHubIPv6Error):
                self.manager.validate_payload(bad_payload)

    def test_active_cannot_change_download_hosts_or_embed_nonpublic_ipv4(self):
        current = self.manager.prepare(enable=True).candidate
        for position, address in ((0, "2606:4700:4700::1111"),
                                  (0, "2a00:1098:2c::5:a00:1"),
                                  (1, self.model.dns_answers[0]),
                                  (2, self.model.dns_answers[0])):
            candidate = copy.deepcopy(current)
            candidate["state"]["active"][position]["address"] = address
            with self.subTest(position=position, address=address), self.assertRaises(g.GitHubIPv6Error):
                self.manager.prepare(restore=candidate)


class DynamicRestoreTests(DynamicFixture):
    def dynamic_history_target(self):
        self.quota()
        self.enable()
        self.answers.append(True)
        self.manager.setup(enable=False)
        return next(row.ref for row in self.histories()
                    if self.store.read(row.ref).payload["state"]["enabled"])

    def coordinator(self):
        registry = b.FeatureRegistry(FEATURES)
        g.register_handlers(registry, self.deployment, self.native)
        return b.RestoreCoordinator(self.store, registry)

    def test_dynamic_typed_restore_uses_recorded_api_and_keeps_later_aliases(self):
        ref = self.dynamic_history_target()
        path = self.paths.at("/etc/hosts")
        host.write(path, path.read_text("utf-8") + "203.0.113.91 restore-later.internal\n")
        self.model.calls.clear()
        with patch.object(g.GitHubIPv6Manager, "lock", new=lambda _: nullcontext()):
            coordinator = self.coordinator()
            prepared = coordinator.prepare(ref)
            result = coordinator.restore(prepared, approved=True)
        self.assertEqual(result["status"], "restored")
        state = json.loads(self.manager.receipt.read_text("utf-8"))["state"]
        self.assertEqual(state["active"][0]["address"], self.model.dns_answers[0])
        self.assertEqual(state["before"]["hosts"], g.projection(ORIGINAL))
        self.assertIn("restore-later.internal", path.read_text("utf-8"))
        self.assertEqual(self.dns_providers(), [])
        self.assertTrue(all(address in (None, self.model.dns_answers[0]) for address in self.api_targets()))

    def test_restore_candidate_failure_after_confirmation_does_not_reselect(self):
        ref = self.dynamic_history_target()
        before = self.paths.at("/etc/hosts").read_bytes()
        histories = len(self.histories())
        with patch.object(g.GitHubIPv6Manager, "lock", new=lambda _: nullcontext()):
            coordinator = self.coordinator()
            prepared = coordinator.prepare(ref)
            self.model.calls.clear()
            self.quota(address=self.model.dns_answers[0])
            with self.assertRaises(g.GitHubIPv6Error):
                coordinator.restore(prepared, approved=True)
        self.assertEqual(self.paths.at("/etc/hosts").read_bytes(), before)
        self.assertEqual(len(self.histories()), histories)
        self.assertEqual(self.api_targets(), [self.model.dns_answers[0]])
        self.assertEqual(self.dns_providers(), [])

    def test_legacy_typed_restore_writes_schema2_without_rewriting_source_backup(self):
        self.enable()
        self.answers.append(True)
        self.manager.setup(enable=False)
        target = next(self.store.read(row.ref).payload for row in self.histories()
                      if self.store.read(row.ref).payload["state"]["enabled"])
        target["schema"] = 1
        target["state"].pop("active")
        record = self.store.create(g.FEATURE, target, summary=("legacy fixture",))
        self.store.finish(record, status="complete", result={"verified": True})
        with patch.object(g.GitHubIPv6Manager, "lock", new=lambda _: nullcontext()):
            coordinator = self.coordinator()
            result = coordinator.restore(coordinator.prepare(record.ref), approved=True)
        self.assertEqual(result["status"], "restored")
        self.assertEqual(json.loads(self.manager.receipt.read_text("utf-8"))["schema"], 2)
        self.assertEqual(self.store.read(record.ref).payload["schema"], 1)
        self.assertNotIn("active", self.store.read(record.ref).payload["state"])
        self.assertEqual(self.dns_providers(), [])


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
