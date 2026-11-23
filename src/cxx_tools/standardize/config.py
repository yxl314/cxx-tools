# -*- coding: utf-8 -*-
"""standardize.toml 配置读取和默认值。

读取统一走 :mod:`cxx_tools.common.config`：``load_toml`` 负责读文件与统一
错误，``Reader`` 负责带位置的字段校验；配置错误统一为 ``ConfigError``。
工具缺失等运行期问题仍用 :class:`StandardizeError`。
"""

import os
import shutil

from cxx_tools.common.config import Reader, load_toml
from cxx_tools.common.paths import resolve

from ..common import host
from ..common.errors import ConfigError
from .errors import StandardizeError


# 未指定 jobs 时的并行度。CLI 的帮助文本和 _worker_count 都从这里取值。
DEFAULT_JOBS = 4

# extends 继承链的最大层数（主配置算第 1 层），防止误写的长链拖慢加载。
MAX_EXTENDS_DEPTH = 8


_DEFAULTS = {
    "paths": ["."],
    "exclude": [],
    "jobs": DEFAULT_JOBS,
    "build_dir": "build/standardize",
    "diff": "standardize.diff",
    "stage_dir": ".standardize",
    "clang_format": "clang-format",
    "clang_tidy": "clang-tidy",
    "clang_format_config": None,
    "clang_tidy_config": None,
    "tidy_extra_args": [],
    "cmake": "cmake",
    "qmake": "qmake",
    "cmake_args": [],
    "qmake_args": [],
    "compiledb": "compiledb",
    "bear": "bear",
    "make": "make",
    "project_file": "",
    "auto_compile_commands": True,
    "tidy": True,
    "tidy_apply": True,
    "format": True,
    "extensions": [],
}

_KEYS = frozenset(_DEFAULTS)
_EXTENSION_KEYS = frozenset(("name", "check", "apply", "timeout_sec"))

# 曾经的内置扩展名。现在只是普通内部步骤，配置里再出现时给出迁移提示。
_REMOVED_BUILTIN_EXTENSIONS = frozenset(
    ("order_header_sections", "align_comments"))


def _require_directory(path, label):
    """要求配置路径在存在时是目录。

    Args:
        path (str): 已解析的绝对路径。
        label (str): 错误信息里的配置项名。

    Raises:
        ConfigError: 路径存在但不是目录。
    """
    if os.path.lexists(path) and not os.path.isdir(path):
        raise ConfigError("{0} is not a directory: {1}".format(label, path))


def _require_file_target(path, label):
    """要求配置路径可作为文件写入目标。

    路径本身或父目录若已被目录占用，后续 open() 会抛 OSError；在加载阶段
    拦住，调用方拿到的仍是统一的 ConfigError，而不是 traceback。

    Args:
        path (str): 已解析的绝对路径。
        label (str): 错误信息里的配置项名。

    Raises:
        ConfigError: 路径是目录，或父路径不是目录。
    """
    if os.path.isdir(path):
        raise ConfigError("{0} is a directory: {1}".format(label, path))
    parent = os.path.dirname(path)
    if parent and os.path.lexists(parent) and not os.path.isdir(parent):
        raise ConfigError(
            "{0} parent is not a directory: {1}".format(label, parent))


def _clang_tidy_config(table):
    """解析 clang_tidy 配置：单个命令名，或按序探测的候选列表。

    字符串形式保持现状兼容（只用一个命令）；数组形式按顺序交给
    ``shutil.which`` 探测，第一个存在的候选生效，全部不存在时由
    :func:`resolve_clang_tidy` 报错并列出已试候选。

    Args:
        table (Reader): ``[standardize]`` 表。

    Returns:
        tuple[str, list[str]]: 兼容旧接口的首选命令名、候选列表。

    Raises:
        ConfigError: 类型非法、空列表或含空字符串。
    """
    candidates = table.string_or_list(
        "clang_tidy", [_DEFAULTS["clang_tidy"]], allow_empty=False)
    return candidates[0], candidates


