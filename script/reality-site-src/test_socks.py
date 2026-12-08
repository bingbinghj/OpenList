"""SOCKS5 专用用户/入站的隔离回归测试；不连接面板、网络或系统服务。

官方 API 的摘要/完整对象、initUsers 关联和丢弃 users 的行为在内存模拟；
备份只操作 TemporaryDirectory 内的测试 SQLite，所有外部命令被 runner
替换。本机认证协议用内存 socket 模拟，绝不绑定实际 1080 或 443 端口。
"""
import contextlib
import copy
import datetime
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
import urllib.parse

import manager as host


spec = importlib.util.spec_from_file_location("reality_socks_test_helper", Path(__file__).with_name("sui-socks.py"))
socks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(socks)


def existing_client():
    return {"id": 7, "enable": True, "name": "old-user", "config": {"vless": {"name": "old-user", "uuid": "keep-old-uuid"}},
            "inbounds": [4], "links": [{"type": "local", "uri": "keep-original-link", "remark": "old-vless"}],
            "volume": 12345678, "expiry": 1999999999, "up": 345, "down": 678,
            "desc": "keep existing description", "group": "old-group", "remark": "old remark", "autoReset": True,
            "resetDays": 30, "nextReset": 1888888888, "delayStart": False, "totalUp": 10, "totalDown": 20}


class MonthlyLock:
    def __init__(self):
        self.locked = False
        self.enabled = False
        self.checks = []

    @contextlib.contextmanager
    def lock(self):
        if self.locked:
            raise AssertionError("共享锁不能重入")
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def existing(self):
        return {"fixture": True}

    def existing_state(self, value):
        assert self.locked
        return {"keep-ledger": True}

    def timer_enabled(self):
        return self.enabled

    def post_lock_check(self, allowed, *, announce=True):
        assert not self.locked
        self.checks.append((allowed, announce))


