# -*- coding: utf-8 -*-
"""standardize.toml 配置读取和默认值。

读取统一走 :mod:`cxx_tools.common.config`：``load_toml`` 负责读文件与统一
错误，``Reader`` 负责带位置的字段校验；配置错误统一为 ``ConfigError``。
工具缺失等运行期问题仍用 :class:`StandardizeError`。
"""

import os
import shutil

from cxx_tools.common.cli import DEFAULT_JOBS
from cxx_tools.common.config import Reader, load_toml
from cxx_tools.common.paths import resolve

from ..common import host
from ..common.errors import ConfigError
from .errors import StandardizeError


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
    "compiledb": "compiledb",
    "cmake_args": [],
    "qmake_args": [],
    "bear": "bear",
    "make": "make",
    "project_file": "",
    "auto_compile_commands": True,
    "tidy": True,
    "tidy_apply": True,
    "format": True,
    "header_steps": False,
    "extensions": [],
}

_KEYS = frozenset(_DEFAULTS) | frozenset(("qmake",))
_TEST_PROJECT_KEYS = frozenset((
    "build_system", "source_dir", "build_dir", "project_file", "qmake_args",
    "build"))
_EXTENSION_KEYS = frozenset(("name", "check", "apply", "timeout_sec"))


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

    字符串等价于单元素列表；数组形式按顺序交给 ``shutil.which`` 探测，
    第一个存在的候选生效，全部不存在时由 :func:`resolve_clang_tidy` 报错
    并列出已试候选。

    Args:
        table (Reader): ``[standardize]`` 表。

    Returns:
        list[str]: 非空候选列表。

    Raises:
        ConfigError: 类型非法、空列表或含空字符串。
    """
    return table.string_or_list(
        "clang_tidy", [_DEFAULTS["clang_tidy"]], allow_empty=False)


def resolve_clang_tidy(cfg):
    """按候选顺序探测 clang-tidy，返回可执行文件路径。

    候选列表来自配置解析（``clang_tidy_candidates``）的唯一形态；全部候选
    都不在 PATH 中时抛出统一错误，错误信息列出所有已试候选，便于定位版本化
    命令名写错的问题。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str: ``shutil.which`` 解析到的可执行文件路径。

    Raises:
        StandardizeError: 候选列表为空，或所有候选都不在 PATH 中。
    """
    candidates = cfg["clang_tidy_candidates"]
    if not candidates:
        raise StandardizeError("standardize.clang_tidy must not be empty")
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
    """解析 qmake 配置；缺省值走平台探测，显式值原样使用。

    Args:
        table (Reader): ``[standardize]`` 表。

    Returns:
        str: qmake 命令名。
    """
    return table.string("qmake", host.default_qmake(), empty=False)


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
    unknown = sorted(set(data) - set(["project", "standardize", "test_project"]))
    if unknown:
        raise ConfigError(
            "unknown top-level key(s) in config {0}: {1}".format(
                path, ", ".join(unknown)))
    if "standardize" not in data:
        raise ConfigError(
            "config must contain [standardize]: {0}".format(path))
    root_reader = Reader(data, "")
    project = root_reader.table("project")
    project.check_keys(("root",))
    test_project = root_reader.table("test_project")
    test_project.check_keys(_TEST_PROJECT_KEYS)
    return root_reader.table("standardize")


def _read_project_root(path):
    """读取主配置的 ``[project].root`` 引导字段。

    Args:
        path (str): 主配置文件路径。

    Returns:
        str: 原始 root 值；未配置或为空时返回空字符串。
    """
    data = load_toml(path)
    project = Reader(data, "").table("project")
    project.check_keys(("root",))
    return project.string("root", "")


def _read_test_project(path):
    """读取主配置的 ``[test_project]`` 原始表。

    Args:
        path (str): 主配置文件路径。

    Returns:
        dict: 原始测试工程配置；未配置时为空字典。
    """
    data = load_toml(path)
    table = Reader(data, "").table("test_project")
    table.check_keys(_TEST_PROJECT_KEYS)
    return dict(table.data)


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


def _test_project_config(raw, root):
    """解析可选的测试工程配置。

    Args:
        raw (dict): ``[test_project]`` 原始表。
        root (str): 项目根绝对路径。

    Returns:
        dict | None: 测试工程配置；未配置时返回 None。

    Raises:
        ConfigError: 字段缺失、类型非法或入口文件不存在。
    """
    if not raw:
        return None
    table = Reader(raw, "test_project")
    table.check_keys(_TEST_PROJECT_KEYS)
    project_file = table.string("project_file", "", empty=False)
    if not project_file.strip():
        raise ConfigError("test_project.project_file must not be empty")
    project_file = resolve(root, project_file)
    if not os.path.isfile(project_file):
        raise ConfigError(
            "test_project.project_file not found: {0}".format(project_file))
    source_dir = table.string("source_dir", ".")
    if not source_dir.strip():
        source_dir = "."
    source_dir = resolve(root, source_dir)
    if not os.path.isdir(source_dir):
        raise ConfigError(
            "test_project.source_dir is not a directory: {0}".format(
                source_dir))
    build_dir = table.string("build_dir", "build/standardize-tests")
    if not build_dir.strip():
        build_dir = "build/standardize-tests"
    build_dir = resolve(root, build_dir)
    _require_directory(build_dir, "test_project.build_dir")
    build_system = table.string("build_system", "auto").lower()
    if build_system == "auto":
        build_system = "cmake" if os.path.basename(project_file) == "CMakeLists.txt" else "qmake"
    if build_system != "qmake":
        raise ConfigError(
            "test_project.build_system currently supports only 'qmake'")
    return {
        "build_system": build_system,
        "source_dir": source_dir,
        "build_dir": build_dir,
        "project_file": project_file,
        "qmake_args": table.string_list("qmake_args", []),
        "build": table.boolean("build", True),
    }


def load_config(path, require_paths=True):
    """读取 standardize.toml，返回标准化后的配置。

    Args:
        path (str | None): 配置文件路径；None 表示全部使用默认配置。
        require_paths (bool): 是否要求 ``paths`` 指向存在的路径。
            ``--apply`` 只按暂存区工作，不需要重新扫描源码，因此可以为
            False；删除或移走路径不应阻止应用上一次的暂存结果。

    Returns:
        dict: 完整 standardize 配置。

    Raises:
        ConfigError: 配置文件、字段类型或工具配置非法。
    """
    raw = {}
    config_root = ""
    test_project = None
    if path and os.path.isfile(path):
        raw = _load_standardize_raw(path)
        config_root = _read_project_root(path)
        test_project = _read_test_project(path)
    elif path:
        raise ConfigError("config file not found: {0}".format(path))

    table = Reader(raw, "standardize")
    table.check_keys(_KEYS)
    if config_root:
        root = resolve(os.path.dirname(os.path.abspath(path)), config_root)
    else:
        root = os.getcwd()
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        raise ConfigError("root is not a directory: {0}".format(root))

    result = {
        "root": root,
        "paths": table.string_list("paths", _DEFAULTS["paths"]),
        "exclude": table.string_list("exclude", _DEFAULTS["exclude"]),
        "jobs": table.integer("jobs", _DEFAULTS["jobs"], minimum=1),
        "build_dir": resolve(
            root, table.string("build_dir", _DEFAULTS["build_dir"])),
        "diff": resolve(
            root, table.string("diff", _DEFAULTS["diff"])),
        "stage_dir": resolve(
            root, table.string("stage_dir", _DEFAULTS["stage_dir"])),
        "clang_format": table.string(
            "clang_format", _DEFAULTS["clang_format"], empty=False),
        "clang_tidy_candidates": _clang_tidy_config(table),
        "clang_format_config": _optional_config_file(
            table, "clang_format_config", root),
        "clang_tidy_config": _optional_config_file(
            table, "clang_tidy_config", root),
        "tidy_extra_args": table.string_list(
            "tidy_extra_args", _DEFAULTS["tidy_extra_args"]),
        "cmake": table.string("cmake", _DEFAULTS["cmake"], empty=False),
        "compiledb": table.string(
            "compiledb", _DEFAULTS["compiledb"], empty=False),
        "qmake": _resolved_qmake(table),
        "cmake_args": table.string_list(
            "cmake_args", _DEFAULTS["cmake_args"]),
        "qmake_args": table.string_list(
            "qmake_args", _DEFAULTS["qmake_args"]),
        "bear": table.string("bear", _DEFAULTS["bear"], empty=False),
        "make": table.string("make", _DEFAULTS["make"], empty=False),
        "project_file": table.string(
            "project_file", _DEFAULTS["project_file"]),
        "test_project": _test_project_config(test_project, root),
        "auto_compile_commands": table.boolean(
            "auto_compile_commands", _DEFAULTS["auto_compile_commands"]),
        "tidy": table.boolean("tidy", _DEFAULTS["tidy"]),
        "tidy_apply": table.boolean(
            "tidy_apply", _DEFAULTS["tidy_apply"]),
        "format": table.boolean("format", _DEFAULTS["format"]),
        "header_steps": table.boolean(
            "header_steps", _DEFAULTS["header_steps"]),
        "extensions": _extensions(table),
    }
    if result["header_steps"] and not result["format"]:
        raise ConfigError(
            "standardize.header_steps requires format = true")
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
