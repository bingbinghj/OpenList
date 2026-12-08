#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主机恢复的隔离回归：临时 Paths、假原生命令，不操作真实 VPS 或系统服务。"""
import base64
import copy
from dataclasses import asdict
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import manager as m


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    result = importlib.util.module_from_spec(spec)
    sys.modules[name] = result
    spec.loader.exec_module(result)
    return result


b = load("host_restore_backup_tests", "backup-restore.py")
h = load("host_restore_tests_module", "host-restore.py")
h.BACKUP_MODULE = b


class NativeModel:
    """模拟 native 状态和真实临时配置文件；未知命令直接报错，避免漏到系统。"""
    def __init__(self, paths):
        self.paths = paths
        self.calls = []
        self.names = {"static": "new-vps", "transient": "new-vps"}
        self.pretty = "保留的展示名称"
        self.zone = "Etc/UTC"
        self.clock = {"NTP": "yes", "LocalRTC": "no"}
        self.services = {"nginx": {"active": "active", "enabled": "enabled"},
                         "openlist-lite": {"active": "active", "enabled": "enabled"}}
        self.kernel = "6.1.0-10-amd64"
        self.packages = [("linux-image-6.1.0-10-amd64", "6.1.38-1", "amd64")]
        self.grub_env = {"saved_entry": "existing-persistent-selection"}
        self.mount = "ext4 /dev/vda1"
        self.grub_abstraction = ""
        self.fail_nginx_test_once = False
        self.fail_reload_once = False
        self.fail_openssl = False
        self.nginx_start_arguments = "-g daemon on; master_process on;"
        self.after_hostname = None
        self.after_timezone = None

    def __call__(self, args, **kwargs):
        command = [str(value) for value in args]
        self.calls.append(command)
        stdout, stderr, status = "", "", 0
        name = command[0]
        if name == "hostnamectl":
            if "set-hostname" in command:
                kind = command[1][2:]
                self.names[kind] = command[-1]
                if kind == "static":
                    path = self.paths.at("/etc/hostname")
                    if command[-1]:
                        m.write(path, command[-1] + "\n")
                    else:
                        path.unlink(missing_ok=True)
                if self.after_hostname:
                    self.after_hostname(command)
            elif command[1] == "--pretty":
                stdout = self.pretty + "\n"
            else:
                stdout = self.names[command[1][2:]] + "\n"
        elif name == "timedatectl":
            if command[1] == "set-timezone":
                self.zone = command[-1]
                m.write(self.paths.at("/etc/localtime"), self.paths.at("/usr/share/zoneinfo/" + self.zone).read_bytes())
                if self.after_timezone:
                    self.after_timezone(command)
            else:
                key = next(word[11:] for word in command if word.startswith("--property="))
                stdout = (self.zone if key == "Timezone" else self.clock[key]) + "\n"
        elif name == "systemctl":
            service = command[-1].removesuffix(".service")
            state = self.services.get(service, {"active": "inactive", "enabled": "disabled"})
            if command[1] == "show" and "--property=ExecStart" in command:
                stdout = "{ path=/usr/sbin/nginx ; argv[]=/usr/sbin/nginx " + self.nginx_start_arguments + " ; ignore_errors=no ; pid=0 ; code=(null) ; status=0/0 }\n"
            elif command[1] == "is-active":
                stdout, status = state["active"] + "\n", 0 if state["active"] == "active" else 3
            elif command[1] == "is-enabled":
                stdout, status = state["enabled"] + "\n", 0 if state["enabled"] == "enabled" else 1
            elif command[1] in ("start", "restart", "stop"):
                self.services[service]["active"] = "inactive" if command[1] == "stop" else "active"
            elif command[1] in ("enable", "disable"):
                self.services[service]["enabled"] = "enabled" if command[1] == "enable" else "disabled"
            elif command[1] == "reload":
                if self.fail_reload_once:
                    self.fail_reload_once = False
                    raise RuntimeError("mock reload failed")
            else:
                raise AssertionError("未经模拟授权的 systemctl 命令：" + repr(command))
        elif name == "nginx":
            if command[1] == "-v":
                stderr = "nginx version: nginx/1.26.3"
            elif command[1] == "-V":
                stderr = "nginx version: nginx/1.26.3\nconfigure arguments: --conf-path=/etc/nginx/nginx.conf --with-stream"
            elif command[1] == "-t":
                if self.fail_nginx_test_once:
                    self.fail_nginx_test_once = False
                    raise RuntimeError("mock syntax failed")
            else:
                raise AssertionError("未知 nginx 测试命令")
        elif name == "openssl":
            if self.fail_openssl:
                raise RuntimeError("mock certificate invalid")
        elif name == "ss":
            stdout = ""
        elif name == "systemd-detect-virt":
            status, stdout = 1, "none\n"
        elif name == "dpkg":
            stdout = "amd64\n" if command[1] == "--print-architecture" else ""
        elif name == "dpkg-query":
            stdout = "".join("\t".join((*package, "ii ")) + "\n" for package in self.packages)
        elif name == "apt-mark":
            stdout = ""
        elif name == "uname":
            stdout = self.kernel + "\n"
        elif name == "grub-editenv":
            if command[2] == "list":
                stdout = "".join(key + "=" + value + "\n" for key, value in self.grub_env.items())
            elif command[2] == "set":
                key, value = command[3].split("=", 1)
                self.grub_env[key] = value
            elif command[2] == "unset":
                self.grub_env.pop(command[3], None)
            else:
                raise AssertionError("未知环境块命令")
        elif name == "grub-reboot":
            self.grub_env["next_entry"] = command[-1]
        elif name == "findmnt":
            stdout = self.mount + "\n"
        elif name == "grub-script-check":
            stdout = ""
        elif name == "grub-probe":
            stdout = self.grub_abstraction
        else:
            raise AssertionError("未经模拟的原生命令：" + repr(command))
        if status and kwargs.get("check", True):
            raise RuntimeError("mock native failure")
        return subprocess.CompletedProcess(command, status, stdout, stderr)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.paths = m.Paths(self.root)
        self.native = NativeModel(self.paths)
        self.deployment = m.Deployment(self.paths, runner=self.native)
        self.restorer = h.HostRestorer(self.deployment, m)
        self.restorer.system.resolve = lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.1.1", 0))]
        m.write(self.paths.at("/etc/machine-id"), "a" * 32 + "\n")
        m.write(self.paths.at("/proc/sys/kernel/random/boot_id"), "boot-fixture\n")
        m.write(self.paths.at("/etc/hosts"), "127.0.0.1 localhost\n::1 localhost ip6-loopback\n")
        m.write(self.paths.at("/etc/hostname"), "new-vps\n")
        for zone in ("Etc/UTC", "Asia/Shanghai"):
            m.write(self.paths.at("/usr/share/zoneinfo/" + zone), b"TZif\0fixture-" + zone.encode())
        m.write(self.paths.at("/etc/localtime"), self.paths.at("/usr/share/zoneinfo/Etc/UTC").read_bytes())
        m.write(self.paths.at("/etc/timezone"), "Etc/UTC\n")

    def names(self, static, transient=None):
        self.native.names = {"static": static, "transient": static if transient is None else transient}
        path = self.paths.at("/etc/hostname")
        if static:
            m.write(path, static + "\n")
        else:
            path.unlink(missing_ok=True)

    def site(self):
        m.save_json(self.paths.at("/opt/openlist-lite/.install.json"),
                    {"owner": "openlist-lite", "service": "openlist-lite", "data": "/var/lib/openlist-lite"})
        m.write(self.paths.at("/opt/openlist-lite/openlist-lite"), b"\x7fELF-test-managed-program")
        m.write(self.paths.at("/etc/systemd/system/openlist-lite.service"),
                "[Service]\nExecStart=/opt/openlist-lite/openlist-lite serve --data /var/lib/openlist-lite\n")
        self.config = self.paths.at("/var/lib/openlist-lite/config.json")
        m.save_json(self.config, {"listen": "127.0.0.1:5244", "username": "admin", "password_hash": "old-secret"})
        self.deployment._openlist_actual = lambda: {"site_port": int(m.read_json(self.config)["listen"].rsplit(":", 1)[1])}
        self.deployment.check_site = lambda settings: None

    def nginx(self, settings=None, *, extra=None):
        settings = settings or m.Settings(domain="files.example.com")
        self.settings = settings
        m.write(self.paths.main, "events {}\nhttp { include " + m.nginx_quote(self.paths.http) + ";" +
                (" include " + m.nginx_quote(extra) + ";" if extra else "") + " }\nstream { include " +
                m.nginx_quote(self.paths.stream) + "; }\n")
        m.write(self.paths.http, m.http_config(settings, self.paths, default=extra is None) + m.tls_config(settings, self.paths, (1, 26, 0)))
        m.write(self.paths.stream, m.stream_config(settings))
        m.save_json(self.paths.state, {"owner": "reality-site-setup", "version": "1.8.0", "settings": asdict(settings),
                                     "stages": ["nginx"], "unrelated_receipt": {"keep": True}})
        m.save_json(self.paths.patch, {"listen": "127.0.0.1", "listen_port": settings.reality_port})
        self.deployment.validate_certificate = lambda settings: None
        self.deployment.check_site = lambda settings: None
        self.deployment.listener_preflight = lambda settings, ports=None: None
        self.deployment._openlist_actual = lambda: {"site_port": 5244}

    def kernel(self, *, add_new=False):
        m.write(self.paths.at("/etc/os-release"), 'ID=debian\nVERSION_CODENAME=bookworm\n')
        if add_new:
            self.native.packages.append(("linux-image-6.1.0-11-amd64", "6.1.40-1", "amd64"))
        entries = []
        for package in self.native.packages:
            release = m.kernel_release(package[0])
            m.write(self.paths.at("/boot/vmlinuz-" + release), b"kernel")
            m.write(self.paths.at("/boot/initrd.img-" + release), b"initrd")
            m.write(self.paths.at("/lib/modules/" + release + "/modules.dep"), "fixture\n")
            entries.extend([f"  menuentry 'Debian with Linux {release}' $menuentry_id_option 'gnulinux-{release}-advanced-fixture' {{",
                            f"    linux /boot/vmlinuz-{release} root=UUID=test ro", "  }"])
            entries.extend([f"  menuentry 'Debian {release} recovery mode' $menuentry_id_option 'gnulinux-{release}-recovery-fixture' {{",
                            f"    linux /boot/vmlinuz-{release} root=UUID=test ro single", "  }"])
        m.write(self.paths.at("/boot/grub/grub.cfg"), 'if [ "${next_entry}" ]; then\n  set default="${next_entry}"\n'
                '  set next_entry=\n  save_env next_entry\nfi\n'
                "submenu 'Advanced options for Debian' $menuentry_id_option 'gnulinux-advanced-fixture' {\n" + "\n".join(entries) + "\n}\n")
        m.write(self.paths.at("/boot/grub/grubenv"), b"# GRUB environment block\nfixture")


