# -*- coding: utf-8 -*-
"""standardize.toml 配置读取和默认值。"""

import os
import shutil

from cxx_tools.common.paths import resolve
from cxx_tools.common.toml_parser import TomlError, load_file

from . import host
from .errors import StandardizeError
from .extensions import BUILTIN_EXTENSIONS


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
_COMMAND_EXTENSION_KEYS = frozenset(("name", "check", "apply", "timeout_sec"))


def _check_keys(data, where, allowed=None):
    """检查配置表是否包含未知键。

    Args:
        data (dict): 待检查的配置表。
        where (str): 错误信息中的配置位置。
        allowed (frozenset | None): 允许键集合；None 表示标准顶层键。

    Raises:
        StandardizeError: 存在未知键。
    """
    for key in data:
        if key not in (allowed if allowed is not None else _KEYS):
            raise StandardizeError(
                "unknown key {0!r} in {1}".format(key, where))


def _string(data, key, default, where):
    """读取字符串字段。

    Args:
        data (dict): 当前配置表。
        key (str): 字段名。
        default (str): 字段缺失时的默认值。
        where (str): 错误信息中的配置位置。

    Returns:
        str: 字段值或默认值。

    Raises:
        StandardizeError: 值不是字符串或为空。
    """
    value = data.get(key, default)
    if not isinstance(value, str):
        raise StandardizeError(
            "{0}.{1} must be a string".format(where, key))
    if not value:
        raise StandardizeError(
            "{0}.{1} must not be empty".format(where, key))
    return value


def _string_items(value, where, key, allow_empty):
    """校验字符串列表并返回副本。

    Args:
        value (object): 待校验的值。
        where (str): 错误信息中的配置位置。
        key (str): 字段名。
        allow_empty (bool): 是否允许空列表。

    Returns:
        list[str]: 校验后的字符串列表。

    Raises:
        StandardizeError: 不是字符串列表、含空字符串，或不允许空列表时为空。
    """
    expected = "a list of strings" if allow_empty else "a non-empty list of strings"
    if not isinstance(value, list) or (not allow_empty and not value):
        raise StandardizeError(
            "{0}.{1} must be {2}".format(where, key, expected))
    result = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise StandardizeError(
                "{0}.{1}[{2}] must be a string".format(where, key, index))
        if not item:
            raise StandardizeError(
                "{0}.{1}[{2}] must not be empty".format(where, key, index))
        result.append(item)
    return result


def _string_list(data, key, default, where):
    """读取字符串列表字段。

    Args:
        data (dict): 当前配置表。
        key (str): 字段名。
        default (list[str]): 字段缺失时的默认列表。
        where (str): 错误信息中的配置位置。

    Returns:
        list[str]: 字段值或默认值的副本。

    Raises:
        StandardizeError: 值不是字符串列表或含空字符串。
    """
    return _string_items(data.get(key, default), where, key, True)


def _integer(data, key, default, where):
    """读取整数字段。

    Args:
        data (dict): 当前配置表。
        key (str): 字段名。
        default (int): 字段缺失时的默认值。
        where (str): 错误信息中的配置位置。

    Returns:
        int: 字段值或默认值。

    Raises:
        StandardizeError: 值不是整数或为负数。
    """
    value = data.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool):
        raise StandardizeError(
            "{0}.{1} must be an integer".format(where, key))
    if value < 0:
        raise StandardizeError(
            "{0}.{1} must not be negative".format(where, key))
    return value


def _boolean(data, key, default, where):
    """读取布尔字段。

    Args:
        data (dict): 当前配置表。
        key (str): 字段名。
        default (bool): 字段缺失时的默认值。
        where (str): 错误信息中的配置位置。

    Returns:
        bool: 字段值或默认值。

    Raises:
        StandardizeError: 值不是布尔。
    """
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise StandardizeError(
            "{0}.{1} must be a boolean".format(where, key))
    return value