class OfficialAPI:
    """模拟已核对的 S-UI v1.6.10，不向真实网络发送任何请求。"""
    def __init__(self, lock):
        self.lock = lock
        self.clients = {7: existing_client()}
        self.inbounds = {4: {"id": 4, "type": "vless", "tag": "old-vless", "enable": True, "tls_id": 8,
                             "listen": "127.0.0.1", "listen_port": 1443,
                             "addrs": [{"server": "old.example.com", "server_port": 443}], "out_json": {"keep": True}}}
        self.running = True
        self.maintenance = False
        self.calls, self.saves, self.starts = [], [], []
        self.auth_users = {}
        self.created_clients, self.created_inbounds = set(), set()
        self.next_client, self.next_inbound = 20, 30
        self.lose_reply_at = None
        self.reject_at = None
        self.mutate_on_bound = None
        self.mutated = False
        self.short_full_client = False
        self.bad_schema = None

    def request(self, name, form=None):
        assert self.lock.locked, "所有 API 必须在共享锁内调用"
        self.calls.append((name, copy.deepcopy(form)))
        if form is None:
            split = urllib.parse.urlsplit(name)
            if split.path == "status":
                return {"sbd": {"running": self.running, "maintenance": self.maintenance}}
            key = split.path
            if key not in ("clients", "inbounds"):
                raise AssertionError("不应读取无关 API：" + name)
            if self.bad_schema == key:
                return {"wrong-wrapper": []}
            values = self.clients if key == "clients" else self.inbounds
            query = urllib.parse.parse_qs(split.query)
            if "id" in query:
                selected = values.get(int(query["id"][0]))
                if selected is None:
                    return {key: None}
                result = copy.deepcopy(selected)
                if key == "clients" and self.short_full_client and result["id"] in self.created_clients:
                    result.pop("config")
                return {key: [result]}
            if key == "clients":
                # 官方 GetAll 不包含 config/links，调用方必须按 ID 获取。
                return {key: [{field: copy.deepcopy(value) for field, value in client.items() if field not in ("config", "links")}
                              for client in self.clients.values()]}
            if self.created_inbounds and self.mutate_on_bound and not self.mutated:
                self.mutated = True
                self.mutate_on_bound(self)
            result = []
            for inbound in self.inbounds.values():
                row = {field: copy.deepcopy(inbound[field]) for field in
                       ("id", "type", "tag", "enable", "tls_id", "listen", "listen_port")}
                row["users"] = [client["name"] for client in self.clients.values() if inbound["id"] in client["inbounds"]]
                result.append(row)
            return {key: result}
        if name != "save":
            raise AssertionError("不应写入非 save API")
        self.saves.append(copy.deepcopy(form))
        sequence = len(self.saves)
        if self.reject_at == sequence:
            raise RuntimeError("fixture rejected with sensitive response; never display")
        data = json.loads(form["data"])
        if form["object"] == "clients":
            assert form["action"] == "new", "不能修改任何既有客户端"
            assert not data.get("id") and data["inbounds"] == []
            assert set(data["config"]) == {"socks"}
            assert data["config"]["socks"]["username"] == data["name"]
            assert data["config"]["socks"]["password"]
            assert not any(client["name"] == data["name"] for client in self.clients.values())
            data["id"] = self.next_client
            self.next_client += 1
            self.clients[data["id"]] = data
            self.created_clients.add(data["id"])
        elif form["object"] == "inbounds" and form["action"] == "new":
            assert data["enable"] is False, "初次创建不允许启动未验证入站"
            assert data["type"] == "socks" and "users" not in data
            selected = int(form["initUsers"])
            assert selected in self.created_clients and self.clients[selected]["enable"] is True
            data["id"] = self.next_inbound
            self.next_inbound += 1
            data["out_json"] = {"type": "socks", "version": "5"}
            data.pop("users", None)  # 官方 Inbound.UnmarshalJSON 会删除这个字段。
            self.inbounds[data["id"]] = data
            self.created_inbounds.add(data["id"])
            self.clients[selected]["inbounds"].append(data["id"])
            self.clients[selected]["links"].append({"type": "local", "uri": "fixture-authenticated-socks-link", "remark": data["tag"]})
        elif form["object"] == "inbounds" and form["action"] == "edit":
            assert data["id"] in self.created_inbounds, "只能操作本次新入站"
            old = self.inbounds[data["id"]]
            assert {key: value for key, value in data.items() if key != "enable"} == {
                key: value for key, value in old.items() if key != "enable"}, "只允许改 enable"
            self.inbounds[data["id"]] = data
            if data["enable"]:
                users = [copy.deepcopy(client["config"]["socks"]) for client in self.clients.values()
                         if client["enable"] and data["id"] in client["inbounds"]]
                assert users and all(user.get("username") and user.get("password") for user in users)
                self.auth_users[data["id"]] = users
                self.starts.append({"id": data["id"], "users": users, "save_sequence": sequence})
            else:
                self.auth_users.pop(data["id"], None)
        else:
            raise AssertionError("禁止操作任何无关对象或 API")
        if self.lose_reply_at == sequence:
            raise OSError("fixture reply lost; secret body must not escape")
        return {"clients": [], "inbounds": []}


