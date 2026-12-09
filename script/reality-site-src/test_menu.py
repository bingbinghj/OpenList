#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""持续菜单与端口审计的行为回归，只使用临时文件和模拟的系统边界。

菜单测试调用正式 main/execute_action，保留真实参数解析和状态读取；仅替换
部署、内核及面板的外部操作，不启动服务、联网或修改测试目录外的文件。
端口测试使用固定 ss 输出，检查 TCP/UDP、IPv4/IPv6 和服务归属的实际结果。
"""

import contextlib
import io
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import manager as m


class MenuFlowTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        root = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.paths = m.Paths(Path(root))
        self.stdout = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stderr = self.stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.stack.enter_context(patch.object(m, "require_system"))
        self.events = []
        self.deployments = []
        self.loaded_settings = []
        self.audit_scopes = []
        self.monthly_status_arguments = []
        self.tune_arguments = []
        self.tune_settings = []
        self.tune_contexts = []
        self.tune_effect = None
        self.socks_arguments = []
        self.socks_effect = None
        self.status_effect = None
        self.settings_effect = None
        self.original_deployment = m.Deployment
        self.stack.enter_context(patch.object(m, "Deployment", side_effect=self.deployment))
        kernel = SimpleNamespace(upgrade=self.kernel_upgrade, cleanup=self.kernel_cleanup)
        self.stack.enter_context(patch.object(m, "KernelManager", return_value=kernel))
        monthly = SimpleNamespace(status=self.monthly_status,
            setup=lambda settings, args: self.events.append("monthly-setup"),
            stop=lambda: self.events.append("monthly-stop"),
            acknowledge=lambda args: self.events.append("monthly-acknowledge"))
        self.stack.enter_context(patch.object(m, "SuiMonthlyManager", return_value=monthly))
        self.tune_loader = self.stack.enter_context(patch.object(m, "network_tune_module",
            return_value=SimpleNamespace(NetworkTuner=self.network_tuner)))
        self.socks_loader = self.stack.enter_context(patch.object(m, "socks_module",
            return_value=SimpleNamespace(SocksInstaller=self.socks_installer)))

    def socks_installer(self, deployment, host_module):
        self.assertIs(host_module, m)
        return SimpleNamespace(install=self.socks_setup)

    def socks_setup(self, args):
        # 只替换面板写入边界，保留实际主菜单/参数隔离与独立入口。
        self.socks_arguments.append(args)
        self.events.append("sui-socks")
        if self.socks_effect:
            self.socks_effect(args)

    def network_tuner(self, deployment, host_module):
        self.assertIs(host_module, m)
        self.tune_contexts.append(deployment)
        return SimpleNamespace(setup=self.network_setup)

    def network_setup(self, settings, args):
        # 只替换网络助手的系统边界；主菜单、参数重建和独立 dispatch 均保留。
        # 此夹具不得实际测速、安装依赖、写 sysctl 或创建 Swap。
        self.tune_settings.append(settings)
        self.tune_arguments.append(args)
        self.events.append("network-tune")
        if self.tune_effect:
            self.tune_effect(settings, args)
        return {"status": "fixture-only"}

    def monthly_status(self, args=None):
        self.monthly_status_arguments.append(args)
        self.events.append("monthly-status")

    @staticmethod
    def unexpected_system_call(args, **kwargs):
        raise AssertionError("菜单测试不允许执行真实系统命令：" + repr(args))

    def deployment(self):
        value = self.original_deployment(self.paths, runner=self.unexpected_system_call)
        self.deployments.append(value)
        original_settings = value.settings

        def settings(args, **kwargs):
            result = original_settings(args, **kwargs)
            self.loaded_settings.append(result)
            if self.settings_effect:
                self.settings_effect(args, result)
            return result

        def status():
            if self.status_effect:
                return self.status_effect()
            self.events.append("status")

        value.settings = settings
        value.status = status
        value.install_site = lambda settings: self.events.append("site")
        value.certificate = lambda settings: self.events.append("acme")
        value.configure_nginx = lambda settings: self.events.append("nginx")
        def audit_ports(settings, *, scope=None):
            self.audit_scopes.append(scope)
            self.events.append(("port-audit", settings.domain))

        value.audit_ports = audit_ports
        return value

    def kernel_upgrade(self, *, apply=False, requested=None, check_only=False):
        self.events.append(("kernel-upgrade", apply, requested, check_only))
        # False 表示操作者取消或无需升级；仍应正常返回菜单。
        return False

    def kernel_cleanup(self, *, apply=False):
        self.events.append(("kernel-cleanup", apply))
        return False

    def invoke(self, choices, arguments=()):
        with patch.object(sys, "argv", ["manager.py", *arguments]), \
                patch.object(m, "ask", side_effect=choices) as ask:
            result = m.main()
        return result, ask

    def invoke_input(self, values, arguments=()):
        # 域名确认测试使用正式 ask，让真实的回车/默认值行为参与验证。
        # 只模拟键盘输入；证书申请和端口扫描仍由上面的系统边界 fixture 替代。
        stdin = SimpleNamespace(isatty=lambda: True)
        with patch.object(sys, "argv", ["manager.py", *arguments]), patch.object(sys, "stdin", stdin), \
                patch("builtins.input", side_effect=values) as read:
            result = m.main()
        return result, read

    def test_each_acme_menu_action_confirms_saved_domain_again(self):
        m.save_json(self.paths.state, {"owner": "reality-site-setup",
            "settings": {"domain": "files.example.com"}})
        result, read = self.invoke_input(["2", "", "2", "", "0"])
        self.assertEqual(result, 0)
        prompts = [call.args[0] for call in read.call_args_list]
        domains = [prompt for prompt in prompts if "本次申请/续期使用的域名" in prompt]
        self.assertEqual(len(domains), 2)
        self.assertTrue(all("files.example.com" in prompt for prompt in domains))
        self.assertEqual(read.call_count, 5)
        self.assertEqual(self.events.count("acme"), 2)
        self.assertEqual([settings.domain for settings in self.loaded_settings],
                         ["files.example.com", "files.example.com"])

    def test_first_acme_action_requests_domain_only_once(self):
        result, read = self.invoke_input(["2", "fresh.example.com", "0"])
        self.assertEqual(result, 0)
        prompts = [call.args[0] for call in read.call_args_list]
        self.assertEqual(sum("域名" in prompt for prompt in prompts), 1)
        self.assertEqual(read.call_count, 3)
        self.assertEqual(self.events.count("acme"), 1)
        self.assertEqual(self.loaded_settings[0].domain, "fresh.example.com")

    def test_explicit_domain_avoids_redundant_acme_menu_confirmation(self):
        m.save_json(self.paths.state, {"owner": "reality-site-setup",
            "settings": {"domain": "files.example.com"}})
        result, read = self.invoke_input(["2", "2", "0"], ["--domain", "files.example.com"])
        self.assertEqual(result, 0)
        self.assertEqual(read.call_count, 3)
        self.assertFalse(any("域名" in call.args[0] for call in read.call_args_list))
        self.assertEqual(self.events.count("acme"), 2)

    def test_changing_saved_domain_is_rejected_and_returns_to_menu(self):
        m.save_json(self.paths.state, {"owner": "reality-site-setup",
            "settings": {"domain": "files.example.com"}})
        result, read = self.invoke_input(["2", "other.example.com", "23", "0"])
        self.assertEqual(result, 0)
        self.assertEqual(read.call_count, 4)
        self.assertEqual(self.events, ["status"])
        self.assertIn("已有站点的域名不同", self.stderr.getvalue())
        self.assertEqual(m.read_json(self.paths.state)["settings"]["domain"], "files.example.com")
        self.assertEqual(self.loaded_settings[0].domain, "files.example.com")

    def test_status_can_run_twice_before_explicit_zero(self):
        result, ask = self.invoke(["23", "23", "0"])
        self.assertEqual(result, 0)
        self.assertEqual(self.events, ["status", "status"])
        self.assertEqual(ask.call_count, 3)
        self.assertEqual(len(self.deployments), 2)
        self.assertIsNot(self.deployments[0], self.deployments[1])

    def test_main_menu_only_shows_options_before_any_action(self):
        result, read = self.invoke_input(["0"])
        self.assertEqual(result, 0)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(self.deployments, [])
        shown = self.stdout.getvalue()
        self.assertIn("2. 申请/安装证书", shown)
        self.assertIn("15. 测试与调优", shown)
        self.assertNotIn("S-UI 新建 SOCKS5", shown)
        self.assertNotIn("HTTP-01", shown)
        self.assertNotIn("预演后确认", shown)
        self.assertNotIn("原始账单日号", shown)
        self.assertNotIn("完整 API 令牌", shown)
        self.assertNotIn("Windows 客户端", shown)
        self.assertNotIn("UDP 测试", shown)
        self.assertEqual(re.findall(r"^(\d+)\. ", shown, re.MULTILINE),
                         [str(number) for number in range(1, 25)] + ["0"])
        self.tune_loader.assert_not_called()
        self.socks_loader.assert_not_called()

    def test_new_route_menus_repeat_and_isolate_their_arguments_without_loading_website_state(self):
        observed = []

        def remove(deployment, host_module):
            self.assertIs(host_module, m)
            return SimpleNamespace(remove=lambda settings, args: observed.append((args.action, settings, args)))

        def router(deployment, host_module):
            self.assertIs(host_module, m)
            return SimpleNamespace(setup=lambda settings, args, remove=False:
                observed.append((args.action, settings, args)))

        m.write(self.paths.state, "{unrelated broken website state")
        options = ["--sui-inbound-tags", "vless-v4", "--sui-music-outbound", "current-direct",
                   "--sui-youtube-outbound", "macau-proxy", "--sui-probe-domains", "probe.example.com",
                   "--sui-new-token"]
        with patch.object(m, "route_guard_module", return_value=SimpleNamespace(RouteGuard=remove)), \
                patch.object(m, "youtube_module", return_value=SimpleNamespace(YouTubeRouter=router)):
            result, ask = self.invoke(["5", "6", "1", "0", "7", "6", "2", "0", "0"], options)
        self.assertEqual(result, 0)
        self.assertEqual(ask.call_count, 9)
        self.assertEqual([action for action, _, _ in observed],
                         ["sui-route-remove", "sui-youtube", "sui-youtube-remove", "sui-youtube"])
        self.assertEqual(self.loaded_settings, [])
        self.assertEqual(self.audit_scopes, [])
        self.socks_loader.assert_not_called()
        self.assertNotIn("S-UI 新建 SOCKS5", self.stdout.getvalue())
        for action, settings, args in observed:
            self.assertEqual(settings, m.Settings())
            self.assertIsNone(args.domain)
            self.assertTrue(args.sui_new_token)
            self.assertIsNone(args.sui_probe_domains)
            if action == "sui-youtube":
                self.assertEqual(args.sui_inbound_tags, "vless-v4")
                self.assertEqual(args.sui_music_outbound, "current-direct")
                self.assertEqual(args.sui_youtube_outbound, "macau-proxy")
            else:
                self.assertIsNone(args.sui_inbound_tags)
                self.assertIsNone(args.sui_music_outbound)
                self.assertIsNone(args.sui_youtube_outbound)
        self.assertIsNot(observed[1][2], observed[3][2])
        self.assertEqual(observed[1][2].sui_youtube_app, "youtube")
        self.assertEqual(observed[3][2].sui_youtube_app, "music")
        self.assertIsNone(observed[0][2].sui_youtube_app)
        self.assertIsNone(observed[2][2].sui_youtube_app)
        self.assertEqual(self.paths.state.read_text("utf-8"), "{unrelated broken website state")

    def test_youtube_zero_returns_to_main_without_executing_an_action(self):
        result, ask = self.invoke(["6", "99", "", "0", "23", "0"])
        self.assertEqual(result, 0)
        self.assertEqual(ask.call_count, 6)
        self.assertEqual(self.events, ["status"])
        self.assertEqual(len(self.loaded_settings), 1)
        self.assertEqual(self.loaded_settings[0].domain, "")

    def test_dns_and_restore_menu_arguments_are_isolated_from_other_features(self):
        base = m.parser().parse_args(["--domain", "files.example.com", "--sui-new-token",
            "--sui-inbound-tags", "vless-v4", "--sui-music-outbound", "current-direct",
            "--sui-youtube-app", "music", "--dns-servers", "1.1.1.1,8.8.8.8",
            "--dns-interface", "ens3", "--dns-sui-tags", "system-resolver",
            "--sui-route-checker", "/usr/bin/sing-box", "--tune-no-swap"])
        for action in ("dns-unlock", "dns-normal", "backup-restore"):
            with self.subTest(action=action):
                args = m.menu_arguments(base, action)
                self.assertIsNone(args.domain)
                self.assertEqual(args.sui_new_token, action == "backup-restore")
                self.assertEqual(args.sui_route_checker,
                                 "/usr/bin/sing-box" if action == "backup-restore" else None)
                self.assertIsNone(args.sui_inbound_tags)
                self.assertIsNone(args.sui_music_outbound)
                self.assertIsNone(args.sui_youtube_app)
                self.assertFalse(args.tune_no_swap)
                if action == "backup-restore":
                    self.assertIsNone(args.dns_servers)
                    self.assertIsNone(args.dns_interface)
                    self.assertIsNone(args.dns_sui_tags)
                else:
                    self.assertEqual(args.dns_servers, "1.1.1.1,8.8.8.8")
                    self.assertEqual(args.dns_interface, "ens3")
                    self.assertFalse(args.dns_sui)
                    self.assertIsNone(args.dns_sui_tags)
        for action in ("sui-route", "sui-youtube", "status", "network-tune"):
            with self.subTest(action=action):
                args = m.menu_arguments(base, action)
                self.assertIsNone(args.dns_servers)
                self.assertIsNone(args.dns_interface)
                self.assertIsNone(args.dns_sui_tags)

    def test_dns_and_restore_main_menu_dispatches_without_website_state(self):
        observed = []
        m.write(self.paths.state, "{unrelated broken website state")
        dns = SimpleNamespace(DNSManager=lambda deployment, host, **kwargs:
            SimpleNamespace(setup=lambda args, *, unlock: observed.append((args.action, unlock))))
        with patch.object(m, "dns_module", return_value=dns), \
                patch.object(m, "operation_backup_store", return_value=object()), \
                patch.object(m, "restore_backups", side_effect=lambda deployment, args:
                    observed.append((args.action, None))):
            result, ask = self.invoke(["11", "12", "24", "0"])
        self.assertEqual(result, 0)
        self.assertEqual(ask.call_count, 4)
        self.assertEqual(observed, [("dns-unlock", True), ("dns-normal", False), ("backup-restore", None)])
        self.assertEqual(self.loaded_settings, [])
        self.assertEqual(self.paths.state.read_text("utf-8"), "{unrelated broken website state")

    def test_dns_explicit_core_link_only_propagates_to_dns_or_selected_restore(self):
        base = m.parser().parse_args(["--dns-sui", "--dns-sui-tags", "resolver",
                                     "--sui-new-token", "--sui-route-checker", "/usr/bin/sing-box"])
        for action in ("dns-unlock", "dns-normal"):
            args = m.menu_arguments(base, action)
            self.assertTrue(args.dns_sui)
            self.assertEqual(args.dns_sui_tags, "resolver")
            self.assertTrue(args.sui_new_token)
            self.assertEqual(args.sui_route_checker, "/usr/bin/sing-box")
        for action in ("site", "sui-route", "sui-youtube", "github-ipv6-enable", "network-tune"):
            args = m.menu_arguments(base, action)
            self.assertFalse(args.dns_sui)
            self.assertIsNone(args.dns_sui_tags)

    def test_system_dns_cli_rejects_core_options_before_any_token_or_deployment(self):
        for option in (["--dns-sui-tags", "resolver"], ["--sui-new-token"],
                       ["--sui-url", "https://panel.example.com:2095/path/"]):
            args = m.parser().parse_args(["dns-normal", "--dns-servers", "8.8.8.8", *option])
            with self.subTest(option=option), \
                    patch.object(m.getpass, "getpass", side_effect=AssertionError("系统 DNS 不读令牌")) as hidden:
                before = len(self.deployments)
                with self.assertRaisesRegex(ValueError, "--dns-sui"):
                    m.execute_action(args)
                self.assertEqual(len(self.deployments), before)
                hidden.assert_not_called()

    def test_sui_menu_entries_ignore_bad_website_history_and_do_not_inherit_site_options(self):
        m.write(self.paths.state, "{unrelated broken website state")
        calls = []
        binder = SimpleNamespace(panel=lambda settings, args, *, enabled:
                                 calls.append((args.action, settings, args.domain)))
        with patch.object(m, "install_sui_route_guard", side_effect=lambda deployment, settings, args:
                          calls.append((args.action, settings, args.domain))), \
                patch.object(m, "SuiBinder", return_value=binder):
            result, _ = self.invoke(["4", "8", "9", "10", "1", "2", "3", "4", "0", "0"],
                ["--domain", "not-a-domain", "--tls-port", "1443", "--reality-port", "1443"])
        self.assertEqual(result, 0)
        self.assertEqual([item[0] for item in calls], ["sui-route", "sui-panel-off", "sui-panel-on"])
        self.assertTrue(all(settings == m.Settings() and domain is None for _, settings, domain in calls))
        self.assertEqual(self.loaded_settings, [])
        self.assertEqual(self.audit_scopes, [])
        self.assertEqual(self.paths.state.read_text("utf-8"), "{unrelated broken website state")
        self.assertNotIn("本项操作失败", self.stderr.getvalue())

    def test_github_ipv6_menu_dispatches_only_its_arguments_without_website_or_sui(self):
        observed = []
        m.write(self.paths.state, "{unrelated broken website state")
        helper = SimpleNamespace(GitHubIPv6Manager=lambda deployment, host, **kwargs:
            SimpleNamespace(setup=lambda args, *, enable: observed.append((args, enable))))
        options = ["--domain", "files.example.com", "--sui-new-token", "--dns-servers", "8.8.8.8",
                   "--sui-youtube-app", "music", "--tune-no-swap"]
        with patch.object(m, "github_ipv6_module", return_value=helper), \
                patch.object(m, "operation_backup_store", return_value=object()):
            result, ask = self.invoke(["13", "14", "0"], options)
        self.assertEqual(result, 0)
        self.assertEqual(ask.call_count, 3)
        self.assertEqual([(args.action, enable) for args, enable in observed],
                         [("github-ipv6-enable", True), ("github-ipv6-disable", False)])
        for args, _ in observed:
            self.assertIsNone(args.domain)
            self.assertFalse(args.sui_new_token)
            self.assertIsNone(args.sui_youtube_app)
            self.assertIsNone(args.dns_servers)
            self.assertFalse(args.tune_no_swap)
        self.assertEqual(self.loaded_settings, [])
        self.assertEqual(self.audit_scopes, [])
        self.assertEqual(self.paths.state.read_text("utf-8"), "{unrelated broken website state")

    def test_ipv6_menu_repeats_without_loading_website_sui_or_outer_backup(self):
        # 仅替换地址操作边界；真实菜单/参数重建必须与网站、API、调优解耦。
        m.write(self.paths.state, "{unrelated broken website state")
        observed = []
        store = object()

        def factory(deployment, host, *, backup_store):
            self.assertIs(host, m)
            self.assertIs(backup_store, store)
            return SimpleNamespace(setup=lambda args: observed.append(args))

        options = ["--ipv6-interface", "eth0", "--ipv6-prefix", "2001:db8:1234:5678::/64",
                   "--ipv6-address", "2001:db8:1234:5678::100", "--ipv6-count", "2",
                   "--domain", "files.example.com", "--sui-new-token", "--dns-servers", "8.8.8.8",
                   "--sui-youtube-app", "music", "--tune-no-swap"]
        with patch.object(m, "ipv6_address_module", return_value=SimpleNamespace(IPv6AddressManager=factory)), \
                patch.object(m, "operation_backup_store", return_value=store), \
                patch.object(m, "OperationHistory", side_effect=AssertionError("IPv6 helper owns its backup")):
            result, ask = self.invoke(["21", "21", "0"], options)
        self.assertEqual(result, 0)
        self.assertEqual(ask.call_count, 3)
        self.assertEqual(len(observed), 2)
        self.assertIsNot(observed[0], observed[1])
        for args in observed:
            self.assertEqual(args.action, "ipv6-allocate")
            self.assertEqual(args.ipv6_interface, "eth0")
            self.assertEqual(args.ipv6_prefix, "2001:db8:1234:5678::/64")
            self.assertEqual(args.ipv6_address, "2001:db8:1234:5678::100")
            self.assertEqual(args.ipv6_count, 2)
            self.assertIsNone(args.domain)
            self.assertFalse(args.sui_new_token)
            self.assertIsNone(args.sui_youtube_app)
            self.assertIsNone(args.dns_servers)
            self.assertFalse(args.tune_no_swap)
        self.assertEqual(self.loaded_settings, [])
        self.assertEqual(self.audit_scopes, [])
        self.assertEqual(self.paths.state.read_text("utf-8"), "{unrelated broken website state")

    def test_ipv6_parameters_are_isolated_from_every_other_menu_action(self):
        base = m.parser().parse_args(["--ipv6-interface", "eth0", "--ipv6-prefix", "2001:db8::/64",
                                     "--ipv6-address", "2001:db8::100", "--ipv6-count", "0"])
        # 显式数量 0 仍须传给本项，由 helper 正式拒绝；不能按真值当作缺少。
        self.assertEqual(m.menu_arguments(base, "ipv6-allocate").ipv6_count, 0)
        actions = ("site", "acme", "nginx", "ports", "status", "hostname", "timezone-shanghai",
                   "kernel-check", "kernel-upgrade", "kernel-cleanup", "network-tune", "dns-unlock",
                   "dns-normal", "github-ipv6-enable", "github-ipv6-disable", "backup-restore",
                   "sui-route", "sui-route-remove", "sui-panel-on", "sui-monthly-setup", "sui-youtube")
        for action in actions:
            with self.subTest(action=action):
                args = m.menu_arguments(base, action)
                self.assertTrue(all(getattr(args, key) is None for key in m.IPV6_ADDRESS_ARGUMENTS))

    def test_ipv6_cli_rejects_unrelated_options_before_loading_helper(self):
        options = (["--dns-servers", "8.8.8.8"], ["--sui-new-token"], ["--tune-no-swap"],
                   ["--apply"], ["--kernel-package", "linux-image-amd64"])
        for option in options:
            with self.subTest(option=option), \
                    patch.object(sys, "argv", ["manager.py", "ipv6-allocate", *option]), \
                    patch.object(m, "ipv6_address_module") as helper, \
                    patch.object(m, "operation_backup_store") as store:
                with self.assertRaises(ValueError):
                    m.main()
                helper.assert_not_called()
                store.assert_not_called()
        self.assertEqual(self.deployments, [])

    def test_ipv6_flags_on_other_cli_actions_are_rejected_before_system_preflight(self):
        for action in ("site", "status", "backup-restore", "github-ipv6-enable", "sui-monthly-menu"):
            for option in (["--ipv6-count", "0"], ["--ipv6-interface", ""], ["--ipv6-prefix", "2001:db8::/64"]):
                with self.subTest(action=action, option=option), \
                        patch.object(sys, "argv", ["manager.py", action, *option]), \
                        patch.object(m, "require_system") as preflight, \
                        patch.object(m, "ipv6_address_module") as helper:
                    with self.assertRaisesRegex(ValueError, "--ipv6"):
                        m.main()
                    preflight.assert_not_called()
                    helper.assert_not_called()

    def test_ipv6_cli_runs_once_and_rejects_cross_feature_direct_dispatch(self):
        observed = []
        helper = SimpleNamespace(IPv6AddressManager=lambda deployment, host, **kwargs:
            SimpleNamespace(setup=lambda args: observed.append(args)))
        with patch.object(m, "ipv6_address_module", return_value=helper), \
                patch.object(m, "operation_backup_store", return_value=object()), \
                patch.object(m, "ask", side_effect=AssertionError("direct dispatch cannot open the menu")), \
                patch.object(sys, "argv", ["manager.py", "ipv6-allocate", "--ipv6-count", "2"]):
            self.assertEqual(m.main(), 0)
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].ipv6_count, 2)
        with patch.object(m, "ipv6_address_module") as loader:
            with self.assertRaisesRegex(ValueError, "--ipv6"):
                m.execute_action(m.parser().parse_args(["status", "--ipv6-count", "0"]))
            loader.assert_not_called()

    def test_github_ipv6_direct_action_rejects_unrelated_options_before_loading_helper(self):
        for action in ("github-ipv6-enable", "github-ipv6-disable"):
            for option in (["--dns-servers", "8.8.8.8"], ["--sui-new-token"], ["--tune-no-swap"]):
                with self.subTest(action=action, option=option), \
                        patch.object(sys, "argv", ["manager.py", action, *option]), \
                        patch.object(m, "github_ipv6_module") as helper:
                    with self.assertRaises(ValueError):
                        m.main()
                    helper.assert_not_called()
        self.assertEqual(self.deployments, [])

    def test_media_route_arguments_cannot_leak_to_unrelated_direct_actions(self):
        options = ("--sui-music-outbound", "--sui-youtube-outbound")
        for action in ("sui-route", "sui-route-remove", "sui-youtube-remove", "sui-panel-off", "site"):
            for option in options:
                with self.subTest(action=action, option=option), \
                        patch.object(sys, "argv", ["manager.py", action, option, "tag"]), \
                        patch.object(m, "ask", side_effect=AssertionError("不得先询问无关设置")):
                    with self.assertRaisesRegex(ValueError, "sui-|Music/YouTube"):
                        m.main()
        self.assertEqual(self.deployments, [])

    def test_socks_is_a_direct_command_and_does_not_open_the_main_menu(self):
        with patch.object(sys, "argv", ["manager.py", "sui-socks", "--socks-port", "1081",
            "--socks-server", "proxy.example.com", "--socks-username", "dedicated-socks"]), \
                patch.object(m, "ask", side_effect=AssertionError("模拟助手无需进入主菜单")):
            self.assertEqual(m.main(), 0)
        self.assertEqual(self.events, ["sui-socks"])
        self.assertEqual(self.socks_arguments[0].socks_port, 1081)
        self.assertEqual(self.socks_arguments[0].socks_username, "dedicated-socks")
        self.assertIsNone(self.socks_arguments[0].domain)
        self.assertEqual(self.loaded_settings, [])
        self.assertEqual(self.audit_scopes, [])
        self.assertNotIn("完整 API 令牌", self.stdout.getvalue())

    def test_socks_direct_action_ignores_broken_website_state_and_preserves_api_failure(self):
        m.write(self.paths.state, "{broken website state")
        self.socks_effect = Mock(side_effect=RuntimeError("SOCKS fixture API failure"))
        with patch.object(sys, "argv", ["manager.py", "sui-socks"]):
            with self.assertRaisesRegex(RuntimeError, "SOCKS fixture API failure"):
                m.main()
        self.assertEqual(self.events, ["sui-socks"])
        self.assertEqual(self.loaded_settings, [])
        self.assertEqual(self.paths.state.read_text("utf-8"), "{broken website state")

    def test_socks_parameters_are_rejected_by_unrelated_direct_actions_before_input(self):
        for action in ("menu", "site", "sui-route", "sui-monthly-menu", "network-tune"):
            with self.subTest(action=action), patch.object(sys, "argv", ["manager.py", action, "--socks-port", "1080"]), \
                    patch.object(m, "ask", side_effect=AssertionError("不得请求无关功能输入")):
                with self.assertRaisesRegex(ValueError, "--socks-"):
                    m.main()
        self.assertEqual(self.deployments, [])
        self.socks_loader.assert_not_called()

    def test_network_menu_can_repeat_then_run_status_with_isolated_parameters(self):
        observed = []
        self.settings_effect = lambda args, settings: observed.append(
            (args.action, args.tune_vps_mbps, args.tune_seconds, args.tune_no_swap, args.tune_dry_run))
        options = ["--tune-vps-mbps", "2000", "--tune-down-mbps", "1000", "--tune-up-mbps", "200",
                   "--tune-devices", "10", "--tune-seconds", "10", "--tune-join-timeout", "300",
                   "--tune-no-swap", "--tune-dry-run"]
        result, ask = self.invoke(["15", "15", "23", "0"], options)
        self.assertEqual(result, 0)
        self.assertEqual(ask.call_count, 4)
        self.assertEqual(self.events, ["network-tune", "network-tune", "status"])
        self.assertEqual(observed, [("status", None, None, False, False)])
        self.assertEqual(len(self.loaded_settings), 1, "网络动作不得加载网站设置")
        self.assertEqual(self.audit_scopes, [])
        self.assertEqual(len(self.tune_arguments), 2)
        self.assertIsNot(self.tune_arguments[0], self.tune_arguments[1])
        self.assertIsNot(self.tune_contexts[0], self.tune_contexts[1])
        for settings, args in zip(self.tune_settings, self.tune_arguments):
            self.assertEqual(settings, m.Settings())
            self.assertEqual(args.action, "network-tune")
            self.assertEqual((args.tune_vps_mbps, args.tune_down_mbps, args.tune_up_mbps),
                             (2000.0, 1000.0, 200.0))
            self.assertEqual((args.tune_devices, args.tune_seconds, args.tune_join_timeout), (10, 10, 300))
            self.assertTrue(args.tune_no_swap)
            self.assertTrue(args.tune_dry_run)
            self.assertFalse(args.apply)
            self.assertFalse(args.sui_new_token)
        self.assertNotIn("本项操作失败", self.stderr.getvalue())

    def test_network_action_ignores_broken_website_certificate_nginx_and_monthly_state(self):
        # 独立动作要能在全新或旧状态损坏的 VPS 上开始，不能被无关配置挡住。
        broken = {self.paths.state: "{broken website state", self.paths.main: "broken nginx {",
                  self.paths.cert: "not a certificate", self.paths.sui_monthly_config: "{bad plan",
                  self.paths.sui_monthly_state: "{bad ledger"}
        for path, content in broken.items():
            m.write(path, content)
        result, _ = self.invoke(["15", "0"])
        self.assertEqual(result, 0)
        self.assertEqual(self.events, ["network-tune"])
        self.assertEqual(self.loaded_settings, [])
        self.assertEqual(self.audit_scopes, [])
        self.assertEqual(self.tune_settings, [m.Settings()])
        self.assertNotIn("本项操作失败", self.stderr.getvalue())
        for path, content in broken.items():
            self.assertEqual(path.read_text("utf-8"), content)

    def test_network_failure_finishes_then_returns_to_main_menu(self):
        self.tune_effect = Mock(side_effect=RuntimeError("network fixture failed"))
        result, _ = self.invoke(["15", "23", "0"])
        self.assertEqual(result, 0)
        self.assertEqual(self.events, ["network-tune", "status"])
        self.assertIn("network fixture failed", self.stderr.getvalue())

    def test_network_explicit_cli_runs_once_without_loading_website_or_opening_menu(self):
        with patch.object(sys, "argv", ["manager.py", "network-tune", "--tune-address4", "203.0.113.7",
                                       "--tune-address6", "2001:db8::7", "--tune-skip-compare", "--tune-no-fallback"]), \
                patch.object(m, "ask", side_effect=AssertionError("模拟助手无需请求菜单输入")) as ask:
            self.assertEqual(m.main(), 0)
        self.assertEqual(self.events, ["network-tune"])
        self.assertEqual(self.loaded_settings, [])
        self.assertEqual(self.tune_arguments[0].tune_address4, "203.0.113.7")
        self.assertEqual(self.tune_arguments[0].tune_address6, "2001:db8::7")
        self.assertTrue(self.tune_arguments[0].tune_skip_compare)
        self.assertTrue(self.tune_arguments[0].tune_no_fallback)
        self.assertIsNone(self.tune_arguments[0].tune_seconds)
        self.assertIsNone(self.tune_arguments[0].tune_join_timeout)
        ask.assert_not_called()

    def test_explicit_tuning_parameters_only_accept_network_action_even_at_default_or_zero(self):
        options = [("--tune-vps-mbps", "0"), ("--tune-down-mbps", "0"), ("--tune-up-mbps", "0"),
                   ("--tune-devices", "0"), ("--tune-address4", ""), ("--tune-address6", ""),
                   ("--tune-seconds", "10"), ("--tune-join-timeout", "300"),
                   ("--tune-no-swap",), ("--tune-skip-compare",), ("--tune-dry-run",), ("--tune-no-fallback",)]
        actions = ("status", "site", "kernel-check", "sui-route", "timezone-shanghai", "sui-monthly-menu")
        for index, option in enumerate(options):
            action = actions[index % len(actions)]
            with self.subTest(action=action, option=option), \
                    patch.object(sys, "argv", ["manager.py", action, *option]), \
                    patch.object(m, "ask", side_effect=AssertionError("无效动作不得请求调优输入")) as ask:
                with self.assertRaisesRegex(ValueError, "--tune-\\*"):
                    m.main()
                ask.assert_not_called()
        self.assertEqual(self.deployments, [])
        self.assertEqual(self.events, [])
        self.tune_loader.assert_not_called()

    def test_network_menu_arguments_are_fresh_and_exclude_other_action_inputs(self):
        base = m.parser().parse_args(["--domain", "files.example.com", "--sui-new-token",
                                      "--tune-seconds", "10", "--tune-no-swap"])
        first = m.menu_arguments(base, "network-tune")
        self.assertIsNone(first.domain)
        self.assertFalse(first.sui_new_token)
        self.assertEqual(first.tune_seconds, 10)
        self.assertTrue(first.tune_no_swap)
        first.tune_seconds = 30
        first.tune_no_swap = False
        repeated = m.menu_arguments(base, "network-tune")
        other = m.menu_arguments(base, "site")
        self.assertEqual(repeated.tune_seconds, 10)
        self.assertTrue(repeated.tune_no_swap)
        self.assertEqual(other.domain, "files.example.com")
        self.assertFalse(other.sui_new_token)
        for key in m.TUNE_VALUE_ARGUMENTS:
            self.assertIsNone(getattr(other, key))
        for key in m.TUNE_FLAG_ARGUMENTS:
            self.assertFalse(getattr(other, key))

    def test_network_cli_rejects_unrelated_system_and_sui_options_before_setup(self):
        for option in (["--apply"], ["--kernel-package", "linux-image-amd64"],
                       ["--sui-new-token"], ["--hostname", "test-vps"]):
            with self.subTest(option=option), patch.object(sys, "argv", ["manager.py", "network-tune", *option]):
                with self.assertRaises(ValueError):
                    m.main()
        self.assertEqual(self.deployments, [])
        self.tune_loader.assert_not_called()

    def test_menu_actions_pass_only_their_port_prompt_scope(self):
        result, read = self.invoke_input(["1", "2", "3", "", "22", "0"],
                                         ["--domain", "files.example.com"])
        self.assertEqual(result, 0)
        self.assertEqual(self.audit_scopes, ["site", "acme", "nginx", None])
        self.assertEqual(self.events.count("site"), 1)
        self.assertEqual(self.events.count("acme"), 1)
        self.assertEqual(self.events.count("nginx"), 1)
        self.assertNotIn("本项操作失败", self.stderr.getvalue())

    def test_cancelled_kernel_action_does_not_leak_apply_to_next_action(self):
        result, _ = self.invoke(["17", "23", "16", "0"])
        self.assertEqual(result, 0)
        self.assertEqual(self.events, [("kernel-upgrade", True, None, False),
                                      "status", ("kernel-upgrade", False, None, True)])
        self.assertNotIn("本项操作失败", self.stderr.getvalue())

    def test_monthly_zero_returns_to_main_and_allows_another_action(self):
        result, ask = self.invoke(["10", "2", "0", "23", "0"])
        self.assertEqual(result, 0)
        self.assertEqual(self.events, ["monthly-status", "status"])
        self.assertEqual(ask.call_count, 5)
        self.assertEqual(len(self.monthly_status_arguments), 1)
        self.assertEqual(self.monthly_status_arguments[0].action, "sui-monthly-status")

    def test_direct_monthly_menu_can_repeat_then_finish_with_zero(self):
        address = "https://panel.example.com:12095/private-panel/"
        result, _ = self.invoke(["2", "2", "0"], ["sui-monthly-menu", "--sui-service",
                                                  "custom-sui.service", "--sui-url", address])
        self.assertEqual(result, 0)
        self.assertEqual(self.events, ["monthly-status", "monthly-status"])
        self.assertEqual(len(self.monthly_status_arguments), 2)
        for args in self.monthly_status_arguments:
            self.assertEqual(args.action, "sui-monthly-status")
            self.assertEqual(args.sui_service, "custom-sui.service")
            self.assertEqual(args.sui_url, address)
        self.assertIsNot(self.monthly_status_arguments[0], self.monthly_status_arguments[1])

    def test_action_failure_finishes_finally_before_next_action(self):
        calls = [0]

        def failing_once():
            calls[0] += 1
            if calls[0] == 1:
                try:
                    self.events.append("first-start")
                    raise RuntimeError("fixture operation failed")
                finally:
                    self.events.append("first-finally")
            self.events.append("second-status")

        self.status_effect = failing_once
        result, _ = self.invoke(["23", "23", "0"])
        self.assertEqual(result, 0)
        self.assertEqual(self.events, ["first-start", "first-finally", "second-status"])
        self.assertIn("fixture operation failed", self.stderr.getvalue())

    def test_action_keyboard_interrupt_returns_to_menu_after_finally(self):
        calls = [0]

        def interrupted_once():
            calls[0] += 1
            if calls[0] == 1:
                try:
                    self.events.append("interrupted-start")
                    raise KeyboardInterrupt()
                finally:
                    self.events.append("interrupted-finally")
            self.events.append("next-status")

        self.status_effect = interrupted_once
        result, _ = self.invoke(["23", "23", "0"])
        self.assertEqual(result, 0)
        self.assertEqual(self.events, ["interrupted-start", "interrupted-finally", "next-status"])

    def test_real_sigint_enters_exception_recovery_and_ignores_repeat_until_complete(self):
        previous = signal.getsignal(signal.SIGINT)
        restored_calls = []

        def prior_handler(signum, frame):
            restored_calls.append(signum)

        calls = [0]

        def transactional_status():
            calls[0] += 1
            if calls[0] == 1:
                try:
                    self.events.append("transaction-start")
                    # 真实发送给当前 Python 进程；不是直接手动抛出模拟异常。
                    signal.raise_signal(signal.SIGINT)
                    self.fail("首次 SIGINT 应进入现有 Exception 恢复分支")
                except Exception as error:
                    self.assertIsInstance(error, m.OperationInterrupted)
                    self.events.append("exception-recovery")
                    self.assertEqual(signal.getsignal(signal.SIGINT), signal.SIG_IGN)
                    # 恢复期间再次 Ctrl+C 不应中断恢复，也不应重复调用旧 handler。
                    signal.raise_signal(signal.SIGINT)
                    self.events.append("recovery-survived-repeat")
                    raise
                finally:
                    self.events.append("transaction-finally")
            else:
                self.assertNotEqual(signal.getsignal(signal.SIGINT), signal.SIG_IGN)
                self.events.append("next-status")

        signal.signal(signal.SIGINT, prior_handler)
        try:
            self.status_effect = transactional_status
            result, _ = self.invoke(["23", "23", "0"])
            self.assertEqual(result, 0)
            self.assertEqual(self.events, ["transaction-start", "exception-recovery",
                "recovery-survived-repeat", "transaction-finally", "next-status"])
            self.assertIs(signal.getsignal(signal.SIGINT), prior_handler)
            self.assertEqual(restored_calls, [])
            # 退出菜单后，真实信号再次由进入动作前的 handler 接收。
            signal.raise_signal(signal.SIGINT)
            self.assertEqual(restored_calls, [signal.SIGINT])
        finally:
            signal.signal(signal.SIGINT, previous)

    def test_sigint_during_handler_installation_still_restores_previous_handler(self):
        previous = signal.getsignal(signal.SIGINT)
        real_signal = signal.signal
        pending = [True]

        def prior_handler(signum, frame):
            self.fail("测试期间不应调用旧信号处理器")

        def install_then_deliver(signum, handler):
            result = real_signal(signum, handler)
            if pending[0] and signum == signal.SIGINT and callable(handler) and handler is not prior_handler:
                pending[0] = False
                # 模拟安装 handler 时已有信号排队：安装完成立即交付真实 SIGINT。
                signal.raise_signal(signal.SIGINT)
            return result

        real_signal(signal.SIGINT, prior_handler)
        try:
            with patch.object(m.signal, "signal", side_effect=install_then_deliver):
                with self.assertRaises(m.OperationInterrupted):
                    with m.menu_interrupts():
                        self.fail("进入动作前的中断不应继续执行动作")
            self.assertFalse(pending[0])
            self.assertIs(signal.getsignal(signal.SIGINT), prior_handler)
        finally:
            real_signal(signal.SIGINT, previous)

    def test_empty_invalid_and_removed_four_never_start_deployment(self):
        result, ask = self.invoke(["", "99", "not-a-choice", "0"])
        self.assertEqual(result, 0)
        self.assertEqual(self.events, [])
        self.assertEqual(self.deployments, [])
        self.assertEqual(ask.call_count, 4)
        self.assertNotIn("按顺序全部执行", self.stdout.getvalue())
        self.assertNotIn("绑定证书和密钥", self.stdout.getvalue())

    def test_menu_keyboard_interrupt_still_waits_for_explicit_zero(self):
        result, ask = self.invoke([KeyboardInterrupt(), "0"])
        self.assertEqual(result, 0)
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(self.deployments, [])

    def test_state_is_reloaded_between_operations(self):
        calls = [0]

        def update_state_after_first_status():
            calls[0] += 1
            if calls[0] == 1:
                m.save_json(self.paths.state, {"owner": "reality-site-setup",
                    "settings": {"site_port": 6280}})

        self.status_effect = update_state_after_first_status
        result, _ = self.invoke(["23", "23", "0"])
        self.assertEqual(result, 0)
        self.assertEqual([settings.site_port for settings in self.loaded_settings], [5244, 6280])
        self.assertIsNot(self.loaded_settings[0], self.loaded_settings[1])

    def test_mutated_action_list_does_not_change_next_action_inputs(self):
        observed = []

        def mutate_action_input(args, settings):
            observed.append(list(args.sni_backend))
            args.sni_backend.append("temporary.example.com=127.0.0.1:9445")

        self.settings_effect = mutate_action_input
        mapping = "existing.example.com=127.0.0.1:9444"
        result, _ = self.invoke(["23", "23", "0"], ["--sni-backend", mapping])
        self.assertEqual(result, 0)
        self.assertEqual(observed, [[mapping], [mapping]])

    def test_new_token_menu_option_only_reaches_sui_actions(self):
        # 走真实主菜单、menu_arguments 与 execute_action，证明非 S-UI 动作
        # 能继续执行而不会继承强制令牌输入；系统/API 边界仍使用 fixture。
        observed = []
        route_arguments = []
        self.settings_effect = lambda args, settings: observed.append((args.action, args.sui_new_token))
        with patch.object(m, "install_sui_route_guard",
                          side_effect=lambda deployment, settings, args:
                          (route_arguments.append(args), self.events.append("sui-route"))):
            result, _ = self.invoke(["4", "1", "23", "16", "0"], ["--sui-new-token"])
        self.assertEqual(result, 0)
        self.assertEqual(observed, [("site", False), ("status", False)])
        self.assertEqual(len(route_arguments), 1)
        self.assertTrue(route_arguments[0].sui_new_token)
        self.assertEqual(self.events, ["sui-route", ("port-audit", ""), "site", "status",
                                      ("kernel-upgrade", False, None, True)])
        self.assertNotIn("本项操作失败", self.stderr.getvalue())

    def test_new_token_conflict_and_non_sui_cli_fail_before_deployment_or_token_input(self):
        arguments = (["sui-route", "--sui-new-token", "--sui-token-file", "never-read.token"],
                     ["site", "--sui-new-token"], ["status", "--sui-new-token"],
                     ["kernel-check", "--sui-new-token"])
        for options in arguments:
            with self.subTest(options=options), patch.object(sys, "argv", ["manager.py", *options]), \
                    patch.object(m, "ask", side_effect=AssertionError("参数错误不得请求输入")) as ask, \
                    patch.object(m.getpass, "getpass",
                                 side_effect=AssertionError("参数错误不得读取令牌")) as hidden:
                with self.assertRaisesRegex(ValueError, "--sui"):
                    m.main()
                ask.assert_not_called()
                hidden.assert_not_called()
                self.assertEqual(self.deployments, [])
                self.assertEqual(self.events, [])

    def test_explicit_status_cli_runs_once_and_never_opens_menu(self):
        with patch.object(sys, "argv", ["manager.py", "status"]), \
                patch.object(m, "ask", side_effect=AssertionError("CLI 不应请求菜单输入")) as ask:
            self.assertEqual(m.main(), 0)
        self.assertEqual(self.events, ["status"])
        ask.assert_not_called()

    def test_explicit_cli_error_is_not_swallowed_by_menu(self):
        self.status_effect = Mock(side_effect=RuntimeError("CLI fixture failed"))
        with patch.object(sys, "argv", ["manager.py", "status"]), \
                patch.object(m, "ask", side_effect=AssertionError("不应进入菜单")):
            with self.assertRaisesRegex(RuntimeError, "CLI fixture failed"):
                m.main()
        self.assertEqual(len(self.deployments), 1)

    def test_removed_all_and_certificate_cli_are_rejected_before_actions(self):
        for action in ("all", "sui-cert"):
            with self.subTest(action=action), patch.object(sys, "argv", ["manager.py", action]):
                with self.assertRaises(SystemExit) as stopped:
                    m.main()
                self.assertEqual(stopped.exception.code, 2)
        self.assertEqual(self.deployments, [])
        self.assertEqual(self.events, [])

    def test_stdin_eof_ends_menu_instead_of_repeating_empty_choices(self):
        stdin = SimpleNamespace(isatty=lambda: True)
        with patch.object(sys, "argv", ["manager.py"]), patch.object(sys, "stdin", stdin), \
                patch("builtins.input", side_effect=EOFError()) as read:
            with self.assertRaises(m.TerminalInputError):
                m.main()
        self.assertEqual(read.call_count, 1)
        self.assertEqual(self.deployments, [])

    def test_missing_control_terminal_ends_menu_without_retry_loop(self):
        stdin = SimpleNamespace(isatty=lambda: False)
        with patch.object(sys, "argv", ["manager.py"]), patch.object(sys, "stdin", stdin), \
                patch("builtins.open", side_effect=OSError("no controlling terminal")) as opened:
            with self.assertRaises(m.TerminalInputError):
                m.main()
        opened.assert_called_once_with("/dev/tty", "r+", encoding="utf-8")
        self.assertEqual(self.deployments, [])

    def test_control_terminal_eof_does_not_apply_prompt_default(self):
        terminal = Mock()
        terminal.readline.return_value = ""
        opened = Mock()
        opened.__enter__ = Mock(return_value=terminal)
        opened.__exit__ = Mock(return_value=False)
        stdin = SimpleNamespace(isatty=lambda: False)
        with patch.object(sys, "stdin", stdin), patch("builtins.open", return_value=opened):
            with self.assertRaises(m.TerminalInputError):
                m.ask("不能在 EOF 执行动作", "1")
        terminal.readline.assert_called_once()

    def test_terminal_failure_during_action_escapes_to_process_exit(self):
        self.status_effect = Mock(side_effect=m.TerminalInputError("terminal closed during action"))
        with patch.object(sys, "argv", ["manager.py"]), \
                patch.object(m, "ask", side_effect=["23", "0"]) as ask:
            with self.assertRaises(m.TerminalInputError):
                m.main()
        self.assertEqual(ask.call_count, 1)


class NetworkHelperLoadingTests(unittest.TestCase):
    def setUp(self):
        self.previous_modules = set(sys.modules)
        self.addCleanup(self.cleanup_modules)
        self.c_source = '#include <sys/socket.h>\nint main(void) { return 0; }\n'
        self.source = ('from dataclasses import dataclass\n'
                       'C_SHIM_SOURCE = ' + repr(self.c_source) + '\n'
                       '@dataclass\nclass NetworkTuner:\n'
                       '    deployment: object\n    host_module: object\n'
                       'if __name__ == "__main__":\n'
                       '    raise RuntimeError("独立 CLI 不得在加载助手定义时执行")\n')

    def cleanup_modules(self):
        for name in set(sys.modules) - self.previous_modules:
            if name.startswith("reality_site_network_tune_"):
                sys.modules.pop(name, None)

    def test_embedded_helper_loads_complete_c_source_and_dataclass_without_cli_or_file_read(self):
        with patch.object(m, "NETWORK_TUNE_SOURCE", self.source), \
                patch.object(Path, "read_text", side_effect=AssertionError("嵌入源码不读取或下载旁置助手")):
            module = m.network_tune_module()
            repeated = m.network_tune_module()
        self.assertIs(module, repeated)
        self.assertEqual(module.C_SHIM_SOURCE, self.c_source)
        self.assertIs(module.NetworkTuner("fixture-deployment", m).host_module, m)

    def test_maintenance_source_loads_helper_from_its_own_directory(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / "network-tune.py").write_text(self.source, "utf-8")
            with patch.object(m, "NETWORK_TUNE_SOURCE", ""), patch.object(m, "__file__", str(root / "manager.py")):
                module = m.network_tune_module()
            self.assertEqual(module.__file__, str(root / "network-tune.py"))
            self.assertEqual(module.C_SHIM_SOURCE, self.c_source)

    def test_load_failure_removes_partial_module_before_retry(self):
        before = {name for name in sys.modules if name.startswith("reality_site_network_tune_")}
        with patch.object(m, "NETWORK_TUNE_SOURCE", 'raise RuntimeError("fixture load failed")\n'):
            for attempt in range(2):
                with self.subTest(attempt=attempt), self.assertRaisesRegex(RuntimeError, "fixture load failed"):
                    m.network_tune_module()
                after = {name for name in sys.modules if name.startswith("reality_site_network_tune_")}
                self.assertEqual(after, before)


SS_FIXTURE = '''Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port Process
tcp LISTEN 0 4096 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=18,fd=3))
tcp LISTEN 0 511 127.0.0.1:5244 0.0.0.0:* users:(("openlist-lite",pid=24,fd=3))
tcp LISTEN 0 511 [::1]:8443 [::]:* users:(("nginx",pid=26,fd=6))
tcp LISTEN 0 512 [::]:443 [::]:* users:(("nginx",pid=26,fd=8),("nginx",pid=27,fd=8))
udp UNCONN 0 0 [::]:443 [::]:* users:(("sui",pid=41,fd=7))
udp UNCONN 0 0 0.0.0.0:11010 0.0.0.0:* users:(("easytier",pid=47,fd=9))
tcp LISTEN 0 511 [2001:db8::7]:5244 [::]:* users:(("other-web",pid=51,fd=5))
tcp LISTEN 0 511 :::9443 :::* users:(("legacy-nginx",pid=53,fd=6))
tcp LISTEN 0 511 [::1%lo]:1443 [::]:*
udp UNCONN 0 0 0.0.0.0:5244 0.0.0.0:* users:(("frps",pid=58,fd=10))
sctp LISTEN 0 4096 0.0.0.0:8000 0.0.0.0:*
tcp LISTEN 0 511 0.0.0.0:65536 0.0.0.0:*
tcp LISTEN 0 511 bad-address:bad 0.0.0.0:*
incomplete row
'''


class PortAuditTests(unittest.TestCase):
    def scoped_audit(self, scope, *, settings=None, text=None):
        # 使用真实端口解析及输出，只替换 ss 系统边界；筛选不能改变返回快照。
        text = text if text is not None else SS_FIXTURE + '''tcp LISTEN 0 511 0.0.0.0:80 0.0.0.0:* users:(("nginx",pid=26,fd=3))
tcp LISTEN 0 511 127.0.0.1:9444 0.0.0.0:* users:(("additional-tls",pid=65,fd=3))
'''
        runner = Mock(return_value=subprocess.CompletedProcess(["ss"], 0, text, ""))
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()) as output:
            deployment = m.Deployment(m.Paths(Path(root)), runner=runner)
            rows = deployment.audit_ports(settings or m.Settings(), scope=scope)
            shown = output.getvalue()
        runner.assert_called_once_with(["ss", "-H", "-lntup"], quiet=True)
        self.assertEqual(rows, m.parse_listening_ports(text))
        return rows, shown

    def test_site_prompt_only_displays_its_tcp_backend_without_certificate_advice(self):
        rows, shown = self.scoped_audit("site")
        self.assertEqual(len(rows), 12)
        self.assertIn("OpenList相关在用端口", shown)
        self.assertIn("127.0.0.1:5244", shown)
        self.assertIn("端口 5244", shown)  # 外部同端口 TCP 的暴露提示仍保留。
        self.assertNotIn("UDP", shown)
        self.assertNotIn("frps(PID", shown)
        self.assertNotIn(":443", shown)
        self.assertNotIn("sshd(PID", shown)
        self.assertNotIn("easytier(PID", shown)
        self.assertNotIn("HTTP-01", shown)
        self.assertNotIn("端口 9443", shown)

    def test_acme_prompt_only_displays_http_port_and_renewal_advice(self):
        _, shown = self.scoped_audit("acme")
        self.assertIn("HTTP-01 验证相关在用端口", shown)
        self.assertIn("0.0.0.0:80", shown)
        self.assertIn("持续放行公网 TCP 80", shown)
        self.assertNotIn(":5244", shown)
        self.assertNotIn(":443", shown)
        self.assertNotIn("sshd(PID", shown)
        self.assertNotIn("需核对：", shown)

    def test_nginx_prompt_covers_sni_backends_and_same_port_udp_but_not_other_services(self):
        settings = m.Settings(sni_backends={"other.example.com": "127.0.0.1:9444"}).validate()
        _, shown = self.scoped_audit("nginx", settings=settings)
        self.assertIn("Nginx 与端口复用相关在用端口", shown)
        for number in (80, 443, 1443, 8443, 9443, 9444):
            self.assertIn(":" + str(number), shown)
        self.assertIn("additional-tls(PID 65)", shown)
        self.assertIn("UDP ::", shown)
        self.assertIn("持续放行公网 TCP 80", shown)
        self.assertIn("端口 9443", shown)
        self.assertNotIn(":5244", shown)
        self.assertNotIn("sshd(PID", shown)
        self.assertNotIn("easytier(PID", shown)
        self.assertNotIn("frps(PID", shown)

    def test_scoped_empty_result_preserves_snapshot_and_does_not_claim_ports_are_free(self):
        text = 'tcp LISTEN 0 4096 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=18,fd=3))\n'
        rows, shown = self.scoped_audit("acme", text=text)
        self.assertEqual(len(rows), 1)
        self.assertIn("未读取到相关监听记录", shown)
        self.assertIn("NAT、容器和动态端口映射", shown)
        self.assertNotIn("sshd(PID", shown)
        self.assertNotIn("端口空闲", shown)

    def test_invalid_prompt_scope_fails_before_any_system_read(self):
        runner = Mock(side_effect=AssertionError("无效范围不得调用 ss"))
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(ValueError):
                m.Deployment(m.Paths(Path(root)), runner=runner).audit_ports(m.Settings(), scope="unrelated")
        runner.assert_not_called()

    def test_ipv4_mapped_loopback_is_private_but_mapped_other_address_is_not(self):
        text = '''tcp LISTEN 0 511 [::ffff:127.0.0.1]:5244 [::]:* users:(("openlist-lite",pid=24,fd=3))
tcp LISTEN 0 511 [::ffff:127.4.3.2]:8443 [::]:* users:(("nginx",pid=26,fd=6))
tcp LISTEN 0 511 [::ffff:192.0.2.8]:1443 [::]:* users:(("sui",pid=41,fd=7))
'''
        rows = {row["port"]: row for row in m.parse_listening_ports(text)}
        self.assertTrue(rows[5244]["loopback"])
        self.assertTrue(rows[8443]["loopback"])
        self.assertFalse(rows[1443]["loopback"])
        runner = Mock(return_value=subprocess.CompletedProcess(["ss"], 0, text, ""))
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()) as output:
            m.Deployment(m.Paths(Path(root)), runner=runner).audit_ports(m.Settings())
            warnings = [line for line in output.getvalue().splitlines() if line.strip().startswith("需核对：")]
        self.assertEqual(len(warnings), 1)
        self.assertIn("端口 1443", warnings[0])
        runner.assert_called_once_with(["ss", "-H", "-lntup"], quiet=True)

    def test_mixed_protocol_families_preserve_endpoint_and_owner(self):
        rows = m.parse_listening_ports(SS_FIXTURE)
        by_endpoint = {(row["protocol"], row["address"], row["port"]): row for row in rows}
        self.assertEqual(len(rows), 10)
        self.assertTrue(by_endpoint[("tcp", "127.0.0.1", 5244)]["loopback"])
        self.assertTrue(by_endpoint[("tcp", "::1", 8443)]["loopback"])
        self.assertTrue(by_endpoint[("tcp", "::1%lo", 1443)]["loopback"])
        self.assertEqual(by_endpoint[("tcp", "::1%lo", 1443)]["owner"], "未提供进程信息")
        self.assertFalse(by_endpoint[("tcp", "::", 443)]["loopback"])
        self.assertEqual(by_endpoint[("tcp", "::", 443)]["owner"], "nginx(PID 26), nginx(PID 27)")
        self.assertEqual(by_endpoint[("udp", "::", 443)]["owner"], "sui(PID 41)")
        self.assertEqual(by_endpoint[("udp", "0.0.0.0", 11010)]["owner"], "easytier(PID 47)")
        self.assertEqual(by_endpoint[("udp", "0.0.0.0", 5244)]["owner"], "frps(PID 58)")
        self.assertFalse(by_endpoint[("tcp", "2001:db8::7", 5244)]["loopback"])

    def test_audit_only_flags_nonloopback_internal_tcp_and_never_mutates_services(self):
        calls = []

        def runner(args, **kwargs):
            calls.append((list(args), kwargs))
            return subprocess.CompletedProcess(args, 0, SS_FIXTURE, "")

        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()) as output:
            deployment = m.Deployment(m.Paths(Path(root)), runner=runner)
            rows = deployment.audit_ports(m.Settings())
            text = output.getvalue()
        self.assertEqual(len(rows), 10)
        self.assertEqual(calls, [(["ss", "-H", "-lntup"], {"quiet": True})])
        warnings = [line for line in text.splitlines() if line.strip().startswith("需核对：")]
        self.assertEqual(len(warnings), 2)
        self.assertTrue(any("端口 5244" in line for line in warnings))
        self.assertTrue(any("端口 9443" in line for line in warnings))
        self.assertIn("sshd(PID 18)", text)
        self.assertIn("frps(PID 58)", text)
        self.assertIn("easytier(PID 47)", text)
        self.assertIn("还取决于防火墙与端口映射", text)

    def test_empty_snapshot_is_not_a_claim_that_all_ports_are_safe(self):
        runner = Mock(return_value=subprocess.CompletedProcess(["ss"], 0, "", ""))
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()) as output:
            deployment = m.Deployment(m.Paths(Path(root)), runner=runner)
            self.assertEqual(deployment.audit_ports(m.Settings()), [])
            self.assertIn("NAT、容器和动态端口映射", output.getvalue())
        runner.assert_called_once_with(["ss", "-H", "-lntup"], quiet=True)


if __name__ == "__main__":
    unittest.main()
