#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""IPv6 分配隔离回归：临时 root + 严格假原生命令，不接触真实接口或 VPS。"""
from contextlib import nullcontext
import copy
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


b = load("ipv6_address_backup_test", "backup-restore.py")
g = load("ipv6_address_test_module", "ipv6-address.py")
g.BACKUP_MODULE = b
FEATURES = tuple(b.FEATURES) + (() if any(row.key == g.FEATURE for row in b.FEATURES) else (
    b.Feature(g.FEATURE, "分配 IPv6", ("21",)),))
PREFIX = "2001:db8:1234:5678::/64"
SECOND_PREFIX = "2001:db8:abcd:1::/64"
MAIN = "2001:db8:1234:5678::2"
NEW = "2001:db8:1234:5678::100"
OTHER = "2001:db8:abcd:1::100"
ORIGINAL = ("# 保留所有原始配置与中文注释\n"
            "auto lo\niface lo inet loopback\n\n"
            "auto eth0\niface eth0 inet dhcp\n    metric 20\n\n"
            "iface eth0 inet6 static\n"
            "    address 2001:db8:1234:5678::2/64\n"
            "    gateway fe80::1\n    mtu 1500\n"
            "    post-up echo keep-original-hook\n")


class Paths:
    def __init__(self, root):
        self.root = Path(root)
        self.backups = self.at("/var/lib/reality-site/backups")

    def at(self, value):
        return self.root.joinpath(*value.strip("/").split("/"))


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    path.chmod(0o600 if path.name.endswith(".json") else 0o644)


def info(address, prefix=128, **extra):
    return {"family": "inet6", "local": address, "prefixlen": prefix,
            "scope": "link" if address.startswith("fe80:") else "global",
            "flags": [], "preferred_life_time": "forever", **extra}