class HostnameTests(Fixture):
    def test_restores_native_names_preserves_current_hosts_and_pretty(self):
        self.names("old-vps", "old-transient")
        source = self.restorer.capture("hostname")
        self.names("new-vps")
        m.write(self.paths.at("/etc/hosts"), self.paths.at("/etc/hosts").read_text("utf-8") + "203.0.113.5 business.example\n")
        before_calls = len(self.native.calls)
        plan = self.restorer.prepare("hostname", source)
        self.assertFalse(any("set-hostname" in command for command in self.native.calls[before_calls:]))
        self.assertIn("business.example", h._raw(plan.candidate["state"]["files"]["files"]["hosts"]).decode())
        result = self.restorer.apply("hostname", plan)
        self.assertTrue(self.restorer.verify("hostname", plan, result))
        self.assertEqual(self.native.names, {"static": "old-vps", "transient": "old-transient"})
        self.assertEqual(self.native.pretty, "保留的展示名称")
        self.assertIn("203.0.113.5 business.example", self.paths.at("/etc/hosts").read_text("utf-8"))

    def test_non_loopback_name_conflict_refuses_without_writes(self):
        self.names("old-vps")
        source = self.restorer.capture("hostname")
        self.names("new-vps")
        m.write(self.paths.at("/etc/hosts"), "203.0.113.3 old-vps\n")
        with self.assertRaises(ValueError):
            self.restorer.prepare("hostname", source)
        self.assertEqual(self.native.names["static"], "new-vps")

    def test_unset_static_can_restore_separate_transient(self):
        self.names("", "temporary-vps")
        source = self.restorer.capture("hostname")
        self.names("new-vps")
        plan = self.restorer.prepare("hostname", source)
        result = self.restorer.apply("hostname", plan)
        self.assertTrue(self.restorer.verify("hostname", plan, result))
        self.assertFalse(self.paths.at("/etc/hostname").exists())
        self.assertEqual(self.native.names["transient"], "temporary-vps")

    def test_wrong_host_identity_and_extra_payload_fields_refuse(self):
        source = self.restorer.capture("hostname")
        source["machine"]["root_ino"] += 1
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("hostname", source)
        source = self.restorer.capture("hostname")
        source["shell"] = "echo injected"
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("hostname", source)

    def test_native_command_does_not_erase_concurrent_hosts_addition(self):
        self.names("old-vps")
        source = self.restorer.capture("hostname")
        self.names("new-vps")
        plan = self.restorer.prepare("hostname", source)
        def concurrent(command):
            if command[1] == "--static":
                path = self.paths.at("/etc/hosts")
                m.write(path, path.read_text("utf-8") + "203.0.113.9 concurrent.example\n")
        self.native.after_hostname = concurrent
        with self.assertRaises(h.HostRestoreError):
            self.restorer.apply("hostname", plan)
        self.assertIn("concurrent.example", self.paths.at("/etc/hosts").read_text("utf-8"))


