# -*- coding: utf-8 -*-
"""按 TU 推导改名用的 clang-tidy 配置。

clang-tidy 的命名检查只会"加"前缀，不会"去"或"换"：把 ``Prefix`` 设成
目标前缀时，它给出的是 ``目标前缀 + 旧名字``（盲目叠加）。要落地
``rename_swaps``，先把对应的 kind 的 ``Prefix`` 换成唯一标记，导出后由
合并阶段整体换算成终名。

配置来源是 ``clang-tidy --dump-config``：它返回合并了最近一层
``.clang-tidy`` 的完整配置，不需要自己解析 YAML。这里只做行级定点覆盖，
其余选项（大小写、后缀、忽略规则）原样保留。
"""

import os
import re

from cxx_tools.common.process import run_command

from ..errors import StandardizeError


# 标记前缀的公共前缀：双下划线开头，正常源码里不会出现；执行前会做全树
# 存在性检查。每个 kind 的标记再拼上 kind 名（``__cxx_rn_Member_``），
# 合并阶段据此判断一条替换属于哪条 rename_swaps，不依赖诊断消息文本。
MARKER = "__cxx_rn_"

# clang-tidy 的命名选项名：readability-identifier-naming.<Kind>Prefix。
_OPTION_TEMPLATE = "readability-identifier-naming.{0}Prefix"

# dump 输出里的一条 CheckOptions 行；缩进由 clang-tidy 决定（通常是两个空格）。
_OPTION_LINE = re.compile(
    r"^(?P<indent>[ \t]*)readability-identifier-naming\."
    r"(?P<kind>[A-Za-z]+)Prefix:[ \t]*(?P<value>.*)$")

_CHECK_OPTIONS_LINE = re.compile(r"^(?P<indent>[ \t]*)CheckOptions:[ \t]*$")


def dump_config(tidy, database, tu, config_file=None):
    """返回一个 TU 的生效 clang-tidy 配置。

    ``config_file`` 是配置里显式指定的 ``clang_tidy_config``：改名模式与
    普通流水线必须用同一份规则文件，否则项目把 ``.clang-tidy`` 放在集中
    目录时，这里的 ``--dump-config`` 读不到命名规则，改名会误报"项目没有
    命名规则"。

    Args:
        tidy (str): clang-tidy 可执行文件。
        database (str): 编译数据库所在目录。
        tu (str): 翻译单元路径。
        config_file (str | None): 显式配置文件的绝对路径；None 表示按
            clang-tidy 自己的就近查找规则。

    Returns:
        str: ``--dump-config`` 输出的 YAML 文本。

    Raises:
        StandardizeError: clang-tidy 无法执行、不支持 ``--dump-config`` 或
            返回空配置。
    """
    command = [tidy, "--dump-config",
               "--checks=-*,readability-identifier-naming"]
    if config_file:
        command.append("--config-file=" + config_file)
    command.extend(["-p", database, tu])
    result = run_command(command)
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "").strip()
        raise StandardizeError(
            "cannot dump clang-tidy config for {0}: {1}".format(
                tu, message.splitlines()[0] if message else
                "exit code {0}".format(result.returncode)))
    if "Checks:" not in result.stdout:
        raise StandardizeError(
            "clang-tidy --dump-config is not supported by {0}; "
            "rename needs clang-tidy 17 or newer".format(tidy))
    return result.stdout


def marker_for(kind):
    """返回某个 kind 的标记前缀。

    Args:
        kind (str): CheckOption 前缀名（如 ``Member``）。

    Returns:
        str: 形如 ``__cxx_rn_Member_`` 的标记。
    """
    return "{0}{1}_".format(MARKER, kind)


def patch_prefixes(text, kinds):
    """把指定 kind 的 ``Prefix`` 覆盖为标记前缀。

    配置里没有该选项时（项目从未约束过这个 kind），在 ``CheckOptions:``
    之后插入一行；缩进取 ``CheckOptions`` 行自身的缩进加两个空格。

    Args:
        text (str): ``--dump-config`` 的配置文本。
        kinds (list[str]): 需要注入标记前缀的 kind 名（CheckOption 前缀名）。

    Returns:
        str: 覆盖后的配置文本。

    Raises:
        StandardizeError: 配置里没有 ``CheckOptions:`` 段。
    """
    lines = text.splitlines(True)
    remaining = set(kinds)
    for index, line in enumerate(lines):
        match = _OPTION_LINE.match(line.rstrip("\r\n"))
        if match is None or match.group("kind") not in remaining:
            continue
        newline = line[len(line.rstrip("\r\n")):]
        lines[index] = "{0}{1}: '{2}'{3}".format(
            match.group("indent"),
            _OPTION_TEMPLATE.format(match.group("kind")),
            marker_for(match.group("kind")), newline)
        remaining.discard(match.group("kind"))
    if remaining:
        for index, line in enumerate(lines):
            match = _CHECK_OPTIONS_LINE.match(line.rstrip("\r\n"))
            if match is None:
                continue
            newline = line[len(line.rstrip("\r\n")):]
            indent = match.group("indent") + "  "
            inserted = ["{0}{1}: '{2}'{3}".format(
                indent, _OPTION_TEMPLATE.format(kind), marker_for(kind),
                newline)
                for kind in sorted(remaining)]
            lines[index + 1:index + 1] = inserted
            return "".join(lines)
        raise StandardizeError(
            "clang-tidy config has no CheckOptions section; cannot inject "
            "prefixes for: {0}".format(", ".join(sorted(remaining))))
    return "".join(lines)


def write_config(text, directory, name):
    """把派生配置写入工作目录。

    Args:
        text (str): 配置文本。
        directory (str): 工作目录。
        name (str): 文件名。

    Returns:
        str: 配置文件路径。

    Raises:
        OSError: 写入失败。
    """
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8", newline="") as stream:
        stream.write(text)
    return path
