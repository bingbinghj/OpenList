"""S-UI 证书绑定的兼容性、原子部分更新与失败恢复检查；不会操作真实服务。"""
import contextlib
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import urllib.parse

import manager as m


class Store:
    def __init__(self):
        self.before = {
            "webPort": "12095", "webPath": "/private-panel/", "webListen": "", "webDomain": "",
            "subPort": "12096", "subPath": "/private-sub/", "subListen": "", "subDomain": "",
            "webCertFile": "", "webKeyFile": "", "subCertFile": "", "subKeyFile": "",
            "webURI": "https://old.example.com/panel", "subURI": "https://old.example.com/sub",
            "subUpdates": "24", "trafficAge": "30", "subClashUdp": "true"}
        self.current = deepcopy(self.before)
        self.protocol = "http"
        self.saves = []
        self.restarts = 0
        self.fail_new_api = False
        self.fail_save_reply = False
        self.factories = []
        self.listen = ""
        self.freeze_listener = False
        self.web_port = int(self.before["webPort"])
        self.web_path = self.before["webPath"]
        self.wildcard_display = "0.0.0.0"


class FakeAPI:
    def __init__(self, store, endpoint, token, **kwargs):
        self.store, self.endpoint = store, endpoint
        store.factories.append((endpoint, kwargs))

    def settings(self):
        if self.endpoint.scheme != self.store.protocol:
            raise OSError("server protocol changed")
        if self.endpoint.port != self.store.web_port or self.endpoint.path != self.store.web_path:
            raise OSError("server native port/path changed")
        if self.endpoint.scheme == "https" and self.store.fail_new_api:
            raise OSError("simulated broken new web server")
        return deepcopy(self.store.current)

    def save_tls(self, values):
        self.settings()
        self.store.saves.append(deepcopy(values))
        self.store.current.update(values)
        if self.store.fail_save_reply:
            self.store.fail_save_reply = False
            raise OSError("commit happened, reply lost")

    def restart(self):
        self.settings()
        self.store.restarts += 1
        self.store.protocol = "https" if self.store.current["webCertFile"] else "http"
        if not self.store.freeze_listener:
            self.store.listen = self.store.current["webListen"]
            self.store.web_port = int(self.store.current["webPort"])
            self.store.web_path = m.sui_path(self.store.current["webPath"])

    def save_panel_listen(self, value):
        self.settings()
        self.store.saves.append({"webListen": value})
        self.store.current["webListen"] = value


class BindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = m.Paths(self.root)
        self.settings = m.Settings(domain="files.example.com")
        self.store = Store()
        self.calls = []
        binary = self.root / "custom-install" / "sui"
        binary.parent.mkdir()
        binary.write_text("test binary, never executed", "utf-8")
        database = self.root / "custom-data" / "s-ui.db"
        database.parent.mkdir()
        with contextlib.closing(sqlite3.connect(database)) as db:
            db.execute("CREATE TABLE fixture_account (value TEXT)")
            db.execute("INSERT INTO fixture_account VALUES ('keep original account')")
            db.commit()
        self.original_database = database.read_bytes()
        self.service = m.SuiService("custom-sui.service", binary, database.parent, database, 77)
        self.paths.acme.parent.mkdir(parents=True)
        self.paths.acme.write_text("test acme", "utf-8")
        m.save_json(self.paths.state, {"owner": "reality-site-setup", "stages": ["certificate"],
                                     "settings": {"domain": self.settings.domain}})
        m.write(self.paths.cert, "fixture certificate")
        m.write(self.paths.key, "fixture key", 0o600)
        m.write(self.paths.at("/etc/ssl/certs/ca-certificates.crt"), "fixture CA")
        self.original_hook = "#!/bin/sh\n" + m.MARKER + "\nnginx -t\nsystemctl reload nginx\n"
        m.write(self.paths.reload, self.original_hook, 0o755)
        self.deployment = m.Deployment(self.paths, runner=self.runner)
        self.deployment.validate_certificate = MagicMock()
        self.binder = m.SuiBinder(self.deployment,
            api_factory=lambda endpoint, token, **kw: FakeAPI(self.store, endpoint, token, **kw),
            sleeper=lambda seconds: None)
        self.binder.discover_service = MagicMock(return_value=self.service)
        self.binder.probe = MagicMock()
        self.args = SimpleNamespace(sui_service=None,
            sui_url="http://127.0.0.1:12095/private-panel/", sui_connect=None,
            sui_token_file=None, sui_ca_file=None, sui_api_insecure=False)
        self.secret = "test-only-opaque-api-token"
        self.environment = patch.dict(os.environ, {"SUI_API_TOKEN": self.secret})
        self.environment.start()
        self.output = io.StringIO()
        self.redirect = contextlib.redirect_stdout(self.output)
        self.redirect.__enter__()
        self.fail_backup = False

    def tearDown(self):
        self.redirect.__exit__(None, None, None)
        self.environment.stop()
        self.temp.cleanup()

    def runner(self, args, **kwargs):
        args = list(map(str, args))
        self.calls.append((args, kwargs))
        out = ""
        code = 0
        if args[:3] == ["ip", "-j", "address"]:
            out = json.dumps([{"addr_info": [{"local": "127.0.0.1"}, {"local": "::1"},
                                           {"local": "198.51.100.7"}]}])
        elif args[:3] == ["ss", "-H", "-lntp"]:
            listen = self.store.listen
            if listen in ("", "0.0.0.0", "::"):
                listen = self.store.wildcard_display
            if ":" in listen:
                listen = "[" + listen + "]"
            out = ('LISTEN 0 4096 ' + listen + ':' + str(self.store.web_port) +
                   ' 0.0.0.0:* users:(("sui",pid=77,fd=4))\n'
                   'LISTEN 0 4096 [::]:12096 [::]:* users:(("sui",pid=77,fd=5))\n')
        elif "backup" in args:
            if not self.fail_backup:
                destination = Path(args[args.index("-output") + 1])
                shutil.copyfile(self.service.database, destination)
        elif args[:3] == ["systemctl", "is-active", "--quiet"]:
            code = 3  # 用于故障恢复时确认 stop 已生效。
        elif args[:2] == ["systemctl", "start"]:
            self.store.current = deepcopy(self.store.before)
            self.store.protocol = "http"
            self.store.listen = self.store.before["webListen"]
            self.store.web_port = int(self.store.before["webPort"])
            self.store.web_path = m.sui_path(self.store.before["webPath"])
        elif args[-1:] == ["-v"]:
            out = "S-UI Panel\t1.6.10\nSing-Box\t1.13.0\n"
        elif args[:2] == ["systemctl", "show"]:
            out = ("LoadState=loaded\nActiveState=active\nMainPID=77\n"
                   "User=root\nRootDirectory=\nRootImage=\n")
        return subprocess.CompletedProcess(args, code, out, "")

    def bind(self):
        self.binder.bind(self.settings, self.args)

    def test_success_changes_only_four_keys_and_preserves_every_other_setting(self):
        self.bind()
        self.assertEqual(len(self.store.saves), 1)
        self.assertEqual(set(self.store.saves[0]), set(m.SUI_TLS_KEYS))
        for key, value in self.store.before.items():
            if key not in m.SUI_TLS_KEYS:
                self.assertEqual(self.store.current[key], value)
        self.assertEqual(self.store.restarts, 1)
        saved = m.read_json(self.paths.sui_binding)
        self.assertEqual(saved["service"], "custom-sui.service")
        self.assertEqual(saved["web"]["port"], 12095)
        self.assertEqual(saved["web"]["path"], "/private-panel/")
        self.assertEqual(saved["sub"]["path"], "/private-sub/")
        self.assertEqual(saved["binary"], str(self.service.binary))
        self.assertEqual(self.paths.reload.read_text("utf-8"), self.original_hook)
        self.assertNotIn(self.secret, self.output.getvalue())
        self.assertNotIn(self.secret, self.paths.sui_binding.read_text("utf-8"))
        backups = list(self.paths.backups.glob("*/s-ui-settings-before.json"))
        self.assertEqual(len(backups), 1)
        self.assertNotIn(self.secret, backups[0].read_text("utf-8"))
        backup_command = next(call for call in self.calls if "backup" in call[0])
        self.assertNotIn(self.secret, repr(backup_command))
        self.assertEqual(backup_command[1]["env_overrides"]["SUI_DB_FOLDER"], str(self.service.db_folder))

    def test_already_bound_paths_do_not_restart_again(self):
        self.store.current.update({key: str(self.paths.key if key.endswith("KeyFile") else self.paths.cert)
                                   for key in m.SUI_TLS_KEYS})
        self.store.before = deepcopy(self.store.current)
        self.store.protocol = "https"
        self.args.sui_url = "https://files.example.com:12095/private-panel/"
        self.bind()
        self.assertEqual(self.store.restarts, 0)
        self.binder.probe.assert_called_once()

    def test_certificate_or_domain_failure_happens_before_backup_and_save(self):
        self.deployment.validate_certificate.side_effect = RuntimeError("certificate/key mismatch")
        with self.assertRaises(RuntimeError):
            self.bind()
        self.assertEqual(self.store.saves, [])
        self.assertFalse(any("backup" in call[0] for call in self.calls))

    def test_missing_certificate_stage_refuses_to_touch_sui(self):
        m.save_json(self.paths.state, {"owner": "reality-site-setup", "stages": []})
        with self.assertRaises(RuntimeError):
            self.bind()
        self.binder.discover_service.assert_not_called()
        self.assertEqual(self.store.saves, [])

    def test_backup_cli_zero_exit_without_file_is_not_success(self):
        self.fail_backup = True
        with self.assertRaises(RuntimeError):
            self.bind()
        self.assertEqual(self.store.saves, [])
        self.assertEqual(self.store.restarts, 0)

    def test_https_probe_failure_rolls_back_four_keys_through_api(self):
        self.binder.probe.side_effect = RuntimeError("wrong live certificate")
        with self.assertRaises(RuntimeError):
            self.bind()
        self.assertEqual(self.store.current, self.store.before)
        self.assertEqual(self.store.protocol, "http")
        self.assertEqual(len(self.store.saves), 2)
        self.assertTrue(all(set(values) == set(m.SUI_TLS_KEYS) for values in self.store.saves))
        self.assertFalse(any(call[0][:2] == ["systemctl", "stop"] for call in self.calls))
        self.assertFalse(self.paths.sui_binding.exists())
        self.assertEqual(self.paths.reload.read_text("utf-8"), self.original_hook)

    def test_save_committed_but_response_lost_is_also_rolled_back(self):
        self.store.fail_save_reply = True
        with self.assertRaises(OSError):
            self.bind()
        self.assertEqual(self.store.current, self.store.before)
        self.assertEqual(self.store.protocol, "http")
        self.assertFalse(any(call[0][:2] == ["systemctl", "stop"] for call in self.calls))

    def test_tls_four_key_rollback_preserves_concurrent_settings_and_new_native_path(self):
        original_save = FakeAPI.save_tls
        def concurrent_save(api, values):
            original_save(api, values)
            if values["webCertFile"]:
                # 并发更新在四键提交后发生；证书失败只允许恢复这四个键。
                api.store.current.update({"subUpdates": "72", "trafficAge": "60",
                                          "webPort": "12195", "webPath": "/moved-panel/"})
        with patch.object(FakeAPI, "save_tls", concurrent_save):
            with self.assertRaises(RuntimeError):
                self.bind()
        for key in m.SUI_TLS_KEYS:
            self.assertEqual(self.store.current[key], self.store.before[key])
        self.assertEqual(self.store.current["subUpdates"], "72")
        self.assertEqual(self.store.current["trafficAge"], "60")
        self.assertEqual(self.store.current["webPort"], "12195")
        self.assertEqual(self.store.current["webPath"], "/moved-panel/")
        recovery = self.store.factories[-1][0]
        self.assertEqual((recovery.port, recovery.path), (12195, "/moved-panel/"))
        self.assertEqual(len(self.store.saves), 2)
        self.assertTrue(all(set(values) == set(m.SUI_TLS_KEYS) for values in self.store.saves))
        self.assertFalse(self.paths.sui_binding.exists())
        self.assertFalse(any(call[0][:2] == ["systemctl", "stop"] for call in self.calls))

    def test_unreachable_new_api_restores_official_backup_without_sql_edits(self):
        self.store.fail_new_api = True
        with self.assertRaises(RuntimeError):
            self.bind()
        self.assertEqual(self.service.database.read_bytes(), self.original_database)
        self.assertEqual(self.store.current, self.store.before)
        self.assertTrue(any(call[0][:2] == ["systemctl", "stop"] for call in self.calls))
        self.assertTrue(any(call[0][:2] == ["systemctl", "start"] for call in self.calls))
        self.assertTrue(list(self.paths.backups.glob("*/failed-database/s-ui.db")))
        self.assertFalse(self.paths.sui_binding.exists())

    def test_remote_connect_address_or_wrong_panel_path_is_rejected(self):
        for connect, url in [("203.0.113.9", self.args.sui_url),
                             ("127.0.0.1", "http://127.0.0.1:12095/wrong/")]:
            with self.subTest(connect=connect):
                self.args.sui_connect, self.args.sui_url = connect, url
                with self.assertRaises((ValueError, RuntimeError, OSError)):
                    self.bind()
                self.assertEqual(self.store.saves, [])

    def test_existing_domain_is_kept_and_checked_against_certificate(self):
        self.store.before["webDomain"] = "panel.example.com"
        self.store.before["subDomain"] = "subscription.example.com"
        self.store.current = deepcopy(self.store.before)
        self.bind()
        verified = [call[0][call[0].index("-verify_hostname") + 1] for call in self.calls
                    if call[0][:2] == ["openssl", "verify"]]
        self.assertEqual(set(verified), {"panel.example.com", "subscription.example.com"})
        self.assertEqual(self.store.current["webDomain"], "panel.example.com")
        self.assertEqual(self.store.current["subDomain"], "subscription.example.com")

    def test_explicit_insecure_option_is_not_reused_for_new_https(self):
        self.args.sui_api_insecure = True
        self.bind()
        initial, new = self.store.factories
        self.assertTrue(initial[1]["insecure"])
        self.assertFalse(new[1].get("insecure", False))

    def test_service_db_environment_and_custom_binary_path_are_discovered(self):
        # 构造 /proc 文件，精确模拟真实进程，不运行 dummy binary。
        proc = self.paths.at("/proc/77")
        proc.mkdir(parents=True)
        (proc / "environ").write_bytes(("SUI_DB_FOLDER=" + str(self.service.db_folder) +
                                       "\0IGNORED_SECRET=never persisted\0").encode())
        (proc / "cmdline").write_bytes((str(self.service.binary) + "\0").encode())
        original_resolve = Path.resolve
        def resolve(path, strict=False):
            if path == proc / "exe":
                return self.service.binary
            if path == proc / "cwd":
                return self.service.binary.parent
            return original_resolve(path, strict=strict)
        self.binder.discover_service = m.SuiBinder.discover_service.__get__(self.binder)
        with patch.object(Path, "resolve", resolve):
            discovered = self.binder.service_record("custom-sui")
        self.assertEqual(discovered.database, self.service.database)
        self.assertEqual(discovered.binary, self.service.binary)
        self.assertEqual(discovered.unit, "custom-sui.service")

    def test_native_rollback_saves_wal_materials_before_restoring_backup(self):
        folder = self.root / "restore"
        folder.mkdir()
        backup = folder / "before.db"
        backup.write_bytes(self.original_database)
        wal = Path(str(self.service.database) + "-wal")
        shm = Path(str(self.service.database) + "-shm")
        # 用独立本机进程创建合法 WAL 并在提交后直接退出，模拟服务异常退出。
        # 这样会保留尚未 checkpoint 的已提交页，无需伪造 WAL/SHM 字节。
        script = """
import os
import sqlite3
import sys
db = sqlite3.connect(sys.argv[1])
db.execute('PRAGMA journal_mode=WAL')
db.execute('PRAGMA wal_autocheckpoint=0')
db.execute("INSERT INTO fixture_account VALUES ('account committed after operation')")
db.commit()
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", script, str(self.service.database)],
                       check=True, capture_output=True, timeout=10)
        self.assertTrue(wal.is_file())
        self.assertTrue(shm.is_file())
        before_wal, before_shm = wal.read_bytes(), shm.read_bytes()
        self.binder.restore_database(self.service, backup, folder, self.service.database.stat())
        self.assertFalse(wal.exists())
        self.assertFalse(shm.exists())
        failed = folder / "failed-database"
        self.assertEqual((failed / "s-ui.db-wal").read_bytes(), before_wal)
        self.assertEqual((failed / "s-ui.db-shm").read_bytes(), before_shm)
        self.assertEqual((failed / "s-ui.db-wal.saved").read_bytes(), before_wal)
        self.assertTrue((failed / "s-ui.db-shm.saved").is_file())
        # 第二份一致快照必须包括 WAL 中新提交的账号；主 DB 则精确回到操作前。
        with contextlib.closing(sqlite3.connect(failed / "s-ui-after.db")) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("SELECT value FROM fixture_account ORDER BY rowid").fetchall(),
                             [("keep original account",), ("account committed after operation",)])
        self.assertEqual(self.service.database.read_bytes(), self.original_database)
        self.assertIn(str(failed / "s-ui-after.db"), self.output.getvalue())

    def test_panel_off_changes_only_web_listen_and_keeps_subscription_and_core_settings(self):
        self.binder.panel(self.settings, self.args, enabled=False)
        self.assertEqual(self.store.saves, [{"webListen": "127.0.0.1"}])
        self.assertEqual(self.store.current["webListen"], "127.0.0.1")
        for key in self.store.before:
            if key != "webListen":
                self.assertEqual(self.store.current[key], self.store.before[key])
        self.assertEqual(self.store.restarts, 1)
        saved = m.read_json(self.paths.sui_panel)
        self.assertEqual(saved["previous_listen"], "")
        self.assertTrue(saved["closed"])
        self.assertNotIn(self.secret, self.paths.sui_panel.read_text("utf-8"))
        self.assertFalse(any(call[0][:2] == ["systemctl", "stop"] for call in self.calls))
        self.assertFalse(any("nft" in call[0] or "iptables" in call[0] for call in self.calls))
        self.assertEqual(self.paths.reload.read_text("utf-8"), self.original_hook)

    def test_panel_on_restores_exact_empty_original_value(self):
        self.binder.panel(self.settings, self.args, enabled=False)
        self.binder.panel(self.settings, self.args, enabled=True)
        self.assertEqual(self.store.current, self.store.before)
        self.assertEqual(self.store.saves[-1], {"webListen": ""})
        self.assertFalse(m.read_json(self.paths.sui_panel)["closed"])

    def test_panel_off_then_cert_then_panel_on_uses_updated_https_receipt(self):
        self.binder.panel(self.settings, self.args, enabled=False)
        self.bind()
        saved = m.read_json(self.paths.sui_panel)
        self.assertEqual(saved["endpoint"]["scheme"], "https")
        self.assertEqual(saved["endpoint"]["host"], self.settings.domain)
        self.assertEqual(saved["previous_listen"], "")
        self.assertTrue(saved["closed"])
        self.args.sui_url = None
        # 恢复菜单仅凭更新后的私有回执访问 HTTPS，无需重新手填面板地址。
        self.binder.panel(self.settings, self.args, enabled=True)
        self.assertEqual(self.store.current["webListen"], "")
        self.assertEqual(self.store.protocol, "https")
        self.assertEqual(set(self.store.saves[1]), set(m.SUI_TLS_KEYS))
        self.assertEqual(self.store.saves[-1], {"webListen": ""})
        self.assertEqual(self.store.restarts, 3)
        self.assertFalse(m.read_json(self.paths.sui_panel)["closed"])

    def test_panel_on_accepts_star_display_for_original_ipv4_wildcard(self):
        self.store.before["webListen"] = "0.0.0.0"
        self.store.current = deepcopy(self.store.before)
        self.store.listen = "0.0.0.0"
        self.store.wildcard_display = "*"
        self.binder.panel(self.settings, self.args, enabled=False)
        self.binder.panel(self.settings, self.args, enabled=True)
        self.assertEqual(self.store.current["webListen"], "0.0.0.0")
        self.assertEqual(self.store.saves[-1], {"webListen": "0.0.0.0"})
        self.assertFalse(any(call[0][:2] == ["systemctl", "stop"] for call in self.calls))

    def test_repeated_panel_off_does_not_replace_original_listen_with_loopback(self):
        self.binder.panel(self.settings, self.args, enabled=False)
        self.binder.panel(self.settings, self.args, enabled=False)
        self.assertEqual(m.read_json(self.paths.sui_panel)["previous_listen"], "")
        self.assertEqual(self.store.restarts, 1)
        self.binder.panel(self.settings, self.args, enabled=True)
        self.assertEqual(self.store.current["webListen"], "")

    def test_panel_restore_uses_saved_non_default_interface(self):
        self.store.before["webListen"] = "198.51.100.7"
        self.store.current = deepcopy(self.store.before)
        self.store.listen = "198.51.100.7"
        self.args.sui_connect = "198.51.100.7"
        self.binder.panel(self.settings, self.args, enabled=False)
        self.args.sui_connect = None
        self.binder.panel(self.settings, self.args, enabled=True)
        self.assertEqual(self.store.current["webListen"], "198.51.100.7")
        self.assertEqual(m.read_json(self.paths.sui_panel)["endpoint"]["connect"], "198.51.100.7")

    def test_panel_off_is_independent_of_acme_and_certificate_stage(self):
        m.save_json(self.paths.state, {"owner": "reality-site-setup", "stages": []})
        self.paths.acme.unlink()
        self.paths.cert.unlink()
        self.paths.key.unlink()
        self.binder.panel(self.settings, self.args, enabled=False)
        self.deployment.validate_certificate.assert_not_called()
        self.assertEqual(self.store.current["webListen"], "127.0.0.1")

    def test_panel_on_without_owned_receipt_cannot_guess_public_address(self):
        with self.assertRaises(RuntimeError):
            self.binder.panel(self.settings, self.args, enabled=True)
        self.binder.discover_service.assert_not_called()
        self.assertEqual(self.store.saves, [])

    def test_panel_socket_failure_rolls_back_even_when_database_readback_succeeds(self):
        self.store.freeze_listener = True
        with self.assertRaises(RuntimeError):
            self.binder.panel(self.settings, self.args, enabled=False)
        self.assertEqual(self.store.current, self.store.before)
        self.assertEqual(self.store.saves, [{"webListen": "127.0.0.1"}, {"webListen": ""}])
        self.assertFalse(self.paths.sui_panel.exists())
        self.assertFalse(any(call[0][:2] == ["systemctl", "stop"] for call in self.calls))

    def test_panel_single_key_rollback_preserves_concurrent_settings_and_new_native_path(self):
        original_save = FakeAPI.save_panel_listen
        def concurrent_save(api, value):
            original_save(api, value)
            if value == "127.0.0.1":
                # 模拟另一位管理员在本操作提交后更新了其他设置和原生入口。
                api.store.current.update({"subUpdates": "72", "trafficAge": "60",
                                          "webPort": "12195", "webPath": "/moved-panel/"})
        with patch.object(FakeAPI, "save_panel_listen", concurrent_save):
            with self.assertRaises(RuntimeError):
                self.binder.panel(self.settings, self.args, enabled=False)
        self.assertEqual(self.store.current["webListen"], self.store.before["webListen"])
        self.assertEqual(self.store.current["subUpdates"], "72")
        self.assertEqual(self.store.current["trafficAge"], "60")
        self.assertEqual(self.store.current["webPort"], "12195")
        self.assertEqual(self.store.current["webPath"], "/moved-panel/")
        recovery = self.store.factories[-1][0]
        self.assertEqual((recovery.port, recovery.path), (12195, "/moved-panel/"))
        self.assertEqual(self.store.saves, [{"webListen": "127.0.0.1"}, {"webListen": ""}])
        self.assertFalse(self.paths.sui_panel.exists())
        self.assertFalse(any(call[0][:2] == ["systemctl", "stop"] for call in self.calls))


class APITests(unittest.TestCase):
    def test_request_uses_native_path_host_token_and_urlencoded_partial_payload(self):
        connection = MagicMock()
        response = connection.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"success":true,"obj":{"settings":{}}}'
        endpoint = m.sui_url("http://panel.example.com:12095/private-panel/")
        values = {key: "/cert/" + key for key in m.SUI_TLS_KEYS}
        with patch.object(m.http.client, "HTTPConnection", return_value=connection) as create:
            m.SuiAPI(endpoint, "opaque-test-token").save_tls(values)
        create.assert_called_once_with("127.0.0.1", 12095, timeout=5)
        method, path, body, headers = connection.request.call_args.args
        self.assertEqual((method, path), ("POST", "/private-panel/apiv2/save"))
        form = urllib.parse.parse_qs(body.decode())
        self.assertEqual(form["object"], ["settings"])
        self.assertEqual(form["action"], ["set"])
        self.assertEqual(json.loads(form["data"][0]), values)
        self.assertEqual(headers["Host"], "panel.example.com:12095")
        self.assertEqual(headers["Token"], "opaque-test-token")
        connection.close.assert_called_once()

    def test_http_200_with_success_false_and_redirect_are_rejected(self):
        for status, raw in [(200, b'{"success":false,"msg":"private error"}'),
                            (302, b'{"success":true}')]:
            with self.subTest(status=status):
                connection = MagicMock()
                connection.getresponse.return_value.status = status
                connection.getresponse.return_value.read.return_value = raw
                with patch.object(m.http.client, "HTTPConnection", return_value=connection):
                    with self.assertRaises(RuntimeError) as error:
                        m.SuiAPI(m.sui_url("http://127.0.0.1:2095/app/"), "secret").settings()
                self.assertNotIn("private error", str(error.exception))
                self.assertNotIn("secret", str(error.exception))

    def test_url_and_unit_injection_are_rejected(self):
        self.assertEqual(m.sui_unit("s-ui"), "s-ui.service")
        self.assertEqual(m.sui_url("http://[::1]:2095/custom/", "::1").connect, "::1")
        for name in ["--all", "s-ui;reboot", "s-ui\n"]:
            with self.assertRaises(ValueError):
                m.sui_unit(name)
        for url in ["http://user:secret@127.0.0.1/app/", "ftp://127.0.0.1/",
                    "http://127.0.0.1/app/?token=secret", "http://127.0.0.1/app/#fragment"]:
            with self.assertRaises(ValueError):
                m.sui_url(url)

    def test_token_rejects_header_injection_and_getpass_echo_fallback(self):
        args = SimpleNamespace(sui_token_file=None)
        with patch.dict(os.environ, {"SUI_API_TOKEN": "abc\nToken: bad"}):
            with self.assertRaises(ValueError):
                m.sui_token(args)
        with patch.dict(os.environ, {"SUI_API_TOKEN": ""}):
            with patch.object(m.getpass, "getpass", side_effect=m.getpass.GetPassWarning("echo")):
                with self.assertRaises(ValueError):
                    m.sui_token(args)

    def test_partial_save_cannot_write_other_settings(self):
        api = m.SuiAPI(m.sui_url("http://127.0.0.1:2095/app/"), "secret")
        with self.assertRaises(ValueError):
            api.save_tls(dict.fromkeys((*m.SUI_TLS_KEYS, "webPort"), "changed"))

    def test_panel_save_uses_only_web_listen_and_preserves_empty_value(self):
        api = m.SuiAPI(m.sui_url("http://127.0.0.1:2095/app/"), "secret")
        with patch.object(api, "request") as request:
            api.save_panel_listen("")
        self.assertEqual(json.loads(request.call_args.args[1]["data"]), {"webListen": ""})
        with self.assertRaises(ValueError):
            api.save_panel_listen("127.0.0.1;reboot")


class RealTLSProbeTests(unittest.TestCase):
    def test_real_sni_host_chain_and_leaf_fingerprint(self):
        openssl = os.environ.get("REALITY_SITE_TEST_OPENSSL") or shutil.which("openssl")
        if not openssl:
            self.skipTest("本地未提供 OpenSSL；CI Debian/Ubuntu 会运行此真实 TLS 检查。")
        with tempfile.TemporaryDirectory() as directory:
            paths = m.Paths(Path(directory))
            paths.cert_dir.mkdir(parents=True)
            # 仅在隔离临时目录生成测试 CA/证书，不修改系统信任库。
            subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-keyout", str(paths.key), "-out", str(paths.cert), "-days", "1",
                            "-subj", "/CN=files.example.com",
                            "-addext", "subjectAltName=DNS:files.example.com"],
                           check=True, capture_output=True, timeout=30)
            m.write(paths.at("/etc/ssl/certs/ca-certificates.crt"), paths.cert.read_bytes())
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(paths.cert, paths.key)
            server = socket.socket()
            server.bind(("127.0.0.1", 0))
            server.listen()
            server.settimeout(10)
            number = server.getsockname()[1]
            errors = []
            def serve():
                try:
                    for attempt in range(2):
                        sock, _ = server.accept()
                        try:
                            with context.wrap_socket(sock, server_side=True):
                                pass
                        except OSError:
                            # 只做握手的客户端可能在 TLS 1.3 后续消息前关闭连接。
                            sock.close()
                except Exception as error:
                    errors.append(error)
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                binder = m.SuiBinder(m.Deployment(paths))
                endpoint = m.SuiEndpoint("https", "files.example.com", number, "/")
                binder.probe([endpoint])
                with self.assertRaises(ssl.SSLCertVerificationError):
                    binder.probe([m.SuiEndpoint("https", "wrong.example.com", number, "/")])
                thread.join(12)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
            finally:
                server.close()


if __name__ == "__main__":
    unittest.main()