class TimezoneTests(Fixture):
    def test_native_timezone_uses_current_tzdata_and_preserves_clock_policy(self):
        source = self.restorer.capture("timezone-shanghai")
        self.native(["timedatectl", "set-timezone", "Asia/Shanghai"])
        m.write(self.paths.at("/etc/timezone"), "Asia/Shanghai\n")
        m.write(self.paths.at("/usr/share/zoneinfo/Etc/UTC"), b"TZif-current-database")
        plan = self.restorer.prepare("timezone-shanghai", source)
        result = self.restorer.apply("timezone-shanghai", plan)
        self.assertTrue(self.restorer.verify("timezone-shanghai", plan, result))
        self.assertEqual(self.native.zone, "Etc/UTC")
        self.assertEqual(self.paths.at("/etc/localtime").read_bytes(), b"TZif-current-database")
        self.assertEqual(self.native.clock, {"NTP": "yes", "LocalRTC": "no"})
        self.assertFalse(any("set-ntp" in command or "set-time" in command or "set-local-rtc" in command for command in self.native.calls))

    def test_zone_traversal_and_missing_tzdata_refuse(self):
        source = self.restorer.capture("timezone-shanghai")
        for invalid in ("../../etc/passwd", "Missing/Zone"):
            value = copy.deepcopy(source)
            value["state"]["zone"] = invalid
            with self.subTest(zone=invalid), self.assertRaises(h.HostRestoreError):
                self.restorer.prepare("timezone-shanghai", value)

    def test_concurrent_timezone_file_change_is_preserved(self):
        source = self.restorer.capture("timezone-shanghai")
        self.native(["timedatectl", "set-timezone", "Asia/Shanghai"])
        m.write(self.paths.at("/etc/timezone"), "Asia/Shanghai\n")
        plan = self.restorer.prepare("timezone-shanghai", source)
        self.native.after_timezone = lambda command: m.write(self.paths.at("/etc/timezone"), "Europe/Berlin\n")
        with self.assertRaises(h.HostRestoreError):
            self.restorer.apply("timezone-shanghai", plan)
        self.assertEqual(self.paths.at("/etc/timezone").read_text("utf-8"), "Europe/Berlin\n")

    def test_target_tzdata_update_after_prepare_stops_before_native_write(self):
        source = self.restorer.capture("timezone-shanghai")
        self.native(["timedatectl", "set-timezone", "Asia/Shanghai"])
        m.write(self.paths.at("/etc/timezone"), "Asia/Shanghai\n")
        plan = self.restorer.prepare("timezone-shanghai", source)
        m.write(self.paths.at("/usr/share/zoneinfo/Etc/UTC"), b"TZif-updated-after-approval")
        with self.assertRaises(h.HostRestoreError):
            self.restorer.apply("timezone-shanghai", plan)
        self.assertEqual(self.native.zone, "Asia/Shanghai")