class NativeModel:
    """只接受列出的 argv；所有地址、路由、HTTP 回执都保存在 Python 内存中。"""
    def __init__(self):
        self.devices = [{"ifname": "eth0", "ifindex": 2, "mtu": 1500,
            "operstate": "UP", "address": "02:00:00:00:00:01",
            "addr_info": [info(MAIN, 64), info("fe80::10", 64)]}]
        self.base_routes = [{"dst": "default", "gateway": "fe80::1", "dev": "eth0",
            "protocol": "ra", "metric": 1024, "expires": 1200},
            {"dst": PREFIX, "dev": "eth0", "protocol": "kernel", "metric": 256}]
        self.services = {"networking.service": "active", "systemd-networkd.service": "inactive",
                         "NetworkManager.service": "inactive"}
        self.names = ["lo", "eth0"]
        self.auto_names = ["lo", "eth0"]
        self.startup = "{ path=/sbin/ifup ; argv[]=/sbin/ifup -a --read-environment ; ignore_errors=no ; }"
        self.events = []
        self.calls = []
        self.probe_fail = False
        self.route_fail = False
        self.dad_mode = "preferred"
        self.after_probe = None
        self.before_mutation = None
        self.after_mutation = None
        self.unknown = None
        self.hook_listed = True

    def row(self, interface="eth0"):
        return next(row for row in self.devices if row["ifname"] == interface)

    def extra_interface(self, address=OTHER, prefix=64):
        self.devices.append({"ifname": "eth1", "ifindex": 3, "mtu": 1500,
            "operstate": "UP", "address": "02:00:00:00:00:02",
            "addr_info": [info(address, prefix)]})
        self.names.append("eth1")

    def routes(self):
        routes = copy.deepcopy(self.base_routes)
        routes += [{"dst": item["local"], "dev": device["ifname"], "protocol": "kernel", "metric": 256}
                   for device in self.devices for item in device["addr_info"] if item["prefixlen"] == 128]
        return routes

    def __call__(self, argv, **kwargs):
        argv = list(argv)
        self.calls.append((argv, dict(kwargs)))
        result = lambda code=0, body="": subprocess.CompletedProcess(argv, code, body, "simulated")
        if argv[:2] == ["systemctl", "is-active"] and len(argv) == 3 and argv[2] in self.services:
            value = self.services[argv[2]]
            return result(0 if value == "active" else 3, value + "\n")
        if argv == ["ifquery", "--list"]:
            return result(body="\n".join(self.names) + "\n")
        if argv == ["ifquery", "--list", "--allow=auto"]:
            return result(body="\n".join(self.auto_names) + "\n")
        if argv in (["ifup", "--version"], ["ifquery", "--version"]):
            return result(body=argv[0] + " version 0.8.44\n")
        if argv == ["systemctl", "show", "networking.service", "--property=ExecStart", "--value"]:
            return result(body=self.startup)
        if argv == ["run-parts", "--test", "/etc/network/if-up.d"]:
            return result(body=g.HOOK + "\n" if self.paths.at(g.HOOK).exists() and self.hook_listed else "")
        if argv == ["ip", "-j", "-6", "address", "show"]:
            return result(body=json.dumps(copy.deepcopy(self.devices)))
        if argv[:5] == ["ip", "-j", "-6", "address", "show"] and len(argv) == 7 and argv[5] == "dev":
            return result(body=json.dumps([copy.deepcopy(row) for row in self.devices if row["ifname"] == argv[6]]))
        if argv == ["ip", "-j", "-6", "route", "show", "table", "main"]:
            return result(body=json.dumps(self.routes()))
        if argv[:5] == ["ip", "-j", "-6", "route", "get"] and len(argv) == 8 and argv[6] == "from":
            owner = next(device["ifname"] for device in self.devices if any(row["local"] == argv[7] for row in device["addr_info"]))
            return result(body=json.dumps([{"dev": "unknown-route" if self.route_fail else owner, "dst": argv[5]}]))
        if argv[:3] == ["ip", "-6", "address"] and len(argv) == 7 and argv[3] in ("add", "del") and argv[5] == "dev":
            action, address, interface = argv[3], argv[4].removesuffix("/128"), argv[6]
            if argv[4] != str(ipaddress.IPv6Address(address)) + "/128":
                raise AssertionError("模拟原生命令只允许规范 /128")
            if self.before_mutation:
                self.before_mutation(action, address)
            rows = self.row(interface)["addr_info"]
            matching = [row for row in rows if row["local"] == address]
            if (action == "add" and matching) or (action == "del" and not matching):
                return result(2)
            if action == "add":
                row = info(address)
                if self.dad_mode != "preferred":
                    row["flags"] = [self.dad_mode]
                rows.append(row)
            else:
                rows.remove(matching[0])
            self.events.append((action, address))
            if self.after_mutation:
                self.after_mutation(action, address)
            if self.unknown == action:
                return result(2)
            return result()
        if argv[:2] == ["curl", "-q"]:
            address = argv[argv.index("--interface") + 1]
            allowed = ["curl", "-q", "-6", "--noproxy", "*", "--interface", address,
                "--connect-timeout", "5", "--max-time", "12", "--output", os.devnull,
                "--write-out", "%{http_code}\t%{local_ip}\t%{remote_ip}\t%{ssl_verify_result}", argv[-1]]
            if argv != allowed or argv[-1] not in [value[1] for value in g.PROBES]:
                raise AssertionError("拒绝未模拟的 HTTPS 命令")
            if self.after_probe:
                self.after_probe()
                self.after_probe = None
            return result(7 if self.probe_fail else 0,
                          "200\t" + address + "\t2606:4700:4700::1111\t0")
        raise AssertionError("测试拒绝未知原生命令：" + repr(argv))


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="ipv6-allocation-mock-")
        self.addCleanup(self.temporary.cleanup)
        self.paths = Paths(self.temporary.name)
        self.source = self.paths.at("/etc/network/interfaces")
        write(self.source, ORIGINAL)
        write(self.paths.at("/etc/machine-id"), "0123456789abcdef0123456789abcdef\n")
        write(self.paths.at("/proc/sys/kernel/random/boot_id"), "00000000-0000-4000-8000-000000000001\n")
        self.model = NativeModel()
        self.model.paths = self.paths
        self.prompts, self.messages, self.answers = [], [], []
        self.confirmed = []
        def ask(prompt, default=""):
            self.prompts.append((prompt, default))
            return self.answers.pop(0) if self.answers else default
        def confirm(prompt):
            self.confirmed.append(prompt)
            return self.answers.pop(0) if self.answers else False
        self.host = SimpleNamespace(say=self.messages.append, ask=ask, confirm_yes_no=confirm)
        self.store = b.BackupStore(self.paths.at("/var/lib/reality-site/backup-history"),
            features=FEATURES, native_root=self.paths.backups, strict_permissions=False, protector=lambda: set())
        original_create = self.store.create
        def create(*args, **kwargs):
            self.model.events.append(("backup", args[0]))
            return original_create(*args, **kwargs)
        self.store.create = create
        self.deployment = SimpleNamespace(paths=self.paths, run=self.model)
        self.tick = 0
        def sleep(value):
            self.tick += value
        self.manager = g.IPv6AddressManager(self.deployment, self.host, backup_store=self.store,
            native_guard=lambda: None, monotonic=lambda: self.tick, sleep=sleep, random_bits=lambda bits: 0x100)
        self.manager.lock = nullcontext

    def history(self):
        return self.store.list(g.FEATURE) if self.store.root.exists() else []

    def plan(self, additions=None):
        return self.manager.prepare("eth0", PREFIX, additions=additions or [NEW])

    def apply(self, additions=None):
        return self.manager.apply(self.plan(additions), approved=True)

    def active(self, interface="eth0"):
        return {row["local"] for row in self.model.row(interface)["addr_info"]}

    def snapshot(self):
        return {str(path.relative_to(self.paths.root)): path.read_bytes()
                for path in self.paths.root.rglob("*") if path.is_file()}