def _require_directory(path, label):
    """要求配置路径在存在时是目录。

    Args:
        path (str): 已解析的绝对路径。
        label (str): 错误信息里的配置项名。

    Raises:
        StandardizeError: 路径存在但不是目录。
    """
    if os.path.lexists(path) and not os.path.isdir(path):
        raise StandardizeError("{0} is not a directory: {1}".format(label, path))


def _require_file_target(path, label):
    """要求配置路径可作为文件写入目标。

    路径本身或父目录若已被目录占用，后续 open() 会抛 OSError；在加载阶段
    拦住，调用方拿到的仍是统一的 StandardizeError，而不是 traceback。

    Args:
        path (str): 已解析的绝对路径。
        label (str): 错误信息里的配置项名。

    Raises:
        StandardizeError: 路径是目录，或父路径不是目录。
    """
    if os.path.isdir(path):
        raise StandardizeError("{0} is a directory: {1}".format(label, path))
    parent = os.path.dirname(path)
    if parent and os.path.lexists(parent) and not os.path.isdir(parent):
        raise StandardizeError(
            "{0} parent is not a directory: {1}".format(label, parent))


def _clang_tidy_config(raw):
    """解析 clang_tidy 配置：单个命令名，或按序探测的候选列表。

    字符串形式保持现状兼容（只用一个命令）；数组形式按顺序交给
    ``shutil.which`` 探测，第一个存在的候选生效，全部不存在时由
    :func:`resolve_clang_tidy` 报错并列出已试候选。

    Args:
        raw (dict): ``[standardize]`` 表。

    Returns:
        tuple[str, list[str]]: 兼容旧接口的首选命令名、候选列表。

    Raises:
        StandardizeError: 类型非法、空列表或含空字符串。
    """
    value = raw.get("clang_tidy", _DEFAULTS["clang_tidy"])
    if isinstance(value, str):
        if not value:
            raise StandardizeError("standardize.clang_tidy must not be empty")
        return value, [value]
    if not isinstance(value, list):
        raise StandardizeError(
            "standardize.clang_tidy must be a string or a non-empty list of "
            "strings")
    if not value:
        raise StandardizeError(
            "standardize.clang_tidy must not be an empty list")
    candidates = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise StandardizeError(
                "standardize.clang_tidy[{0}] must be a string".format(index))
        if not item:
            raise StandardizeError(
                "standardize.clang_tidy[{0}] must not be empty".format(index))
        candidates.append(item)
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


def _optional_config_file(raw, key, root, where):
    """读取可选的工具配置文件路径。

    ``clang_format_config`` / ``clang_tidy_config`` 指定集中存放的
    ``.clang-format`` / ``.clang-tidy``：相对 ``root`` 解析，配置了就必须
    存在；未配置时返回 None，运行期仍读项目根的默认文件。

    Args:
        raw (dict): ``[standardize]`` 表。
        key (str): 字段名。
        root (str): 项目根目录。
        where (str): 错误信息中的配置位置。

    Returns:
        str | None: 已解析的绝对路径；未配置时为 None。

    Raises:
        StandardizeError: 值不是非空字符串，或路径不存在。
    """
    if key not in raw:
        return None
    value = raw[key]
    if not isinstance(value, str):
        raise StandardizeError(
            "{0}.{1} must be a string".format(where, key))
    if not value:
        raise StandardizeError(
            "{0}.{1} must not be empty".format(where, key))
    path = resolve(root, value)
    if not os.path.isfile(path):
        raise StandardizeError(
            "{0}.{1} not found: {2}".format(where, key, path))
    return path


def _resolved_qmake(raw):
    """解析 qmake 配置（缺省值走平台探测，显式名字走 Windows 别名）。

    Args:
        raw (dict): ``[standardize]`` 表。

    Returns:
        str: 实际使用的 qmake 命令名。
    """
    qmake = _string(raw, "qmake", host.default_qmake(), "standardize")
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