class MissingTzdataTests(Fixture):
    """模拟无 tzdata 的最小 Debian；所有删除和写入仅限本测试临时根目录。"""
    def remove_tzdata(self, *, empty=False):
        root = self.paths.at("/usr/share/zoneinfo")
        self.assertTrue(root.resolve().is_relative_to(self.root.resolve()))
        shutil.rmtree(root)
        if empty:
            root.mkdir()
        return root

    def symlink(self, path, target, *, directory=False):
        try:
            path.symlink_to(target, target_is_directory=directory)
        except OSError as error:
            if os.name == "nt" and error.winerror == 1314:
                self.skipTest("Windows 当前权限不能创建符号链接；原生 Linux 应执行本边界测试")
            raise

    def assert_no_native_write(self):
        self.assertTrue(all(command[:2] == ["timedatectl", "show"] for command in self.native.calls))

    def test_absent_tzdata_captures_copied_localtime_as_audit_only(self):
        localtime = self.paths.at("/etc/localtime").read_bytes()
        self.remove_tzdata()
        source = self.restorer.capture("timezone-shanghai")
        self.assertEqual(source["state"]["audit_only_reason"], "tzdata-missing")
        self.assertEqual(source["state"]["zone"], "Etc/UTC")
        self.assertEqual(source["state"]["clock_policy"], self.native.clock)
        self.assertEqual(h._raw(source["state"]["files"]["files"]["localtime"]), localtime)
        self.assertFalse(h.payload_restorable("timezone-shanghai", source))
        self.assertIn("可继续原生 tzdata 安装", " ".join(h.capture_note("timezone-shanghai", source)))
        self.assert_no_native_write()

    def test_empty_tzdata_and_absent_localtime_are_audit_only(self):
        self.remove_tzdata(empty=True)
        self.paths.at("/etc/localtime").unlink()
        self.paths.at("/etc/timezone").unlink()
        source = self.restorer.capture("timezone-shanghai")
        self.assertEqual(source["state"]["files"]["files"],
                         {"localtime": {"kind": "absent"}, "timezone": {"kind": "absent"}})
        self.assertFalse(h.payload_restorable("timezone-shanghai", source))
        self.assert_no_native_write()

    def test_audit_source_cannot_become_restorable_after_native_install(self):
        self.remove_tzdata()
        source = self.restorer.capture("timezone-shanghai")
        m.write(self.paths.at("/usr/share/zoneinfo/Etc/UTC"), self.paths.at("/etc/localtime").read_bytes())
        self.assertFalse(h.payload_restorable("timezone-shanghai", source))
        with self.assertRaisesRegex(h.HostRestoreError, "仅供审计"):
            self.restorer.prepare("timezone-shanghai", source)
        self.assert_no_native_write()

    def test_normal_source_cannot_restore_into_current_missing_tzdata(self):
        source = self.restorer.capture("timezone-shanghai")
        self.remove_tzdata()
        with self.assertRaisesRegex(h.HostRestoreError, "请先完成原生安装"):
            self.restorer.prepare("timezone-shanghai", source)
        self.assert_no_native_write()

    def test_partial_tzdata_missing_current_zone_is_still_rejected(self):
        self.paths.at("/usr/share/zoneinfo/Etc/UTC").unlink()
        with self.assertRaisesRegex(h.HostRestoreError, "系统 tzdata 没有该时区"):
            self.restorer.capture("timezone-shanghai")
        self.assert_no_native_write()

    def test_corrupt_existing_zone_is_still_rejected(self):
        m.write(self.paths.at("/usr/share/zoneinfo/Etc/UTC"), b"damaged-zone-file")
        with self.assertRaisesRegex(h.HostRestoreError, "不是 TZif"):
            self.restorer.capture("timezone-shanghai")
        self.assert_no_native_write()

    def test_missing_tzdata_does_not_allow_invalid_native_zone_names(self):
        self.remove_tzdata()
        for invalid in ("", "../../etc/passwd", "/etc/localtime", "Etc/UTC\nexternal"):
            self.native.zone = invalid
            with self.subTest(zone=invalid), self.assertRaises(h.HostRestoreError):
                self.restorer.capture("timezone-shanghai")
        self.assert_no_native_write()

    def test_unknown_audit_marker_is_not_a_restorable_source(self):
        source = self.restorer.capture("timezone-shanghai")
        self.assertEqual(set(source["state"]), {"zone", "clock_policy", "files"})
        self.assertTrue(h.payload_restorable("timezone-shanghai", source))
        source["state"]["audit_only_reason"] = "unsupported"
        self.assertFalse(h.payload_restorable("timezone-shanghai", source))
        with self.assertRaisesRegex(h.HostRestoreError, "结构不兼容"):
            self.restorer.prepare("timezone-shanghai", source)
        self.assert_no_native_write()

    def test_explicit_dangling_localtime_links_are_audit_only(self):
        self.remove_tzdata()
        localtime = self.paths.at("/etc/localtime")
        targets = ("/usr/share/zoneinfo/Etc/UTC", "../usr/share/zoneinfo/Etc/UTC",
                   str(self.paths.at("/usr/share/zoneinfo/Etc/UTC")))
        for target in targets:
            localtime.unlink()
            self.symlink(localtime, target)
            source = self.restorer.capture("timezone-shanghai")
            self.assertEqual(source["state"]["files"]["files"]["localtime"],
                             {"kind": "symlink", "target": target})
            self.assertFalse(h.payload_restorable("timezone-shanghai", source))
        self.assert_no_native_write()

    def test_external_localtime_link_is_still_rejected(self):
        self.remove_tzdata()
        localtime = self.paths.at("/etc/localtime")
        localtime.unlink()
        self.symlink(localtime, self.paths.at("/etc/hosts"))
        with self.assertRaisesRegex(b.BackupError, "明确白名单"):
            self.restorer.capture("timezone-shanghai")
        self.assert_no_native_write()

    def test_linked_zoneinfo_directory_cannot_be_reported_as_missing(self):
        root = self.remove_tzdata()
        other = self.root / "untrusted-zoneinfo"
        other.mkdir()
        self.symlink(root, other, directory=True)
        with self.assertRaisesRegex(h.HostRestoreError, "不能判定为缺省"):
            self.restorer.capture("timezone-shanghai")
        self.assert_no_native_write()

    def test_non_directory_zoneinfo_cannot_be_reported_as_missing(self):
        root = self.remove_tzdata()
        m.write(root, b"unexpected-regular-file")
        with self.assertRaisesRegex(h.HostRestoreError, "不能判定为缺省"):
            self.restorer.capture("timezone-shanghai")
        self.assert_no_native_write()

    def test_tzdata_populated_during_capture_requires_new_audit(self):
        self.remove_tzdata(empty=True)
        def populate():
            m.write(self.paths.at("/usr/share/zoneinfo/Etc/UTC"), self.paths.at("/etc/localtime").read_bytes())
            return copy.deepcopy(self.native.clock)
        with patch.object(self.restorer, "_clock_policy", side_effect=populate):
            with self.assertRaisesRegex(h.HostRestoreError, "在审计捕获期间出现"):
                self.restorer.capture("timezone-shanghai")
        self.assert_no_native_write()


