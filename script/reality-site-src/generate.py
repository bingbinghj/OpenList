#!/usr/bin/env python3
"""从本目录可维护源码生成父目录 reality-site.sh，始终使用 UTF-8/LF。"""
import argparse
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT.parent / "reality-site.sh"


def render():
    """用 AST 读取常量版本，避免为打包而执行管理引擎代码。"""
    source = (ROOT / "manager.py").read_text("utf-8").rstrip("\n")
    tree = ast.parse(source)
    versions = [node.value.value for node in tree.body
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                and any(isinstance(target, ast.Name) and target.id == "VERSION" for target in node.targets)]
    if len(versions) != 1 or not isinstance(versions[0], str):
        raise ValueError("manager.py 必须包含唯一的字符串 VERSION 常量。")
    replacements = []
    for constant, filename in (("MONTHLY_RESET_SOURCE", "sui-monthly-reset.py"),
                               ("ROUTE_GUARD_SOURCE", "sui-route-guard.py")):
        helper = (ROOT / filename).read_text("utf-8")
        ast.parse(helper)
        marker = constant + ' = ""'
        if source.count(marker) != 1:
            raise ValueError("manager.py 必须保留唯一的 " + constant + " 空字符串占位。")
        # 在原管理器中定位两个唯一占位，然后由后向前替换。助手自己的
        # 注释或字符串即使包含另一助手的占位文字，也不能参与下一次匹配。
        # 用 Python 字符串字面量完整嵌入，不执行助手、也不需要部署时下载。
        replacements.append((source.index(marker), marker, constant + " = " + repr(helper)))
    for position, marker, replacement in sorted(replacements, reverse=True):
        source = source[:position] + replacement + source[position + len(marker):]
    ast.parse(source)
    template = (ROOT / "launcher.sh.in").read_text("utf-8")
    for marker in ("@VERSION@", "@PYTHON_SOURCE@"):
        if template.count(marker) != 1:
            raise ValueError("启动模板占位符数量异常：" + marker)
    if "REALITY_SITE_PYTHON_EOF" in source:
        raise ValueError("Python 源码与 shell heredoc 结束符冲突。")
    result = template.replace("@VERSION@", versions[0]).replace("@PYTHON_SOURCE@", source)
    return result.replace("\r\n", "\n").encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description="同步公开维护源码与父目录单文件 reality-site.sh")
    parser.add_argument("--check", action="store_true", help="只检查发布脚本是否一致，不写文件")
    args = parser.parse_args()
    expected = render()
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_bytes() != expected:
            parser.error("发布脚本与维护源码不一致：" + str(OUTPUT))
    else:
        OUTPUT.write_bytes(expected)
        print(str(OUTPUT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