def resolve_clang_tidy(cfg):
    """按候选顺序探测 clang-tidy，返回可执行文件路径。

    候选列表来自配置解析（``clang_tidy_candidates``）；直接构造的旧配置
    没有该键时退回单个 ``clang_tidy`` 命令。全部候选都不在 PATH 中时抛出
    统一错误，错误信息列出所有已试候选，便于定位版本化命令名写错的问题。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str: ``shutil.which`` 解析到的可执行文件路径。

    Raises:
        StandardizeError: 所有候选都不在 PATH 中。
    """
    candidates = cfg.get("clang_tidy_candidates")
    if not candidates:
        candidates = [cfg.get("clang_tidy", _DEFAULTS["clang_tidy"])]
    for candidate in candidates:
        executable = shutil.which(candidate)
        if executable is not None:
            return executable
    raise StandardizeError(
        "clang-tidy not found; checked candidates: {0}".format(
            ", ".join(candidates)))


def _optional_config_file(table, key, root):
    """读取可选的工具配置文件路径。

    ``clang_format_config`` / ``clang_tidy_config`` 指定集中存放的
    ``.clang-format`` / ``.clang-tidy``：相对 ``root`` 解析，配置了就必须
    存在；未配置时返回 None，运行期仍读项目根的默认文件。

    Args:
        table (Reader): ``[standardize]`` 表。
        key (str): 字段名。
        root (str): 项目根目录。

    Returns:
        str | None: 已解析的绝对路径；未配置时为 None。

    Raises:
        ConfigError: 值不是非空字符串，或路径不存在。
    """
    if not table.has(key):
        return None
    value = table.string(key, "", empty=False)
    path = resolve(root, value)
    if not os.path.isfile(path):
        raise ConfigError("{0}.{1} not found: {2}".format(
            table.where, key, path))
    return path


def _resolved_qmake(table):
    """解析 qmake 配置（缺省值走平台探测，显式名字走 Windows 别名）。

    Args:
        table (Reader): ``[standardize]`` 表。

    Returns:
        str: 实际使用的 qmake 命令名。
    """
    qmake = table.string("qmake", host.default_qmake(), empty=False)
    if not host.is_windows() or os.path.basename(qmake) != qmake:
        return qmake
    if shutil.which(qmake) is not None:
        return qmake
    for alias in host.WINDOWS_QMAKE_ALIASES.get(qmake.lower(), ()):
        if shutil.which(alias) is not None:
            print("[cxx-standardize] {0} not found; using {1} (Windows alias)"
                  .format(qmake, alias))
            return alias
    return qmake


def _removed_builtin_error(name, where):
    """构造"该内置扩展已删除"的迁移提示。

    Args:
        name (str): 配置里出现的旧内置扩展名。
        where (str): 错误信息中的配置位置。

    Returns:
        str: 面向用户的迁移提示。
    """
    return (
        "{0}: built-in extension {1!r} was removed; order_header_sections "
        "and align_comments now run automatically after clang-format when "
        "format is enabled; remove this entry".format(where, name))


def _extensions(table):
    """解析外部命令扩展列表，默认空。

    每项是内联表 ``{ name, check, apply, timeout_sec = 300 }``：``check``/
    ``apply`` 为非空 argv 数组，不经过 shell，cwd 为项目根。

    Args:
        table (Reader): ``[standardize]`` 表。

    Returns:
        list[dict]: 扩展描述列表。

    Raises:
        ConfigError: 列表类型、扩展项或命令非法。
    """
    if not table.has("extensions"):
        return []
    value = table.data["extensions"]
    if not isinstance(value, list):
        raise ConfigError(
            "{0}.extensions must be a list".format(table.where))
    result = []
    seen = set()
    for index, item in enumerate(value):
        item_where = "{0}.extensions[{1}]".format(table.where, index)
        if isinstance(item, str):
            if item in _REMOVED_BUILTIN_EXTENSIONS:
                raise ConfigError(_removed_builtin_error(item, item_where))
            raise ConfigError(
                "{0} must be an inline table".format(item_where))
        if not isinstance(item, dict):
            raise ConfigError(
                "{0} must be an inline table".format(item_where))
        item_reader = Reader(item, item_where)
        name = item_reader.required("name")
        if not isinstance(name, str) or not name:
            raise ConfigError(
                "{0}.name must be a non-empty string".format(item_where))
        if (name in _REMOVED_BUILTIN_EXTENSIONS
                and not item_reader.has("check")
                and not item_reader.has("apply")):
            raise ConfigError(_removed_builtin_error(name, item_where))
        item_reader.check_keys(_EXTENSION_KEYS)
        if name in seen:
            raise ConfigError(
                "duplicate extension {0!r} in {1}".format(name, table.where))
        seen.add(name)
        timeout = item_reader.integer("timeout_sec", 300)
        if timeout <= 0:
            raise ConfigError(
                "{0}.timeout_sec must be positive".format(item_where))
        result.append({
            "name": name,
            "check": item_reader.string_list("check", allow_empty=False),
            "apply": item_reader.string_list("apply", allow_empty=False),
            "timeout_sec": timeout,
        })
    return result