class NginxTests(Fixture):
    def test_restores_owned_ports_preserves_current_external_sni_and_business(self):
        self.nginx(m.Settings(domain="files.example.com", sni_backends={"old.example.com": "127.0.0.1:9000"}))
        source = self.restorer.capture("nginx")
        external = self.paths.main.parent / "business.conf"
        business = "server { listen 127.0.0.1:9443 ssl; server_name new.example.com; return 200 'KEEP'; }\n"
        m.write(external, business)
        self.nginx(m.Settings(domain="files.example.com", reality_port=2443,
                              sni_backends={"new.example.com": "127.0.0.1:9443"}), extra=external)
        main = self.paths.main.read_bytes()
        plan = self.restorer.prepare("nginx", source)
        result = self.restorer.apply("nginx", plan)
        self.assertTrue(self.restorer.verify("nginx", plan, result))
        self.assertEqual(m.read_json(self.paths.state)["settings"]["reality_port"], 1443)
        self.assertEqual(m.read_json(self.paths.state)["settings"]["sni_backends"], {"new.example.com": "127.0.0.1:9443"})
        self.assertEqual(self.paths.main.read_bytes(), main)
        self.assertEqual(external.read_text("utf-8"), business)
        self.assertTrue(m.read_json(self.paths.state)["unrelated_receipt"]["keep"])

    def test_syntax_failure_rolls_back_only_owned_files(self):
        self.nginx()
        source = self.restorer.capture("nginx")
        self.nginx(m.Settings(domain="files.example.com", reality_port=2443))
        plan = self.restorer.prepare("nginx", source)
        before = b.capture_files(self.restorer._paths("nginx"))
        self.native.fail_nginx_test_once = True
        with self.assertRaises(RuntimeError):
            self.restorer.apply("nginx", plan)
        self.assertEqual(b.capture_files(self.restorer._paths("nginx")), before)

    def test_unknown_managed_edit_refuses_without_overwrite(self):
        self.nginx()
        source = self.restorer.capture("nginx")
        m.write(self.paths.http, self.paths.http.read_text("utf-8") + "server { listen 8765; return 200; }\n")
        original = self.paths.http.read_bytes()
        with self.assertRaises(ValueError):
            self.restorer.prepare("nginx", source)
        self.assertEqual(self.paths.http.read_bytes(), original)

    def test_external_candidate_port_conflict_refuses(self):
        self.nginx()
        source = self.restorer.capture("nginx")
        external = self.paths.main.parent / "business.conf"
        m.write(external, "server { listen 443 ssl; server_name business.example.com; }\n")
        self.nginx(m.Settings(domain="files.example.com", https_port=444), extra=external)
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("nginx", source)
        self.assertFalse(any(command[0] == "apt-get" for command in self.native.calls))

    def test_stopped_nginx_is_not_started_or_enabled_by_restore(self):
        self.nginx()
        source = self.restorer.capture("nginx")
        self.nginx(m.Settings(domain="files.example.com", reality_port=2443))
        self.native.services["nginx"] = {"active": "inactive", "enabled": "disabled"}
        plan = self.restorer.prepare("nginx", source)
        result = self.restorer.apply("nginx", plan)
        self.assertTrue(self.restorer.verify("nginx", plan, result))
        self.assertFalse(any(command[0] == "systemctl" and command[1] in ("start", "enable", "reload") for command in self.native.calls))

    def test_initial_install_snapshot_is_audit_only(self):
        source = self.restorer.capture("nginx")
        self.assertFalse(h.payload_restorable("nginx", source))
        self.nginx()
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("nginx", source)

    def test_external_configuration_drift_invalidates_prepared_plan(self):
        external = self.paths.main.parent / "business.conf"
        m.write(external, "server { listen 127.0.0.1:9000; server_name business.example.com; return 200 'original'; }\n")
        self.nginx(extra=external)
        source = self.restorer.capture("nginx")
        self.nginx(m.Settings(domain="files.example.com", reality_port=2443), extra=external)
        plan = self.restorer.prepare("nginx", source)
        m.write(external, external.read_text("utf-8").replace("original", "concurrent"))
        before = self.paths.stream.read_bytes()
        with self.assertRaises(h.HostRestoreError):
            self.restorer.apply("nginx", plan)
        self.assertEqual(self.paths.stream.read_bytes(), before)
        self.assertIn("concurrent", external.read_text("utf-8"))

    def test_patch_and_state_unrelated_fields_are_preserved(self):
        self.nginx()
        source = self.restorer.capture("nginx")
        self.nginx(m.Settings(domain="files.example.com", reality_port=2443))
        m.save_json(self.paths.patch, {"custom": "keep", "tls": {"custom_tls": "keep", "reality": {"custom_reality": "keep"}}})
        plan = self.restorer.prepare("nginx", source)
        patch_ = h._json(h._raw(plan.candidate["state"]["files"]["files"]["patch"]))
        self.assertEqual(patch_["custom"], "keep")
        self.assertEqual(patch_["tls"]["custom_tls"], "keep")
        self.assertEqual(patch_["tls"]["reality"]["custom_reality"], "keep")

    def test_existing_but_unreferenced_managed_files_are_audit_only(self):
        self.nginx()
        source = self.restorer.capture("nginx")
        m.write(self.paths.main, "events {}\nhttp {}\nstream {}\n")
        orphan = self.restorer.capture("nginx")
        self.assertFalse(h.payload_restorable("nginx", orphan))
        before = self.paths.http.read_bytes()
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("nginx", source)
        self.assertEqual(self.paths.http.read_bytes(), before)

    def test_custom_native_configuration_source_refuses_default_file_restore(self):
        self.nginx()
        source = self.restorer.capture("nginx")
        for arguments in ("-c /etc/custom/nginx.conf", "-p /opt/nginx"):
            self.native.nginx_start_arguments = arguments
            before = self.paths.http.read_bytes()
            with self.subTest(arguments=arguments), self.assertRaises(h.HostRestoreError):
                self.restorer.prepare("nginx", source)
            self.assertEqual(self.paths.http.read_bytes(), before)

    def test_native_start_arguments_drift_rejects_prepared_plan(self):
        self.nginx()
        source = self.restorer.capture("nginx")
        self.nginx(m.Settings(domain="files.example.com", reality_port=2443))
        plan = self.restorer.prepare("nginx", source)
        before = self.paths.stream.read_bytes()
        self.native.nginx_start_arguments = "-g daemon on; master_process on; worker_processes 2;"
        with self.assertRaises(h.HostRestoreError):
            self.restorer.apply("nginx", plan)
        self.assertEqual(self.paths.stream.read_bytes(), before)


