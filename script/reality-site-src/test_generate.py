#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单文件打包边界测试：只使用临时夹具和 render，不生成真实发布脚本。"""

import ast
import importlib.util
from pathlib import Path
import tempfile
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
        self.manager = ('VERSION = "test-1.7.0"\nMONTHLY_RESET_SOURCE = ""\nROUTE_GUARD_SOURCE = ""\n'
                        'NETWORK_TUNE_SOURCE = ""\nSOCKS_SOURCE = ""\nYOUTUBE_SOURCE = ""\n'
                        'raise RuntimeError("manager must never execute while rendering")\n')
        self.monthly = '# 月度助手中文注释\nVALUE = "\\n\\t\\\\"\nraise RuntimeError("do not execute")\n'
        self.route = '# 路由助手中文注释\nVALUE = "例外优先，保留用户规则"\nraise RuntimeError("do not execute")\n'
        self.network = ('# 网络助手中文注释；C shim 原样嵌入，不在打包机编译或执行。\n'
                        'C_SHIM_SOURCE = r\'\'\'#include <sys/socket.h>\n'
                        'int main(void) { return 0; } /* 中文注释 */\n\'\'\'\n'
                        'raise RuntimeError("network helper must never execute")\n')
        self.socks = '# SOCKS 助手中文注释\nVALUE = "先验证认证再启用入站"\nraise RuntimeError("do not execute")\n'
        self.youtube = '# YouTube 助手中文注释\nVALUE = "共享媒体优先 Music"\nraise RuntimeError("do not execute")\n'
        self.template = ('#!/usr/bin/env bash\n# @VERSION@\n'
                         "cat <<'REALITY_SITE_PYTHON_EOF'\n@PYTHON_SOURCE@\nREALITY_SITE_PYTHON_EOF\n")
        self.write_fixtures()

    def write_fixtures(self):
        for name, source in (("manager.py", self.manager), ("sui-monthly-reset.py", self.monthly),
                             ("sui-route-guard.py", self.route), ("network-tune.py", self.network), ("sui-socks.py", self.socks),
                             ("sui-youtube.py", self.youtube),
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

    def test_render_embeds_five_complete_helpers_without_running_or_writing(self):
        # 管理器与五份 Python 夹具都有顶层 raise。render 只能解析，不能 import/exec 它们；
        # write_bytes 也被禁止，保证验证草稿时不会覆盖已有公开单文件。
        with patch.object(Path, "write_bytes", side_effect=AssertionError("render must not publish files")):
            rendered = g.render()
        embedded = self.embedded(rendered)
        self.assertEqual(embedded["VERSION"], "test-1.7.0")
        self.assertEqual(embedded["MONTHLY_RESET_SOURCE"], self.monthly)
        self.assertEqual(embedded["ROUTE_GUARD_SOURCE"], self.route)
        self.assertEqual(embedded["NETWORK_TUNE_SOURCE"], self.network)
        self.assertEqual(embedded["SOCKS_SOURCE"], self.socks)
        self.assertEqual(embedded["YOUTUBE_SOURCE"], self.youtube)

    def test_helper_placeholders_must_be_unique_top_level_empty_assignments(self):
        original = self.manager
        for constant in ("MONTHLY_RESET_SOURCE", "ROUTE_GUARD_SOURCE", "NETWORK_TUNE_SOURCE", "SOCKS_SOURCE", "YOUTUBE_SOURCE"):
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
        for constant in ("MONTHLY_RESET_SOURCE", "ROUTE_GUARD_SOURCE", "NETWORK_TUNE_SOURCE", "SOCKS_SOURCE", "YOUTUBE_SOURCE"):
            self.manager += '# ' + constant + ' = ""\n'
            self.manager += 'TEXT_' + constant + ' = \'' + constant + ' = ""\'\n'
        self.write_fixtures()
        embedded = self.embedded(g.render())
        self.assertEqual(embedded["MONTHLY_RESET_SOURCE"], self.monthly)
        self.assertEqual(embedded["ROUTE_GUARD_SOURCE"], self.route)
        self.assertEqual(embedded["NETWORK_TUNE_SOURCE"], self.network)
        self.assertEqual(embedded["SOCKS_SOURCE"], self.socks)
        self.assertEqual(embedded["YOUTUBE_SOURCE"], self.youtube)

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
        self.write_fixtures()
        embedded = self.embedded(g.render())
        self.assertEqual(embedded["MONTHLY_RESET_SOURCE"], self.monthly)
        self.assertEqual(embedded["ROUTE_GUARD_SOURCE"], self.route)
        self.assertEqual(embedded["NETWORK_TUNE_SOURCE"], self.network)
        self.assertEqual(embedded["SOCKS_SOURCE"], self.socks)
        self.assertEqual(embedded["YOUTUBE_SOURCE"], self.youtube)

    def test_invalid_helper_source_stops_packaging(self):
        for name in ("sui-monthly-reset.py", "sui-route-guard.py", "network-tune.py", "sui-socks.py", "sui-youtube.py"):
            with self.subTest(name=name):
                self.write_fixtures()
                (self.root / name).write_text("def unfinished(\n", "utf-8")
                with self.assertRaises(SyntaxError):
                    g.render()

    def test_missing_helper_does_not_silently_generate_old_capabilities(self):
        for name in ("sui-monthly-reset.py", "sui-route-guard.py", "network-tune.py", "sui-socks.py", "sui-youtube.py"):
            with self.subTest(name=name):
                self.write_fixtures()
                (self.root / name).unlink()
                with self.assertRaises(FileNotFoundError):
                    g.render()

    def test_empty_helper_does_not_silently_generate_incomplete_capabilities(self):
        for name in ("sui-monthly-reset.py", "sui-route-guard.py", "network-tune.py", "sui-socks.py", "sui-youtube.py"):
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
        self.manager = self.manager.replace('VERSION = "test-1.7.0"',
                                             'VERSION = "test-@PYTHON_SOURCE@"')
        self.write_fixtures()
        embedded = self.embedded(g.render())
        self.assertEqual(embedded["VERSION"], "test-@PYTHON_SOURCE@")
        self.assertEqual(embedded["NETWORK_TUNE_SOURCE"], self.network)


if __name__ == "__main__":
    unittest.main()