class DetectionTests(Fixture):
    def test_unique_scope_is_automatic_without_interface_prompt(self):
        self.assertEqual(self.manager.choose_scope(), ("eth0", PREFIX))
        self.assertFalse(self.prompts)
        self.assertTrue(any("自动读取" in message for message in self.messages))

    def test_multiple_equal_priority_scopes_prompt_one_selection(self):
        self.model.extra_interface()
        self.model.base_routes.append({"dst": "default", "dev": "eth1", "gateway": "fe80::2", "metric": 1024})
        self.answers.append("2")
        self.assertEqual(self.manager.choose_scope(), ("eth1", SECOND_PREFIX))
        self.assertEqual(len(self.prompts), 1)

    def test_only_128_does_not_imply_assigned_64(self):
        self.model.row()["addr_info"][0]["prefixlen"] = 128
        self.answers.append(PREFIX)
        self.assertEqual(self.manager.choose_scope(), ("eth0", PREFIX))
        self.assertIn("服务商明确分配", self.prompts[0][0])

    def test_tentative_deprecated_temporary_candidates_are_not_preferred(self):
        for flags in (["tentative"], ["dadfailed"], ["deprecated"]):
            self.model.row()["addr_info"][0]["flags"] = flags
            self.answers.append(PREFIX)
            self.assertEqual(self.manager.choose_scope(), ("eth0", PREFIX))
        self.assertEqual(len(self.prompts), 3)

    def test_default_route_remaining_lifetime_is_not_cas_change(self):
        plan = self.plan()
        self.model.base_routes[0]["expires"] -= 1
        self.manager.assert_current(plan)

    def test_boot_proc_zero_stat_size_is_supported_separately(self):
        real_fstat = os.fstat
        def virtual_stat(fd):
            row = real_fstat(fd)
            if row.st_ino == self.paths.at("/proc/sys/kernel/random/boot_id").stat().st_ino:
                values = list(row)
                values[6] = 0
                return os.stat_result(values)
            return row
        with patch.object(g.os, "fstat", side_effect=virtual_stat):
            self.assertEqual(self.manager.boot_id(), "00000000-0000-4000-8000-000000000001")

    def test_invalid_boot_uuid_refuses_before_mutation(self):
        write(self.paths.at("/proc/sys/kernel/random/boot_id"), "bad UUID\n")
        with self.assertRaises(g.IPv6AddressError):
            self.plan()
        self.assertFalse(self.history())


class AddressTests(Fixture):
    def test_complete_and_suffix_addresses_are_canonical(self):
        self.assertEqual(g.address_value("::100", PREFIX), NEW)
        self.assertEqual(g.address_value("2001:db8:1234:5678::0100", PREFIX), NEW)
        self.assertEqual(g.requested_addresses(PREFIX, "::100", 2, set()), [NEW, NEW[:-3] + "101"])

    def test_invalid_prefix_address_and_reserved_anycast_ranges(self):
        for prefix in ("2001:db8:1234:5678::2/64", "2001:db8:1234::/48", "fd00::/64", "::/64"):
            with self.subTest(prefix=prefix), self.assertRaises(g.IPv6AddressError):
                g.prefix_value(prefix)
        for suffix in ("::", "::ffff:ffff:ffff:ff80", "::ffff:ffff:ffff:ffff",
                       "::fdff:ffff:ffff:ff80", "::fdff:ffff:ffff:ffff", "::100/128", "::100%eth0"):
            with self.subTest(suffix=suffix), self.assertRaises(g.IPv6AddressError):
                g.address_value(suffix, PREFIX)
        self.assertEqual(g.address_value("::fdff:ffff:ffff:ff7f", PREFIX), "2001:db8:1234:5678:fdff:ffff:ffff:ff7f")

    def test_random_generation_skips_reserved_and_occupied(self):
        values = iter((0, g.EUI64_ANYCAST_START, (1 << 64) - 1, 2, 0x100, 0x101))
        self.assertEqual(g.requested_addresses(PREFIX, "", 2, {MAIN}, random_bits=lambda count: next(values)),
                         [NEW, NEW[:-3] + "101"])

    def test_batch_and_documentation_production_limits(self):
        for count in (0, 33, True):
            with self.assertRaises(g.IPv6AddressError):
                g.requested_addresses(PREFIX, "::100", count, set())
        with self.assertRaises(g.IPv6AddressError):
            g.address_value(NEW, PREFIX, allow_documentation=False)

    def test_selected_or_other_interface_existing_address_refuses(self):
        self.model.row()["addr_info"].append(info(NEW))
        with self.assertRaises(g.IPv6AddressError):
            self.plan()
        self.model.row()["addr_info"].pop()
        self.model.extra_interface(NEW, 128)
        with self.assertRaises(g.IPv6AddressError):
            self.plan()
        self.assertFalse(self.history())
        self.assertNotIn(("add", NEW), self.model.events)

    def test_total_cap_counts_other_prefix_same_interface(self):
        self.apply([NEW])
        other_plan = self.manager.prepare("eth0", SECOND_PREFIX, additions=[OTHER])
        self.manager.apply(other_plan, approved=True)
        with patch.object(g, "MAX_MANAGED", 2), self.assertRaises(g.IPv6AddressError):
            self.plan([NEW[:-3] + "101"])