def _script_argv(data, key, where):
    """读取扩展命令的 argv 数组。

    Args:
        data (dict): 扩展项内联表。
        key (str): ``check`` 或 ``apply``。
        where (str): 错误信息中的配置位置。

    Returns:
        list[str]: 脚本命令与参数。

    Raises:
        StandardizeError: 缺失、不是非空字符串数组，或含空字符串。
    """
    return _string_items(data.get(key), where, key, False)


def _builtin_defaults(meta):
    """返回内置扩展选项的默认值。

    Args:
        meta (dict): ``BUILTIN_EXTENSIONS`` 元数据。

    Returns:
        dict: 选项名到默认值的副本。
    """
    return {
        key: rule["default"]
        for key, rule in meta.get("options", {}).items()
    }


def _builtin_options(meta, item, where):
    """按元数据 schema 校验内置扩展选项。

    Args:
        meta (dict): ``BUILTIN_EXTENSIONS`` 元数据。
        item (dict): 扩展内联表。
        where (str): 错误信息中的配置位置。

    Returns:
        dict: 校验后的选项。

    Raises:
        StandardizeError: 选项类型或范围非法。
    """
    result = {}
    for key, rule in meta.get("options", {}).items():
        kind = rule["type"]
        default = rule["default"]
        if kind == "bool":
            result[key] = _boolean(item, key, default, where)
        elif kind == "int":
            value = _integer(item, key, default, where)
            minimum = rule.get("min")
            if minimum is not None and value < minimum:
                raise StandardizeError(
                    "{0}.{1} must be at least {2}".format(
                        where, key, minimum))
            result[key] = value
        else:
            raise StandardizeError(
                "unsupported built-in option type {0!r}".format(kind))
    return result


def _extension_item(item, where):
    """解析一个扩展项：内置名称字符串或外部命令内联表。

    Args:
        item (str | dict): 配置中的扩展项。
        where (str): 错误信息中的配置位置。

    Returns:
        dict: 标准化后的扩展描述。

    Raises:
        StandardizeError: 名称、选项或命令非法。
    """
    if isinstance(item, str):
        if item not in BUILTIN_EXTENSIONS:
            raise StandardizeError(
                "unknown built-in extension {0!r} in {1}".format(item, where))
        meta = BUILTIN_EXTENSIONS[item]
        return {
            "name": item,
            "kind": "builtin",
            "options": _builtin_defaults(meta),
        }

    if not isinstance(item, dict):
        raise StandardizeError(
            "{0} must be a string or inline table".format(where))
    name = item.get("name")
    if not isinstance(name, str) or not name:
        raise StandardizeError("{0}.name must be a non-empty string".format(where))

    if name in BUILTIN_EXTENSIONS:
        meta = BUILTIN_EXTENSIONS[name]
        allowed = frozenset(("name",) + tuple(meta.get("options", {})))
        _check_keys(item, where, allowed)
        return {
            "name": name,
            "kind": "builtin",
            "options": _builtin_options(meta, item, where),
        }

    _check_keys(item, where, _COMMAND_EXTENSION_KEYS)
    timeout = _integer(item, "timeout_sec", 300, where)
    if timeout <= 0:
        raise StandardizeError("{0}.timeout_sec must be positive".format(where))
    return {
        "name": name,
        "kind": "command",
        "check": _script_argv(item, "check", where),
        "apply": _script_argv(item, "apply", where),
        "timeout_sec": timeout,
    }


