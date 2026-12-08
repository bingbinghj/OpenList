"""内核维护的本地 mock 与解析测试：所有 apt/dpkg 操作均由假执行器接管。"""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import manager as m


class FakeDebian:
    """模拟 Debian 包状态与 apt 官方候选，拒绝漏配的命令，避免误调用本机工具。"""
    def __init__(self, paths):
        self.paths = paths
        self.calls = []
        self.current = "6.1.0-7-amd64"
        self.candidate = "6.1.2"
        self.meta_candidate = None
        self.container = False
        self.held = set()
        self.automatic = { "linux-image-6.1.0-7-amd64" }
        self.source_override = {}
        self.extra_removal = None
        self.records = {}
        self.add("linux-image-amd64", "6.1.1")
        self.add("openssh-server", "1.0")
        self.add_kernel(self.current, "6.1.1")
        m.write(paths.at("/etc/os-release"), 'ID=debian\nVERSION_CODENAME="bookworm"\n')
        m.write(paths.at("/etc/apt/sources.list"), "# user source must remain unchanged\n")
        m.write(paths.at("/usr/share/keyrings/debian-archive-keyring.gpg"), "mock keyring")

    def add(self, name, version, architecture="amd64"):
        self.records[name] = (version, architecture)

    def dependency_release(self):
        # 元包不变时仍指向当前 ABI；元包升高时 fixture 指向新 ABI。
        meta_version = self.meta_candidate or self.candidate
        return self.current if meta_version == "6.1.1" else "6.1.0-8-amd64"

    def add_kernel(self, release, version, ready=True):
        self.add("linux-image-" + release, version)
        if ready:
            m.write(self.paths.at("/boot/vmlinuz-" + release), "kernel")
            m.write(self.paths.at("/boot/initrd.img-" + release), "initramfs")
            m.write(self.paths.at("/lib/modules/" + release + "/modules.dep"), "module.ko:\n")
            grub = self.paths.at("/boot/grub/grub.cfg")
            previous = grub.read_text("utf-8") if grub.exists() else ""
            m.write(grub, previous + "linux /vmlinuz-" + release + "\n")

    def __call__(self, args, **kwargs):
        args = [str(value) for value in args]
        self.calls.append((args, kwargs))
        output, code = "", 0
        if args[:2] == ["systemd-detect-virt", "--container"]:
            output, code = ("lxc\n", 0) if self.container else ("none\n", 1)
        elif args == ["dpkg", "--print-architecture"]:
            output = "amd64\n"
        elif args == ["uname", "-r"]:
            output = self.current + "\n"
        elif args == ["dpkg", "--audit"]:
            pass
        elif args[0] == "dpkg-query":
            output = "".join(name + "\t" + version + "\t" + architecture + "\t" +
                             ("hi " if name in self.held else "ii ") + "\n"
                             for name, (version, architecture) in sorted(self.records.items()))
        elif args == ["apt-mark", "showhold"]:
            output = "\n".join(sorted(self.held))
        elif args == ["apt-mark", "showauto"]:
            output = "\n".join(sorted(self.automatic))
        elif args[:2] == ["apt-mark", "auto"]:
            self.automatic.update(args[2:])
        elif args[:2] == ["dpkg", "--compare-versions"]:
            # 测试 fixture 都是数字版本；生产路径必须实际调用 dpkg 比较器。
            left = tuple(int(part) for part in re.findall(r"\d+", args[2]))
            right = tuple(int(part) for part in re.findall(r"\d+", args[4]))
            code = 0 if left < right else 1
        elif args[:2] == ["sysctl", "-n"]:
            output = "bbr\n" if args[-1].endswith("tcp_congestion_control") else "fq\n"
        elif args[0] == "apt-cache" and "policy" in args:
            name = args[-1]
            installed = self.records.get(name, ("(none)", ""))[0]
            version = (self.meta_candidate or self.candidate) if name == "linux-image-amd64" else self.candidate
            source = self.source_override.get(name, "https://deb.debian.org/debian bookworm/main amd64 Packages")
            output = (f"{name}:\n  Installed: {installed}\n  Candidate: {version}\n"
                      f"  Version table:\n     {version} 500\n        500 {source}\n")
            if installed != "(none)":
                output += f" *** {installed} 100\n        100 /var/lib/dpkg/status\n"
        elif args[0] == "apt-cache" and "show" in args:
            name = args[-1].split("=", 1)[0]
            architecture = self.records.get(name, ("", "amd64"))[1]
            output = f"Package: {name}\nArchitecture: {architecture}\n"
            if name == "linux-image-amd64":
                output += f"Depends: linux-image-{self.dependency_release()} (>= 6.1.1)\n"
        elif args[0] == "apt-get" and args[-1] == "update":
            pass
        elif args[0] == "apt-get" and "install" in args:
            if "--simulate" in args:
                for pin in args[args.index("install") + 1:]:
                    name, version = pin.split("=", 1)
                    old = " [" + self.records[name][0] + "]" if name in self.records else ""
                    output += f"Inst {name}{old} ({version} Debian:12 [amd64])\n"
                    output += f"Conf {name} ({version} Debian:12 [amd64])\n"
                if self.extra_removal:
                    output += "Remv " + self.extra_removal + " [1.0]\n"
            else:
                for pin in args[args.index("install") + 1:]:
                    name, version = pin.split("=", 1)
                    self.automatic.discard(name)
                    release = m.kernel_release(name)
                    if release:
                        self.add_kernel(release, version)
                    else:
                        self.add(name, version)
        elif args[0] == "apt-get" and "purge" in args:
            names = args[args.index("purge") + 1:]
            if "--simulate" in args:
                output = "".join("Purg " + name + " [" + self.records[name][0] + "]\n" for name in names)
                if self.extra_removal:
                    output += "Remv " + self.extra_removal + " [1.0]\n"
            else:
                for name in names:
                    del self.records[name]
        else:
            raise AssertionError("未模拟命令，禁止实际执行：" + repr(args))
        return subprocess.CompletedProcess(args, code, output, "")


class KernelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.paths = m.Paths(Path(self.temp.name))
        self.fake = FakeDebian(self.paths)
        self.manager = m.KernelManager(self.paths, runner=self.fake, confirmer=lambda prompt: "y")
        self.output = io.StringIO()
        self.redirect = redirect_stdout(self.output)
        self.redirect.__enter__()

    def tearDown(self):
        self.redirect.__exit__(None, None, None)
        self.temp.cleanup()

    def kernel_set(self):
        for number in (5, 6, 8, 10):
            self.fake.add_kernel(f"6.1.0-{number}-amd64", f"6.1.{number}")
            self.fake.add(f"linux-headers-6.1.0-{number}-amd64", f"6.1.{number}")
        self.fake.add("linux-headers-amd64", "6.1.1")
        self.fake.add("linux-headers-6.1.0-5-common", "6.1.5", "all")
        self.fake.add("linux-kbuild-6.1", "6.1.1")

    def mutating_apt_calls(self):
        return [args for args, _ in self.fake.calls if args[0] == "apt-get"
                and "--simulate" not in args and ("install" in args or "purge" in args)]

    def test_enabled_bbr_still_installs_new_official_candidate(self):
        before_source = self.paths.at("/etc/apt/sources.list").read_bytes()
        self.assertTrue(self.manager.upgrade(apply=True))
        self.assertEqual(self.fake.records["linux-image-amd64"][0], "6.1.2")
        self.assertEqual(self.fake.current, "6.1.0-7-amd64")
        self.assertIn("bbr", self.output.getvalue())
        self.assertEqual(self.paths.at("/etc/apt/sources.list").read_bytes(), before_source)
        calls = self.mutating_apt_calls()
        self.assertEqual(len(calls), 1)
        self.assertIn("--no-remove", calls[0])
        self.assertIn("linux-image-amd64=6.1.2", calls[0])
        for args, kwargs in self.fake.calls:
            self.assertNotIn("autoremove", args)
            self.assertNotIn("dist-upgrade", args)
            self.assertNotIn("reboot", args)
            self.assertNotIn("modprobe", args)
            self.assertNotIn("-w", args)
            if args in calls:
                self.assertIsNone(kwargs["timeout"])
                self.assertEqual(kwargs["env_overrides"]["NEEDRESTART_MODE"], "l")

    def test_same_candidate_queries_but_does_not_install(self):
        self.fake.candidate = "6.1.1"
        self.assertFalse(self.manager.upgrade(apply=True))
        self.assertTrue(any(args[0] == "apt-cache" and "policy" in args for args, _ in self.fake.calls))
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_same_meta_candidate_still_installs_image_patch_candidate(self):
        self.fake.meta_candidate = "6.1.1"
        self.assertTrue(self.manager.upgrade(apply=True))
        self.assertEqual(self.fake.records["linux-image-amd64"][0], "6.1.1")
        self.assertEqual(self.fake.records["linux-image-" + self.fake.current][0], "6.1.2")
        self.assertIn("linux-image-" + self.fake.current + "=6.1.2", self.mutating_apt_calls()[0])
        self.assertIn("linux-image-" + self.fake.current, self.fake.automatic)

    def test_new_image_auto_and_existing_manual_flags_are_preserved(self):
        self.assertTrue(self.manager.upgrade(apply=True))
        self.assertIn("linux-image-6.1.0-8-amd64", self.fake.automatic)
        self.assertNotIn("linux-image-amd64", self.fake.automatic)
        self.fake.current = "6.1.0-8-amd64"
        self.fake.meta_candidate = self.fake.records["linux-image-amd64"][0]
        self.fake.candidate = "6.1.3"
        self.fake.automatic.discard("linux-image-" + self.fake.current)
        self.assertTrue(self.manager.upgrade(apply=True))
        self.assertNotIn("linux-image-" + self.fake.current, self.fake.automatic)

    def test_older_candidate_does_not_downgrade(self):
        self.fake.candidate = "6.1.0"
        self.assertFalse(self.manager.upgrade(apply=True))
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_default_upgrade_is_only_a_simulation(self):
        self.assertFalse(self.manager.upgrade())
        self.assertTrue(any("--simulate" in args for args, _ in self.fake.calls))
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_check_only_never_applies_even_if_internal_flag_true(self):
        self.assertFalse(self.manager.upgrade(apply=True, check_only=True))
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_rejects_foreign_suite_and_third_party_candidate(self):
        for source in ("https://deb.debian.org/debian trixie/main amd64 Packages",
                       "https://example.com/debian bookworm/main amd64 Packages"):
            with self.subTest(source=source), self.assertRaises(RuntimeError):
                self.fake.source_override["linux-image-amd64"] = source
                self.manager.upgrade(apply=True)
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_dependency_from_third_party_is_rejected(self):
        self.fake.source_override["linux-image-6.1.0-8-amd64"] = \
            "https://example.com/debian bookworm/main amd64 Packages"
        with self.assertRaises(RuntimeError):
            self.manager.upgrade(apply=True)
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_upgrade_that_removes_another_package_is_rejected(self):
        self.fake.extra_removal = "openssh-server"
        with self.assertRaises(RuntimeError):
            self.manager.upgrade(apply=True)
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_held_meta_is_preserved(self):
        self.fake.held.add("linux-image-amd64")
        with self.assertRaisesRegex(RuntimeError, "hold"):
            self.manager.upgrade(apply=True)
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_headers_meta_is_maintained_when_previously_installed_or_dkms_present(self):
        environment = self.manager.environment()
        self.assertEqual(self.manager.metapackages(environment), ["linux-image-amd64"])
        self.fake.add("dkms", "1.0", "all")
        self.assertEqual(self.manager.metapackages(self.manager.environment()),
                         ["linux-image-amd64", "linux-headers-amd64"])
        del self.fake.records["dkms"]
        self.fake.add("linux-headers-amd64", "6.1.1")
        self.assertEqual(self.manager.metapackages(self.manager.environment()),
                         ["linux-image-amd64", "linux-headers-amd64"])

    def test_official_temp_sources_are_signed_and_removed_after_context(self):
        before = self.paths.at("/etc/apt/sources.list").read_bytes()
        with self.manager.official_apt(self.manager.environment()) as options:
            source = Path(next(option.split("=", 1)[1] for option in options
                               if option.startswith("Dir::Etc::sourcelist=")))
            text = source.read_text("utf-8")
            self.assertIn("signed-by=", text)
            self.assertIn("bookworm-security main", text)
            self.assertNotIn("backports", text)
            self.assertIn("Dir::Etc::sourceparts=-", options)
            self.assertIn("Dir::Etc::preferencesparts=-", options)
        self.assertFalse(source.exists())
        self.assertEqual(self.paths.at("/etc/apt/sources.list").read_bytes(), before)

    def test_confirmation_state_change_stops_upgrade(self):
        def confirm(prompt):
            self.fake.add("openssh-server", "1.1")
            return "y"
        self.manager.confirm = confirm
        with self.assertRaisesRegex(RuntimeError, "状态已改变"):
            self.manager.upgrade(apply=True)
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_cancellation_stops_upgrade(self):
        self.manager.confirm = lambda prompt: "n"
        self.assertFalse(self.manager.upgrade(apply=True))
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_cleanup_protects_current_newest_fallback_and_shared_packages(self):
        self.kernel_set()
        plan = self.manager.cleanup_plan(self.manager.environment())
        self.assertEqual(set(plan["protected"]), {"6.1.0-7-amd64", "6.1.0-10-amd64", "6.1.0-8-amd64"})
        self.assertEqual(set(plan["removals"]), {f"linux-{kind}-6.1.0-{number}-amd64"
                                                for kind in ("image", "headers") for number in (5, 6)})
        self.assertNotIn("linux-image-amd64", plan["removals"])
        self.assertNotIn("linux-headers-amd64", plan["removals"])
        self.assertNotIn("linux-headers-6.1.0-5-common", plan["removals"])
        self.assertNotIn("linux-kbuild-6.1", plan["removals"])

    def test_incomplete_newer_kernel_is_always_retained(self):
        self.kernel_set()
        self.fake.add_kernel("6.1.0-11-amd64", "6.1.11", ready=False)
        plan = self.manager.cleanup_plan(self.manager.environment())
        self.assertIn("6.1.0-11-amd64", plan["protected"])
        self.assertNotIn("linux-image-6.1.0-11-amd64", plan["removals"])

    def test_missing_bootloader_evidence_prevents_cleanup(self):
        self.kernel_set()
        self.paths.at("/boot/grub/grub.cfg").unlink()
        plan = self.manager.cleanup_plan(self.manager.environment())
        self.assertEqual(plan["removals"], {})

    def test_held_old_headers_protect_associated_image(self):
        self.kernel_set()
        self.fake.held.add("linux-headers-6.1.0-5-amd64")
        plan = self.manager.cleanup_plan(self.manager.environment())
        self.assertIn("6.1.0-5-amd64", plan["protected"])
        self.assertNotIn("linux-image-6.1.0-5-amd64", plan["removals"])

    def test_unknown_current_kernel_stops_cleanup(self):
        self.fake.current = "6.1.0-99-amd64"
        with self.assertRaises(RuntimeError):
            self.manager.cleanup()

    def test_cleanup_simulation_refuses_dependent_service_removal(self):
        self.kernel_set()
        self.fake.extra_removal = "openssh-server"
        with self.assertRaisesRegex(RuntimeError, "计划外"):
            self.manager.cleanup(apply=True)
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_cleanup_default_is_preview_and_apply_requires_exact_confirmation(self):
        self.kernel_set()
        self.assertFalse(self.manager.cleanup())
        self.assertEqual(self.mutating_apt_calls(), [])
        self.manager.confirm = lambda prompt: "yes"
        with self.assertRaisesRegex(ValueError, "y.*n"):
            self.manager.cleanup(apply=True)
        self.assertEqual(self.mutating_apt_calls(), [])
        self.manager.confirm = lambda prompt: "y"
        self.assertTrue(self.manager.cleanup(apply=True))
        self.assertIn("linux-image-amd64", self.fake.records)
        self.assertIn("linux-image-6.1.0-7-amd64", self.fake.records)
        self.assertIn("linux-image-6.1.0-10-amd64", self.fake.records)
        self.assertIn("linux-image-6.1.0-8-amd64", self.fake.records)
        self.assertIn("openssh-server", self.fake.records)
        self.assertNotIn("linux-image-6.1.0-5-amd64", self.fake.records)
        self.assertFalse(any("autoremove" in args for args, _ in self.fake.calls))

    def test_container_and_non_debian_stop_before_apt(self):
        self.fake.container = True
        with self.assertRaisesRegex(RuntimeError, "容器"):
            self.manager.upgrade(apply=True)
        self.fake.container = False
        m.write(self.paths.at("/etc/os-release"), 'ID=ubuntu\nVERSION_CODENAME=noble\n')
        with self.assertRaisesRegex(RuntimeError, "Debian"):
            self.manager.cleanup(apply=True)
        self.assertEqual(self.mutating_apt_calls(), [])

    def test_guard_is_executable_and_protocol_option_uses_first_command_token(self):
        expected = {"installs": {}, "removals": {"linux-image-old": ["6.1.1", "amd64"]}}
        protocol = "VERSION 3\nConfig=value\n\nlinux-image-old 6.1.1 amd64 none > - - none **REMOVE**\n"
        with self.manager.transaction_guard(expected) as options:
            config = Path(options[1])
            root = config.parent
            text = config.read_text("utf-8")
            self.assertIn("Version \"3\"", text)
            self.assertIn("Tools { Options", text)
            guard = root / "guard.py"
            self.assertTrue(guard.read_text("utf-8").startswith("#!/usr/bin/env python3\n"))
            result = subprocess.run([sys.executable, "-B", str(guard), str(root / "plan.json")],
                                    input=protocol, capture_output=True, text=True, encoding="utf-8",
                                    env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1"))
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([sys.executable, "-B", str(guard), str(root / "plan.json")],
                                    input=protocol.replace("linux-image-old", "openssh-server"),
                                    capture_output=True, text=True, encoding="utf-8",
                                    env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1"))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("计划外", result.stderr)
        self.assertFalse(root.exists())


class ParserTests(unittest.TestCase):
    def test_meta_dependencies_fold_lines_and_reject_ambiguous_alternatives(self):
        text = ("Package: linux-headers-amd64\nDepends: linux-headers-6.1.0-57-amd64 (= 6.1.1),\n"
                " linux-headers-6.1.0-57-common (= 6.1.1)\nArchitecture: amd64\n")
        self.assertEqual(m.kernel_meta_dependencies(text),
                         ["linux-headers-6.1.0-57-amd64", "linux-headers-6.1.0-57-common"])
        for invalid in ("Depends: linux-image-6.1.0-57-amd64 | linux-image-6.1.0-57-amd64-unsigned\n",
                        "Package: linux-image-amd64\nDepends: libc6\n"):
            with self.subTest(text=invalid), self.assertRaises(RuntimeError):
                m.kernel_meta_dependencies(invalid)

    def test_dpkg_retains_hold_and_skips_residual_config(self):
        text = "linux-image-amd64\t6.1.1\tamd64\thi \nold-package\t1.0\tamd64\trc \n"
        packages = m.parse_dpkg_packages(text)
        self.assertEqual(set(packages), {("linux-image-amd64", "amd64")})
        for invalid in ("name\t1.0\tamd64\tiU \n", "name\t1.0\tamd64\tiF \n", "name 1.0 amd64 ii"):
            with self.subTest(text=invalid), self.assertRaises((RuntimeError, ValueError)):
                m.parse_dpkg_packages(invalid)

    def test_signed_unsigned_meta_and_new_abi_names(self):
        self.assertEqual(m.kernel_release("linux-image-6.1.0-57-amd64-unsigned"), "6.1.0-57-amd64")
        self.assertEqual(m.kernel_release("linux-image-6.12.57+deb13-amd64"), "6.12.57+deb13-amd64")
        self.assertIsNone(m.kernel_release("linux-image-amd64"))
        self.assertEqual(m.kernel_flavor("6.1.0-57-cloud-amd64", "amd64"), "cloud-amd64")
        self.assertEqual(m.kernel_flavor("6.12.57+deb13-arm64", "arm64"), "arm64")

    def test_simulation_reads_purge_and_versioned_installs(self):
        plan = m.parse_apt_simulation("Inst linux-image-amd64 [6.1.1] (6.1.2 Debian:12 [amd64])\n"
                                     "Conf linux-image-amd64 (6.1.2 Debian:12 [amd64])\n"
                                     "Purg linux-image-6.1.0-5-amd64 [6.1.0]\n")
        self.assertEqual(plan["installs"], {"linux-image-amd64": "6.1.2"})
        self.assertEqual(plan["removals"], {"linux-image-6.1.0-5-amd64": "6.1.0"})

    def test_policy_mixed_same_version_sources_are_rejected(self):
        text = ("p:\n Installed: (none)\n Candidate: 6.1.2\n Version table:\n 6.1.2 500\n"
                " 500 https://deb.debian.org/debian bookworm/main amd64 Packages\n"
                " 500 https://example.com/debian bookworm/main amd64 Packages\n")
        policy = m.parse_apt_policy(text)
        with self.assertRaises(RuntimeError):
            m.validate_official_candidate(policy, "6.1.2", "bookworm", "amd64")

    def test_transaction_rejects_plan_change_missing_actions_foreign_arch_and_v2(self):
        expected = {"installs": {"linux-image-amd64": {"old": ["6.1.1", "amd64"],
                                                     "new": ["6.1.2", "amd64"]}}, "removals": {}}
        protocol = ("VERSION 3\nConfig=value\n\n"
                    "linux-image-amd64 6.1.1 amd64 none < 6.1.2 amd64 none /tmp/image.deb\n"
                    "linux-image-amd64 6.1.1 amd64 none < 6.1.2 amd64 none **CONFIGURE**\n")
        m.validate_apt_transaction(protocol, expected)
        for invalid in (protocol.replace("6.1.2", "6.1.3"), protocol.replace("amd64", "arm64"),
                        protocol.replace("VERSION 3", "VERSION 2"), "VERSION 3\n\n",
                        protocol + "openssh-server 1.0 amd64 none > - - none **REMOVE**\n"):
            with self.subTest(protocol=invalid), self.assertRaises(RuntimeError):
                m.validate_apt_transaction(invalid, expected)

    def test_kernel_cli_does_not_request_domain_or_touch_deployment(self):
        with patch.object(sys, "argv", ["manager.py", "kernel-check"]), \
                patch.object(m, "require_system"), patch.object(m.KernelManager, "upgrade") as upgrade, \
                patch.object(m.Deployment, "settings", side_effect=AssertionError("不能请求域名")):
            self.assertEqual(m.main(), 0)
            upgrade.assert_called_once_with(apply=False, requested=None, check_only=True)


if __name__ == "__main__":
    unittest.main()