class SourceTests(Fixture):
    def test_actual_source_directory_ignores_dot_filenames(self):
        write(self.source, "auto lo\niface lo inet loopback\nsource-directory /etc/network/interfaces.d\n")
        write(self.paths.at("/etc/network/interfaces.d/eth0"), ORIGINAL.split("auto eth0", 1)[1].join(("auto eth0", "")))
        write(self.paths.at("/etc/network/interfaces.d/unused.cfg"), "iface eth0 inet6 manual\n")
        plan = self.plan()
        self.assertEqual(plan.before["scope"]["iface_source"], "/etc/network/interfaces.d/eth0")
        self.assertEqual(plan.before["scope"]["source"], g.HOOK)
        self.assertNotIn("/etc/network/interfaces.d/unused.cfg", plan.sources)

    def test_wildcard_source_honors_dot_filename(self):
        write(self.source, "source /etc/network/interfaces.d/*\n")
        write(self.paths.at("/etc/network/interfaces.d/eth0.cfg"), ORIGINAL)
        self.assertEqual(self.plan().before["scope"]["iface_source"], "/etc/network/interfaces.d/eth0.cfg")

    def test_loop_duplicate_unknown_generated_and_multiple_stanzas_refuse(self):
        for text in ("source /etc/network/interfaces\n", ORIGINAL + "source /etc/network/interfaces\n",
                     "source /etc/network/interfaces.d/*\nsource /etc/network/interfaces.d/*\n",
                     ORIGINAL + "\niface eth0 inet6 manual\n"):
            with self.subTest(text=text[:35]):
                write(self.source, text)
                if "interfaces.d" in text:
                    write(self.paths.at("/etc/network/interfaces.d/eth0"), ORIGINAL)
                with self.assertRaises(g.IPv6AddressError):
                    self.plan()
        self.assertFalse(self.history())

    def test_active_networkd_or_netplan_refuses_actual_source_guess(self):
        self.model.services["systemd-networkd.service"] = "active"
        with self.assertRaises(g.IPv6AddressError):
            self.plan()
        self.model.services["systemd-networkd.service"] = "inactive"
        write(self.paths.at("/etc/netplan/50-cloud-init.yaml"), "network: {}\n")
        with self.assertRaises(g.IPv6AddressError):
            self.plan()

    def test_tampered_managed_commands_are_never_executed(self):
        self.apply()
        write(self.manager.hook, self.manager.hook.read_text("utf-8").replace("exit 0\n", "touch /tmp/unsafe\nexit 0\n", 1))
        with self.assertRaises(g.IPv6AddressError):
            self.plan([NEW[:-3] + "101"])
        self.assertFalse(any("unsafe" in " ".join(argv) for argv, _ in self.model.calls))

    def test_cloud_init_actual_source_is_read_only_and_hook_is_persistent_source(self):
        generated = "# Generated by cloud-init\n" + ORIGINAL
        write(self.source, "source /etc/network/interfaces.d/*\n")
        source = self.paths.at("/etc/network/interfaces.d/50-cloud-init")
        write(source, generated)
        plan = self.plan()
        self.manager.apply(plan, approved=True)
        self.assertEqual(source.read_text("utf-8"), generated)
        self.assertEqual(self.source.read_text("utf-8"), "source /etc/network/interfaces.d/*\n")
        self.assertEqual(plan.before["scope"]["iface_source"], "/etc/network/interfaces.d/50-cloud-init")
        self.assertEqual(plan.before["scope"]["source"], g.HOOK)
        self.assertIn(NEW, self.manager.hook.read_text("utf-8"))

    def test_no_scripts_continuation_mapping_rename_or_inline_comment_refuse(self):
        for prefix in ("no-scripts eth0\n", "no-scripts lo " + chr(92) + "\n eth*\n",
                       "# ambiguous comment " + chr(92) + "\nno-scripts eth0\n",
                       "mapping eth*\n    script /bin/true\n", "rename eth0=wan0\n", "auto eth0 # invalid inline comment\n"):
            with self.subTest(prefix=prefix):
                write(self.source, prefix + ORIGINAL)
                with self.assertRaises(g.IPv6AddressError):
                    self.plan()
        self.assertFalse(self.history())

    def test_inactive_auto_or_custom_ifup_startup_refuses_persistence(self):
        self.model.auto_names = ["lo"]
        with self.assertRaises(g.IPv6AddressError):
            self.plan()
        self.model.auto_names = ["lo", "eth0"]
        for startup in ("{ path=/bin/sh ; argv[]=/bin/sh -c ifup -a ; }",
                        "{ path=/sbin/ifup ; argv[]=/sbin/ifup -a --no-scripts ; }",
                        "{ path=/sbin/ifup ; argv[]=/sbin/ifup -a -i /tmp/unknown ; }"):
            self.model.startup = startup
            with self.assertRaises(g.IPv6AddressError):
                self.plan()

    def test_unknown_ifupdown_implementation_refuses_hook_template(self):
        real_run = self.manager.run
        def changed(argv, **kwargs):
            if argv == ["ifup", "--version"]:
                return subprocess.CompletedProcess(argv, 0, "ifupdown2: version 3.0\n", "")
            return real_run(argv, **kwargs)
        self.manager.run = changed
        with self.assertRaises(g.IPv6AddressError):
            self.plan()
        self.assertFalse(self.history())

    def test_native_hooks_only_add_and_never_delete_or_replace(self):
        block = g.native_hook({"eth0": {"addresses": [NEW]}})
        self.assertNotIn("address replace", block)
        self.assertNotIn("pre-down", block)
        self.assertNotIn("address del", block)
        for required in ("address add", "scope", "temporary", "tentative", "split($4", "n==1 && good==1", "ADDRFAM", "PHASE", "MODE", g.LOCK):
            self.assertIn(required, block)