@unittest.skipUnless(os.name != "posix" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                     "Linux 真实私有文件检查要求 root；Windows 仅运行 mock 边界")
class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.temp = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="socks-isolated-test-"))
        self.paths = host.Paths(Path(self.temp))
        self.lock = MonthlyLock()
        self.api = OfficialAPI(self.lock)
        self.original_clients, self.original_inbounds = copy.deepcopy(self.api.clients), copy.deepcopy(self.api.inbounds)
        self.system_calls = []
        self.ss_text = 'tcp LISTEN 0 128 127.0.0.1:2095 0.0.0.0:* users:(("sui",pid=123,fd=4))\n'
        self.ss_returncode = 0
        self.service = host.SuiService("fixture-sui.service", self.paths.at("/fixture/sui"),
                                      self.paths.at("/fixture/db"), self.paths.at("/fixture/db/s-ui.db"), 123)
        self.service.database.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(self.service.database)) as db:
            db.execute("CREATE TABLE fixture (value TEXT)")
            db.execute("INSERT INTO fixture VALUES ('preserve fixture only')")
            db.commit()
        self.before_db = self.service.database.read_bytes()
        self.deployment = host.Deployment(self.paths, runner=self.runner)
        self.binder = host.SuiBinder(self.deployment, api_factory=lambda endpoint, token, **kwargs: self.api)
        self.binder.discover_service = MagicMock(return_value=self.service)
        self.binder.local_addresses = lambda: {"127.0.0.1", "::1", "198.51.100.10", "2001:db8::10"}
        self.binder.listeners = MagicMock()
        self.password_file = self.paths.at("/fixture/new-socks-password.txt")
        host.write(self.password_file, "fixture-only-password-123\n", 0o600)
        self.args = SimpleNamespace(socks_listen="127.0.0.1", socks_port=1080, socks_tag="socks5-test",
                                    socks_username="socks-test-user", socks_server="127.0.0.1",
                                    socks_password_file=str(self.password_file), sui_url="http://panel.example.com:2095/8888/",
                                    sui_connect="127.0.0.1", sui_service=None, sui_token_file=None,
                                    sui_ca_file=None, sui_api_insecure=False)
        self.manager = socks.SocksInstaller(self.deployment, host, binder=self.binder, monthly=self.lock,
                                            probe=self.probe, clock=lambda: datetime.datetime(2026, 12, 8, tzinfo=datetime.timezone.utc))
        self.stack.enter_context(patch.dict(os.environ, {"SUI_API_TOKEN": "fixture-api-token-never-log"}))
        self.output = self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.ask = self.stack.enter_context(patch.object(host, "ask", return_value="y"))
        if os.name != "posix":
            # NTFS 不提供 POSIX 0600；仅替换权限元数据边界，类型、链接、
            # 内容、API、状态机仍是实际代码。生产永不使用这个替换。
            self.stack.enter_context(patch.object(socks, "private_metadata", self.windows_private))

    @staticmethod
    def windows_private(metadata):
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise socks.SocksError("mock private file type/link refused")

    def runner(self, command, **kwargs):
        self.assertTrue(self.lock.locked)
        command = [str(value) for value in command]
        self.system_calls.append(command)
        if command == ["ss", "-H", "-lntup"]:
            return subprocess.CompletedProcess(command, self.ss_returncode, self.ss_text, "")
        if command[:2] == [str(self.service.binary), "backup"]:
            self.assertEqual(kwargs["env_overrides"]["SUI_DB_FOLDER"], str(self.service.db_folder))
            self.assertEqual(kwargs["env_overrides"]["SUI_API_TOKEN"], "")
            destination = Path(command[command.index("-output") + 1])
            # 使用 SQLite 原生一致性备份，但只能访问临时测试数据库。
            with contextlib.closing(sqlite3.connect(self.service.database)) as source:
                with contextlib.closing(sqlite3.connect(destination)) as target:
                    source.backup(target)
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError("不能启动真实系统命令：" + repr(command))

    def probe(self, connect, number, user, secret):
        self.assertTrue(self.lock.locked)
        self.assertEqual(connect, "::1" if self.args.socks_listen == "::" else self.args.socks_listen if self.args.socks_listen != "0.0.0.0" else "127.0.0.1")
        self.assertEqual(number, self.args.socks_port)
        self.assertEqual(self.api.auth_users[30], [{"username": user, "password": secret}])
        return {"no_auth_rejected": True, "correct_password_accepted": True,
                "wrong_password_rejected": True, "proxy_target_requested": False}

    def install(self):
        return self.manager.install(self.args)

    def assert_old_unchanged(self):
        self.assertEqual(self.api.clients[7], self.original_clients[7])
        self.assertEqual(self.api.inbounds[4], self.original_inbounds[4])
        self.assertEqual(self.service.database.read_bytes(), self.before_db)
        self.assertFalse(any(name in ("restartApp", "restartSb", "resetTraffic") for name, form in self.api.calls))
        self.assertFalse(any(form and form["object"] in ("settings", "config", "tls") for name, form in self.api.calls))
        self.assertFalse(any(name == "clients?id=7" for name, form in self.api.calls), "不得读取既有用户密码")

    def test_success_starts_only_after_disabled_binding_and_password_readback(self):
        receipt = self.install()
        self.assertEqual(receipt["status"], "active")
        self.assertEqual([(form["object"], form["action"]) for form in self.api.saves],
                         [("clients", "new"), ("inbounds", "new"), ("inbounds", "edit")])
        self.assertFalse(json.loads(self.api.saves[1]["data"])["enable"])
        self.assertEqual(self.api.saves[1]["initUsers"], "20")
        self.assertEqual(self.api.starts[0]["save_sequence"], 3)
        self.assertEqual(len(self.api.starts), 1)
        self.assertEqual(self.api.clients[20]["inbounds"], [30])
        self.assertEqual(self.lock.checks, [(False, False)])
        self.assertFalse(self.lock.locked)
        self.assert_old_unchanged()
        self.assertNotIn("fixture-only-password-123", self.output.getvalue())
        self.assertNotIn("fixture-api-token-never-log", self.output.getvalue())
        self.assertIn("流量不限、永不过期", self.output.getvalue())
        self.assertIn("不共享", self.output.getvalue())
        backup = Path(receipt["backup"])
        self.assertTrue((backup / "s-ui-before.db").exists())
        self.assertEqual(socks.private_read(backup / "credentials.json")["password"], "fixture-only-password-123")

    def test_ipv6_wildcard_uses_local_v6_authentication_without_remote_probe(self):
        self.args.socks_listen, self.args.socks_server = "::", "2001:db8::10"
        receipt = self.install()
        self.assertEqual(receipt["parameters"]["listen"], "::")
        self.assertEqual(receipt["parameters"]["server"], "2001:db8::10")
        self.assertEqual(self.binder.listeners.call_args.args[1][0].connect, "::1")
        self.assert_old_unchanged()

    def test_name_conflict_stops_before_password_read_or_any_save(self):
        self.args.socks_username = "old-user"
        with patch.object(socks, "password_from_file", side_effect=AssertionError("cannot read password on conflict")):
            with self.assertRaisesRegex(socks.SocksError, "名称已存在"):
                self.install()
        self.assertEqual(self.api.saves, [])
        self.assert_old_unchanged()

    def test_tag_conflict_never_reconfigures_existing_inbound(self):
        self.args.socks_tag = "old-vless"
        with self.assertRaisesRegex(socks.SocksError, "标签已存在"):
            self.install()
        self.assertEqual(self.api.saves, [])
        self.assert_old_unchanged()

    def test_tcp_and_udp_port_conflicts_do_not_stop_existing_service(self):
        for protocol, state in (("tcp", "LISTEN"), ("udp", "UNCONN")):
            with self.subTest(protocol=protocol):
                self.ss_text = f'{protocol} {state} 0 0 [::]:1080 [::]:* users:(("frp",pid=99,fd=4))\n'
                with self.assertRaisesRegex(socks.SocksError, "已有 TCP/UDP 监听"):
                    self.install()
        self.assertEqual(self.api.saves, [])
        self.assert_old_unchanged()

    def test_disabled_configured_inbound_port_still_blocks_duplicate(self):
        self.api.inbounds[4]["listen_port"] = 1080
        self.api.inbounds[4]["enable"] = False
        with self.assertRaisesRegex(socks.SocksError, "其他 S-UI 入站"):
            self.install()
        self.assertEqual(self.api.saves, [])

    def test_failed_or_unrecognized_socket_inventory_never_assumes_port_free(self):
        self.ss_returncode = 1
        with self.assertRaisesRegex(socks.SocksError, "端口失败"):
            self.install()
        self.ss_returncode, self.ss_text = 0, "unexpected ss output\n"
        with self.assertRaisesRegex(socks.SocksError, "不能完整识别"):
            self.install()
        self.assertEqual(self.api.saves, [])

    def test_official_summary_is_not_used_for_editing_or_authentication(self):
        self.api.short_full_client = True
        with self.assertRaisesRegex(socks.SocksError, "完整字段"):
            self.install()
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(self.api.starts, [])
        self.assertEqual(socks.private_read(self.manager.receipt_path)["status"], "pending")

    def test_core_stopped_or_maintenance_refuses_creation_and_full_restart(self):
        for running, maintenance in ((False, False), (True, True)):
            self.api.running, self.api.maintenance = running, maintenance
            with self.assertRaisesRegex(socks.SocksError, "核心未运行"):
                self.install()
        self.assertEqual(self.api.saves, [])
        self.assert_old_unchanged()

    def test_incompatible_api_wrapper_stops_without_guessing_schema(self):
        self.api.bad_schema = "clients"
        with self.assertRaisesRegex(socks.SocksError, "响应格式不兼容"):
            self.install()
        self.assertEqual(self.api.saves, [])

    def test_lost_new_client_reply_stays_pending_and_is_never_retried(self):
        self.api.lose_reply_at = 1
        with self.assertRaisesRegex(socks.SocksError, "未自动重发"):
            self.install()
        self.assertEqual(len(self.api.saves), 1)
        with self.assertRaisesRegex(socks.SocksError, "不会重复创建"):
            self.install()
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(self.api.starts, [])
        self.assertEqual(socks.private_read(self.manager.receipt_path)["step"], "client-sent")
        self.assert_old_unchanged()

    def test_lost_disabled_inbound_reply_does_not_enable_or_recreate(self):
        self.api.lose_reply_at = 2
        with self.assertRaisesRegex(socks.SocksError, "未自动重发"):
            self.install()
        self.assertFalse(self.api.inbounds[30]["enable"])
        with self.assertRaisesRegex(socks.SocksError, "不会重复创建"):
            self.install()
        self.assertEqual(len(self.api.saves), 2)
        self.assertEqual(self.api.starts, [])
        self.assert_old_unchanged()

    def test_lost_enable_reply_can_be_confirmed_read_only_on_next_call(self):
        self.api.lose_reply_at = 3
        with self.assertRaisesRegex(socks.SocksError, "未自动重发"):
            self.install()
        self.assertTrue(self.api.inbounds[30]["enable"])
        self.assertEqual(socks.private_read(self.manager.receipt_path)["step"], "enable-sent")
        self.assertEqual(self.install()["status"], "active")
        self.assertEqual(len(self.api.saves), 3)
        self.assert_old_unchanged()

    def test_http_200_failure_stops_with_private_receipt_not_sensitive_error_body(self):
        self.api.reject_at = 1
        with self.assertRaises(socks.SocksError) as caught:
            self.install()
        self.assertNotIn("sensitive response", str(caught.exception))
        self.assertEqual(len(self.api.saves), 1)
        self.assertEqual(self.api.starts, [])
        self.assertEqual(socks.private_read(self.manager.receipt_path)["request_error"], "RuntimeError")

    def test_changed_authentication_or_binding_prevents_first_listen(self):
        def remove_password(api):
            api.clients[20]["config"]["socks"]["password"] = ""
        self.api.mutate_on_bound = remove_password
        with self.assertRaisesRegex(socks.SocksError, "认证"):
            self.install()
        self.assertEqual(len(self.api.saves), 2)
        self.assertFalse(self.api.inbounds[30]["enable"])
        self.assertEqual(self.api.starts, [])
        self.assert_old_unchanged()

    def test_unrelated_user_cannot_be_bound_to_dedicated_inbound(self):
        self.api.mutate_on_bound = lambda api: api.clients[7]["inbounds"].append(30)
        with self.assertRaisesRegex(socks.SocksError, "不再仅绑定"):
            self.install()
        self.assertEqual(len(self.api.saves), 2)
        self.assertEqual(self.api.starts, [])

    def test_authentication_failure_disables_only_new_inbound(self):
        self.manager.probe = MagicMock(side_effect=socks.SocksError("fixture no-auth accepted"))
        with self.assertRaisesRegex(socks.SocksError, "已停用本次"):
            self.install()
        self.assertEqual(len(self.api.saves), 4)
        self.assertFalse(self.api.inbounds[30]["enable"])
        self.assertEqual(socks.private_read(self.manager.receipt_path)["status"], "disabled")
        self.assertIn(20, self.api.clients)
        self.assert_old_unchanged()

    def test_failed_disable_is_not_retried_and_preserves_unknown_result(self):
        self.manager.probe = MagicMock(side_effect=socks.SocksError("fixture auth unavailable"))
        self.api.lose_reply_at = 4
        with self.assertRaisesRegex(socks.SocksError, "停用新入站也未能确认"):
            self.install()
        self.assertEqual(len(self.api.saves), 4)
        self.assertEqual(socks.private_read(self.manager.receipt_path)["step"], "disable-sent")
        self.assert_old_unchanged()

    def test_service_identity_change_refuses_saving_to_replacement_instance(self):
        # 第二次发现发生在候选/备份准备完成后，但首次保存之前。
        changed = host.SuiService(self.service.unit, self.service.binary, self.service.db_folder,
                                 self.service.database, 999)
        self.binder.discover_service.side_effect = [self.service, changed]
        with self.assertRaisesRegex(socks.SocksError, "实例或进程"):
            self.install()
        self.assertEqual(self.api.saves, [])

    def test_locked_billing_schedule_only_schedules_silent_post_check(self):
        host.write(self.paths.sui_monthly_config, "fixture marker", 0o600)
        self.lock.enabled = True
        self.install()
        self.assertEqual(self.lock.checks, [(True, False)])
        self.assertNotIn("账本补查", self.output.getvalue())

    def test_interactive_password_confirmation_and_cancel_leave_only_local_candidates(self):
        self.args.socks_password_file = None
        with patch.object(socks.getpass, "getpass", side_effect=["fixture-only-password-456", "fixture-only-password-456"]):
            self.ask.return_value = "n"
            self.assertIsNone(self.install())
        self.assertEqual(self.api.saves, [])
        self.assertFalse(self.manager.receipt_path.exists())
        self.assertTrue(list(self.paths.backups.glob("*/credentials.json")))

    def test_random_password_is_saved_privately_and_never_printed(self):
        self.args.socks_password_file = None
        with patch.object(socks.getpass, "getpass", return_value=""), patch.object(socks.secrets, "token_urlsafe", return_value="generated-fixture-password-456"):
            self.install()
        self.assertEqual(self.api.clients[20]["config"]["socks"]["password"], "generated-fixture-password-456")
        self.assertNotIn("generated-fixture-password-456", self.output.getvalue())


