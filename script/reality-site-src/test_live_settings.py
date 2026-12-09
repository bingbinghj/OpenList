#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""菜单必须跟随实际配置；只使用临时根和模拟 systemd/socket，不访问 VPS。

这些回归覆盖旧 state 与实际配置冲突、手工修改、SNI 条目删除、未知结构、
显式参数优先级及菜单隔离。账号文件仅作为保留性证据，不打印敏感字段。
"""
import contextlib
from dataclasses import asdict, replace
import io
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import manager as m


class LiveSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.paths = m.Paths(Path(self.temp.name))
        self.before = m.Settings(domain="old.example.com", ipv6=False,
            legacy_hosts=["old-app.example.com"],
            sni_backends={"removed.example.com": "127.0.0.1:9555"})
        m.save_json(self.paths.state, {"owner": "reality-site-setup",
            "settings": asdict(self.before), "stages": ["nginx"]})
        self.saved_state = self.paths.state.read_bytes()
        self.commands = []
        self.pid = 0
        self.openlist_active = False
        self.socket_output = ""
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)
        self.deployment = m.Deployment(self.paths, runner=self.runner)

    def runner(self, command, **kwargs):
        command = list(map(str, command))
        self.commands.append(command)
        if command[:3] == ["systemctl", "show", "openlist-lite.service"]:
            output = str(self.pid) + "\n"
        elif command == ["ss", "-H", "-lntp"]:
            output = self.socket_output
        elif command[:2] == ["systemctl", "start"]:
            output = ""
            if command[-1] == "openlist-lite":
                self.openlist_active = True
        elif command == ["systemctl", "is-active", "openlist-lite"]:
            return subprocess.CompletedProcess(command, 0 if self.openlist_active else 3,
                                               "active\n" if self.openlist_active else "inactive\n", "")
        else:
            raise AssertionError("不得执行非测试边界命令：" + repr(command))
        return subprocess.CompletedProcess(command, 0, output, "")

    @staticmethod
    def args(action, **values):
        return SimpleNamespace(action=action, **values)

    def nginx(self, actual, *, full=True, default=True, version=(1, 26, 0)):
        m.write(self.paths.http, m.http_config(actual, self.paths, default=default) +
                (m.tls_config(actual, self.paths, version) if full else ""))
        if full:
            m.write(self.paths.stream, m.stream_config(actual))

    def openlist(self, number=5344, *, marker_port=5244):
        marker = self.paths.at("/opt/openlist-lite/.install.json")
        m.save_json(marker, {"owner": "openlist-lite", "service": "openlist-lite",
                            "data": "/var/lib/openlist-lite", "port": marker_port})
        self.site_config = self.paths.at("/var/lib/openlist-lite/config.json")
        m.save_json(self.site_config, {"listen": "127.0.0.1:" + str(number),
                                      "username": "fixture-user", "password_hash": "never-display"})
        return self.site_config

    def test_actual_domain_ports_and_sni_replace_saved_defaults(self):
        actual = replace(self.before, domain="new.example.com", site_port=5344,
            reality_port=1543, tls_port=8543, legacy_port=9543,
            legacy_hosts=["old-app.example.com"],
            sni_backends={"new-app.example.com": "[::1]:9655"})
        self.nginx(actual)
        result = self.deployment.settings(self.args("nginx"))
        self.assertEqual(asdict(result), asdict(actual))
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)
        self.assertIn("实际配置", self.output.getvalue())

    def test_every_entry_reads_new_file_instead_of_previous_observation(self):
        self.nginx(self.before)
        first = self.deployment.settings(self.args("nginx"))
        changed = replace(self.before, reality_port=1543, sni_backends={})
        self.nginx(changed)
        second = self.deployment.settings(self.args("nginx"))
        self.assertEqual(first.reality_port, 1443)
        self.assertEqual(second.reality_port, 1543)
        self.assertEqual(second.sni_backends, {})

    def test_deleted_legacy_and_manual_sni_are_not_added_back_from_state(self):
        actual = replace(self.before, legacy_hosts=[], sni_backends={})
        self.nginx(actual)
        result = self.deployment.settings(self.args("nginx"))
        self.assertEqual(result.legacy_hosts, [])
        self.assertEqual(result.sni_backends, {})

    def test_new_wildcard_mapping_is_preserved_as_migrated_host(self):
        actual = replace(self.before, legacy_port=9543,
                         legacy_hosts=["*.app.example.com"], sni_backends={})
        self.nginx(actual)
        result = self.deployment.settings(self.args("nginx"))
        self.assertEqual(result.legacy_hosts, ["*.app.example.com"])
        self.assertEqual(result.legacy_port, 9543)

    def test_explicit_arguments_override_actual_defaults_after_observation(self):
        actual = replace(self.before, reality_port=1543,
            sni_backends={"new-app.example.com": "127.0.0.1:9655"})
        self.nginx(actual)
        result = self.deployment.settings(self.args("nginx", reality_port=1643,
            sni_backend=["new-app.example.com=[::1]:9755", "extra.example.com=127.0.0.1:9855"],
            remove_sni_backend=["extra.example.com"]))
        self.assertEqual(result.reality_port, 1643)
        self.assertEqual(result.sni_backends, {"new-app.example.com": "[::1]:9755"})

    def test_domain_move_needs_actual_evidence_even_with_explicit_argument(self):
        self.nginx(self.before)
        with self.assertRaisesRegex(ValueError, "域名不同"):
            self.deployment.settings(self.args("nginx", domain="unrelated.example.com"))
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)

    def test_acme_confirmation_uses_current_domain(self):
        actual = replace(self.before, domain="new.example.com", legacy_hosts=[], sni_backends={})
        self.nginx(actual, full=False)
        with patch.object(m, "ask", side_effect=lambda prompt, default="": default) as prompt:
            result = self.deployment.settings(self.args("acme"), interactive=True)
        self.assertEqual(result.domain, "new.example.com")
        prompt.assert_called_once_with("本次申请/续期使用的域名", "new.example.com")
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)

    def test_acme_uses_actual_account_email_instead_of_saved_default(self):
        m.write(self.paths.acme_home / "account.conf", "ACCOUNT_EMAIL='actual@example.com'\n")
        result = self.deployment.settings(self.args("acme"))
        self.assertEqual(result.email, "actual@example.com")
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)

    def test_acme_current_ca_email_has_priority_over_global_account_email(self):
        m.write(self.paths.acme_home / "account.conf", "ACCOUNT_EMAIL='global@example.com'\n")
        m.write(self.paths.acme_home / "ca/acme-v02.api.letsencrypt.org/directory/ca.conf",
                "CA_EMAIL='ca-current@example.com'\n")
        result = self.deployment.settings(self.args("acme"))
        self.assertEqual(result.email, "ca-current@example.com")

    def test_acme_valid_ca_email_skips_broken_global_email_in_all_supported_failure_cases(self):
        account = self.paths.acme_home / "account.conf"
        m.write(self.paths.acme_home / "ca/acme-v02.api.letsencrypt.org/directory/ca.conf",
                "CA_EMAIL='ca-current@example.com'\n")
        cases = {
            "动态表达式": 'ACCOUNT_EMAIL="$(fixture-never-execute)"\n',
            "重复赋值": "ACCOUNT_EMAIL='one@example.com'\nACCOUNT_EMAIL='two@example.com'\n",
            "损坏引号": "ACCOUNT_EMAIL='unterminated@example.com\n",
        }
        for label, content in cases.items():
            with self.subTest(case=label):
                m.write(account, content)
                # CA 默认值已经确定；全局邮箱不应继续解析，更不能执行 shell
                # 来修复它。使用正式菜单 settings 入口覆盖完整优先级链。
                with patch.object(self.deployment, "_acme_assignment",
                                  wraps=self.deployment._acme_assignment) as read_value:
                    result = self.deployment.settings(self.args("acme"))
                self.assertEqual(result.email, "ca-current@example.com")
                self.assertTrue(all(call.args[1] != "ACCOUNT_EMAIL" for call in read_value.call_args_list))
                self.assertEqual(self.commands, [])
                self.assertEqual(account.read_text("utf-8"), content)
                self.assertEqual(self.paths.state.read_bytes(), self.saved_state)
                self.assertNotIn("fixture-never-execute", self.output.getvalue())

    def test_acme_explicit_email_does_not_read_invalid_old_default(self):
        m.write(self.paths.acme_home / "account.conf", "ACCOUNT_EMAIL=\"$(fixture-never-execute)\"\n")
        result = self.deployment.settings(self.args("acme", email="explicit@example.com"))
        self.assertEqual(result.email, "explicit@example.com")
        self.assertEqual(self.commands, [])

    def test_acme_dynamic_value_is_never_executed_or_displayed(self):
        content = "ACCOUNT_EMAIL=\"$(fixture-never-execute)\"\nDNS_SECRET='never-display'\n"
        m.write(self.paths.acme_home / "account.conf", content)
        with self.assertRaisesRegex(ValueError, "简单赋值"):
            self.deployment.settings(self.args("acme"))
        self.assertEqual(self.commands, [])
        self.assertNotIn("never-display", self.output.getvalue())
        self.assertEqual((self.paths.acme_home / "account.conf").read_text("utf-8"), content)

    def test_acme_removed_email_does_not_revive_saved_email(self):
        saved = asdict(self.before)
        saved["email"] = "removed@example.com"
        m.save_json(self.paths.state, {"owner": "reality-site-setup", "settings": saved})
        m.write(self.paths.acme_home / "account.conf", "# email intentionally removed\n")
        result = self.deployment.settings(self.args("acme"))
        self.assertEqual(result.email, "")

    def test_acme_reads_actual_custom_account_path_without_mutating_it(self):
        m.write(self.paths.acme_home / "account.conf", "ACCOUNT_CONF_PATH='/etc/acme-account.conf'\n")
        m.write(self.paths.at("/etc/acme-account.conf"), "ACCOUNT_EMAIL='custom@example.com'\n")
        result = self.deployment.settings(self.args("acme"))
        self.assertEqual(result.email, "custom@example.com")
        self.assertEqual(self.commands, [])

    def test_acme_missing_custom_account_is_not_replaced_by_cached_email(self):
        m.write(self.paths.acme_home / "account.conf", "ACCOUNT_CONF_PATH='/etc/missing-account.conf'\n")
        with self.assertRaisesRegex(ValueError, "实际账户文件不存在"):
            self.deployment.settings(self.args("acme"))
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)

    def test_acme_base64_saved_email_is_decoded_without_shell(self):
        encoded = m.base64.b64encode(b"encoded@example.com").decode("ascii")
        m.write(self.paths.acme_home / "account.conf",
                "ACCOUNT_EMAIL='__ACME_BASE64__START_" + encoded + "__ACME_BASE64__END_'\n")
        self.assertEqual(self.deployment.settings(self.args("acme")).email, "encoded@example.com")
        self.assertEqual(self.commands, [])

    def test_acme_duplicate_assignment_is_not_guessed(self):
        m.write(self.paths.acme_home / "account.conf",
                "ACCOUNT_EMAIL='one@example.com'\nACCOUNT_EMAIL='two@example.com'\n")
        with self.assertRaisesRegex(ValueError, "唯一"):
            self.deployment.settings(self.args("acme"))
        self.assertEqual(self.commands, [])

    def test_http_only_bootstrap_does_not_need_stream_or_certificate(self):
        actual = replace(self.before, domain="bootstrap.example.com", legacy_hosts=[], sni_backends={})
        self.nginx(actual, full=False)
        result = self.deployment.settings(self.args("acme", domain=actual.domain))
        self.assertEqual(result.domain, actual.domain)
        # 证书菜单不观察也不重建 stream；SNI 不是此菜单负责的默认值。
        self.assertEqual(result.legacy_hosts, self.before.legacy_hosts)
        self.assertEqual(result.sni_backends, self.before.sni_backends)
        self.assertFalse(self.paths.cert.exists())
        self.assertEqual(self.commands, [])

    def test_acme_ignores_unrelated_stream_and_preserves_custom_https_section(self):
        self.nginx(self.before)
        m.write(self.paths.stream, m.MARKER + "\ncustom stream layout, not part of acme\n")
        custom = self.paths.http.read_text("utf-8").replace("client_max_body_size 1m;", "client_max_body_size 2m;")
        m.write(self.paths.http, custom)
        result = self.deployment.settings(self.args("acme"))
        self.assertEqual(result.domain, self.before.domain)
        self.assertEqual(self.paths.http.read_text("utf-8"), custom)
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)

    def test_site_ignores_unrelated_nginx_and_acme_files(self):
        self.openlist(5344)
        m.write(self.paths.http, m.MARKER + "\ninvalid nginx {\n")
        m.write(self.paths.acme_home / "account.conf", "ACCOUNT_EMAIL=\"$(fixture-never-execute)\"\n")
        result = self.deployment.settings(self.args("site"))
        self.assertEqual(result.site_port, 5344)

    def test_old_and_new_nginx_http2_layouts_both_supported(self):
        for version in ((1, 24, 0), (1, 26, 0)):
            with self.subTest(version=version):
                self.nginx(self.before, default=False, version=version)
                self.assertEqual(self.deployment.settings(self.args("nginx")).domain, self.before.domain)

    def test_manual_ipv6_disable_remains_actual_default(self):
        m.write(self.paths.at("/proc/net/if_inet6"), "fixture IPv6 interface\n")
        self.nginx(self.before)
        with patch.object(m.socket, "has_ipv6", True):
            result = self.deployment.settings(self.args("nginx"))
        self.assertFalse(result.ipv6)

    def test_actual_ipv6_listeners_are_preserved(self):
        actual = replace(self.before, ipv6=True)
        self.nginx(actual)
        result = self.deployment.settings(self.args("nginx"))
        self.assertTrue(result.ipv6)

    def test_unknown_template_change_fails_without_replacing_file_or_state(self):
        self.nginx(self.before)
        content = self.paths.http.read_text("utf-8").replace("client_max_body_size 1m;", "client_max_body_size 2m;")
        m.write(self.paths.http, content)
        with self.assertRaisesRegex(ValueError, "模板之外"):
            self.deployment.settings(self.args("nginx"))
        self.assertEqual(self.paths.http.read_text("utf-8"), content)
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)

    def test_unmanaged_nginx_file_is_not_used_or_overwritten(self):
        content = "server { listen 80; server_name other.example.com; }\n"
        m.write(self.paths.http, content)
        with self.assertRaisesRegex(RuntimeError, "其他配置"):
            self.deployment.settings(self.args("nginx"))
        self.assertEqual(self.paths.http.read_text("utf-8"), content)
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)

    def test_malformed_nginx_file_is_not_replaced_by_cached_template(self):
        content = m.MARKER + "\nserver { listen 80;\n"
        m.write(self.paths.http, content)
        with self.assertRaisesRegex(ValueError, "闭合"):
            self.deployment.settings(self.args("acme"))
        self.assertEqual(self.paths.http.read_text("utf-8"), content)
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)

    def test_disagreement_between_http_and_stream_is_reported(self):
        self.nginx(self.before)
        m.write(self.paths.stream, m.stream_config(replace(self.before, domain="other.example.com")))
        with self.assertRaisesRegex(ValueError, "SNI 网站映射"):
            self.deployment.settings(self.args("nginx"))
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)

    def test_actual_openlist_config_overrides_stale_install_port(self):
        self.openlist(5344, marker_port=5244)
        result = self.deployment.settings(self.args("site"))
        self.assertEqual(result.site_port, 5344)
        original = self.site_config.read_bytes()
        self.deployment.check_site = MagicMock()
        self.deployment.persist = MagicMock()
        self.deployment.install_site(result)
        self.assertEqual(self.site_config.read_bytes(), original)
        self.deployment.check_site.assert_called_once_with(result)
        self.deployment.persist.assert_called_once_with(result, "openlist")
        self.assertIn(["systemctl", "start", "openlist-lite"], self.commands)
        self.assertNotIn("never-display", self.output.getvalue())

    def test_actual_openlist_reloaded_after_manual_change(self):
        config = self.openlist(5344)
        self.assertEqual(self.deployment.settings(self.args("site")).site_port, 5344)
        actual = m.read_json(config)
        actual["listen"] = "127.0.0.1:5444"
        m.save_json(config, actual)
        self.assertEqual(self.deployment.settings(self.args("site")).site_port, 5444)
        self.assertEqual(m.read_json(config)["username"], "fixture-user")

    def test_installed_active_openlist_is_not_started_again(self):
        config = self.openlist(5344)
        self.openlist_active = True
        before = config.read_bytes()
        result = self.deployment.settings(self.args("site"))
        self.deployment.check_site = MagicMock()
        self.deployment.persist = MagicMock()
        with patch.object(m, "begin_host_operation", side_effect=AssertionError("无需启动不建历史")):
            self.deployment.install_site(result)
        self.assertEqual(config.read_bytes(), before)
        self.assertNotIn(["systemctl", "start", "openlist-lite"], self.commands)
        self.deployment.check_site.assert_called_once_with(result)

    def test_nginx_uses_actual_openlist_when_proxy_port_is_outdated(self):
        self.nginx(self.before)
        self.openlist(5344)
        result = self.deployment.settings(self.args("nginx"))
        self.assertEqual(result.site_port, 5344)
        self.assertIn("监听与 Nginx 反代端口不同", self.output.getvalue())

    def test_status_shows_actual_values_before_historical_record_without_persisting(self):
        actual = replace(self.before, domain="current.example.com", legacy_hosts=[], sni_backends={})
        self.nginx(actual)
        self.deployment.run = MagicMock()
        self.deployment.status()
        output = self.output.getvalue()
        self.assertLess(output.index("当前本机配置"), output.index("保存的部署记录"))
        self.assertLess(output.index("current.example.com"), output.index("old.example.com"))
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)

    def test_sui_menus_do_not_read_unrelated_site_configs_or_show_site_notices(self):
        m.write(self.paths.http, m.MARKER + "\ninvalid {\n")
        config = self.openlist(5344)
        m.write(config, "invalid json")
        for action in ("sui-route", "sui-panel-off", "sui-panel-on", "sui-monthly-menu",
                       "sui-monthly-setup", "sui-monthly-status", "sui-monthly-stop",
                       "sui-monthly-acknowledge"):
            with self.subTest(action=action):
                result = self.deployment.settings(self.args(action))
                self.assertEqual(result, m.Settings())
        self.assertEqual(self.commands, [])
        self.assertEqual(self.output.getvalue(), "")

    def test_sui_settings_ignore_invalid_website_cache_before_any_system_read(self):
        # 缓存属于网站菜单；S-UI 的实际入口和端口由对应助手读取。
        m.write(self.paths.state, "{broken unrelated website history")
        before = self.paths.state.read_bytes()
        for action in ("sui-route", "sui-panel-off", "sui-panel-on",
                       "sui-monthly-setup", "sui-monthly-status", "sui-monthly-stop"):
            with self.subTest(action=action):
                self.assertEqual(self.deployment.settings(self.args(action)), m.Settings())
        self.assertEqual(self.paths.state.read_bytes(), before)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.output.getvalue(), "")

    def test_sui_persist_preserves_all_website_settings_and_extra_metadata(self):
        # 真实 persist 路径不能用 S-UI 的占位 Settings 重置网站域名、端口或 SNI。
        original = m.read_json(self.paths.state)
        original["settings"].update(tls_port=1443, custom_site_setting={"keep": True})
        original["administrator_metadata"] = {"keep": "original"}
        m.save_json(self.paths.state, original)
        self.deployment.persist(m.Settings(), "s-ui-panel")
        changed = m.read_json(self.paths.state)
        self.assertEqual(changed["settings"], original["settings"])
        self.assertEqual(changed["administrator_metadata"], original["administrator_metadata"])
        self.assertIn("s-ui-panel", changed["stages"])
        self.assertTrue(self.paths.manager.is_file())
        self.assertTrue(self.paths.wrapper.is_file())
        self.assertEqual(self.commands, [])

    def test_sui_persist_leaves_corrupt_website_cache_and_updates_its_entry_point(self):
        for invalid in ("{incomplete", "[]", '{"stages":"nginx","settings":{"tls_port":1443}}'):
            with self.subTest(invalid=invalid):
                m.write(self.paths.state, invalid)
                before = self.paths.state.read_bytes()
                self.deployment.persist(m.Settings(), "s-ui-panel")
                self.assertEqual(self.paths.state.read_bytes(), before)
                self.assertTrue(self.paths.manager.is_file())
                self.assertTrue(self.paths.wrapper.is_file())
        self.assertEqual(self.commands, [])

    def test_openlist_invalid_listener_does_not_fall_back_to_marker_port(self):
        config = self.openlist()
        m.save_json(config, {"listen": "0.0.0.0:5344"})
        with self.assertRaisesRegex(ValueError, "实际 listen"):
            self.deployment.settings(self.args("site"))
        self.assertEqual(self.paths.state.read_bytes(), self.saved_state)

    def test_openlist_unknown_owner_is_rejected(self):
        self.openlist()
        marker = self.paths.at("/opt/openlist-lite/.install.json")
        value = m.read_json(marker)
        value["owner"] = "another-installer"
        m.save_json(marker, value)
        with self.assertRaisesRegex(ValueError, "标记不匹配"):
            self.deployment.settings(self.args("site"))

    @unittest.skipUnless(os.name == "posix", "运行实例使用 Linux /proc exe 符号链接")
    def test_running_openlist_socket_must_match_config_and_owned_pid(self):
        self.openlist(5344)
        self.pid = 77
        binary = self.paths.at("/opt/openlist-lite/openlist-lite")
        m.write(binary, "fixture binary, never execute")
        proc = self.paths.at("/proc/77")
        proc.mkdir(parents=True)
        (proc / "exe").symlink_to(binary)
        m.write(proc / "cmdline", b"/opt/openlist-lite/openlist-lite\0serve\0--data\0/var/lib/openlist-lite\0")
        self.socket_output = 'LISTEN 0 4096 127.0.0.1:5344 0.0.0.0:* users:(("openlist-lite",pid=77,fd=4))\n'
        self.assertEqual(self.deployment.settings(self.args("site")).site_port, 5344)
        self.socket_output = self.socket_output.replace("pid=77", "pid=177")
        with self.assertRaisesRegex(RuntimeError, "socket 不一致"):
            self.deployment.settings(self.args("site"))

    @unittest.skipUnless(os.name == "posix", "运行实例使用 Linux /proc exe 符号链接")
    def test_running_openlist_different_data_path_is_not_an_instance_match(self):
        self.openlist(5344)
        self.pid = 77
        binary = self.paths.at("/opt/openlist-lite/openlist-lite")
        m.write(binary, "fixture binary, never execute")
        proc = self.paths.at("/proc/77")
        proc.mkdir(parents=True)
        (proc / "exe").symlink_to(binary)
        m.write(proc / "cmdline", b"/opt/openlist-lite/openlist-lite\0serve\0--data\0/other-data\0")
        with self.assertRaisesRegex(RuntimeError, "数据路径"):
            self.deployment.settings(self.args("site"))


if __name__ == "__main__":
    unittest.main()