class TransactionTests(Fixture):
    def test_enter_or_no_confirmation_causes_no_writes_locks_or_backup(self):
        initial = self.snapshot()
        self.answers.extend(("1", "::100", False))
        result = self.manager.setup()
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(initial, self.snapshot())
        self.assertEqual(self.active(), {MAIN, "fe80::10"})
        self.assertFalse(self.history())
        self.assertFalse(self.paths.at(g.LOCK).exists())
        self.assertFalse(self.model.events)

    def test_success_preserves_primary_native_settings_and_backup_precedes_add(self):
        result = self.apply()
        self.assertTrue(result["verified"])
        self.assertFalse(result["reboot_verified"])
        self.assertFalse(result["external_inbound_verified"])
        current = self.source.read_text("utf-8")
        self.assertEqual(current, ORIGINAL)
        self.assertIn(NEW, self.manager.hook.read_text("utf-8"))
        self.assertEqual(self.active(), {MAIN, NEW, "fe80::10"})
        self.assertEqual(self.model.events[:2], [("backup", g.FEATURE), ("add", NEW)])
        self.assertEqual(self.history()[0].manifest["status"], "complete")
        self.assertFalse(any(argv[0] in ("sysctl", "ifdown") or
                             (argv[0] == "ifup" and argv != ["ifup", "--version"]) for argv, _ in self.model.calls))

    def test_run_parts_rejects_nonexecuted_hook_and_rolls_back(self):
        self.model.hook_listed = False
        with self.assertRaises(g.IPv6AddressError):
            self.apply()
        self.assertFalse(self.manager.hook.exists())
        self.assertFalse(self.manager.receipt.exists())
        self.assertEqual(self.active(), {MAIN, "fe80::10"})
        self.assertEqual(self.history()[0].manifest["status"], "failed")

    def test_foreign_fixed_hook_is_not_overwritten_or_claimed(self):
        write(self.manager.hook, "#!/bin/sh\n# external admin hook\nexit 0\n")
        self.manager.hook.chmod(0o700)
        initial = self.manager.hook.read_bytes()
        with self.assertRaises(g.IPv6AddressError):
            self.plan()
        self.assertEqual(self.manager.hook.read_bytes(), initial)
        self.assertFalse(self.history())

    def test_setup_requires_backup_module_and_store_only_after_confirmation(self):
        self.manager.store = None
        self.answers.extend(("1", "::100", True))
        with self.assertRaises(g.IPv6AddressError):
            self.manager.setup()
        self.assertEqual(self.active(), {MAIN, "fe80::10"})
        self.assertEqual(self.source.read_text("utf-8"), ORIGINAL)

    def test_dad_failure_and_timeout_rollback_without_disabling_dad(self):
        for mode in ("dadfailed", "tentative"):
            self.model.dad_mode = mode
            with self.assertRaises(g.IPv6AddressError):
                self.apply()
            self.assertEqual(self.active(), {MAIN, "fe80::10"})
            self.assertEqual(self.source.read_text("utf-8"), ORIGINAL)
            self.assertEqual(self.history()[0].manifest["status"], "failed")
        self.assertFalse(any("dad" in " ".join(argv).lower() for argv, _ in self.model.calls))

    def test_source_https_or_route_failure_rollback(self):
        self.model.probe_fail = True
        with self.assertRaises(g.IPv6AddressError):
            self.apply()
        self.assertEqual(self.active(), {MAIN, "fe80::10"})
        self.model.probe_fail, self.model.route_fail = False, True
        with self.assertRaises(g.IPv6AddressError):
            self.apply()
        self.assertEqual(self.active(), {MAIN, "fe80::10"})
        self.assertFalse(self.manager.receipt.exists())

    def test_source_or_receipt_readback_failure_after_replace_rolls_back_own_commit(self):
        real_read = g.read_file
        for target in (self.manager.hook, self.manager.receipt):
            failed = []
            def flaky(path, **kwargs):
                path = Path(path)
                if path == target and path.exists() and not failed and (target == self.manager.receipt or g.OWNER in path.read_text("utf-8")):
                    failed.append(True)
                    raise OSError("simulated one-time post-replace read failure")
                return real_read(path, **kwargs)
            with patch.object(g, "read_file", side_effect=flaky), self.assertRaises(OSError):
                self.apply()
            self.assertTrue(failed)
            self.assertEqual(self.active(), {MAIN, "fe80::10"})
            self.assertEqual(self.source.read_text("utf-8"), ORIGINAL)
            self.assertFalse(self.manager.hook.exists())
            self.assertFalse(self.manager.receipt.exists())
            self.assertEqual(self.history()[0].manifest["status"], "failed")

    def test_concurrent_admin_source_is_never_overwritten_on_failure(self):
        admin_text = ORIGINAL + "# admin edit during HTTPS\n"
        self.model.after_probe = lambda: write(self.source, admin_text)
        with self.assertRaises(g.IPv6AddressError):
            self.apply()
        self.assertEqual(self.source.read_text("utf-8"), admin_text)
        self.assertIn(NEW, self.active())
        self.assertEqual(self.history()[0].manifest["status"], "recovery_pending")
        self.assertNotIn(("del", NEW), self.model.events)

    def test_confirm_cas_rejects_global_address_and_route_change_without_backup(self):
        plan = self.plan()
        self.model.extra_interface(NEW, 128)
        with self.assertRaises(g.IPv6AddressError):
            self.manager.apply(plan, approved=True)
        self.assertFalse(self.history())
        self.model.devices.pop()
        self.model.base_routes[0]["gateway"] = "fe80::9"
        with self.assertRaises(g.IPv6AddressError):
            self.manager.apply(plan, approved=True)
        self.assertFalse(self.history())

    def test_other_interface_mutation_during_probe_stops_without_deleting_foreign(self):
        self.model.after_probe = lambda: self.model.extra_interface(NEW, 128)
        with self.assertRaises(g.IPv6AddressError):
            self.apply()
        self.assertIn(NEW, self.active("eth1"))
        self.assertIn(NEW, self.active("eth0"))
        self.assertEqual(self.history()[0].manifest["status"], "recovery_pending")

    def test_unknown_native_add_result_is_protected_not_claimed_or_deleted(self):
        self.model.unknown = "add"
        with self.assertRaises(g.IPv6AddressError):
            self.apply()
        self.assertIn(NEW, self.active())
        self.assertEqual(self.source.read_text("utf-8"), ORIGINAL)
        self.assertFalse(self.manager.receipt.exists())
        self.assertEqual(self.history()[0].manifest["status"], "recovery_pending")
        self.assertNotIn(("del", NEW), self.model.events)

    def test_pending_operation_blocks_next_confirmed_allocation_without_new_backup(self):
        self.model.unknown = "add"
        with self.assertRaises(g.IPv6AddressError):
            self.apply()
        self.model.unknown = None
        self.answers.extend(("1", "::101", True))
        with self.assertRaises(g.IPv6AddressError):
            self.manager.setup()
        self.assertEqual(len(self.history()), 1)
        self.assertNotIn(NEW[:-3] + "101", self.active())

    def test_concurrent_content_after_replace_remains_protected(self):
        real_replace = os.replace
        admin_text = "#!/bin/sh\n# concurrent content replaces own candidate\nexit 0\n"
        touched = []
        def replace(source, target):
            real_replace(source, target)
            if Path(target) == self.manager.hook and not touched:
                touched.append(True)
                write(self.manager.hook, admin_text)
        with patch.object(g.os, "replace", side_effect=replace), self.assertRaises(g.IPv6AddressError):
            self.apply()
        self.assertEqual(self.manager.hook.read_text("utf-8"), admin_text)
        self.assertEqual(self.source.read_text("utf-8"), ORIGINAL)
        self.assertEqual(self.history()[0].manifest["status"], "recovery_pending")


