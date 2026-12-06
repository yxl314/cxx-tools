# -*- coding: utf-8 -*-
"""deb：dpkg-deb 打包，control 文件按 Deb822 续行规则生成。"""

import os
import re
import shutil

from ...common.errors import ConfigError
from ...common.log import log
from ...common.fs import remove_tree
from ...common.paths import ensure_dir
from .common import atomic_output, output_path, reject_multiline

# Debian 包名规则：小写字母/数字/+/-/.，至少两个字符，以字母或数字开头。
_DEB_PACKAGE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")

# Debian 版本规则：[epoch:]以数字开头的字母数字与 . + - ~ 组合。
_DEB_VERSION_RE = re.compile(r"^(\d+:)?\d[A-Za-z0-9.+~-]*$")


def validate_metadata(name, version, maintainer="", depends=""):
    """校验 deb 包名、版本与单行字段，避免生成非法/可注入的 control。

    ``Package``/``Version`` 有格式约束，``Maintainer``/``Depends`` 是单行
    字段：值里出现换行会把后续内容变成新的 control 字段（包元数据被注入或
    dpkg-deb 报语法错误）。这些错误在写 control 之前按配置错误报出。

    Args:
        name (str): 包名（``[project].name``）。
        version (str): 包版本。
        maintainer (str): ``[package].maintainer``。
        depends (str): ``[package].depends``。

    Raises:
        ConfigError: 包名/版本不符合 Debian 规则，或单行字段含换行。
    """
    if not _DEB_PACKAGE_NAME_RE.match(name or ""):
        raise ConfigError(
            "deb package name must match [a-z0-9][a-z0-9+.-]+ "
            "(at least 2 chars, lower case): %r" % (name,))
    if not _DEB_VERSION_RE.match(version or ""):
        raise ConfigError(
            "deb version must start with a digit and contain only "
            "alphanumerics and . + ~ - (optional epoch): %r" % (version,))
    for label, value in (("maintainer", maintainer),
                         ("depends", depends)):
        reject_multiline(value, "[package].%s" % label, "deb control field")


def write_deb(ctx):
    """生成 deb 安装包。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        str: 生成的 deb 文件路径。

    Raises:
        ConfigError: 未找到 dpkg-deb。
        PackError: 打包命令失败。
    """
    dpkg = shutil.which("dpkg-deb")
    if not dpkg:
        raise ConfigError("dpkg-deb not found; cannot build deb")
    validate_metadata(ctx.name, ctx.version, ctx.maintainer, ctx.depends)
    root = os.path.join(ctx.work_dir, "debroot")
    remove_tree(root)
    ensure_dir(os.path.join(root, "DEBIAN"))
    # 保留 staging 的符号链接结构：逐文件走 copy_file 的"目标已存在才保留
    # 相对链接"策略时，版本化共享库（libX.so -> libX.so.1 -> libX.so.1.2.3）
    # 的结果取决于 os.listdir 顺序，链接会被解引用成多份实体，deb 内容与
    # tar/zip/rpm 不一致。staging 已在写包前归一过绝对链接，这里只需原样
    # 保留链接（symlinks=True），实体/链接顺序不再影响结果。
    shutil.copytree(ctx.stage_root, root, symlinks=True, dirs_exist_ok=True)
    depends = ctx.depends
    description = ctx.description
    control = [
        "Package: %s" % ctx.name,
        "Version: %s" % ctx.version,
        "Section: utils",
        "Priority: optional",
        "Architecture: %s" % ctx.arch[1],
        "Maintainer: %s" % ctx.maintainer,
    ]
    if depends:
        control.append("Depends: %s" % depends)
    # Deb822 的续行语义：多行字段的每一行都要以空格开头。只写一行
    # " %s" % description 时，描述里带换行就会让 dpkg-deb 把第二行当成
    # 新字段名，报"字段名后必须跟冒号"。
    lines = description.splitlines() or [""]
    control.append("Description: %s" % lines[0])
    for line in lines[1:]:
        control.append(" " + line if line else " .")
    control = "\n".join(control) + "\n"
    # Deb822 是 LF 行尾的跨平台文本格式：Windows 宿主上 text 模式默认
    # 会把 \n 翻成 \r\n，dpkg-deb 解析时把 \r 当成字段内容的一部分。
    with open(os.path.join(root, "DEBIAN", "control"), "w",
              encoding="utf-8", newline="\n") as stream:
        stream.write(control)
    output = output_path(ctx, "deb")
    fakeroot = shutil.which("fakeroot")
    with atomic_output(ctx, "deb") as temporary:
        if fakeroot:
            command = [fakeroot, dpkg, "--build", root, temporary]
        else:
            # 没有 fakeroot 时显式让 dpkg-deb 把 root:root 写进包，不能保留
            # 构建用户的 uid/gid；dpkg-deb 1.19+ 支持该选项。
            command = [dpkg, "--build", "--root-owner-group", root, temporary]
        ctx.commands.run(command)
    log("created %s" % output)
    return output