class SiteTests(Fixture):
    def test_restores_service_state_without_restoring_old_credentials(self):
        self.site()
        self.native.services["openlist-lite"] = {"active": "inactive", "enabled": "disabled"}
        source = self.restorer.capture("site")
        value = m.read_json(self.config)
        value.update(username="new-admin", password_hash="new-secret")
        m.save_json(self.config, value)
        self.native.services["openlist-lite"] = {"active": "active", "enabled": "enabled"}
        plan = self.restorer.prepare("site", source)
        result = self.restorer.apply("site", plan)
        self.assertTrue(self.restorer.verify("site", plan, result))
        self.assertEqual(m.read_json(self.config)["username"], "new-admin")
        self.assertEqual(m.read_json(self.config)["password_hash"], "new-secret")
        self.assertEqual(self.native.services["openlist-lite"], {"active": "inactive", "enabled": "disabled"})

    def test_program_change_refuses_binary_or_unit_replay(self):
        self.site()
        source = self.restorer.capture("site")
        m.write(self.paths.at("/opt/openlist-lite/openlist-lite"), b"\x7fELF-new-version")
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("site", source)
        self.assertFalse(any(command[0] in ("bash", "sh") for command in self.native.calls))

    def test_port_restore_without_nginx_patches_only_current_listen(self):
        self.site()
        source = self.restorer.capture("site")
        value = m.read_json(self.config)
        value["listen"], value["username"] = "127.0.0.1:5255", "new-admin"
        m.save_json(self.config, value)
        plan = self.restorer.prepare("site", source)
        result = self.restorer.apply("site", plan)
        self.assertTrue(self.restorer.verify("site", plan, result))
        self.assertEqual(m.read_json(self.config)["listen"], "127.0.0.1:5244")
        self.assertEqual(m.read_json(self.config)["username"], "new-admin")

    def test_initial_site_restore_is_audit_only(self):
        source = self.restorer.capture("site")
        self.assertFalse(h.payload_restorable("site", source))
        self.site()
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("site", source)


