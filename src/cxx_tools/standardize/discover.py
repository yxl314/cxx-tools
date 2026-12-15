# -*- coding: utf-8 -*-
"""C/C++ 源文件发现和路径黑名单过滤。"""

import os

from cxx_tools.common.compile_db.constants import SOURCE_SUFFIXES
from cxx_tools.common.pathmatch import ExcludeMatcher
from cxx_tools.common.paths import is_within

from . import pathkey
from .errors import StandardizeError


def _has_source_suffix(path):
    """判断路径是否带 C/C++ 源文件后缀。

    与 :func:`cxx_tools.audit.sources.iter_sources` 保持同一口径：后缀按
    小写比较，Windows 上常见的 ``Foo.CPP``/``BAR.H`` 因此不会被静默漏掉。

    Args:
        path (str): 文件路径。

    Returns:
        bool: 后缀（小写）在 :data:`SOURCE_SUFFIXES` 中时返回 True。
    """
    return os.path.splitext(path)[1].lower() in SOURCE_SUFFIXES


def _sorted_entries(path):
    """返回排序后的目录项，保证并行前结果稳定。

    Args:
        path (str): 目录路径。

    Returns:
        list[str]: 排序后的子项绝对路径。

    Raises:
        StandardizeError: 目录无法读取。
    """
    entries = []
    try:
        names = os.listdir(path)
    except OSError as exc:
        raise StandardizeError("cannot list {0}: {1}".format(path, exc))
    for name in sorted(names):
        entries.append(os.path.join(path, name))
    return entries


def _exclusion_policy(cfg):
    """返回路径排除策略：固定目录列表与配置排除匹配器。

    发现源文件与 tidy 跨文件合并共用同一份口径：构建目录、暂存区、
    diff 输出、VCS 元数据与配置 ``exclude`` 命中的路径都不允许被当作
    源文件处理，也不允许被 tidy 修复改写。

    Args:
        cfg (dict): 标准化后的完整配置。

    Returns:
        tuple[list[str], ExcludeMatcher]: 固定排除目录（含文件）列表与
        配置排除匹配器。
    """
    root = cfg["root"]
    fixed_dirs = [
        cfg["build_dir"], cfg["stage_dir"], cfg.get("diff"),
        os.path.join(root, ".git"),
        os.path.join(root, ".svn"),
        os.path.join(root, ".hg"),
    ]
    fixed_dirs = [item for item in fixed_dirs if item]
    # 测试工程的构建目录默认是 <主 build_dir>-tests，不在主 build_dir 之下；
    # 启用 build 后会生成 moc_*/qrc_*.cpp，这些构建产物不能被当源码处理。
    test_project = cfg.get("test_project") or {}
    test_build_dir = test_project.get("build_dir")
    if test_build_dir:
        fixed_dirs.append(test_build_dir)
    return (fixed_dirs,
            ExcludeMatcher(root, list(cfg.get("exclude") or []),
                           component_names=True))


def is_excluded_path(cfg, path):
    """判断路径是否在 standardize 的排除范围内。

    用于 tidy 跨文件合并阶段判定"这个目标文件能不能被改写"：构建/暂存
    /diff 产物与配置排除的路径不能改；项目外的系统/Qt 头文件由调用方先
    按项目根过滤。

    Args:
        cfg (dict): 标准化后的完整配置。
        path (str): 待检查的文件路径。

    Returns:
        bool: 被固定目录或配置排除时返回 True。
    """
    fixed_dirs, matcher = _exclusion_policy(cfg)
    if os.path.basename(path) in (".git", ".svn", ".hg"):
        return True
    if any(is_within(item, path) for item in fixed_dirs):
        return True
    return matcher.matches(path)


def discover_files(cfg):
    """发现待处理文件并应用路径黑名单。

    Args:
        cfg (dict): 标准化后的完整配置。

    Returns:
        list[str]: 排序后的文件绝对路径。

    Raises:
        StandardizeError: 目标路径越界或目录无法读取。
    """
    root = cfg["root"]
    fixed_dirs, matcher = _exclusion_policy(cfg)
    found = []
    seen = set()


    def _add_file(path):
        """添加一个未处理过的源文件。

        Args:
            path (str): 源文件路径。
        """
        # 去重按文件身份（st_dev, st_ino）：Windows 与 macOS 的大小写不敏感
        # 文件系统上，同一文件的不同大小写拼写 realpath 未必归一，用路径键
        # 会重复发现、重复 diff/staging。取不到 inode 时在 pathkey 里退回
        # normcase(realpath)。
        key = pathkey.file_key(path)
        if key in seen:
            return
        seen.add(key)
        found.append(path)

    def _walk(start):
        """迭代遍历目录树，跳过黑名单路径与符号链接。

        符号链接不跟随：链接自身既不被当作源文件，也不会被递归进入，避免
        越界到项目外和目录循环。

        用**显式栈**而不是递归：``paths`` 下极深目录（约上千层）时递归会
        爆栈成 ``RecursionError`` traceback，且 ``--check`` 下的退出码 1 会
        被误读成"发现了差异"（R3S-5）。迭代遍历没有深度上限，结果与递归
        版本一致（最终 ``sorted`` 输出，顺序不影响语义）。

        Args:
            start (str): 起始路径（可以是文件或目录）。
        """
        stack = [start]
        while stack:
            path = stack.pop()
            if os.path.islink(path) or any(
                    is_within(item, path) for item in fixed_dirs):
                continue
            # 固定排除任意层级的 VCS 元数据；只检查 root 下的固定路径会漏掉
            # sub/.git 这类被复制进来的嵌套仓库。
            if os.path.basename(path) in (".git", ".svn", ".hg"):
                continue
            if matcher.matches(path):
                continue
            if os.path.isfile(path):
                if _has_source_suffix(path):
                    _add_file(path)
                continue
            if not os.path.isdir(path):
                continue
            # 逆序入栈，pop 时按名字升序访问，与递归版本的遍历顺序一致。
            for entry in reversed(_sorted_entries(path)):
                stack.append(entry)

    for target in cfg["paths"]:
        if not is_within(root, target):
            raise StandardizeError(
                "path is outside project root: {0}".format(target))
        if os.path.isdir(target):
            _walk(target)
        elif os.path.isfile(target):
            _walk(target)
        else:
            raise StandardizeError("path does not exist: {0}".format(target))
    return sorted(found)