class RestoreTests(Fixture):
    def test_scoped_restore_keeps_other_prefix_and_foreign_addresses(self):
        before = self.plan().before
        self.apply()
        self.manager.apply(self.manager.prepare("eth0", SECOND_PREFIX, additions=[OTHER]), approved=True)
        foreign = NEW[:-3] + "200"
        self.model.row()["addr_info"].append(info(foreign))
        restore = self.manager.prepare("eth0", PREFIX, restore=before)
        result = self.manager.apply(restore, approved=True, operation="restore")
        self.assertTrue(result["verified"])
        self.assertEqual(self.active(), {MAIN, "fe80::10", OTHER, foreign})
        self.assertIn(OTHER, self.manager.hook.read_text("utf-8"))
        self.assertNotIn(NEW, self.manager.hook.read_text("utf-8"))
        self.assertNotIn(NEW, self.manager.receipt.read_text("utf-8"))

    def test_scoped_restore_keeps_managed_other_interface_hook_entries(self):
        before = self.plan().before
        self.apply()
        self.model.extra_interface("2001:db8:abcd:1::2", 64)
        self.model.auto_names.append("eth1")
        write(self.source, ORIGINAL + "\nauto eth1\niface eth1 inet6 manual\n")
        second = self.manager.prepare("eth1", SECOND_PREFIX, additions=[OTHER])
        self.manager.apply(second, approved=True)
        self.manager.apply(self.manager.prepare("eth0", PREFIX, restore=before), approved=True, operation="restore")
        self.assertIn(OTHER, self.active("eth1"))
        self.assertNotIn(NEW, self.active("eth0"))
        self.assertIn("ensure_address eth1 " + OTHER, self.manager.hook.read_text("utf-8"))
        self.assertNotIn("ensure_address eth0", self.manager.hook.read_text("utf-8"))

    def test_cross_machine_source_migration_and_arbitrary_payload_refuse(self):
        old = self.plan().before
        bad_machine = copy.deepcopy(old)
        bad_machine["machine"]["machine_id_sha256"] = "0" * 64
        bad_path = copy.deepcopy(old)
        bad_path["scope"]["source"] = "/etc/ssh/sshd_config"
        command = copy.deepcopy(old)
        command["command"] = "shutdown now"
        malformed = copy.deepcopy(old)
        malformed["managed"] = [{}]
        for payload in (bad_machine, bad_path, command, malformed):
            with self.subTest(payload=payload), self.assertRaises(g.IPv6AddressError):
                self.manager.prepare("eth0", PREFIX, restore=payload)
        write(self.source, "source /etc/network/interfaces.d/*\n")
        write(self.paths.at("/etc/network/interfaces.d/eth0"), ORIGINAL)
        with self.assertRaises(g.IPv6AddressError):
            self.manager.prepare("eth0", PREFIX, restore=old)
        self.assertFalse(self.history())

    def test_unknown_native_del_keeps_pending_without_resend(self):
        before = self.plan().before
        self.apply()
        self.model.unknown = "del"
        restore = self.manager.prepare("eth0", PREFIX, restore=before)
        with self.assertRaises(g.IPv6AddressError):
            self.manager.apply(restore, approved=True, operation="restore")
        self.assertNotIn(NEW, self.active())
        self.assertEqual(self.history()[0].manifest["status"], "recovery_pending")
        self.assertEqual([event for event in self.model.events if event == ("add", NEW)], [("add", NEW)])

    def test_last_hook_delete_readback_failure_restores_owned_files_and_address(self):
        before = self.plan().before
        self.apply()
        original_hook, original_receipt = self.manager.hook.read_bytes(), self.manager.receipt.read_bytes()
        restore = self.manager.prepare("eth0", PREFIX, restore=before)
        real_read = g.read_file
        failed = []
        def flaky(path, **kwargs):
            if Path(path) == self.manager.hook and not Path(path).exists() and not failed:
                failed.append(True)
                raise OSError("simulated delete commit readback failure")
            return real_read(path, **kwargs)
        with patch.object(g, "read_file", side_effect=flaky), self.assertRaises(OSError):
            self.manager.apply(restore, approved=True, operation="restore")
        self.assertTrue(failed)
        self.assertEqual(self.manager.hook.read_bytes(), original_hook)
        self.assertEqual(self.manager.receipt.read_bytes(), original_receipt)
        self.assertIn(NEW, self.active())
        self.assertEqual(self.history()[0].manifest["status"], "failed")

    def test_only_latest_five_completed_operations_remain(self):
        for suffix in range(0x100, 0x107):
            self.apply(["2001:db8:1234:5678::" + format(suffix, "x")])
        records = self.history()
        self.assertEqual(len(records), 5)
        self.assertTrue(all(row.manifest["status"] == "complete" for row in records))
        self.assertEqual(len(self.active()) - 2, 7)

    def test_restore_registry_uses_one_outer_backup_only(self):
        self.apply()
        selected = self.history()[0]
        registry = b.FeatureRegistry(FEATURES)
        with patch.object(g.IPv6AddressManager, "require_native", lambda manager: None), \
             patch.object(g.IPv6AddressManager, "lock", lambda manager: nullcontext()):
            g.register_handlers(registry, self.deployment, self.host)
            coordinator = b.RestoreCoordinator(self.store, registry)
            prepared = coordinator.prepare(selected.ref)
            before_records = len(self.history())
            result = coordinator.restore(prepared, approved=True)
        self.assertEqual(result["status"], "restored")
        self.assertEqual(len(self.history()), before_records + 1)
        self.assertNotIn(NEW, self.active())
        self.assertFalse(self.manager.hook.exists())
        self.assertFalse(self.manager.receipt.exists())