class CertificateTests(Fixture):
    def set_certificates(self, suffix):
        m.write(self.paths.cert, "CERTIFICATE-" + suffix)
        m.write(self.paths.key, "PRIVATE-KEY-" + suffix, 0o600)

    @unittest.skipIf(os.name == "nt", "Windows chmod 不能表达完整 0600；真实私钥权限核验需 Linux")
    def test_certificate_restore_preserves_acme_and_service_state(self):
        self.nginx()
        self.set_certificates("old")
        source = self.restorer.capture("acme")
        self.set_certificates("new")
        m.write(self.paths.acme_home / "account.conf", "TOKEN=private-acme-token\n", 0o600)
        account = (self.paths.acme_home / "account.conf").read_bytes()
        with patch.object(h.ssl, "SSLContext") as context:
            plan = self.restorer.prepare("acme", source)
            result = self.restorer.apply("acme", plan)
            context.return_value.load_cert_chain.assert_called_once()
        self.assertTrue(self.restorer.verify("acme", plan, result))
        self.assertEqual(self.paths.cert.read_text("utf-8"), "CERTIFICATE-old")
        self.assertEqual((self.paths.acme_home / "account.conf").read_bytes(), account)
        self.assertFalse(any(command[0] in ("sh", "bash", "crontab") for command in self.native.calls))

    def test_private_key_permissions_are_always_0600_in_candidate(self):
        self.nginx()
        self.set_certificates("old")
        source = self.restorer.capture("acme")
        self.set_certificates("new")
        with patch.object(h.ssl, "SSLContext"):
            plan = self.restorer.prepare("acme", source)
        self.assertEqual(plan.candidate["state"]["files"]["files"]["key"]["mode"], 0o600)
        self.assertNotIn("PRIVATE-KEY", " ".join(plan.summary))

    def test_invalid_pem_private_material_is_not_echoed(self):
        self.nginx()
        self.set_certificates("private-test-content")
        source = self.restorer.capture("acme")
        with self.assertRaises(h.HostRestoreError) as error:
            self.restorer.prepare("acme", source)
        self.assertNotIn("private-test-content", str(error.exception))

    def test_expired_or_wrong_hostname_refuses_before_write(self):
        self.nginx()
        self.set_certificates("old")
        source = self.restorer.capture("acme")
        self.set_certificates("new")
        self.native.fail_openssl = True
        with patch.object(h.ssl, "SSLContext"), self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("acme", source)
        self.assertEqual(self.paths.cert.read_text("utf-8"), "CERTIFICATE-new")

    def test_first_certificate_snapshot_is_audit_only(self):
        source = self.restorer.capture("acme")
        self.assertFalse(h.payload_restorable("acme", source))
        self.nginx()
        self.set_certificates("new")
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("acme", source)


