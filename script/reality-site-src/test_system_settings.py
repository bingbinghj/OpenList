#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""系统主机名与时区管理的隔离回归，不读取或修改真实 /etc，不执行系统命令。

纯函数测试直接检查管理员原有配置是否被保留；集成测试使用临时 Paths 和明确
列举的模拟命令。输入覆盖 Linux 主机名长度限制以及 hosts 同名映射冲突，避免
为了修改主机名而误删业务别名或把服务域名静默改成回环地址。
"""
import contextlib
import io
import json
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import manager as m


class HostnameValidationTests(unittest.TestCase):
    def test_plain_and_fully_qualified_names_normalize_only_ascii_case(self):
        for value, expected in (("Debee", "debee"), ("BageDe-01", "bagede-01"),
                                ("NODE.Example.COM", "node.example.com"), ("a", "a")):
            with self.subTest(value=value):
                self.assertEqual(m.system_hostname(value), expected)

    def test_kernel_total_length_and_dns_label_limits_are_both_enforced(self):
        # 64 字节的合法 FQDN 可以包含多个短标签；单标签仍不能超过 63 字节。
        accepted = ("a" * 63, "A" * 62 + ".B")
        rejected = ("a" * 64, "a" * 63 + ".b", "a." + "b" * 63)
        for value in accepted:
            with self.subTest(value=value):
                self.assertEqual(m.system_hostname(value), value.lower())
        for value in rejected:
            with self.subTest(value=value), self.assertRaises(ValueError):
                m.system_hostname(value)

    def test_bad_labels_whitespace_unicode_and_command_syntax_are_rejected(self):
        # 不做 strip、IDNA 或 shell 展开：错误输入必须在任何系统修改前被拒绝。
        invalid = ("", "-node", "node-", ".node", "node.", "node..example",
                   "node.-example", "node_.example", " node", "node ", "node\t",
                   "node\n", "node name", "节点", "nöde", "K", "K-node", "node/example",
                   "node:443", "*.example", "$(reboot)", "node;reboot",
                   None, True, 123, b"debee", ["debee"])
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                m.system_hostname(value)


class HostsFileTests(unittest.TestCase):
    def test_addition_preserves_every_original_line_and_business_alias(self):
        content = ("# 管理员备注：保留业务域名与原主机名\n"
                   "127.0.0.1\tlocalhost\n"
                   "127.0.1.1 old-vps old-vps.internal # 本地服务依赖旧别名\n"
                   "::1 localhost ip6-localhost ip6-loopback\n"
                   "192.0.2.20 api.example.com api # 业务地址不能改成回环\n"
                   "\n")
        expected = content + "127.0.1.1\tdebee\n"
        self.assertEqual(m.hostname_hosts(content, "debee"), expected)
        self.assertEqual(m.hostname_hosts(expected, "debee"), expected)

    def test_final_newline_is_added_without_reformatting_previous_lines(self):
        # 原文件没有尾部换行时必须先补分隔符，不能把新地址接到旧注释或别名后面。
        for content in ("", "127.0.0.1 localhost", "# untouched\r\n127.0.0.1\tlocalhost"):
            with self.subTest(content=content):
                separator = "\n" if content and not content.endswith("\n") else ""
                self.assertEqual(m.hostname_hosts(content, "debee"),
                                 content + separator + "127.0.1.1\tdebee\n")

    def test_existing_ipv4_or_ipv6_loopback_alias_returns_original_bytes(self):
        # 整个 127/8 都是 IPv4 回环；IPv6 的 ::1 也已足够，无须重复添加 IPv4。
        for address in ("127.0.0.1", "127.0.1.1", "127.23.45.67", "::1"):
            content = ("# untouched\r\n" + address + "\tlocalhost DeBee alias # note\r\n"
                       "192.0.2.3 service.example\r\n")
            with self.subTest(address=address):
                self.assertEqual(m.hostname_hosts(content, "debee"), content)

    def test_nonloopback_name_mapping_is_rejected_even_if_loopback_also_exists(self):
        for address in ("192.0.2.20", "192.168.13.10", "2001:db8::20", "::", "0.0.0.0"):
            # 遍历两种顺序，防止遇到第一个回环条目就提前返回而漏检后续冲突。
            conflict = address + " api DeBee # same name on another address\n"
            loopback = "127.0.1.1 debee\n"
            for content in (conflict, loopback + conflict, conflict + loopback):
                with self.subTest(address=address, content=content):
                    with self.assertRaises((ValueError, RuntimeError)):
                        m.hostname_hosts(content, "debee")

    def test_invalid_address_for_target_is_rejected_but_unrelated_lines_survive(self):
        for address in ("not-an-ip", "999.1.2.3", "127.0.0.01", "2001:::1"):
            with self.subTest(address=address):
                with self.assertRaises((ValueError, RuntimeError)):
                    m.hostname_hosts(address + "\tDeBee service\n", "debee")
                unrelated = address + "\tlegacy-alias # 保留管理员尚未修复的其它行\n"
                self.assertEqual(m.hostname_hosts(unrelated, "debee"),
                                 unrelated + "127.0.1.1\tdebee\n")

    def test_comments_and_name_fragments_do_not_count_as_existing_mapping(self):
        content = ("# 127.0.1.1 debee\n"
                   "127.0.0.1 debee-old prefix-debee debee.example.com # debee\n"
                   "192.0.2.5 api.example.com # planned name: debee\n")
        self.assertEqual(m.hostname_hosts(content, "debee"),
                         content + "127.0.1.1\tdebee\n")


class FakeNativeSystem:
    """只模拟本功能明确需要的原生命令，任何其它命令直接失败，绝不回退执行。

    命令模拟修改临时 Paths 中的文件，正式管理器继续使用真实 Snapshot 和核验。
    故障发生在命令或核验阶段时，测试同时观察原生状态与文件是否恢复。
    """

    def __init__(self, paths, *, have_zone=True, have_timezone_file=True):
        self.paths = paths
        self.calls = []
        self.resolver_calls = []
        self.static = "old-vps"
        self.transient = "dhcp-name"
        self.pretty = "My Debian node"
        self.timezone = "Etc/UTC"
        self.hostname_fault = None
        self.timezone_fault = None
        self.install_zone = True
        self.loopback = "127.0.1.1"
        self.hosts = paths.at("/etc/hosts")
        self.hostname_file = paths.at("/etc/hostname")
        self.localtime = paths.at("/etc/localtime")
        self.timezone_file = paths.at("/etc/timezone")
        m.write(self.hosts, "# 管理员原始配置\n127.0.0.1 localhost\n"
                "127.0.1.1 old-vps legacy-alias\n192.0.2.20 api.example.com\n", 0o640)
        m.write(self.hostname_file, self.static + "\n", 0o640)
        m.write(paths.at("/usr/share/zoneinfo/Etc/UTC"), b"TZif:fixture-UTC")
        m.write(self.localtime, b"TZif:fixture-UTC", 0o640)
        if have_timezone_file:
            m.write(self.timezone_file, "Etc/UTC\n", 0o640)
        if have_zone:
            self.provide_shanghai_zone()
        # 账单使用独立 IANA 时区；系统显示时区变化不得重算或改写这些账单。
        m.save_json(paths.sui_monthly_config, {"timezone": "America/New_York",
            "anchor_day": 20, "first_reset": "2026-12-20T00:00:00", "client_ids": [1]})
        m.save_json(paths.sui_monthly_state, {"client_id": 1,
            "next_reset": "2026-12-20T00:00:00-05:00", "pending": None})

    def provide_shanghai_zone(self):
        m.write(self.paths.at("/usr/share/zoneinfo/Asia/Shanghai"), b"TZif:fixture-Shanghai")

    @staticmethod
    def file_mode(path):
        return stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644

    @staticmethod
    def address_record(address):
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        sockaddr = (address, 0, 0, 0) if family == socket.AF_INET6 else (address, 0)
        return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)

    def resolve(self, hostname, port, **kwargs):
        self.resolver_calls.append((hostname, port, kwargs))
        if self.hostname_fault == "nss-error":
            raise socket.gaierror("fixture NSS lookup failure")
        if self.hostname_fault == "nss-empty":
            return []
        result = [self.address_record(self.loopback)]
        if self.hostname_fault == "nss-v4":
            result.append(self.address_record("192.0.2.99"))
        if self.hostname_fault == "nss-v6":
            result.append(self.address_record("2001:db8::99"))
        return result

    def __call__(self, args, **kwargs):
        args = [str(value) for value in args]
        self.calls.append((args, kwargs))
        output = ""
        if args == ["hostnamectl", "--static"]:
            output = self.static + "\n"
        elif args == ["hostnamectl", "--transient"]:
            output = self.transient + "\n"
        elif args[:4] == ["hostnamectl", "--static", "--transient", "set-hostname"] and len(args) == 5:
            self.static = args[4]
            if self.hostname_fault != "transient":
                self.transient = args[4]
            if self.hostname_fault != "file":
                m.write(self.hostname_file, args[4] + "\n", self.file_mode(self.hostname_file))
            if self.hostname_fault == "command":
                raise RuntimeError("fixture hostnamectl failure after partial change")
            if self.hostname_fault == "interrupt":
                raise KeyboardInterrupt()
        elif args[:3] == ["hostnamectl", "--static", "set-hostname"] and len(args) == 4:
            self.static = args[3]
            m.write(self.hostname_file, args[3] + "\n", self.file_mode(self.hostname_file))
        elif args[:3] == ["hostnamectl", "--transient", "set-hostname"] and len(args) == 4:
            self.transient = args[3]
        elif args == ["apt-get", "update"]:
            pass
        elif args == ["apt-get", "install", "-y", "--no-install-recommends", "tzdata"]:
            if self.install_zone:
                self.provide_shanghai_zone()
        elif args == ["timedatectl", "show", "--property=Timezone", "--value"]:
            output = self.timezone + "\n"
        elif args[:2] == ["timedatectl", "set-timezone"] and len(args) == 3:
            target = args[2]
            if target != "Asia/Shanghai" or self.timezone_fault != "state":
                self.timezone = target
            data = self.paths.at("/usr/share/zoneinfo/" + target).read_bytes()
            if target == "Asia/Shanghai" and self.timezone_fault == "localtime":
                data = b"fixture wrong timezone database"
            m.write(self.localtime, data, self.file_mode(self.localtime))
            if target == "Asia/Shanghai" and self.timezone_fault == "command":
                raise RuntimeError("fixture timedatectl failure after partial change")
            if target == "Asia/Shanghai" and self.timezone_fault == "interrupt":
                raise KeyboardInterrupt()
        elif args == ["date", "+%Y-%m-%d %H:%M:%S %Z %z"]:
            output = "2026-12-07 18:08:09 CST +0800\n"
        else:
            raise AssertionError("未模拟命令，禁止实际执行：" + repr(args))
        return subprocess.CompletedProcess(args, 0, output, "")


class SystemSettingsTests(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(contextlib.redirect_stdout(self.output))
        # 意外绕过注入的 runner/resolver 也应报错，不得触碰宿主系统与解析器。
        self.stack.enter_context(patch.object(m.subprocess, "run",
            side_effect=AssertionError("系统设置测试不允许调用真实 subprocess")))
        self.stack.enter_context(patch.object(m.socket, "getaddrinfo",
            side_effect=AssertionError("系统设置测试不允许调用真实 NSS")))

    def isolated(self, **kwargs):
        root = self.stack.enter_context(tempfile.TemporaryDirectory())
        paths = m.Paths(Path(root))
        fake = FakeNativeSystem(paths, **kwargs)
        return paths, fake, m.SystemSettingsManager(paths, runner=fake, resolver=fake.resolve)

    @staticmethod
    def snapshots(paths):
        return list(paths.backups.glob("*/manifest.json"))

    def test_hostname_changes_both_names_preserves_pretty_and_archives_originals(self):
        # 仅有 IPv6 回环的结果也应被接受，解析时不能加 AI_ADDRCONFIG 过滤它。
        for loopback in ("127.0.1.1", "::1"):
            with self.subTest(loopback=loopback):
                paths, fake, settings = self.isolated()
                fake.loopback = loopback
                if loopback == "::1":
                    # 覆盖管理员从 Windows 写入的 CRLF 文件，追加时不能重排旧行。
                    m.write(fake.hosts, fake.hosts.read_bytes().replace(b"\n", b"\r\n"),
                            FakeNativeSystem.file_mode(fake.hosts))
                originals = {path: path.read_bytes() for path in (fake.hosts, fake.hostname_file)}
                self.assertTrue(settings.hostname("DeBee"))
                self.assertEqual((fake.static, fake.transient, fake.pretty),
                                 ("debee", "debee", "My Debian node"))
                self.assertEqual(fake.hostname_file.read_text("utf-8"), "debee\n")
                self.assertEqual(fake.hosts.read_bytes(), originals[fake.hosts] + b"127.0.1.1\tdebee\n")
                commands = [args for args, _ in fake.calls]
                self.assertIn(["hostnamectl", "--static", "--transient", "set-hostname", "debee"], commands)
                self.assertFalse(any("--pretty" in args for args in commands))
                self.assertEqual(fake.resolver_calls,
                    [("debee", None, {"family": socket.AF_UNSPEC, "type": socket.SOCK_STREAM, "flags": 0})])
                manifests = self.snapshots(paths)
                self.assertEqual(len(manifests), 1)
                entries = json.loads(manifests[0].read_text("utf-8"))
                self.assertEqual(set(entries), {str(path) for path in originals})
                for path, data in originals.items():
                    self.assertEqual(Path(entries[str(path)]["backup"]).read_bytes(), data)
                # 同名重入只核对状态，不重复更名或建立备份。
                before = len(fake.calls)
                self.assertTrue(settings.hostname("debee"))
                self.assertFalse(any("set-hostname" in args for args, _ in fake.calls[before:]))
                self.assertEqual(self.snapshots(paths), manifests)

        # 旧静态名称未设置时，回车也只能取消，不能把 DHCP 瞬态名称固化。
        for entered in ("", "0"):
            with self.subTest(cancel=entered):
                paths, fake, settings = self.isolated()
                fake.static = ""
                fake.hostname_file.unlink()
                hosts = fake.hosts.read_bytes()
                with patch.object(m, "ask", return_value=entered) as ask:
                    self.assertFalse(settings.hostname())
                ask.assert_called_once()
                self.assertEqual(len(ask.call_args.args), 1)
                self.assertNotIn("default", ask.call_args.kwargs)
                self.assertEqual((fake.static, fake.transient), ("", "dhcp-name"))
                self.assertEqual(fake.hosts.read_bytes(), hosts)
                self.assertFalse(fake.hostname_file.exists())
                self.assertFalse(any("set-hostname" in args for args, _ in fake.calls))
                self.assertEqual(fake.resolver_calls, [])
                self.assertEqual(self.snapshots(paths), [])

        with self.subTest(retry_invalid_input=True):
            paths, fake, settings = self.isolated()
            with patch.object(m, "ask", side_effect=["-invalid", "DeBee"]) as ask:
                self.assertTrue(settings.hostname())
            self.assertEqual(ask.call_count, 2)
            changes = [args for args, _ in fake.calls if "set-hostname" in args]
            self.assertEqual(changes,
                [["hostnamectl", "--static", "--transient", "set-hostname", "debee"]])
            self.assertEqual(len(self.snapshots(paths)), 1)

    def test_hostname_failure_restores_native_names_and_exact_original_files(self):
        # 混合回环/公网结果必须失败，不能因为其中一个地址是回环就放过冲突。
        faults = ("command", "transient", "file", "nss-v4", "nss-v6",
                  "nss-empty", "nss-error", "interrupt")
        for fault in faults:
            with self.subTest(fault=fault):
                paths, fake, settings = self.isolated()
                originals = {path: (path.read_bytes(), FakeNativeSystem.file_mode(path))
                             for path in (fake.hosts, fake.hostname_file)}
                fake.hostname_fault = fault
                error = KeyboardInterrupt if fault == "interrupt" else (RuntimeError, socket.gaierror)
                with self.assertRaises(error):
                    settings.hostname("debee")
                self.assertEqual((fake.static, fake.transient, fake.pretty),
                                 ("old-vps", "dhcp-name", "My Debian node"))
                for path, (content, mode) in originals.items():
                    self.assertEqual(path.read_bytes(), content)
                    self.assertEqual(FakeNativeSystem.file_mode(path), mode)
                restores = [args for args, _ in fake.calls if "set-hostname" in args][-2:]
                self.assertEqual(restores, [["hostnamectl", "--static", "set-hostname", "old-vps"],
                                           ["hostnamectl", "--transient", "set-hostname", "dhcp-name"]])
                self.assertEqual(len(self.snapshots(paths)), 1)

    def test_shanghai_installs_only_missing_tzdata_and_preserves_monthly_plan(self):
        for have_zone in (True, False):
            for have_timezone_file in (True, False):
                with self.subTest(have_zone=have_zone, have_timezone_file=have_timezone_file):
                    paths, fake, settings = self.isolated(have_zone=have_zone,
                                                        have_timezone_file=have_timezone_file)
                    monthly = {path: path.read_bytes() for path in
                               (paths.sui_monthly_config, paths.sui_monthly_state)}
                    self.assertTrue(settings.timezone_shanghai())
                    self.assertEqual(fake.timezone, "Asia/Shanghai")
                    self.assertEqual(fake.localtime.read_bytes(),
                                     paths.at("/usr/share/zoneinfo/Asia/Shanghai").read_bytes())
                    if have_timezone_file:
                        self.assertEqual(fake.timezone_file.read_text("utf-8"), "Asia/Shanghai\n")
                    else:
                        self.assertFalse(fake.timezone_file.exists())
                    apt = [args for args, _ in fake.calls if args[0] == "apt-get"]
                    self.assertEqual(apt, [] if have_zone else [["apt-get", "update"],
                        ["apt-get", "install", "-y", "--no-install-recommends", "tzdata"]])
                    display = [(args, options) for args, options in fake.calls if args[0] == "date"]
                    self.assertEqual(len(display), 1)
                    self.assertEqual(display[0][1]["env_overrides"], {"TZ": "Asia/Shanghai"})
                    for path, content in monthly.items():
                        self.assertEqual(path.read_bytes(), content)
                    self.assertEqual(len(self.snapshots(paths)), 1)

    def test_repeated_shanghai_action_does_not_write_or_create_another_snapshot(self):
        paths, fake, settings = self.isolated()
        self.assertTrue(settings.timezone_shanghai())
        before = {path: path.read_bytes() for path in (fake.localtime, fake.timezone_file,
                  paths.sui_monthly_config, paths.sui_monthly_state)}
        fake.calls.clear()
        with patch.object(m, "Snapshot", side_effect=AssertionError("已一致不创建快照")), \
                patch.object(m, "begin_host_operation", side_effect=AssertionError("已一致不创建历史")):
            self.assertFalse(settings.timezone_shanghai())
        self.assertEqual([args for args, _ in fake.calls],
                         [["timedatectl", "show", "--property=Timezone", "--value"]])
        self.assertEqual(len(self.snapshots(paths)), 1)
        for path, content in before.items():
            self.assertEqual(path.read_bytes(), content)

    def test_missing_tzdata_begins_history_before_native_package_installation(self):
        paths, fake, settings = self.isolated(have_zone=False)
        history_events = []
        def begin(current_paths):
            self.assertIs(current_paths, paths)
            history_events.append(list(fake.calls))
        with patch.object(m, "begin_host_operation", side_effect=begin):
            self.assertTrue(settings.timezone_shanghai())
        self.assertEqual(len(history_events), 1)
        self.assertFalse(any(args[0] == "apt-get" for args, _ in history_events[0]))

    def test_timezone_failure_restores_config_and_missing_database_stops_before_change(self):
        for fault in ("command", "state", "localtime", "interrupt", "missing-database"):
            with self.subTest(fault=fault):
                paths, fake, settings = self.isolated(have_zone=fault != "missing-database")
                originals = {path: (path.read_bytes(), FakeNativeSystem.file_mode(path))
                             for path in (fake.localtime, fake.timezone_file)}
                monthly = paths.sui_monthly_config.read_bytes()
                fake.timezone_fault = fault
                fake.install_zone = fault != "missing-database"
                error = KeyboardInterrupt if fault == "interrupt" else RuntimeError
                with self.assertRaises(error):
                    settings.timezone_shanghai()
                self.assertEqual(fake.timezone, "Etc/UTC")
                for path, (content, mode) in originals.items():
                    self.assertEqual(path.read_bytes(), content)
                    self.assertEqual(FakeNativeSystem.file_mode(path), mode)
                self.assertEqual(paths.sui_monthly_config.read_bytes(), monthly)
                commands = [args for args, _ in fake.calls]
                if fault == "missing-database":
                    self.assertFalse(any(args[:2] == ["timedatectl", "set-timezone"] for args in commands))
                    self.assertEqual(self.snapshots(paths), [])
                else:
                    self.assertEqual(commands[-1], ["timedatectl", "set-timezone", "Etc/UTC"])
                    self.assertEqual(len(self.snapshots(paths)), 1)
                self.assertFalse(any(args[0] == "date" for args in commands))


class SystemMenuTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stdout = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stderr = self.stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.stack.enter_context(patch.object(m, "require_system"))
        self.stack.enter_context(patch.object(m.subprocess, "run",
            side_effect=AssertionError("菜单测试不允许执行真实系统命令")))
        self.system = SimpleNamespace(hostname=Mock(return_value=True),
                                      timezone_shanghai=Mock(return_value=True))
        self.factory = self.stack.enter_context(patch.object(m, "SystemSettingsManager",
                                                            return_value=self.system))

    def test_system_menu_actions_need_no_site_state_and_continue_until_zero(self):
        # 错误加载 Deployment 会立即失败，空 VPS 无站点域名也必须能使用两项。
        with patch.object(m, "Deployment", side_effect=AssertionError("不得加载站点状态")) as deployment, \
                patch.object(sys, "argv", ["manager.py"]), \
                patch.object(m, "ask", side_effect=["19", "20", "19", "0"]) as ask:
            self.assertEqual(m.main(), 0)
        self.assertEqual(ask.call_count, 4)
        self.assertEqual(self.system.hostname.call_args_list, [call(None), call(None)])
        self.system.timezone_shanghai.assert_called_once_with()
        self.assertEqual(self.factory.call_count, 3)
        deployment.assert_not_called()
        self.assertEqual(self.stderr.getvalue(), "")

    def test_explicit_hostname_stays_with_hostname_and_does_not_leak_to_next_action(self):
        seen = []
        deployment = SimpleNamespace(settings=lambda args: seen.append(args) or m.Settings(),
                                     status=Mock())
        with patch.object(m, "Deployment", return_value=deployment), \
                patch.object(sys, "argv", ["manager.py", "--hostname", "DeBee"]), \
                patch.object(m, "ask", side_effect=["19", "20", "23", "0"]) as ask:
            self.assertEqual(m.main(), 0)
        self.system.hostname.assert_called_once_with("debee")
        self.system.timezone_shanghai.assert_called_once_with()
        deployment.status.assert_called_once_with()
        self.assertEqual(len(seen), 1)
        self.assertIsNone(seen[0].hostname)
        self.assertEqual(ask.call_count, 4)
        self.assertEqual(self.stderr.getvalue(), "")
        # CLI 误把主机名交给其它动作，应在创建部署对象之前报错。
        with patch.object(m, "Deployment") as factory:
            with self.assertRaisesRegex(ValueError, "--hostname"):
                m.execute_action(m.parser().parse_args(["status", "--hostname", "debee"]))
        factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