class MetadataTests(Fixture):
    def test_xattrs_preserved_and_unreadable_attributes_abort_before_replace(self):
        # Windows 没有 Linux xattr 接口：按 inode 模拟扩展属性，仍只操作临时文件。
        self.apply()
        values = {self.manager.hook.stat().st_ino: {"user.ipv6-test": b"keep-native-attribute"}}
        def key(path):
            return (os.fstat(path) if isinstance(path, int) else Path(path).stat()).st_ino
        def listing(path):
            return list(values.get(key(path), {}))
        def getting(path, name):
            return values[key(path)][name]
        def setting(path, name, value):
            values.setdefault(key(path), {})[name] = value
        def removing(path, name):
            values[key(path)].pop(name)
        with patch.object(g.os, "listxattr", side_effect=listing, create=True), \
             patch.object(g.os, "getxattr", side_effect=getting, create=True), \
             patch.object(g.os, "setxattr", side_effect=setting, create=True), \
             patch.object(g.os, "removexattr", side_effect=removing, create=True):
            self.apply([NEW[:-3] + "101"])
            self.assertEqual(values[self.manager.hook.stat().st_ino]["user.ipv6-test"], b"keep-native-attribute")
            initial = self.source.read_bytes()
            with patch.object(g.os, "getxattr", side_effect=OSError("simulated ACL read failure")):
                with self.assertRaises(OSError):
                    self.plan([NEW[:-3] + "101"])
            self.assertEqual(self.source.read_bytes(), initial)

    @unittest.skipUnless(os.name == "posix", "真实 Linux 权限断言；Windows 测试不伪装为宿主 root")
    def test_source_permissions_and_receipt_0600_are_preserved(self):
        self.source.chmod(0o640)
        self.apply()
        self.assertEqual(stat.S_IMODE(self.source.stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(self.manager.hook.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.manager.receipt.stat().st_mode), 0o600)

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "setxattr"), "真实 Linux xattr；Windows 使用显式模拟元数据")
    def test_real_linux_xattr_on_temporary_hook_survives_atomic_replace(self):
        self.apply()
        os.setxattr(self.manager.hook, "user.ipv6-isolated-test", b"native-kept")
        self.apply([NEW[:-3] + "101"])
        self.assertEqual(os.getxattr(self.manager.hook, "user.ipv6-isolated-test"), b"native-kept")


