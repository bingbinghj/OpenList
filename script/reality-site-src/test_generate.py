#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单文件打包边界测试：只使用临时夹具和 render，不生成真实发布脚本。"""

import ast
import importlib.util
from pathlib import Path
import tempfile
import sys
import types
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location("reality_site_generator", Path(__file__).with_name("generate.py"))
g = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(g)


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.root_patch = patch.object(g, "ROOT", self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)
        self.manager = ('VERSION = "test-1.9.0"\nMONTHLY_RESET_SOURCE = ""\nROUTE_GUARD_SOURCE = ""\n'
                        'NETWORK_TUNE_SOURCE = ""\nSOCKS_SOURCE = ""\nYOUTUBE_SOURCE = ""\n'
                        'DNS_UNLOCK_SOURCE = ""\nBACKUP_RESTORE_SOURCE = ""\nSUI_RESTORE_SOURCE = ""\n'
                        'HOST_RESTORE_SOURCE = ""\nNETWORK_RESTORE_SOURCE = ""\n'
                        'GITHUB_IPV6_SOURCE = ""\n'
                        'IPV6_ADDRESS_SOURCE = ""\n'
                        'raise RuntimeError("manager must never execute while rendering")\n')
        self.monthly = '# 月度助手中文注释\nVALUE = "\\n\\t\\\\"\nraise RuntimeError("do not execute")\n'
        self.route = '# 路由助手中文注释\nVALUE = "例外优先，保留用户规则"\nraise RuntimeError("do not execute")\n'
        self.network = ('# 网络助手中文注释；C shim 原样嵌入，不在打包机编译或执行。\n'
                        'C_SHIM_SOURCE = r\'\'\'#include <sys/socket.h>\n'
                        'int main(void) { return 0; } /* 中文注释 */\n\'\'\'\n'
                        'raise RuntimeError("network helper must never execute")\n')
        self.socks = '# SOCKS 助手中文注释\nVALUE = "先验证认证再启用入站"\nraise RuntimeError("do not execute")\n'
        self.youtube = '# YouTube 助手中文注释\nVALUE = "共享媒体优先 Music"\nraise RuntimeError("do not execute")\n'
        self.dns = '# DNS 助手中文注释\nVALUE = "有限字段恢复"\nraise RuntimeError("do not execute")\n'
        self.backup = '# 备份助手中文注释\nVALUE = "按功能保留五份"\nraise RuntimeError("do not execute")\n'
        self.sui_restore = '# S-UI 恢复助手中文注释\nVALUE = "保留实时账本"\nraise RuntimeError("do not execute")\n'
        self.host_restore = '# 原生恢复助手中文注释\nVALUE = "不执行历史脚本"\nraise RuntimeError("do not execute")\n'
        self.network_restore = '# 网络恢复助手中文注释\nVALUE = "不缩减在用 Swap"\nraise RuntimeError("do not execute")\n'
        self.github_ipv6 = '# GitHub IPv6 助手中文注释\nVALUE = "单独 TLS 和有限 hosts 验证"\nraise RuntimeError("do not execute")\n'
        self.ipv6_address = '# IPv6 分配助手中文注释\nVALUE = "只增受控地址并保留原生来源"\nraise RuntimeError("do not execute")\n'
        self.template = ('#!/usr/bin/env bash\n# @VERSION@\n'
                         "cat <<'REALITY_SITE_PYTHON_EOF'\n@PYTHON_SOURCE@\nREALITY_SITE_PYTHON_EOF\n")
        self.write_fixtures()

    def helpers(self):
        return (("MONTHLY_RESET_SOURCE", "sui-monthly-reset.py", self.monthly),
                ("ROUTE_GUARD_SOURCE", "sui-route-guard.py", self.route),
                ("NETWORK_TUNE_SOURCE", "network-tune.py", self.network),
                ("SOCKS_SOURCE", "sui-socks.py", self.socks),
                ("YOUTUBE_SOURCE", "sui-youtube.py", self.youtube),
                ("DNS_UNLOCK_SOURCE", "dns-unlock.py", self.dns),
                ("BACKUP_RESTORE_SOURCE", "backup-restore.py", self.backup),
                ("SUI_RESTORE_SOURCE", "sui-restore.py", self.sui_restore),
                ("HOST_RESTORE_SOURCE", "host-restore.py", self.host_restore),
                ("NETWORK_RESTORE_SOURCE", "network-restore.py", self.network_restore),
                ("GITHUB_IPV6_SOURCE", "github-ipv6.py", self.github_ipv6),
                ("IPV6_ADDRESS_SOURCE", "ipv6-address.py", self.ipv6_address))

    def write_fixtures(self):
        for name, source in (("manager.py", self.manager),
                             *((name, source) for _, name, source in self.helpers()),
                             ("launcher.sh.in", self.template)):
            (self.root / name).write_bytes(source.encode("utf-8"))

    def embedded(self, rendered):
        text = rendered.decode("utf-8")
        source = text.split("<<'REALITY_SITE_PYTHON_EOF'\n", 1)[1].rsplit("\nREALITY_SITE_PYTHON_EOF", 1)[0]
        result = {}
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                result[node.targets[0].id] = ast.literal_eval(node.value)
        return result

    def assert_helpers(self, embedded):
        for constant, _, source in self.helpers():
            self.assertEqual(embedded[constant], source)

    def test_render_embeds_twelve_complete_helpers_without_running_or_writing(self):
        # 管理器与十二份 Python 夹具都有顶层 raise。render 只能解析，不能 import/exec 它们；
        # write_bytes 也被禁止，保证验证草稿时不会覆盖已有公开单文件。
        with patch.object(Path, "write_bytes", side_effect=AssertionError("render must not publish files")):
            rendered = g.render()
        embedded = self.embedded(rendered)
        self.assertEqual(embedded["VERSION"], "test-1.9.0")
        self.assertEqual(len(self.helpers()), 12)
        self.assert_helpers(embedded)

    def test_helper_placeholders_must_be_unique_top_level_empty_assignments(self):
        original = self.manager
        for constant, _, _ in self.helpers():
            statement = constant + ' = ""'
            variants = (
                original.replace(statement + "\n", ""),
                original + statement + "\n",
                original.replace(statement, constant + ' = "already-populated"'),
                original.replace(statement, constant + ' = alias = ""'),
                original.replace(statement, constant + ': str = ""'),
                original.replace(statement, constant + ' = "" + ""'),
                original.replace(statement, 'def nested():\n    ' + statement),
                original + constant + ' = "overridden"\n',
            )
            for source in variants:
                with self.subTest(constant=constant, source=source):
                    self.manager = source
                    self.write_fixtures()
                    with self.assertRaisesRegex(ValueError, constant):
                        g.render()

    def test_placeholder_lookalikes_in_comments_and_strings_are_not_declarations(self):
        # 文本 count 会把这里的注释及字符串误计成重复占位；AST 必须忽略。
        for constant, _, _ in self.helpers():
            self.manager += '# ' + constant + ' = ""\n'
            self.manager += 'TEXT_' + constant + ' = \'' + constant + ' = ""\'\n'
        self.write_fixtures()
        embedded = self.embedded(g.render())
        self.assert_helpers(embedded)

    def test_ast_utf8_byte_columns_preserve_chinese_text_before_placeholder(self):
        self.manager = self.manager.replace('NETWORK_TUNE_SOURCE = ""',
            '前缀 = "保留中文"; NETWORK_TUNE_SOURCE = ""  # 同一行的注释也需保留')
        self.write_fixtures()
        rendered = g.render()
        embedded = self.embedded(rendered)
        self.assertEqual(embedded["前缀"], "保留中文")
        self.assertEqual(embedded["NETWORK_TUNE_SOURCE"], self.network)
        self.assertIn("同一行的注释也需保留", rendered.decode("utf-8"))

    def test_helper_text_cannot_replace_another_helpers_placeholder(self):
        # 复现按字符串顺序替换的危险：第一个嵌入的助手可含第二个占位文字。
        # 必须始终替换原管理器的确切位置，不扫描已经插入的字符串字面量。
        self.monthly += 'TEXT = \'ROUTE_GUARD_SOURCE = ""; NETWORK_TUNE_SOURCE = ""\'\n'
        self.route += 'TEXT = \'MONTHLY_RESET_SOURCE = ""; NETWORK_TUNE_SOURCE = ""\'\n'
        self.network += 'TEXT = \'MONTHLY_RESET_SOURCE = ""; ROUTE_GUARD_SOURCE = ""\'\n'
        self.socks += 'TEXT = \'MONTHLY_RESET_SOURCE = ""; NETWORK_TUNE_SOURCE = ""; SOCKS_SOURCE = ""\'\n'
        self.youtube += 'TEXT = \'ROUTE_GUARD_SOURCE = ""; YOUTUBE_SOURCE = ""\'\n'
        self.dns += 'TEXT = \'SUI_RESTORE_SOURCE = ""; DNS_UNLOCK_SOURCE = ""\'\n'
        self.backup += 'TEXT = \'HOST_RESTORE_SOURCE = ""; BACKUP_RESTORE_SOURCE = ""\'\n'
        self.sui_restore += 'TEXT = \'DNS_UNLOCK_SOURCE = ""; NETWORK_RESTORE_SOURCE = ""\'\n'
        self.host_restore += 'TEXT = \'BACKUP_RESTORE_SOURCE = ""; HOST_RESTORE_SOURCE = ""\'\n'
        self.network_restore += 'TEXT = \'NETWORK_TUNE_SOURCE = ""; NETWORK_RESTORE_SOURCE = ""\'\n'
        self.github_ipv6 += 'TEXT = \'BACKUP_RESTORE_SOURCE = ""; GITHUB_IPV6_SOURCE = ""\'\n'
        self.ipv6_address += 'TEXT = \'BACKUP_RESTORE_SOURCE = ""; IPV6_ADDRESS_SOURCE = ""\'\n'
        self.write_fixtures()
        embedded = self.embedded(g.render())
        self.assert_helpers(embedded)

    def test_invalid_helper_source_stops_packaging(self):
        for _, name, _ in self.helpers():
            with self.subTest(name=name):
                self.write_fixtures()
                (self.root / name).write_text("def unfinished(\n", "utf-8")
                with self.assertRaises(SyntaxError):
                    g.render()

    def test_missing_helper_does_not_silently_generate_old_capabilities(self):
        for _, name, _ in self.helpers():
            with self.subTest(name=name):
                self.write_fixtures()
                (self.root / name).unlink()
                with self.assertRaises(FileNotFoundError):
                    g.render()

    def test_empty_helper_does_not_silently_generate_incomplete_capabilities(self):
        for _, name, _ in self.helpers():
            with self.subTest(name=name):
                self.write_fixtures()
                (self.root / name).write_text("\n \t\n", "utf-8")
                with self.assertRaisesRegex(ValueError, "源码为空"):
                    g.render()

    def test_heredoc_end_marker_inside_helper_is_rejected(self):
        self.network += '# REALITY_SITE_PYTHON_EOF\n'
        self.write_fixtures()
        with self.assertRaisesRegex(ValueError, "heredoc"):
            g.render()

    def test_crlf_inputs_generate_utf8_lf_and_keep_chinese_source(self):
        self.template = self.template.replace("\n", "\r\n")
        self.write_fixtures()
        rendered = g.render()
        self.assertNotIn(b"\r", rendered)
        self.assertNotIn("\ufffd", rendered.decode("utf-8"))
        embedded = self.embedded(rendered)
        self.assertEqual(embedded["ROUTE_GUARD_SOURCE"], self.route)
        self.assertEqual(embedded["NETWORK_TUNE_SOURCE"], self.network)

    def test_template_markers_inside_helper_and_version_are_literal(self):
        self.network += 'TEXT = "@VERSION@ @PYTHON_SOURCE@"\n'
        self.manager = self.manager.replace('VERSION = "test-1.9.0"',
                                             'VERSION = "test-@PYTHON_SOURCE@"')
        self.write_fixtures()
        embedded = self.embedded(g.render())
        self.assertEqual(embedded["VERSION"], "test-@PYTHON_SOURCE@")
        self.assertEqual(embedded["NETWORK_TUNE_SOURCE"], self.network)