def _extensions(raw, where):
    """解析有序扩展列表，默认空。

    Args:
        raw (dict): ``[standardize]`` 表。
        where (str): 错误信息中的配置位置。

    Returns:
        list[dict]: 扩展描述列表。

    Raises:
        StandardizeError: 列表类型、扩展项或顺序非法。
    """
    value = raw.get("extensions", [])
    if not isinstance(value, list):
        raise StandardizeError("{0}.extensions must be a list".format(where))
    result = []
    seen = set()
    for index, item in enumerate(value):
        item_where = "{0}.extensions[{1}]".format(where, index)
        spec = _extension_item(item, item_where)
        if spec["name"] in seen:
            raise StandardizeError(
                "duplicate extension {0!r} in {1}".format(spec["name"], where))
        seen.add(spec["name"])
        result.append(spec)

    builtins = [spec for spec in result if spec["kind"] == "builtin"]
    for index, spec in enumerate(builtins):
        meta = BUILTIN_EXTENSIONS[spec["name"]]
        if meta.get("must_be_last") and index != len(builtins) - 1:
            raise StandardizeError(
                "{0}.extensions: {1} must be the last built-in extension"
                .format(where, spec["name"]))
    seen_command = False
    for spec in result:
        if spec["kind"] == "command":
            seen_command = True
        elif seen_command:
            raise StandardizeError(
                "{0}.extensions: built-in extensions must precede command "
                "extensions".format(where))
    return result


def _read_standardize_table(path):
    """读取一个 TOML 配置文件并返回 ``[standardize]`` 表。

    Args:
        path (str): 配置文件路径。

    Returns:
        dict: ``[standardize]`` 表副本（已确认是表）。

    Raises:
        StandardizeError: 文件读不了、TOML 非法、顶层键非法或缺少
            ``[standardize]``。
    """
    try:
        data = load_file(path)
    except TomlError as exc:
        raise StandardizeError(
            "invalid TOML in {0}: {1}".format(path, exc))
    except OSError as exc:
        raise StandardizeError(
            "cannot read config {0}: {1}".format(path, exc))
    unknown = sorted(set(data) - set(["standardize"]))
    if unknown:
        raise StandardizeError(
            "unknown top-level key(s) in config {0}: {1}".format(
                path, ", ".join(unknown)))
    if "standardize" not in data:
        raise StandardizeError(
            "config must contain [standardize]: {0}".format(path))
    if not isinstance(data["standardize"], dict):
        raise StandardizeError(
            "[cxx-standardize] must be a table: {0}".format(path))
    return dict(data["standardize"])


