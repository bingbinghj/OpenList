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
        self.manager = ('VERSION = "test-1.4.0"\nMONTHLY_RESET_SOURCE = ""\nROUTE_GUARD_SOURCE = ""\n'
                        'raise RuntimeError("manager must never execute while rendering")\n')
        self.monthly = '# 月度助手中文注释\nVALUE = "\\n\\t\\\\"\nraise RuntimeError("do not execute")\n'
        self.route = '# 路由助手中文注释\nVALUE = "例外优先，保留用户规则"\nraise RuntimeError("do not execute")\n'
        self.template = ('#!/usr/bin/env bash\n# @VERSION@\n'
                         "cat <<'REALITY_SITE_PYTHON_EOF'\n@PYTHON_SOURCE@\nREALITY_SITE_PYTHON_EOF\n")
        self.write_fixtures()

    def write_fixtures(self):
        for name, source in (("manager.py", self.manager), ("sui-monthly-reset.py", self.monthly),
                             ("sui-route-guard.py", self.route), ("launcher.sh.in", self.template)):
            (self.root / name).write_bytes(source.encode("utf-8"))

    def embedded(self, rendered):
        text = rendered.decode("utf-8")
        source = text.split("<<'REALITY_SITE_PYTHON_EOF'\n", 1)[1].rsplit("\nREALITY_SITE_PYTHON_EOF", 1)[0]
        result = {}
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                result[node.targets[0].id] = ast.literal_eval(node.value)
        return result

    def test_render_embeds_both_complete_helpers_without_running_or_writing(self):
        # 三份 Python 夹具都有顶层 raise。render 只能解析，不能 import/exec 它们；
        # write_bytes 也被禁止，保证验证草稿时不会覆盖已有公开单文件。
        with patch.object(Path, "write_bytes", side_effect=AssertionError("render must not publish files")):
            rendered = g.render()
        embedded = self.embedded(rendered)
        self.assertEqual(embedded["VERSION"], "test-1.4.0")
        self.assertEqual(embedded["MONTHLY_RESET_SOURCE"], self.monthly)
        self.assertEqual(embedded["ROUTE_GUARD_SOURCE"], self.route)

    def test_route_placeholder_must_be_unique_and_empty(self):
        original = self.manager
        variants = (
            original.replace('ROUTE_GUARD_SOURCE = ""\n', ""),
            original + 'ROUTE_GUARD_SOURCE = ""\n',
            original.replace('ROUTE_GUARD_SOURCE = ""', 'ROUTE_GUARD_SOURCE = "already-populated"'),
        )
        for source in variants:
            with self.subTest(source=source):
                self.manager = source
                self.write_fixtures()
                with self.assertRaisesRegex(ValueError, "ROUTE_GUARD_SOURCE"):
                    g.render()

    def test_helper_text_cannot_replace_another_helpers_placeholder(self):
        # 复现按字符串顺序替换的危险：第一个嵌入的助手可含第二个占位文字。
        # 必须始终替换原管理器的确切位置，不扫描已经插入的字符串字面量。
        self.monthly += 'TEXT = \'ROUTE_GUARD_SOURCE = ""\'\n'
        self.route += 'TEXT = \'MONTHLY_RESET_SOURCE = ""\'\n'
        self.write_fixtures()
        embedded = self.embedded(g.render())
        self.assertEqual(embedded["MONTHLY_RESET_SOURCE"], self.monthly)
        self.assertEqual(embedded["ROUTE_GUARD_SOURCE"], self.route)

    def test_invalid_route_source_stops_packaging(self):
        self.route = "def unfinished(\n"
        self.write_fixtures()
        with self.assertRaises(SyntaxError):
            g.render()

    def test_missing_route_helper_does_not_silently_generate_old_capabilities(self):
        (self.root / "sui-route-guard.py").unlink()
        with self.assertRaises(FileNotFoundError):
            g.render()

    def test_heredoc_end_marker_inside_helper_is_rejected(self):
        self.route += '# REALITY_SITE_PYTHON_EOF\n'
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


if __name__ == "__main__":
    unittest.main()
