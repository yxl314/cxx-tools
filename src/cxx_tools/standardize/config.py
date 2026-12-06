# -*- coding: utf-8 -*-
"""standardize.toml 配置读取和默认值。

读取统一走 :mod:`cxx_tools.common.config`：``load_toml`` 负责读文件与统一
错误，``Reader`` 负责带位置的字段校验；配置错误统一为 ``ConfigError``。
工具缺失等运行期问题仍用 :class:`StandardizeError`。
"""

import os
import re

from cxx_tools.common.cli import DEFAULT_JOBS
from cxx_tools.common.config import Reader, load_toml, require_file_target
from cxx_tools.common.paths import resolve
from cxx_tools.common.tools import require_tool_candidates

from ..common import host, test_project as common_test_project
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
    "rename_swaps": [],
    "rename_compile": [],
}

_KEYS = frozenset(_DEFAULTS) | frozenset(("qmake",))
# [test_project] 字段与 cxx-ci 共用公共定义；build 是 standardize 私有开关
# （生成数据库后是否构建测试工程以产出 moc/rcc 等文件）。
_TEST_PROJECT_KEYS = (
    common_test_project.TEST_PROJECT_KEYS | frozenset(("build",)))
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


def _clang_tidy_config(table):
    """解析 clang_tidy 配置：单个命令名，或按序探测的候选列表。

    字符串等价于单元素列表；数组形式按顺序交给公共探测函数
    :func:`cxx_tools.common.tools.resolve_tool`，第一个存在的候选生效，
    全部不存在时由 :func:`resolve_clang_tidy` 报错并列出已试候选。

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

    候选列表来自配置解析（``clang_tidy_candidates``）的唯一形态；探测复用
    :func:`cxx_tools.common.tools.resolve_tool`，全部候选都不在 PATH 中时在
    这里抛出 standardize 的统一错误，错误信息列出所有已试候选，便于定位
    版本化命令名写错的问题。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str: 第一个命中的可执行文件路径。

    Raises:
        StandardizeError: 候选列表为空，或所有候选都不在 PATH 中。
    """
    candidates = cfg["clang_tidy_candidates"]
    if not candidates:
        raise StandardizeError("standardize.clang_tidy must not be empty")
    return require_tool_candidates(candidates, "clang-tidy", StandardizeError)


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


# 命名 kind 名就是 CheckOption 的前缀名（Member、LocalVariable、MacroDefinition
# ……）。这里只做形状校验，不固化 clang-tidy 的完整 kind 列表：新版本新增的
# kind 也要能用，拼错会在派生配置阶段暴露成 clang-tidy 的未知选项告警。
_RENAME_KIND_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")

# 标记前缀由实现保留，配置里不允许自己占用。
_RENAME_MARKER = "__cxx_rn_"


