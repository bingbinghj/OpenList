#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S-UI 共享访问层的隔离回归：真实临时文件/SQLite，模拟 Linux 权限和外部边界。

不读取宿主认证资料、不调用真实 S-UI/systemd、不访问网络。令牌均是测试专用
字符串；负例检查日志和异常不包含其内容。Windows 上只模拟 uid/权限位，文件
内容、inode、硬链接数、SQL 查询和只读数据库仍由真实临时文件参与验证。
"""
import contextlib
import copy
import io
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import warnings

import manager as m


class StatView:
    """保留真实 stat 的所有字段，仅替换测试需要的 Linux 权限或所有者字段。"""
    def __init__(self, original, changes):
        self.original = original
        self.changes = changes

    def __getattr__(self, name):
        return self.changes[name] if name in self.changes else getattr(self.original, name)


@contextlib.contextmanager
def linux_metadata(root, overrides=None):
    """给临时普通文件建立 root/0600 的可移植权限视图，不修改真实所有者。

    path stat/lstat 与打开后的 fstat 使用同一视图，防止测试只绕过其中一层。
    文件类型、实际长度及链接数默认保持真实值；负例可以单独覆盖目标字段。
    """
    originals = os.stat, os.lstat, os.fstat
    normalize = lambda value: os.path.normcase(os.path.abspath(os.fsdecode(value)))
    task_root = normalize(root)
    rules = {normalize(path): values for path, values in (overrides or {}).items()}
    identities = {}
    for path in Path(root).rglob("*"):
        for reader in originals[:2]:
            try:
                record = reader(path)
            except OSError:
                continue
            identities[(record.st_dev, record.st_ino)] = normalize(path)

    def decorated(record, path=None):
        if path is not None and not isinstance(path, int):
            name = normalize(path)
        else:
            name = identities.get((record.st_dev, record.st_ino))
        try:
            inside = name is not None and os.path.commonpath([task_root, name]) == task_root
        except ValueError:
            inside = False  # Windows 的不同盘符属于测试目录之外。
        if not inside:
            return record
        changes = {"st_uid": 0}
        if stat.S_ISREG(record.st_mode):
            changes["st_mode"] = stat.S_IFREG | 0o600
        changes.update(rules.get(name, {}))
        return StatView(record, changes)

    with patch.object(m.os, "stat", side_effect=lambda path, *a, **kw:
                      decorated(originals[0](path, *a, **kw), path)), \
            patch.object(m.os, "lstat", side_effect=lambda path, *a, **kw:
                         decorated(originals[1](path, *a, **kw), path)), \
            patch.object(m.os, "fstat", side_effect=lambda fd:
                         decorated(originals[2](fd))):
        yield


class IsolatedAccessCase(unittest.TestCase):
    SECRET = "sui-access-test-secret-never-production"

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        root = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(root)
        self.paths = m.Paths(self.root)
        self.stdout = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stderr = self.stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.stack.enter_context(patch.dict(os.environ, {"SUI_API_TOKEN": ""}))
        self.stack.enter_context(patch.object(m.subprocess, "run",
            side_effect=AssertionError("访问层测试禁止执行真实系统命令")))
        self.stack.enter_context(patch.object(m.socket, "create_connection",
            side_effect=AssertionError("访问层测试禁止访问网络")))
        self.hidden = self.stack.enter_context(patch.object(m.getpass, "getpass",
            side_effect=AssertionError("没有声明的隐藏输入不应发生")))
        self.binary = self.root / "custom-install" / "sui"
        m.write(self.binary, "fixture binary, never executed")
        database = self.root / "custom-data" / "s-ui.db"
        database.parent.mkdir(parents=True)
        self.service = m.SuiService("custom-sui.service", self.binary,
                                    database.parent, database, 77)
        self.deployment = m.Deployment(self.paths, runner=self.unexpected_command)
        self.binder = m.SuiBinder(self.deployment, sleeper=lambda value: None)

    @staticmethod
    def unexpected_command(args, **kwargs):
        raise AssertionError("未模拟命令，不得执行 S-UI CLI：" + repr(args))

    @staticmethod
    def args(**values):
        defaults = dict(sui_token_file=None, sui_new_token=False, sui_url=None,
                        sui_connect=None, sui_ca_file=None, sui_api_insecure=False)
        defaults.update(values)
        return SimpleNamespace(**defaults)

    def token_file(self, name="fixture.token", value=None):
        path = self.root / name
        m.write(path, (value if value is not None else self.SECRET + "\n"), 0o600)
        return path

    def assert_secret_absent(self, error=None, secrets=()):
        text = self.stdout.getvalue() + self.stderr.getvalue()
        if error is not None:
            text += str(error)
        for value in (self.SECRET, *secrets):
            self.assertNotIn(value, text)


class TokenFileTests(IsolatedAccessCase):
    def test_private_regular_single_link_file_accepts_token_and_length_boundary(self):
        for value in (self.SECRET, "x" * 4096):
            with self.subTest(length=len(value)):
                path = self.token_file(value=value + "\n")
                before = path.read_bytes()
                with linux_metadata(self.root):
                    self.assertEqual(m.read_sui_token_file(path), value)
                self.assertEqual(path.read_bytes(), before)
        self.assert_secret_absent()

    def test_symlink_and_real_hardlink_are_rejected_without_changing_target(self):
        target = self.token_file()
        before = target.read_bytes()
        link = self.root / "alias.token"
        try:
            link.symlink_to(target)
        except OSError:
            # Windows 没有创建符号链接权限时，使用同样的 lstat 类型负例。
            with linux_metadata(self.root, {target: {"st_mode": stat.S_IFLNK | 0o600}}):
                with self.assertRaises((ValueError, OSError)) as caught:
                    m.read_sui_token_file(target)
        else:
            with linux_metadata(self.root):
                with self.assertRaises((ValueError, OSError)) as caught:
                    m.read_sui_token_file(link)
            link.unlink()
        self.assert_secret_absent(caught.exception)
        os.link(target, link)
        self.assertEqual(target.stat().st_nlink, 2)
        with linux_metadata(self.root):
            with self.assertRaises((ValueError, OSError)) as caught:
                m.read_sui_token_file(target)
        self.assert_secret_absent(caught.exception)
        self.assertEqual(target.read_bytes(), before)

    def test_nonroot_public_permissions_and_nonregular_types_are_rejected(self):
        path = self.token_file()
        changes = ({"st_uid": 1000}, {"st_mode": stat.S_IFREG | 0o644},
                   {"st_mode": stat.S_IFREG | 0o660}, {"st_mode": stat.S_IFREG | 0o604},
                   {"st_mode": stat.S_IFIFO | 0o600}, {"st_mode": stat.S_IFDIR | 0o600})
        for change in changes:
            with self.subTest(change=change), linux_metadata(self.root, {path: change}):
                with self.assertRaises((ValueError, OSError)) as caught:
                    m.read_sui_token_file(path)
            self.assert_secret_absent(caught.exception)

    def test_invalid_payloads_and_oversize_fail_without_logging_the_payload(self):
        values = (b"", b"\n\t\n", b"\xff", self.SECRET + " unexpected-space",
                  self.SECRET + "\r\nInjected: value", self.SECRET + "\x00suffix", "x" * 4097)
        for value in values:
            with self.subTest(value_type=type(value).__name__, length=len(value)):
                path = self.token_file(value=value)
                before = path.read_bytes()
                with linux_metadata(self.root):
                    with self.assertRaises((ValueError, OSError)) as caught:
                        m.read_sui_token_file(path)
                self.assert_secret_absent(caught.exception)
                self.assertEqual(path.read_bytes(), before)

    def test_missing_token_is_not_created_or_silently_replaced(self):
        path = self.root / "missing.token"
        with linux_metadata(self.root):
            with self.assertRaises((ValueError, OSError)) as caught:
                m.read_sui_token_file(path)
        self.assertFalse(path.exists())
        self.assert_secret_absent(caught.exception)

    def test_replaced_file_between_check_and_open_is_rejected_before_payload_read(self):
        # 用真实 inode 变化模拟检查后被管理员/其它进程替换，不伪造 fstat 身份。
        path = self.token_file("original.token")
        replacement = self.token_file("replacement.token", "replacement-test-token\n")
        open_file = os.open
        observed = []

        def changed_file(value, flags, *args, **kwargs):
            if Path(value) == path:
                observed.append(flags)
                os.replace(replacement, path)
            return open_file(value, flags, *args, **kwargs)

        with linux_metadata(self.root), patch.object(m.os, "open", side_effect=changed_file), \
                patch.object(m.os, "fdopen", side_effect=AssertionError("身份变化后不能读取令牌")):
            with self.assertRaises(ValueError) as caught:
                m.read_sui_token_file(path)
        self.assertEqual(len(observed), 1)
        for option in (getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_NONBLOCK", 0)):
            if option:
                self.assertTrue(observed[0] & option)
        self.assertEqual(path.read_bytes(), b"replacement-test-token\n")
        self.assert_secret_absent(caught.exception, secrets=("replacement-test-token",))


class TokenSelectionTests(IsolatedAccessCase):
    def test_explicit_file_precedes_env_and_does_not_inspect_bad_default_file(self):
        path = self.token_file(value="explicit-test-token\n")
        default = self.root / "not-existing-auto.token"
        with linux_metadata(self.root), patch.dict(os.environ, {"SUI_API_TOKEN": "env-test-token"}):
            self.assertEqual(m.sui_token(self.args(sui_token_file=str(path)), default_file=default),
                             "explicit-test-token")
        self.hidden.assert_not_called()
        self.assert_secret_absent(secrets=("explicit-test-token", "env-test-token"))

    def test_env_precedes_saved_default_and_saved_default_precedes_hidden_input(self):
        path = self.token_file(value="saved-test-token\n")
        with linux_metadata(self.root), patch.dict(os.environ, {"SUI_API_TOKEN": "env-test-token"}):
            self.assertEqual(m.sui_token(self.args(), default_file=path), "env-test-token")
        with linux_metadata(self.root):
            self.assertEqual(m.sui_token(self.args(), default_file=path), "saved-test-token")
        with linux_metadata(self.root, {path: {"st_mode": stat.S_IFREG | 0o644}}):
            with self.assertRaises((ValueError, OSError)) as caught:
                m.sui_token(self.args(), default_file=path)
        self.hidden.assert_not_called()
        self.assert_secret_absent(caught.exception)
        self.assert_secret_absent(secrets=("saved-test-token", "env-test-token"))

    def test_missing_automatic_file_uses_hidden_input_but_missing_explicit_file_fails(self):
        missing = self.root / "missing.token"
        with patch.object(m.getpass, "getpass", return_value="hidden-test-token") as hidden:
            self.assertEqual(m.sui_token(self.args(), default_file=missing), "hidden-test-token")
        hidden.assert_called_once()
        with linux_metadata(self.root):
            with self.assertRaises((ValueError, OSError)):
                m.sui_token(self.args(sui_token_file=str(missing)))
        self.hidden.assert_not_called()
        self.assertFalse(missing.exists())
        self.assert_secret_absent(secrets=("hidden-test-token",))

    def test_new_token_ignores_env_and_automatic_file_and_never_persists_input(self):
        path = self.token_file(value="saved-test-token\n")
        before = path.read_bytes()
        with linux_metadata(self.root), patch.dict(os.environ, {"SUI_API_TOKEN": "old invalid token"}), \
                patch.object(m.getpass, "getpass", return_value="new-test-token") as hidden:
            self.assertEqual(m.sui_token(self.args(sui_new_token=True), default_file=path), "new-test-token")
        hidden.assert_called_once()
        self.assertEqual(path.read_bytes(), before)
        self.assert_secret_absent(secrets=("saved-test-token", "new-test-token"))

    def test_new_token_and_explicit_file_conflict_before_any_hidden_input(self):
        path = self.token_file()
        before = path.read_bytes()
        with linux_metadata(self.root):
            with self.assertRaises(ValueError) as caught:
                m.sui_token(self.args(sui_new_token=True, sui_token_file=str(path)))
        self.hidden.assert_not_called()
        self.assertEqual(path.read_bytes(), before)
        self.assert_secret_absent(caught.exception)

    def test_invalid_env_or_hidden_token_and_echo_fallback_are_rejected_safely(self):
        for source in ("env", "hidden"):
            with self.subTest(source=source):
                bad = self.SECRET + "\r\nInjected: value"
                if source == "env":
                    scope = patch.dict(os.environ, {"SUI_API_TOKEN": bad})
                else:
                    scope = patch.object(m.getpass, "getpass", return_value=bad)
                with scope, self.assertRaises(ValueError) as caught:
                    m.sui_token(self.args())
                self.assert_secret_absent(caught.exception)

        def unsafe_getpass(prompt):
            warnings.warn("fixture: would echo the token", m.getpass.GetPassWarning)
            return self.SECRET

        for failure in (EOFError("fixture EOF"), OSError("fixture tty missing"), unsafe_getpass):
            with self.subTest(failure=type(failure).__name__), \
                    patch.object(m.getpass, "getpass", side_effect=failure), \
                    patch("builtins.input", side_effect=AssertionError("禁止回显输入")):
                with self.assertRaises(ValueError) as caught:
                    m.sui_token(self.args())
                self.assert_secret_absent(caught.exception)


class NativePanelSettingsTests(IsolatedAccessCase):
    VALUES = {"webListen": "::", "webDomain": "panel.example.com", "webPort": "2095",
              "webPath": "/private-panel/", "webCertFile": "/etc/ssl/panel.pem",
              "webKeyFile": "/etc/ssl/panel.key", "webURI": ""}

    def seed_database(self, values=None, *, table="settings"):
        with contextlib.closing(sqlite3.connect(self.service.database)) as database:
            database.execute("CREATE TABLE " + table + " (key TEXT PRIMARY KEY, value TEXT)")
            rows = dict(self.VALUES if values is None else values)
            rows.update(subPort="8444", token=self.SECRET, unrelatedSetting="do not expose")
            database.executemany("INSERT INTO " + table + " VALUES (?, ?)", rows.items())
            database.commit()

    def test_native_read_returns_only_seven_panel_keys_without_setting_cli(self):
        self.seed_database()
        before = self.service.database.read_bytes()
        self.assertEqual(self.binder.native_panel_settings(self.service), self.VALUES)
        self.assertEqual(self.service.database.read_bytes(), before)
        self.assert_secret_absent()

    def test_native_connection_is_readonly_and_query_only_without_creating_sidecars(self):
        self.seed_database()
        before = {path.name: path.read_bytes() for path in self.service.db_folder.iterdir()}
        connect = sqlite3.connect
        calls, statements = [], []

        def observed_connect(*args, **kwargs):
            calls.append((args, kwargs))
            database = connect(*args, **kwargs)
            database.set_trace_callback(statements.append)
            return database

        with patch.object(m.sqlite3, "connect", side_effect=observed_connect):
            self.assertEqual(self.binder.native_panel_settings(self.service), self.VALUES)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][1].get("uri"))
        self.assertIn("mode=ro", str(calls[0][0][0]))
        pragmas = ["".join(sql.lower().split()).rstrip(";") for sql in statements]
        self.assertTrue(any(sql in ("pragmaquery_only=on", "pragmaquery_only=1") for sql in pragmas))
        selects = [sql for sql in statements if sql.lstrip().lower().startswith("select")]
        self.assertTrue(selects)
        self.assertTrue(all("where" in sql.lower() for sql in selects),
                        "不能先读取整张 settings 表再在 Python 中过滤认证等其它字段")
        self.assertEqual({path.name: path.read_bytes() for path in self.service.db_folder.iterdir()}, before)
        self.assert_secret_absent()

    def test_missing_database_bad_database_or_missing_table_returns_empty_without_writes(self):
        self.assertEqual(self.binder.native_panel_settings(self.service), {})
        self.assertFalse(self.service.database.exists())
        m.write(self.service.database, b"not SQLite: " + self.SECRET.encode("ascii"))
        before = self.service.database.read_bytes()
        self.assertEqual(self.binder.native_panel_settings(self.service), {})
        self.assertEqual(self.service.database.read_bytes(), before)
        self.service.database.unlink()
        self.seed_database(table="unrelated_table")
        before = self.service.database.read_bytes()
        self.assertEqual(self.binder.native_panel_settings(self.service), {})
        self.assertEqual(self.service.database.read_bytes(), before)
        self.assert_secret_absent()

        # 畸形 schema 可以绕过 TEXT affinity 或主键约束，读取器仍须拒绝不兼容值。
        rows_cases = ([('webPort', '2095'), ('webPort', '2096')],
                      [('webPort', 2095)], [('webDomain', b'binary-value')],
                      [('webDomain', 'x' * 4097)], [('webPort', '2095')] * 15)
        for rows in rows_cases:
            with self.subTest(rows=len(rows), value_type=type(rows[0][1]).__name__):
                self.service.database.unlink()
                with contextlib.closing(sqlite3.connect(self.service.database)) as database:
                    database.execute('CREATE TABLE settings (key, value)')
                    database.executemany('INSERT INTO settings VALUES (?, ?)', rows)
                    database.commit()
                before = self.service.database.read_bytes()
                self.assertEqual(self.binder.native_panel_settings(self.service), {})
                self.assertEqual(self.service.database.read_bytes(), before)
                self.assert_secret_absent()


class SavedAccessCase(IsolatedAccessCase):
    ENDPOINT = {"scheme": "https", "host": "saved.example.com", "port": 2995,
                "path": "/saved-panel/", "connect": "::1"}

    def identity(self):
        return {"owner": "reality-site-setup", "service": self.service.unit,
                "binary": str(self.service.binary), "db_folder": str(self.service.db_folder)}

    def record_paths(self):
        return (self.paths.sui_monthly_config, self.paths.sui_monthly_receipt,
                self.paths.sui_panel, self.paths.sui_binding,
                self.paths.at("/var/lib/reality-site/s-ui-route-guard.json"))

    def clear_records(self):
        for path in self.record_paths():
            path.unlink(missing_ok=True)

    def seed_record(self, kind, *, change=None, endpoint=None):
        endpoint = copy.deepcopy(endpoint or self.ENDPOINT)
        receipt = dict(self.identity(), endpoint=endpoint)
        if kind == "monthly":
            config = {"schema": 1, "owner": "reality-site-setup", "service": self.service.unit,
                      "endpoint": endpoint, "token_file": self.monthly_token_path(),
                      "client_ids": [1], "first_reset": "2026-12-20T00:00:00",
                      "anchor_day": 20, "anchor_time": "00:00:00", "timezone": "Asia/Shanghai",
                      "reenable_disabled": False}
            # 使用正式验证器种完整有效计划，不 mock 或绕过配置版本和日历校验。
            config = m.monthly_module().validate_config(config)
            receipt["endpoint"] = config["endpoint"]
            m.save_json(self.paths.sui_monthly_config, config)
            path = self.paths.sui_monthly_receipt
        elif kind == "panel":
            receipt.update(closed=True, previous_listen="::")
            path = self.paths.sui_panel
        elif kind == "binding":
            receipt.pop("endpoint")
            receipt["web"] = endpoint
            path = self.paths.sui_binding
        elif kind == "route":
            receipt.update(schema=1, status="active")
            path = self.paths.at("/var/lib/reality-site/s-ui-route-guard.json")
        else:
            raise AssertionError("未定义回执类型：" + kind)
        receipt.update(change or {})
        m.save_json(path, receipt)
        return path

    def monthly_token_path(self):
        # 月度配置的路径必须是 Linux 绝对路径；Windows 单元测试在读文件边界
        # 映射此虚拟根路径，生产 Linux 的临时目录本身就是合法的绝对路径。
        return ("/etc/reality-site/s-ui-monthly.token" if os.name == "nt" else
                str(self.paths.sui_monthly_token))

    def seed_monthly_token(self, *, change=None):
        self.seed_record("monthly", change=change)
        m.write(self.paths.sui_monthly_token, self.SECRET + "\n", 0o600)
        return self.paths.sui_monthly_token

    def file_snapshot(self):
        return {str(path.relative_to(self.root)): path.read_bytes()
                for path in self.root.rglob("*") if path.is_file()}

    @staticmethod
    def endpoint_values(value):
        if isinstance(value, m.SuiEndpoint):
            return {key: getattr(value, key) for key in ("scheme", "host", "port", "path", "connect")}
        return value


class SavedEndpointTests(SavedAccessCase):
    def test_same_instance_monthly_panel_tls_and_route_records_are_reused_without_writes(self):
        for kind in ("monthly", "panel", "binding", "route"):
            with self.subTest(kind=kind):
                self.clear_records()
                self.seed_record(kind)
                before = self.file_snapshot()
                with linux_metadata(self.root):
                    endpoint = self.binder.saved_web_endpoint(self.service)
                self.assertEqual(self.endpoint_values(endpoint), self.ENDPOINT)
                self.assertEqual(self.file_snapshot(), before)
                self.assert_secret_absent()

    def test_foreign_incomplete_insecure_or_inconsistent_records_are_not_used(self):
        changes = ({"owner": "another-manager"}, {"service": "other-sui.service"},
                   {"binary": str(self.root / "another-install" / "sui")},
                   {"db_folder": str(self.root / "other-data")}, {"binary": None})
        for kind in ("monthly", "panel", "binding", "route"):
            for change in changes:
                with self.subTest(kind=kind, change=change):
                    self.clear_records()
                    self.seed_record(kind, change=change)
                    before = self.file_snapshot()
                    with linux_metadata(self.root):
                        self.assertFalse(self.binder.saved_web_endpoint(self.service))
                    self.assertEqual(self.file_snapshot(), before)

        for field, value in (("schema", 2), ("owner", "another-manager"),
                             ("service", "other-sui.service")):
            with self.subTest(config_field=field):
                self.clear_records()
                self.seed_record("monthly")
                config = m.read_json(self.paths.sui_monthly_config)
                config[field] = value
                m.save_json(self.paths.sui_monthly_config, config)
                with linux_metadata(self.root):
                    self.assertFalse(self.binder.saved_web_endpoint(self.service))
        self.clear_records()
        path = self.seed_record("monthly")
        receipt = m.read_json(path)
        receipt["endpoint"] = dict(self.ENDPOINT, path="/different-panel/")
        m.save_json(path, receipt)
        with linux_metadata(self.root):
            self.assertFalse(self.binder.saved_web_endpoint(self.service))

        self.clear_records()
        path = self.seed_record("panel")
        with linux_metadata(self.root, {path: {"st_mode": stat.S_IFREG | 0o644}}):
            self.assertFalse(self.binder.saved_web_endpoint(self.service))
        self.assert_secret_absent()


class PanelEndpointTests(SavedAccessCase):
    NATIVE = {"webListen": "::", "webDomain": "native.example.com", "webPort": "2095",
              "webPath": "/native-panel/", "webCertFile": "", "webKeyFile": "", "webURI": ""}

    def setUp(self):
        super().setUp()
        self.binder.native_panel_settings = Mock(return_value=dict(self.NATIVE))
        self.binder.saved_web_endpoint = Mock(return_value=None)
        self.binder.local_addresses = Mock(return_value={"127.0.0.1", "::1", "198.51.100.7", "2001:db8::7"})
        self.binder.listeners = Mock()
        self.ask = self.stack.enter_context(patch.object(m, "ask",
            side_effect=AssertionError("已知字段不应重复询问")))

    def test_native_tls_or_plaintext_components_win_over_stale_saved_values(self):
        for scheme in ("http", "https"):
            with self.subTest(scheme=scheme):
                native = dict(self.NATIVE)
                if scheme == "https":
                    native.update(webCertFile="/etc/ssl/native.pem", webKeyFile="/etc/ssl/native.key")
                self.binder.native_panel_settings.return_value = native
                endpoint = self.binder.panel_endpoint(self.args(), self.service, fallback=m.SuiEndpoint(**self.ENDPOINT))
                self.assertEqual(self.endpoint_values(endpoint),
                    {"scheme": scheme, "host": "native.example.com", "port": 2095,
                     "path": "/native-panel/", "connect": "::1"})
        self.binder.native_panel_settings.return_value = dict(self.NATIVE, webDomain="[2001:db8::99]")
        endpoint = self.binder.panel_endpoint(self.args(), self.service)
        self.assertEqual(endpoint.host, "2001:db8::99")
        self.assertEqual(endpoint.url, "http://[2001:db8::99]:2095/native-panel/")
        self.ask.assert_not_called()

    def test_explicit_url_skips_native_db_cache_and_prompts_and_checks_local_listener(self):
        self.binder.native_panel_settings.side_effect = AssertionError("显式 URL 不应读取数据库")
        self.binder.saved_web_endpoint.side_effect = AssertionError("显式 URL 不应读取缓存")
        args = self.args(sui_url="https://manual.example.com:4443/explicit/", sui_connect="::1")
        endpoint = self.binder.panel_endpoint(args, self.service)
        self.assertEqual(endpoint.url, args.sui_url)
        self.assertEqual(endpoint.connect, "::1")
        self.binder.listeners.assert_called_once_with(self.service, [endpoint])
        self.ask.assert_not_called()
        self.binder.listeners.reset_mock()
        args.sui_connect = "198.51.100.99"
        with self.assertRaises((ValueError, RuntimeError)):
            self.binder.panel_endpoint(args, self.service)
        self.binder.listeners.assert_not_called()

    def test_only_unknown_host_is_prompted_without_loopback_or_site_domain_default(self):
        self.binder.native_panel_settings.return_value = dict(self.NATIVE, webDomain="")
        with patch.object(m, "ask", return_value="access.example.com") as ask:
            endpoint = self.binder.panel_endpoint(self.args(), self.service)
        ask.assert_called_once()
        prompt = " ".join(str(value) for value in (*ask.call_args.args, *ask.call_args.kwargs.values()))
        for forbidden in ("127.0.0.1", "::1", "files.example.com"):
            self.assertNotIn(forbidden, prompt)
        self.assertEqual(self.endpoint_values(endpoint), {"scheme": "http", "host": "access.example.com",
            "port": 2095, "path": "/native-panel/", "connect": "::1"})
        # 官方设置与管理员输入都可能把 IPv6 写成 [地址]，两种来源统一规范化。
        with patch.object(m, "ask", return_value="[2001:db8::99]") as ask:
            endpoint = self.binder.panel_endpoint(self.args(), self.service)
        ask.assert_called_once()
        self.assertEqual(endpoint.host, "2001:db8::99")
        self.assertEqual(endpoint.url, "http://[2001:db8::99]:2095/native-panel/")

    def test_unreadable_native_state_asks_all_unknown_fields_including_local_connect(self):
        self.binder.native_panel_settings.return_value = {}
        prompted = []

        def answer(prompt, default=""):
            if "协议" in prompt:
                key, value = "scheme", "https"
            elif "端口" in prompt:
                key, value = "port", "2095"
            elif "路径" in prompt:
                key, value = "path", "/manual-panel/"
            elif "连接" in prompt:
                key, value = "connect", "::1"
            elif "域名" in prompt or "Host" in prompt or "公网" in prompt:
                key, value = "host", "access.example.com"
            else:
                raise AssertionError("未约定的提示：" + prompt)
            prompted.append(key)
            return value

        with patch.object(m, "ask", side_effect=answer) as ask:
            endpoint = self.binder.panel_endpoint(self.args(), self.service)
        self.assertEqual(ask.call_count, 5)
        self.assertEqual(set(prompted), {"scheme", "host", "port", "path", "connect"})
        self.assertEqual(self.endpoint_values(endpoint), {"scheme": "https", "host": "access.example.com",
            "port": 2095, "path": "/manual-panel/", "connect": "::1"})
        self.binder.listeners.assert_called_once_with(self.service, [endpoint])

    def test_native_listen_selects_correct_loopback_family_or_bound_local_address(self):
        pairs = (("", "127.0.0.1"), ("0.0.0.0", "127.0.0.1"), ("::", "::1"),
                 ("127.0.0.1", "127.0.0.1"), ("::1", "::1"),
                 ("198.51.100.7", "198.51.100.7"), ("2001:db8::7", "2001:db8::7"))
        for listen, connect in pairs:
            with self.subTest(listen=listen):
                self.binder.native_panel_settings.return_value = dict(self.NATIVE, webListen=listen)
                endpoint = self.binder.panel_endpoint(self.args(), self.service)
                self.assertEqual(endpoint.connect, connect)
        self.ask.assert_not_called()
        self.binder.listeners.reset_mock()
        self.binder.native_panel_settings.return_value = dict(self.NATIVE, webListen="198.51.100.99")
        with self.assertRaises((ValueError, RuntimeError)):
            self.binder.panel_endpoint(self.args(), self.service)
        self.binder.listeners.assert_not_called()

    def test_fallback_fills_missing_fields_and_web_uri_supplies_only_host(self):
        self.binder.native_panel_settings.return_value = {"webListen": "::",
            "webURI": "http://uri.example.com:8080/obsolete-path/"}
        endpoint = self.binder.panel_endpoint(self.args(), self.service, fallback=m.SuiEndpoint(**self.ENDPOINT))
        self.assertEqual(self.endpoint_values(endpoint), self.ENDPOINT)
        self.binder.native_panel_settings.return_value = dict(self.NATIVE, webDomain="",
            webURI="https://uri.example.com:8080/obsolete-path/")
        endpoint = self.binder.panel_endpoint(self.args(), self.service)
        self.assertEqual(self.endpoint_values(endpoint), {"scheme": "http", "host": "uri.example.com",
            "port": 2095, "path": "/native-panel/", "connect": "::1"})
        self.ask.assert_not_called()

        # 配了半套 TLS 不能猜协议或沿用旧 HTTPS，先要求管理员修复原生配置。
        self.binder.native_panel_settings.return_value = dict(self.NATIVE, webCertFile="/etc/ssl/only-cert.pem")
        with self.assertRaises((ValueError, RuntimeError)):
            self.binder.panel_endpoint(self.args(), self.service, fallback=m.SuiEndpoint(**self.ENDPOINT))


class AccessTokenTests(SavedAccessCase):
    def setUp(self):
        super().setUp()
        self.default_token_paths = []
        original = m.sui_token

        def isolated_token(args, default_file=None):
            self.default_token_paths.append(default_file)
            if os.name == "nt" and default_file == self.monthly_token_path():
                default_file = self.paths.sui_monthly_token
            return original(args, default_file=default_file)

        # 只映射 Windows 的虚拟 Linux 文件路径；完整计划验证、实例匹配、
        # 正式 sui_token 优先级与安全文件读取都保留，同时观察原始参数。
        self.stack.enter_context(patch.object(m, "sui_token", side_effect=isolated_token))

    def test_only_same_instance_existing_monthly_token_is_reused_without_general_copy(self):
        path = self.seed_monthly_token()
        before = self.file_snapshot()
        with linux_metadata(self.root):
            self.assertEqual(self.binder.access_token(self.args(), self.service), self.SECRET)
        self.assertEqual(self.default_token_paths[-1], self.monthly_token_path())
        self.hidden.assert_not_called()
        self.assertEqual(self.file_snapshot(), before)

        for change in ({"service": "other-sui.service"}, {"binary": str(self.root / "other" / "sui")},
                       {"db_folder": str(self.root / "other-data")}):
            with self.subTest(foreign=change):
                self.seed_monthly_token(change=change)
                before = self.file_snapshot()
                with linux_metadata(self.root), patch.object(m.getpass, "getpass", return_value="fresh-test-token") as hidden:
                    self.assertEqual(self.binder.access_token(self.args(), self.service), "fresh-test-token")
                hidden.assert_called_once()
                self.assertEqual(self.file_snapshot(), before)

        self.seed_monthly_token()
        path.unlink()
        before = self.file_snapshot()
        with linux_metadata(self.root), patch.object(m.getpass, "getpass", return_value="fresh-test-token") as hidden:
            self.assertEqual(self.binder.access_token(self.args(), self.service), "fresh-test-token")
        hidden.assert_called_once()
        self.assertFalse(path.exists())
        self.assertEqual(self.file_snapshot(), before)
        self.assert_secret_absent(secrets=("fresh-test-token",))

    def test_expired_api_does_not_replace_saved_token_and_new_input_stays_ephemeral(self):
        path = self.seed_monthly_token()
        self.binder.discover_service = Mock(return_value=self.service)
        self.binder.local_addresses = Mock(return_value={"127.0.0.1", "::1"})
        self.binder.listeners = Mock()
        self.binder.official_backup = Mock(side_effect=AssertionError("API 预检失败不应开始备份/变更"))
        api = SimpleNamespace(settings=Mock(side_effect=RuntimeError("S-UI API 未确认操作成功；请核对令牌。")))
        self.binder.api_factory = Mock(return_value=api)
        args = self.args(sui_url="http://access.example.com:2095/private-panel/", sui_connect="127.0.0.1")
        before = self.file_snapshot()
        with linux_metadata(self.root):
            with self.assertRaisesRegex(RuntimeError, "S-UI API") as caught:
                self.binder._panel(m.Settings(), args, enabled=False)
        self.assertEqual(self.binder.api_factory.call_args.args[1], self.SECRET)
        self.hidden.assert_not_called()
        self.assertEqual(self.file_snapshot(), before)
        self.assert_secret_absent(caught.exception)

        args.sui_new_token = True
        with linux_metadata(self.root), patch.object(m.getpass, "getpass", return_value="new-test-token") as hidden:
            with self.assertRaisesRegex(RuntimeError, "S-UI API") as caught:
                self.binder._panel(m.Settings(), args, enabled=False)
        hidden.assert_called_once()
        self.assertEqual(self.binder.api_factory.call_args.args[1], "new-test-token")
        self.assertEqual(path.read_text("utf-8"), self.SECRET + "\n")
        self.assertEqual(self.file_snapshot(), before)
        self.binder.official_backup.assert_not_called()
        self.assert_secret_absent(caught.exception, secrets=("new-test-token",))

        # 畸形方括号 Host 从 DB 或交互进入时，整个面板流程也必须在取令牌前停止。
        # 因而不仅验证纯 URL 解析失败，还阻断 credential/API 两个实际调用边界。
        self.binder.saved_web_endpoint = Mock(return_value=None)
        invalid_hosts = ("[127.0.0.1]", "[2001:db8::99", "2001:db8::99]",
                         "[not-ip]", "[2001:db8::99]:443", "[[::1]]")
        for source in ("native", "interactive"):
            for host in invalid_hosts:
                with self.subTest(source=source, host=host):
                    values = dict(PanelEndpointTests.NATIVE, webDomain=host if source == "native" else "")
                    self.binder.native_panel_settings = Mock(return_value=values)
                    self.binder.api_factory.reset_mock()
                    with linux_metadata(self.root), patch.object(m, "ask", return_value=host) as ask, \
                            patch.object(self.binder, "access_token",
                                         side_effect=AssertionError("坏 Host 不得读取令牌")) as token:
                        with self.assertRaises((ValueError, RuntimeError)) as caught:
                            self.binder._panel(m.Settings(), self.args(), enabled=False)
                    token.assert_not_called()
                    self.binder.api_factory.assert_not_called()
                    if source == "native":
                        ask.assert_not_called()
                    else:
                        ask.assert_called_once()
                    self.assertEqual(self.file_snapshot(), before)
                    self.assert_secret_absent(caught.exception)


class ServiceDiscoverySelectionTests(unittest.TestCase):
    """多实例只在交互时编号选择；只模拟服务枚举，不读取真实 /proc 或认证信息。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.paths = m.Paths(root)
        self.services = [m.SuiService(name, root / name / "sui", root / name,
                                     root / name / "s-ui.db", index + 10)
                         for index, name in enumerate(("a-sui.service", "b-sui.service"))]
        runner = lambda command, **kwargs: SimpleNamespace(returncode=0,
            stdout="\n".join(service.unit + " loaded active running fixture" for service in self.services))
        self.binder = m.SuiBinder(m.Deployment(self.paths, runner=runner))
        self.binder.service_record = Mock(side_effect=lambda unit, **kwargs:
            next(service for service in self.services if service.unit == unit))

    def test_multiple_services_accept_number_or_current_service_name(self):
        for value in ("2", "b-sui.service"):
            with self.subTest(value=value), contextlib.redirect_stdout(io.StringIO()) as output, \
                    patch.object(m.sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
                    patch.object(m, "ask", return_value=value) as ask:
                chosen = self.binder.discover_service()
                self.assertEqual(chosen, self.services[1])
                self.assertIn("1: a-sui.service", output.getvalue())
                self.assertIn("2: b-sui.service", output.getvalue())
                ask.assert_called_once()

    def test_multiple_services_do_not_guess_when_noninteractive(self):
        with patch.object(m.sys, "stdin", SimpleNamespace(isatty=lambda: False)), \
                patch.object(m, "ask", side_effect=AssertionError("后台任务不询问")) as ask:
            with self.assertRaisesRegex(RuntimeError, "--sui-service"):
                self.binder.discover_service()
            ask.assert_not_called()

    def test_unique_service_is_selected_without_input(self):
        self.services = self.services[:1]
        with patch.object(m, "ask", side_effect=AssertionError("唯一实例不询问")) as ask:
            self.assertEqual(self.binder.discover_service(), self.services[0])
            ask.assert_not_called()

    def test_multiple_services_empty_input_never_selects_first(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                patch.object(m.sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
                patch.object(m, "ask", return_value=""):
            with self.assertRaisesRegex(ValueError, "本轮列出"):
                self.binder.discover_service()

    def test_zero_cancels_multiple_service_selection(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                patch.object(m.sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
                patch.object(m, "ask", return_value="0"):
            with self.assertRaises(m.OperationInterrupted):
                self.binder.discover_service()


if __name__ == "__main__":
    unittest.main()