def _extends_list(value):
    """把 extends 值解析为非空字符串列表。

    Args:
        value (object): ``extends`` 的原始值（字符串或字符串数组）。

    Returns:
        list[str]: 父配置文件路径（未解析）。

    Raises:
        StandardizeError: 类型非法、空列表或含空字符串。
    """
    if isinstance(value, str):
        if not value:
            raise StandardizeError(
                "standardize.extends must not be empty")
        return [value]
    if not isinstance(value, list):
        raise StandardizeError(
            "standardize.extends must be a string or a non-empty list of "
            "strings")
    if not value:
        raise StandardizeError(
            "standardize.extends must not be an empty list")
    result = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item:
            raise StandardizeError(
                "standardize.extends[{0}] must be a non-empty string".format(
                    index))
        result.append(item)
    return result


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
        dict: 合并后的 ``[standardize]`` 原始表（含 ``extends`` 以外的键）。

    Raises:
        StandardizeError: 文件缺失、层级超限或出现继承环。
    """
    stack = list(stack or [])
    absolute = os.path.abspath(path)
    identity = os.path.realpath(absolute)
    if identity in stack:
        chain = " -> ".join(stack + [identity])
        raise StandardizeError(
            "config inheritance cycle detected: {0}".format(chain))
    if depth > MAX_EXTENDS_DEPTH:
        raise StandardizeError(
            "config inheritance too deep (limit {0}): {1}".format(
                MAX_EXTENDS_DEPTH, absolute))
    if not os.path.isfile(absolute):
        raise StandardizeError("config file not found: {0}".format(absolute))
    raw = _read_standardize_table(absolute)
    extends = raw.pop("extends", None)
    _check_keys(raw, "standardize")
    parents = []
    if extends is not None:
        base_dir = os.path.dirname(absolute)
        for item in _extends_list(extends):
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
        StandardizeError: 配置文件、字段类型或工具配置非法。
    """
    raw = {}
    if path and os.path.isfile(path):
        raw = _load_standardize_raw(path)
    elif path:
        raise StandardizeError("config file not found: {0}".format(path))

    _check_keys(raw, "standardize")
    if root is None:
        root = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        raise StandardizeError("root is not a directory: {0}".format(root))

    _clang_tidy_choice = _clang_tidy_config(raw)
    result = {
        "root": root,
        "paths": _string_list(raw, "paths", _DEFAULTS["paths"], "standardize"),
        "exclude": _string_list(
            raw, "exclude", _DEFAULTS["exclude"], "standardize"),
        "jobs": _integer(raw, "jobs", _DEFAULTS["jobs"], "standardize"),
        "build_dir": resolve(
            root, _string(raw, "build_dir", _DEFAULTS["build_dir"], "standardize")),
        "diff": resolve(
            root, _string(raw, "diff", _DEFAULTS["diff"], "standardize")),
        "stage_dir": resolve(
            root, _string(raw, "stage_dir", _DEFAULTS["stage_dir"], "standardize")),
        "clang_format": _string(
            raw, "clang_format", _DEFAULTS["clang_format"], "standardize"),
        "clang_tidy": _clang_tidy_choice[0],
        "clang_tidy_candidates": _clang_tidy_choice[1],
        "clang_format_config": _optional_config_file(
            raw, "clang_format_config", root, "standardize"),
        "clang_tidy_config": _optional_config_file(
            raw, "clang_tidy_config", root, "standardize"),
        "tidy_extra_args": _string_list(
            raw, "tidy_extra_args", _DEFAULTS["tidy_extra_args"],
            "standardize"),
        "cmake": _string(raw, "cmake", _DEFAULTS["cmake"], "standardize"),
        "qmake": _resolved_qmake(raw),
        "cmake_args": _string_list(
            raw, "cmake_args", _DEFAULTS["cmake_args"], "standardize"),
        "qmake_args": _string_list(
            raw, "qmake_args", _DEFAULTS["qmake_args"], "standardize"),
        "compiledb": _string(
            raw, "compiledb", _DEFAULTS["compiledb"], "standardize"),
        "bear": _string(raw, "bear", _DEFAULTS["bear"], "standardize"),
        "make": _string(raw, "make", _DEFAULTS["make"], "standardize"),
        "project_file": raw.get(
            "project_file", _DEFAULTS["project_file"]),
        "auto_compile_commands": _boolean(
            raw, "auto_compile_commands",
            _DEFAULTS["auto_compile_commands"], "standardize"),
        "tidy": _boolean(raw, "tidy", _DEFAULTS["tidy"], "standardize"),
        "tidy_apply": _boolean(
            raw, "tidy_apply", _DEFAULTS["tidy_apply"], "standardize"),
        "format": _boolean(raw, "format", _DEFAULTS["format"], "standardize"),
        "extensions": _extensions(raw, "standardize"),
    }
    if not isinstance(result["project_file"], str):
        raise StandardizeError("standardize.project_file must be a string")
    if result["project_file"]:
        result["project_file"] = resolve(root, result["project_file"])
        if not os.path.isfile(result["project_file"]):
            raise StandardizeError(
                "standardize.project_file not found: {0}".format(
                    result["project_file"]))
    else:
        result["project_file"] = None

    _require_directory(result["build_dir"], "standardize.build_dir")
    _require_directory(result["stage_dir"], "standardize.stage_dir")
    _require_file_target(result["diff"], "standardize.diff")

    if not result["paths"]:
        raise StandardizeError("standardize.paths must not be empty")
    resolved_paths = []
    for item in result["paths"]:
        absolute = resolve(root, item)
        if require_paths and not os.path.exists(absolute):
            raise StandardizeError("path does not exist: {0}".format(absolute))
        resolved_paths.append(absolute)
    result["paths"] = resolved_paths
    return result