SHELL = shutil.which("sh") if os.name == "posix" else (str(Path("D:/Git/bin/bash.exe")) if Path("D:/Git/bin/bash.exe").exists() else None)


@unittest.skipUnless(SHELL, "原生 sh/Git Bash 不可用，shell 执行交由 Linux CI")
class NativeHookShellTests(Fixture):
    """运行固定 hook 的真实 shell/awk，但所有网络与运行锁命令替换为严格临时假后端。"""
    def script(self, initial=""):
        state = self.paths.at("/shell-state.txt")
        calls = self.paths.at("/shell-calls.txt")
        lockdir = self.paths.at("/run/reality-site")
        lockdir.mkdir(parents=True, exist_ok=True)
        write(state, initial)
        write(calls, "")
        state_arg, calls_arg = shlex.quote(state.as_posix()), shlex.quote(calls.as_posix())
        directory_arg = shlex.quote(lockdir.as_posix())
        prefix = ("#!/bin/sh\n"
            "mock_ip() {\n"
            "    if [ \"$*\" = '-o -6 address show' ]; then cat " + state_arg + "; return; fi\n"
            "    [ \"$*\" = '-6 address add " + NEW + "/128 dev eth0' ] || return 99\n"
            "    printf '%s\\n' '2: eth0 inet6 " + NEW + "/128 scope global valid_lft forever preferred_lft forever' >>" + state_arg + "\n"
            "    printf '%s\\n' 'add " + NEW + "' >>" + calls_arg + "\n"
            "}\n"
            "mock_mkdir() { [ \"$*\" = '-p " + lockdir.as_posix() + "' ]; }\n"
            "mock_stat() {\n"
            "    [ \"$1\" = '-c' ] || return 99\n"
            "    case \"$2\" in '%u:%a') [ \"$3\" = " + directory_arg + " ] && printf '0:700';;\n"
            "       '%u:%a:%h') [ \"$3\" = " + shlex.quote(self.paths.at(g.LOCK).as_posix()) + " ] && printf '0:600:1';;\n"
            "       *) return 99;; esac\n"
            "}\n"
            "mock_flock() { [ \"$*\" = '-w 10 9' ]; }\n")
        hook = g.native_hook({"eth0": {"addresses": [NEW]}})
        for original, replacement in (("/usr/sbin/ip", "mock_ip"), ("/usr/bin/mkdir", "mock_mkdir"),
                                      ("/usr/bin/stat", "mock_stat"), ("/usr/bin/flock", "mock_flock"),
                                      ("/run/reality-site", lockdir.as_posix())):
            hook = hook.replace(original, replacement)
        return prefix + hook, state, calls

    def run_hook(self, script, family="inet6", interface="eth0", mode="start", phase="post-up"):
        environment = {**os.environ, "IFACE": interface, "ADDRFAM": family, "MODE": mode, "PHASE": phase}
        result = subprocess.run([SHELL, "-s"], input=script, text=True, encoding="utf-8", capture_output=True,
                                env=environment, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_original_hook_has_shell_syntax_and_meta_unknown_events_do_not_touch_run(self):
        script = g.native_hook({"eth0": {"addresses": [NEW]}})
        syntax = subprocess.run([SHELL, "-n"], input=script, text=True, encoding="utf-8", capture_output=True, timeout=10)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        for family, interface, mode, phase in (("meta", "--all", "start", "post-up"),
                                                ("inet6", "unknown-iface", "start", "post-up"),
                                                ("inet6", "eth0", "stop", "post-down")):
            self.run_hook(script, family, interface, mode, phase)
        self.assertFalse(self.paths.at(g.LOCK).exists())

    def test_ipv4_and_ipv6_repeat_calls_add_exactly_once_in_mock_sandbox(self):
        script, state, calls = self.script()
        self.run_hook(script, "inet")
        self.run_hook(script, "inet6")
        self.assertEqual(calls.read_text("utf-8").splitlines(), ["add " + NEW])
        self.assertIn(NEW + "/128", state.read_text("utf-8"))

    def test_prefix_flags_or_other_interface_conflicts_never_add_or_break_primary(self):
        cases = [("eth0", 64, ""), ("eth1", 128, ""), ("eth0", 128, "dynamic"),
                 ("eth0", 128, "temporary"), ("eth0", 128, "tentative"), ("eth0", 128, "dadfailed")]
        for interface, prefix, flags in cases:
            with self.subTest(interface=interface, prefix=prefix, flags=flags):
                initial = "2: " + interface + " inet6 " + NEW + "/" + str(prefix) + " scope global " + flags + "\n"
                script, state, calls = self.script(initial)
                result = self.run_hook(script)
                self.assertEqual(state.read_text("utf-8"), initial)
                self.assertEqual(calls.read_text("utf-8"), "")
                self.assertIn("conflict or add failure", result.stderr)


if __name__ == "__main__":
    unittest.main()