def _read_standardize_table(path):
    """读取一个 TOML 配置文件并返回 ``[standardize]`` 表。

    Args:
        path (str): 配置文件路径。

    Returns:
        Reader: ``[standardize]`` 表读取器。

    Raises:
        ConfigError: 文件读不了、TOML 非法、顶层键非法或缺少
            ``[standardize]``。
    """
    data = load_toml(path)
    unknown = sorted(set(data) - set(["standardize"]))
    if unknown:
        raise ConfigError(
            "unknown top-level key(s) in config {0}: {1}".format(
                path, ", ".join(unknown)))
    if "standardize" not in data:
        raise ConfigError(
            "config must contain [standardize]: {0}".format(path))
    return Reader(data, "").table("standardize")


def _extends_list(value, where):
    """把 extends 值解析为非空字符串列表。

    ``extends`` 是"单个父配置或父配置数组"字段：字符串等价于单元素列表。

    Args:
        value (object): ``extends`` 的原始值（字符串或字符串数组）。
        where (str): 错误信息中的配置位置。

    Returns:
        list[str]: 父配置文件路径（未解析）。

    Raises:
        ConfigError: 类型非法、空列表或含空字符串。
    """
    return Reader({"extends": value}, where).string_or_list(
        "extends", allow_empty=False)


def _load_standardize_raw(path, depth=1, stack=None):
    """递归读取配置并合并 extends 继承链。

    合并规则（与文档一致）：父配置按声明顺序合并，后出现的父覆盖先出现的；
    子配置覆盖父配置。合并是浅合并——标量、数组、``extensions`` 都整体覆盖，
    不做拼接。每层文件都校验顶层键、``[standardize]`` 表与未知键；路径类
    字段仍在最终配置里相对项目根解析。

    Args:
        path (str): 当前配置文件路径。
        depth (int): 当前层级；主配置为 1。
        stack (list[str] | None): 祖先配置的 realpath 链，用于环检测。

    Returns:
        dict: 合并后的 ``[standardize]`` 原始表。

    Raises:
        ConfigError: 文件缺失、层级超限、未知键或出现继承环。
    """
    stack = list(stack or [])
    absolute = os.path.abspath(path)
    identity = os.path.realpath(absolute)
    if identity in stack:
        chain = " -> ".join(stack + [identity])
        raise ConfigError(
            "config inheritance cycle detected: {0}".format(chain))
    if depth > MAX_EXTENDS_DEPTH:
        raise ConfigError(
            "config inheritance too deep (limit {0}): {1}".format(
                MAX_EXTENDS_DEPTH, absolute))
    table = _read_standardize_table(absolute)
    table.check_keys(_KEYS | frozenset(("extends",)))
    raw = dict(table.data)
    extends = raw.pop("extends", None)
    parents = []
    if extends is not None:
        base_dir = os.path.dirname(absolute)
        for item in _extends_list(extends, "standardize"):
            parent_path = resolve(base_dir, item)
            parents.append(_load_standardize_raw(
                parent_path, depth + 1, stack + [identity]))
    merged = {}
    for parent in parents:
        merged.update(parent)
    merged.update(raw)
    return merged