class EmbeddedIPv6IntegrationTests(unittest.TestCase):
    def test_real_single_file_loads_ipv6_and_backup_helpers_without_sidecar_reads_or_operations(self):
        # render 正常读取维护源码；生成后加载阶段禁止任何 sidecar 读取/联网/
        # 系统操作，证明实际单文件可独立加载完整的同版本地址与备份助手。
        text = g.render().decode("utf-8")
        source = text.split("<<'REALITY_SITE_PYTHON_EOF'\n", 1)[1].rsplit("\nREALITY_SITE_PYTHON_EOF", 1)[0]
        with tempfile.TemporaryDirectory() as root:
            name = "reality_ipv6_embedded_fixture"
            module = types.ModuleType(name)
            module.__file__ = str(Path(root) / "standalone.py")
            with patch.dict(sys.modules, {name: module}), \
                    patch.object(Path, "read_text", side_effect=AssertionError("embedded helpers cannot read sidecars")), \
                    patch("subprocess.run", side_effect=AssertionError("loading cannot execute system commands")), \
                    patch("urllib.request.urlopen", side_effect=AssertionError("loading cannot access the network")):
                exec(compile(source, module.__file__, "exec"), module.__dict__)
                helper = module.ipv6_address_module()
                self.assertEqual(helper.IPv6AddressManager.__name__, "IPv6AddressManager")
                self.assertIs(helper.BACKUP_MODULE, module.backup_module())
                self.assertEqual(module.parser().parse_args(["ipv6-allocate"]).action, "ipv6-allocate")


if __name__ == "__main__":
    unittest.main()