class KernelTests(Fixture):
    def test_selects_existing_old_kernel_without_deleting_or_rebooting(self):
        self.kernel()
        source = self.restorer.capture("kernel-upgrade")
        self.kernel(add_new=True)
        self.native.kernel = "6.1.0-11-amd64"
        plan = self.restorer.prepare("kernel-upgrade", source)
        result = self.restorer.apply("kernel-upgrade", plan)
        self.assertTrue(self.restorer.verify("kernel-upgrade", plan, result))
        self.assertEqual(self.native.kernel, "6.1.0-11-amd64")
        self.assertIn("6.1.0-10-amd64", self.native.grub_env["next_entry"])
        self.assertEqual(self.native.grub_env["saved_entry"], "existing-persistent-selection")
        self.assertEqual(len(self.native.packages), 2)
        self.assertFalse(any(command[0] in ("reboot", "shutdown", "apt-get") for command in self.native.calls))

    def test_missing_old_package_refuses_instead_of_metadata_restore(self):
        self.kernel()
        source = self.restorer.capture("kernel-upgrade")
        self.native.packages = [("linux-image-6.1.0-11-amd64", "6.1.40-1", "amd64")]
        self.native.kernel = "6.1.0-11-amd64"
        self.kernel()
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("kernel-upgrade", source)
        self.assertNotIn("next_entry", self.native.grub_env)

    def test_existing_next_boot_plan_and_lvm_are_preserved(self):
        self.kernel()
        source = self.restorer.capture("kernel-upgrade")
        self.native.grub_env["next_entry"] = "other-maintenance-plan"
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("kernel-upgrade", source)
        self.assertEqual(self.native.grub_env["next_entry"], "other-maintenance-plan")
        self.native.grub_env.pop("next_entry")
        self.native.mount = "ext4 /dev/mapper/root"
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("kernel-upgrade", source)

    def test_probe_detected_storage_abstraction_is_rejected(self):
        self.kernel()
        source = self.restorer.capture("kernel-upgrade")
        self.native.grub_abstraction = "lvm"
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("kernel-upgrade", source)
        self.assertNotIn("next_entry", self.native.grub_env)

    def test_unresolved_historical_boot_target_is_audit_only(self):
        self.kernel()
        self.native.grub_env["next_entry"] = "unknown-menu"
        source = self.restorer.capture("kernel-upgrade")
        self.assertFalse(h.payload_restorable("kernel-upgrade", source))
        self.native.grub_env.pop("next_entry")
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("kernel-upgrade", source)

    def test_boot_environment_mount_change_after_prepare_stops_before_write(self):
        self.kernel()
        source = self.restorer.capture("kernel-upgrade")
        plan = self.restorer.prepare("kernel-upgrade", source)
        self.native.mount = "ext4 /dev/vdb1"
        with self.assertRaises(h.HostRestoreError):
            self.restorer.apply("kernel-upgrade", plan)
        self.assertNotIn("next_entry", self.native.grub_env)

    def test_kernel_cleanup_is_explicit_audit_only(self):
        self.kernel()
        source = self.restorer.capture("kernel-cleanup")
        self.assertFalse(h.payload_restorable("kernel-cleanup", source))
        with self.assertRaises(h.HostRestoreError):
            self.restorer.prepare("kernel-cleanup", source)


class CoordinatorTests(Fixture):
    def test_confirm_drift_rejects_before_creating_restore_backup(self):
        source = self.restorer.capture("hostname")
        self.names("changed-name")
        store = b.BackupStore(self.paths.at("/var/lib/reality-site/backup-history"))
        record = store.finish(store.create("hostname", source, summary="原生主机名"))["record"]
        registry = b.FeatureRegistry()
        h.register_handlers(registry, self.deployment, m)
        coordinator = b.RestoreCoordinator(store, registry)
        prepared = coordinator.prepare(record.ref)
        self.names("concurrent-name")
        with self.assertRaises(b.BackupError):
            coordinator.restore(prepared, approved=True)
        self.assertEqual(len(store.list("hostname")), 1)
        self.assertEqual(self.native.names["static"], "concurrent-name")

    def test_cancelled_confirmation_performs_no_mutation_or_backup(self):
        source = self.restorer.capture("hostname")
        self.names("changed-name")
        store = b.BackupStore(self.paths.at("/var/lib/reality-site/backup-history"))
        record = store.finish(store.create("hostname", source, summary="原生主机名"))["record"]
        registry = b.FeatureRegistry()
        h.register_handlers(registry, self.deployment, m)
        coordinator = b.RestoreCoordinator(store, registry)
        prepared = coordinator.prepare(record.ref)
        for approval in (False, "y", "n", "CONFIRM", None):
            self.assertEqual(coordinator.restore(prepared, approved=approval)["status"], "cancelled")
        self.assertEqual(len(store.list("hostname")), 1)
        self.assertEqual(self.native.names["static"], "changed-name")


if __name__ == "__main__":
    unittest.main()