def load_config(path, root=None, require_paths=True):
    """读取 standardize.toml，返回标准化后的配置。

    Args:
        path (str | None): 配置文件路径；None 表示全部使用默认配置。
        root (str | None): 显式指定的项目根目录；None 表示取配置文件所在
            目录，没有配置文件时取当前目录。
        require_paths (bool): 是否要求 ``paths`` 指向存在的路径。
            ``--apply`` 只按暂存区工作，不需要重新扫描源码，因此可以为
            False；删除或移走路径不应阻止应用上一次的暂存结果。

    Returns:
        dict: 完整 standardize 配置。

    Raises:
        ConfigError: 配置文件、字段类型或工具配置非法。
    """
    raw = {}
    if path and os.path.isfile(path):
        raw = _load_standardize_raw(path)
    elif path:
        raise ConfigError("config file not found: {0}".format(path))

    table = Reader(raw, "standardize")
    table.check_keys(_KEYS)
    if root is None:
        root = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        raise ConfigError("root is not a directory: {0}".format(root))

    clang_tidy_choice = _clang_tidy_config(table)
    result = {
        "root": root,
        "paths": table.string_list("paths", _DEFAULTS["paths"]),
        "exclude": table.string_list("exclude", _DEFAULTS["exclude"]),
        "jobs": table.integer("jobs", _DEFAULTS["jobs"], minimum=0),
        "build_dir": resolve(
            root, table.string("build_dir", _DEFAULTS["build_dir"])),
        "diff": resolve(
            root, table.string("diff", _DEFAULTS["diff"])),
        "stage_dir": resolve(
            root, table.string("stage_dir", _DEFAULTS["stage_dir"])),
        "clang_format": table.string(
            "clang_format", _DEFAULTS["clang_format"], empty=False),
        "clang_tidy": clang_tidy_choice[0],
        "clang_tidy_candidates": clang_tidy_choice[1],
        "clang_format_config": _optional_config_file(
            table, "clang_format_config", root),
        "clang_tidy_config": _optional_config_file(
            table, "clang_tidy_config", root),
        "tidy_extra_args": table.string_list(
            "tidy_extra_args", _DEFAULTS["tidy_extra_args"]),
        "cmake": table.string("cmake", _DEFAULTS["cmake"], empty=False),
        "qmake": _resolved_qmake(table),
        "cmake_args": table.string_list(
            "cmake_args", _DEFAULTS["cmake_args"]),
        "qmake_args": table.string_list(
            "qmake_args", _DEFAULTS["qmake_args"]),
        "compiledb": table.string(
            "compiledb", _DEFAULTS["compiledb"], empty=False),
        "bear": table.string("bear", _DEFAULTS["bear"], empty=False),
        "make": table.string("make", _DEFAULTS["make"], empty=False),
        "project_file": table.string(
            "project_file", _DEFAULTS["project_file"]),
        "auto_compile_commands": table.boolean(
            "auto_compile_commands", _DEFAULTS["auto_compile_commands"]),
        "tidy": table.boolean("tidy", _DEFAULTS["tidy"]),
        "tidy_apply": table.boolean(
            "tidy_apply", _DEFAULTS["tidy_apply"]),
        "format": table.boolean("format", _DEFAULTS["format"]),
        "extensions": _extensions(table),
    }
    if result["project_file"]:
        result["project_file"] = resolve(root, result["project_file"])
        if not os.path.isfile(result["project_file"]):
            raise ConfigError(
                "standardize.project_file not found: {0}".format(
                    result["project_file"]))
    else:
        result["project_file"] = None

    _require_directory(result["build_dir"], "standardize.build_dir")
    _require_directory(result["stage_dir"], "standardize.stage_dir")
    _require_file_target(result["diff"], "standardize.diff")

    if not result["paths"]:
        raise ConfigError("standardize.paths must not be empty")
    resolved_paths = []
    for item in result["paths"]:
        absolute = resolve(root, item)
        if require_paths and not os.path.exists(absolute):
            raise ConfigError("path does not exist: {0}".format(absolute))
        resolved_paths.append(absolute)
    result["paths"] = resolved_paths
    return result