def _rename_swaps(table):
    """解析 ``rename_swaps``：``[kind, 旧前缀, 新前缀]`` 数组。

    去前缀用新前缀空串表示（``["LocalVariable", "v_", ""]``）。旧前缀为空
    等价于"只加新前缀"，与不声明该项的区别仅是前者要求对应 kind 的
    ``Prefix`` 被显式覆盖。

    **允许旧前缀 == 新前缀**（含两者都为空串）：表示"仅启用该 kind，前缀
    不变"。这种声明不迁移前缀，只让该 kind 参与标记轮次，用于纯大小写/后缀
    等非前缀规则（例如 ``["Function", "", ""]`` 让 ``FunctionCase`` 的修复
    进入 apply 的 kind 轮次）。不声明也不影响：apply 会为导出结果里出现的
    全部 kind 追加轮次（见 ``rename.driver._pass_kinds``）；显式声明的作用是
    固定轮次顺序、并把该 kind 排在其它未声明 kind 之前。

    Args:
        table (Reader): ``[standardize]`` 表。

    Returns:
        list[tuple[str, str, str]]: ``(kind, 旧前缀, 新前缀)`` 列表。

    Raises:
        ConfigError: 形状、类型或 kind 名非法，或同一 kind 重复声明。
    """
    value = table.data.get("rename_swaps", [])
    if not isinstance(value, list):
        raise ConfigError(
            "{0}.rename_swaps must be an array of "
            "[kind, old_prefix, new_prefix]".format(table.where))
    result = []
    seen = set()
    for index, item in enumerate(value):
        where = "{0}.rename_swaps[{1}]".format(table.where, index)
        if not isinstance(item, list) or len(item) != 3:
            raise ConfigError(
                "{0} must be [kind, old_prefix, new_prefix]".format(where))
        kind, old_prefix, new_prefix = item
        for part in (kind, old_prefix, new_prefix):
            if not isinstance(part, str):
                raise ConfigError(
                    "{0} entries must be strings".format(where))
        if not _RENAME_KIND_RE.match(kind):
            raise ConfigError(
                "{0}: invalid naming kind {1!r}".format(where, kind))
        if kind in seen:
            raise ConfigError(
                "duplicate naming kind {0!r} in {1}".format(
                    kind, table.where))
        seen.add(kind)
        # 旧前缀 == 新前缀是合法的："仅启用该 kind、不迁移前缀"（含两者都
        # 为空，即纯大小写/后缀规则）。具体语义见本函数 docstring。
        for prefix in (old_prefix, new_prefix):
            if _RENAME_MARKER in prefix:
                raise ConfigError(
                    "{0}: {1!r} is reserved for the rename marker".format(
                        where, _RENAME_MARKER))
        result.append((kind, old_prefix, new_prefix))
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
        dict | None: 原始测试工程配置；未配置时返回 None。
    """
    data = load_toml(path)
    reader = Reader(data, "")
    if not reader.has("test_project"):
        return None
    table = reader.table("test_project")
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


def _test_project_config(raw, root, main_build_dir, protected_paths=()):
    """解析 ``[test_project]`` 并补充 standardize 私有开关。

    字段、默认值、路径解析与根内校验全部复用
    :func:`cxx_tools.common.test_project.parse_test_project`，因此与 cxx-ci
    对同一份配置得到相同的规范化结果。standardize 只准备编译数据库/生成物，
    不执行测试；``build`` 决定生成数据库后是否构建测试工程。

    standardize 没有 ci 的"单一主源码目录"字段，但 ``[standardize].paths``
    里的显式源码目录起同样的作用：测试工程构建目录不能等于它们，否则构建
    产物/编译数据库会被写进主源码目录（同一个 ``[test_project]`` 表在 cxx-ci
    下会被拒绝，两个工具的语义必须一致）。

    Args:
        raw (dict | None): ``[test_project]`` 原始表；未配置时为 None。
        root (str): 项目根绝对路径。
        main_build_dir (str): 主工程构建目录，用于推导默认测试构建目录。
        protected_paths (list[str]): 不允许被测试构建目录占用的额外目录
            （``[standardize].paths`` 解析后的绝对路径）。

    Returns:
        dict | None: 测试工程配置；未配置时为 None。

    Raises:
        ConfigError: 字段、路径或构建入口非法。
    """
    if raw is None:
        return None
    table = Reader(raw, "test_project")
    build = table.boolean("build", True)
    data = {key: value for key, value in raw.items() if key != "build"}
    protected = [(path, "standardize.paths") for path in protected_paths]
    parsed = common_test_project.parse_test_project(
        {"test_project": data}, root, main_build_dir, protected)
    result = parsed.as_dict()
    result["build"] = build
    return result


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
    root = (os.path.realpath(os.path.abspath(root))
            if host.is_macos() else os.path.abspath(root))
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
        "test_project": None,
        "auto_compile_commands": table.boolean(
            "auto_compile_commands", _DEFAULTS["auto_compile_commands"]),
        "tidy": table.boolean("tidy", _DEFAULTS["tidy"]),
        "tidy_apply": table.boolean(
            "tidy_apply", _DEFAULTS["tidy_apply"]),
        "format": table.boolean("format", _DEFAULTS["format"]),
        "header_steps": table.boolean(
            "header_steps", _DEFAULTS["header_steps"]),
        "extensions": _extensions(table),
        "rename_swaps": _rename_swaps(table),
        "rename_compile": table.string_list(
            "rename_compile", _DEFAULTS["rename_compile"]),
    }
    # 测试工程默认构建目录依赖主工程 build_dir，只能在 result 建好后再解析。
    # paths 尚未做"必须存在"校验，但 protected_build_dirs 只需要解析后的
    # 绝对路径，所以这里先用同一解析规则预览一份，保证与最终 paths 一致。
    result["test_project"] = _test_project_config(
        test_project, root, result["build_dir"],
        [resolve(root, item) for item in result["paths"]])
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
    require_file_target(result["diff"], "standardize.diff")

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
