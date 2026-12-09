#!/usr/bin/env python3
"""从可维护源码生成单文件 .sh；只写明确的发布路径，始终使用 UTF-8/LF。"""
import argparse
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parent
OUTPUTS = (ROOT.parent / "reality-site.sh",)
HELPERS = (("MONTHLY_RESET_SOURCE", "sui-monthly-reset.py"),
           ("ROUTE_GUARD_SOURCE", "sui-route-guard.py"),
           ("NETWORK_TUNE_SOURCE", "network-tune.py"),
           ("SOCKS_SOURCE", "sui-socks.py"),
           ("YOUTUBE_SOURCE", "sui-youtube.py"),
           ("DNS_UNLOCK_SOURCE", "dns-unlock.py"),
           ("BACKUP_RESTORE_SOURCE", "backup-restore.py"),
           ("SUI_RESTORE_SOURCE", "sui-restore.py"),
           ("HOST_RESTORE_SOURCE", "host-restore.py"),
           ("NETWORK_RESTORE_SOURCE", "network-restore.py"),
           ("GITHUB_IPV6_SOURCE", "github-ipv6.py"),
           ("IPV6_ADDRESS_SOURCE", "ipv6-address.py"))


def helper_placeholder(tree, constant):
    """只接受唯一的顶层单目标空字符串赋值，不把注释/字符串当占位。"""
    stores = [node for node in ast.walk(tree) if isinstance(node, ast.Name)
              and isinstance(node.ctx, ast.Store) and node.id == constant]
    declarations = [node for node in tree.body if isinstance(node, ast.Assign)
                    and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == constant]
    if (len(stores) != 1 or len(declarations) != 1 or
            not isinstance(declarations[0].value, ast.Constant) or
            declarations[0].value.value != ""):
        # 嵌套声明、链式赋值、注解赋值及二次覆盖都不是打包占位，必须停止。
        raise ValueError("manager.py 必须保留唯一的顶层 " + constant + " 空字符串占位。")
    return declarations[0]


def source_offset(lines, lineno, byte_column):
    """AST 列号按 UTF-8 字节计数；替换索引则必须按 Python 字符计数。"""
    prefix = lines[lineno - 1].encode("utf-8")[:byte_column].decode("utf-8")
    return sum(len(line) for line in lines[:lineno - 1]) + len(prefix)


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
    lines = source.splitlines(keepends=True)
    for constant, filename in HELPERS:
        declaration = helper_placeholder(tree, constant)
        helper = (ROOT / filename).read_text("utf-8")
        if not helper.strip():
            raise ValueError(filename + " 助手源码为空，未生成缺少能力的发布脚本。")
        ast.parse(helper)
        start = source_offset(lines, declaration.lineno, declaration.col_offset)
        end = source_offset(lines, declaration.end_lineno, declaration.end_col_offset)
        # 在原管理器的 AST 中定位各个唯一占位，然后由后向前替换。助手自己的
        # 注释或字符串即使包含另一助手的占位文字，也不能参与下一次匹配。
        # 用 Python 字符串字面量完整嵌入，不执行助手、也不需要部署时下载。
        # 网络助手内嵌的 C shim 也作为原始源码字符串保留，不在打包机执行。
        replacements.append((start, end, constant + " = " + repr(helper)))
    for start, end, replacement in sorted(replacements, reverse=True):
        source = source[:start] + replacement + source[end:]
    ast.parse(source)
    template = (ROOT / "launcher.sh.in").read_text("utf-8")
    template_replacements = []
    for marker, replacement in (("@VERSION@", versions[0]), ("@PYTHON_SOURCE@", source)):
        if template.count(marker) != 1:
            raise ValueError("启动模板占位符数量异常：" + marker)
        template_replacements.append((template.index(marker), marker, replacement))
    if "REALITY_SITE_PYTHON_EOF" in source:
        raise ValueError("Python 源码与 shell heredoc 结束符冲突。")
    # 模板也按原始位置替换，源码或版本内的相似文字不能变成额外占位。
    for position, marker, replacement in sorted(template_replacements, reverse=True):
        template = template[:position] + replacement + template[position + len(marker):]
    return template.replace("\r\n", "\n").encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description="同步维护源码与单文件 .sh")
    parser.add_argument("--check", action="store_true", help="只检查生成产物是否一致，不写文件")
    args = parser.parse_args()
    expected = render()
    stale = []
    for path in OUTPUTS:
        if args.check:
            if not path.is_file() or path.read_bytes() != expected:
                stale.append(str(path))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(expected)
            print(str(path))
    if stale:
        parser.error("生成文件与维护源码不一致：" + ", ".join(stale))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