class FakeSocket:
    def __init__(self, data):
        self.data = bytearray(data)
        self.sent = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def settimeout(self, value):
        self.timeout = value

    def sendall(self, value):
        self.sent.append(value)

    def recv(self, length):
        # 故意分成单字节，验证 TCP 半包不能误判认证结果。
        result = self.data[:min(length, 1)]
        del self.data[:len(result)]
        return bytes(result)


class PureTests(unittest.TestCase):
    def test_actual_wire_authentication_probe_only_sends_greeting_and_auth(self):
        streams = [FakeSocket(b"\x05\xff"), FakeSocket(b"\x05\x02\x01\x00"), FakeSocket(b"\x05\x02\x01\xff")]
        connector = MagicMock(side_effect=streams)
        with patch.object(socks.secrets, "token_urlsafe", return_value="independent-fixture-wrong-password"):
            result = socks.auth_probe("::1", 1080, "test-user", "real-fixture-password-123", connector=connector)
        self.assertTrue(result["wrong_password_rejected"])
        self.assertFalse(result["proxy_target_requested"])
        self.assertEqual(streams[0].sent, [b"\x05\x01\x00"])
        self.assertEqual(streams[1].sent[0], b"\x05\x01\x02")
        self.assertEqual(len(streams[1].sent), 2)
        self.assertNotIn(b"real-fixture-password-123", streams[2].sent[1])
        self.assertTrue(all(stream.closed for stream in streams))
        self.assertTrue(all(call.args[0] == ("::1", 1080) for call in connector.call_args_list))

    def test_no_auth_acceptance_wrong_password_acceptance_or_disconnect_fail(self):
        cases = ([b"\x05\x00"], [b"\x05\xff", b"\x05\x02\x01\x00", b"\x05\x02\x01\x00"], [b""])
        for data in cases:
            with self.subTest(data=data):
                with self.assertRaises(socks.SocksError):
                    socks.auth_probe("127.0.0.1", 1080, "test-user", "fixture-password-123",
                                     connector=MagicMock(side_effect=[FakeSocket(item) for item in data]))

    def test_nonempty_password_length_checks_utf8_bytes_and_controls(self):
        for value in ("", "short", "x" * 256, "密码" * 43, "fixture-password\n"):
            with self.subTest(value_length=len(value)):
                with self.assertRaises(ValueError):
                    socks.password(value)
        self.assertEqual(socks.password(" 密码password-123 "), " 密码password-123 ")

    def test_password_confirm_mismatch_and_no_tty_never_fall_back_to_echo(self):
        with patch.object(socks.getpass, "getpass", side_effect=["fixture-password-123", "fixture-password-456"]):
            with self.assertRaisesRegex(ValueError, "两次"):
                socks.hidden_password()
        with patch.object(socks.getpass, "getpass", side_effect=socks.getpass.GetPassWarning("fixture echo denied")):
            with self.assertRaisesRegex(socks.SocksError, "安全隐藏输入"):
                socks.hidden_password()

    def test_ids_ports_and_names_reject_control_characters_and_bools(self):
        for value in (True, False, 0, "1;echo hi", -1):
            with self.assertRaises(ValueError):
                socks.integer(value, "fixture")
        for value in ("", "x", "name\nclear", "foo/bar"):
            with self.assertRaises(ValueError):
                socks.username(value)

    def test_private_metadata_rejects_other_user_permissions_fifo_and_hardlinks(self):
        for changes in ({"st_uid": 1}, {"st_mode": stat.S_IFREG | 0o644},
                        {"st_mode": stat.S_IFIFO | 0o600}, {"st_nlink": 2}):
            values = {"st_mode": stat.S_IFREG | 0o600, "st_uid": 0, "st_nlink": 1}
            values.update(changes)
            with self.assertRaises(socks.SocksError):
                socks.private_metadata(SimpleNamespace(**values))


@unittest.skipUnless(os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0,
                     "真实 POSIX 权限/链接回归只在 Linux root 执行")
class PrivateFileTests(unittest.TestCase):
    def test_generated_credentials_and_receipt_have_private_modes_under_loose_umask(self):
        with tempfile.TemporaryDirectory(prefix="socks-permission-test-") as temporary:
            path = Path(temporary) / "credentials.json"
            previous = os.umask(0)
            try:
                socks.private_json(path, {"password": "fixture-only-password"})
            finally:
                os.umask(previous)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(socks.private_read(path)["password"], "fixture-only-password")

    def test_symlink_and_hardlink_password_files_are_refused(self):
        with tempfile.TemporaryDirectory(prefix="socks-link-test-") as temporary:
            folder = Path(temporary)
            source = folder / "password"
            host.write(source, "fixture-password-123\n", 0o600)
            symlink = folder / "password-link"
            symlink.symlink_to(source)
            with self.assertRaises(socks.SocksError):
                socks.password_from_file(symlink)
            hardlink = folder / "password-hardlink"
            os.link(source, hardlink)
            with self.assertRaises(socks.SocksError):
                socks.password_from_file(hardlink)


if __name__ == "__main__":
    unittest.main()
