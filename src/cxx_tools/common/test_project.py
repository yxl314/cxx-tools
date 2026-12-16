# -*- coding: utf-8 -*-
"""公共 ``[test_project]`` 解析：字段、默认值、路径与构建入口校验。

cxx-ci 与 cxx-standardize 共用这一套解析，只有一份实现：

- :data:`TEST_PROJECT_KEYS`：允许出现的字段；
- :class:`TestProjectConfig`：规范化结果（路径全是绝对路径）；
- :func:`parse_test_project`：唯一入口，读取 ``[test_project]`` 并做完整校验；
- 构建入口识别（:func:`detect_build_system` / :func:`resolve_project_file`）
  与构建目录校验（:func:`checked_build_dir`）也被各工具的主工程解析复用。

统一语义（与具体工具无关）：

- 所有配置路径相对 ``[project].root`` 解析，且必须位于项目根内；
- ``source_dir`` 默认 ``tests``；
- ``build_dir`` 默认 ``<主工程 build_dir>-tests``；
- ``build_system`` 默认 ``auto``：按显式 ``project_file`` 的文件名判断，否则
  按 ``source_dir`` 里的 ``CMakeLists.txt`` / 唯一 ``.pro`` 检测；
- ``build_args`` 只来自本表，不继承主工程，且不允许 ``-jN``（并行度只来自
  ``jobs``）；
- ``configure_args`` 是 configure 阶段参数，cmake/qmake 含义相同；
- ``clean_paths`` 只在这里做根内 / 非项目根 / 非 ``.git`` 元数据校验；是否
  实际删除由工具决定（cxx-ci 删除，cxx-standardize 没有 clean 阶段，只校验）。

工具差异不在解析层，而在消费层：cxx-ci 执行测试与 clean，cxx-standardize
只准备编译数据库与生成物。
"""

import os
from dataclasses import dataclass

from .buildtools import BUILD_SYSTEMS
from .config import Reader, reject_jobs_args
from .errors import ConfigError
from .paths import (is_within, is_within_real, resolve, safe_realpath,
                    same_path)


#: 允许显式配置的构建系统；``auto`` 表示按入口自动检测。
TEST_PROJECT_BUILD_SYSTEMS = ("auto",) + BUILD_SYSTEMS

#: ``[test_project]`` 允许出现的字段；``build`` 等工具私有开关不在此列。
TEST_PROJECT_KEYS = frozenset((
    "build_system", "source_dir", "build_dir", "project_file",
    "configure_args", "build_args", "clean_paths",
))

#: 未配置 ``source_dir`` 时的默认测试源码目录（相对项目根）。
DEFAULT_SOURCE_DIR = "tests"


@dataclass(frozen=True)
class TestProjectConfig(object):
    """规范化后的独立测试工程配置。

    所有路径都是已解析的绝对路径，并且已通过项目根内校验；``build_args``
    已拒绝 ``-jN``。同一份 ``[test_project]`` 配置在 cxx-ci 与
    cxx-standardize 中得到相等的本对象。
    """

    source_dir: str
    build_dir: str
    build_system: str
    project_file: str
    configure_args: tuple
    build_args: tuple
    clean_paths: tuple

    def as_dict(self):
        """返回供工具运行期配置使用的普通 dict。

        Returns:
            dict: 键与 ``[test_project]`` 字段同名，值是绝对路径或参数列表。
        """
        return {
            "source_dir": self.source_dir,
            "build_dir": self.build_dir,
            "build_system": self.build_system,
            "project_file": self.project_file,
            "configure_args": list(self.configure_args),
            "build_args": list(self.build_args),
            "clean_paths": list(self.clean_paths),
        }


def pro_files(source):
    """返回目录下直接包含的所有 ``.pro`` 文件（排序后）。

    Args:
        source (str): 要扫描的源码目录。

    Returns:
        list[str]: ``.pro`` 文件绝对路径；目录不可读时为空列表。
    """
    try:
        names = sorted(os.listdir(source))
    except OSError:
        return []
    return [
        os.path.join(source, name) for name in names
        if name.endswith(".pro") and os.path.isfile(os.path.join(source, name))
    ]


def detect_build_system(source):
    """按目录内容自动检测构建系统。

    两种入口同时存在时不猜：强制显式配置 ``build_system``。

    Args:
        source (str): 源码目录。

    Returns:
        str: ``cmake`` 或 ``qmake``。

    Raises:
        ConfigError: 无法检测或同时存在两种入口。
    """
    candidates = pro_files(source)
    has_cmake = os.path.isfile(os.path.join(source, "CMakeLists.txt"))
    if has_cmake and candidates:
        raise ConfigError(
            "both CMakeLists.txt and .pro found in {0}; set build_system".format(
                source))
    if has_cmake:
        return "cmake"
    if candidates:
        return "qmake"
    raise ConfigError(
        "cannot detect build system in {0}; set build_system".format(source))


def find_project_file(source):
    """查找目录下唯一的 ``.pro`` 文件。

    Args:
        source (str): 源码目录。

    Returns:
        str: ``.pro`` 文件绝对路径。

    Raises:
        ConfigError: 没有 ``.pro`` 或存在多个 ``.pro``。
    """
    candidates = pro_files(source)
    if not candidates:
        raise ConfigError(
            "no .pro file found in source_dir {0}; set project_file".format(
                source))
    if len(candidates) > 1:
        names = ", ".join(os.path.basename(item) for item in candidates)
        raise ConfigError(
            "multiple .pro files found; set project_file: {0}".format(names))
    return candidates[0]


def resolve_project_file(table, root, source, build_system):
    """解析 CMake/qmake 的构建入口文件。

    显式 ``project_file`` 相对项目根解析（不是相对 ``source_dir``）；未配置
    时按构建系统从 ``source_dir`` 推断。

    Args:
        table (Reader): 当前配置表（用于读取字段与拼接错误位置）。
        root (str): 项目根目录。
        source (str): 源码目录。
        build_system (str): ``cmake`` 或 ``qmake``。

    Returns:
        str: 构建入口文件绝对路径。

    Raises:
        ConfigError: 入口文件缺失、为空、类型与构建系统不匹配，或 ``.pro``
            不唯一。
    """
    if table.has("project_file"):
        raw = table.string("project_file", "", empty=False)
        path = resolve(root, raw)
        if not os.path.isfile(path):
            raise ConfigError(
                "{0}.project_file not found: {1}".format(table.where, path))
        name = os.path.basename(path).lower()
        if build_system == "cmake" and name != "cmakelists.txt":
            raise ConfigError(
                "{0}.project_file must be CMakeLists.txt for cmake, got: {1}"
                .format(table.where, path))
        if build_system == "qmake" and not name.endswith(".pro"):
            raise ConfigError(
                "{0}.project_file must be a .pro file for qmake, got: {1}"
                .format(table.where, path))
        return path
    if build_system == "cmake":
        path = os.path.join(source, "CMakeLists.txt")
        if not os.path.isfile(path):
            raise ConfigError(
                "CMakeLists.txt not found in source_dir: {0}".format(source))
        return path
    return find_project_file(source)


def checked_build_dir(raw_value, root, label, protected):
    """解析并校验构建目录，返回绝对路径。

    主工程与独立测试工程的构建目录共用同一套边界规则：必须在项目根内、
    不能等于受保护目录，已存在的路径必须是目录。

    Args:
        raw_value (str): 配置中的构建目录，相对项目根解析。
        root (str): 项目根目录。
        label (str): 错误信息中的配置项名。
        protected (list[tuple[str, str]]): 不允许等于的 ``(路径, 说明)``。

    Returns:
        str: 构建目录绝对路径。

    Raises:
        ConfigError: 路径越界、等于受保护目录、已存在但不是目录，或路径含
            NUL 等无法交给文件系统 API 的字符。
    """
    root_real = safe_realpath(root, "project root")
    build = resolve(root, raw_value)
    # 含 NUL 的配置路径（TOML 的 ``\u0000``）会让 realpath 抛 ValueError；
    # 这里是 --check-config 的入口，必须收敛成配置错误（退出 2）而不是
    # traceback（V3 回归）。
    build_real = safe_realpath(build, label)
    if not is_within(root_real, build_real):
        raise ConfigError(
            "{0} must be inside project root: {1}".format(label, build))
    for path, description in protected:
        if same_path(build_real, safe_realpath(path, description)):
            raise ConfigError(
                "{0} must not be {1}".format(label, description))
    if os.path.lexists(build) and not os.path.isdir(build):
        raise ConfigError("{0} is not a directory: {1}".format(label, build))
    return build


def _parse_clean_paths(table, root):
    """解析测试工程的 ``clean_paths``，只做配置边界校验。

    cxx-ci 会真正删除（并在自己的 clean 目标解析里做更细的源码目录保护），
    cxx-standardize 没有 clean 阶段。公共层负责所有工具都该遵守的底线：非
    空、位于项目根内、不能是项目根本身、不能指向 ``.git`` 元数据。

    Args:
        table (Reader): ``[test_project]`` 表。
        root (str): 项目根绝对路径。

    Returns:
        list[str]: 已解析的绝对路径列表。

    Raises:
        ConfigError: 路径越过项目根、等于项目根、进入 ``.git`` 元数据，或
            含 NUL 等无法交给文件系统 API 的字符。
    """
    root_real = safe_realpath(root, "project root")
    result = []
    for index, raw in enumerate(table.string_list("clean_paths", [])):
        path = resolve(root, raw)
        label = "{0}.clean_paths[{1}]".format(table.where, index)
        real = safe_realpath(path, label)
        if same_path(real, root_real):
            raise ConfigError(
                "{0} must not be the project root: {1}".format(label, path))
        if not is_within_real(root, path):
            raise ConfigError(
                "{0} must be inside project root: {1}".format(label, path))
        relative = os.path.relpath(real, root_real)
        if ".git" in relative.split(os.sep):
            raise ConfigError(
                "{0} must not point into .git metadata: {1}".format(
                    label, path))
        result.append(path)
    return result


def _detect_configured_build_system(table, source):
    """在 ``build_system = auto`` 时确定构建系统。

    先按显式 ``project_file`` 的文件名判断（最能说明构建系统），再看
    ``source_dir`` 里实际存在的入口。

    Args:
        table (Reader): ``[test_project]`` 表。
        source (str): 已解析的测试源码目录。

    Returns:
        str: ``cmake`` 或 ``qmake``。

    Raises:
        ConfigError: 无法从文件名或目录内容判断。
    """
    configured = table.string("project_file", "")
    name = os.path.basename(configured.strip()).lower()
    if name == "cmakelists.txt":
        return "cmake"
    if name.endswith(".pro"):
        return "qmake"
    return detect_build_system(source)


def parse_test_project(data, root, main_build_dir, protected_build_dirs=()):
    """解析可选的 ``[test_project]``，返回规范化结果。

    Args:
        data (dict): 根配置表（包含 ``test_project`` 键的映射）。
        root (str): 项目根目录。
        main_build_dir (str): 主工程构建目录绝对路径，用于推导默认测试构建
            目录 ``<main_build_dir>-tests``。
        protected_build_dirs (list[tuple[str, str]]): 测试构建目录不能等于的
            额外 ``(路径, 说明)``；项目根与 ``source_dir`` 总是受保护。

    Returns:
        TestProjectConfig | None: 未配置 ``[test_project]`` 时返回 None。

    Raises:
        ConfigError: 字段非法、路径越界或构建入口缺失/类型不符。
    """
    reader = Reader(data, "")
    if not reader.has("test_project"):
        return None
    table = reader.table("test_project")
    table.check_keys(TEST_PROJECT_KEYS)

    raw_source_dir = table.string("source_dir", DEFAULT_SOURCE_DIR)
    if not raw_source_dir.strip():
        raw_source_dir = DEFAULT_SOURCE_DIR
    source = resolve(root, raw_source_dir)
    if not os.path.isdir(source):
        raise ConfigError(
            "{0}.source_dir is not a directory: {1}".format(
                table.where, source))
    source_real = os.path.realpath(source)
    if not is_within_real(root, source_real):
        raise ConfigError(
            "{0}.source_dir must be inside project root: {1}".format(
                table.where, source))

    build_system = table.string("build_system", "auto")
    if not build_system.strip():
        build_system = "auto"
    build_system = build_system.strip().lower()
    if build_system not in TEST_PROJECT_BUILD_SYSTEMS:
        raise ConfigError(
            "{0}.build_system must be one of: {1}".format(
                table.where, ", ".join(TEST_PROJECT_BUILD_SYSTEMS)))
    if build_system == "auto":
        build_system = _detect_configured_build_system(table, source)

    project_file = resolve_project_file(table, root, source, build_system)
    if not is_within_real(root, project_file):
        raise ConfigError(
            "{0}.project_file must be inside project root: {1}".format(
                table.where, project_file))

    default_build = main_build_dir + "-tests"
    raw_build_dir = table.string("build_dir", default_build)
    if not raw_build_dir.strip():
        raw_build_dir = default_build
    protected = [
        (root, "project root"),
        (source, "test_project.source_dir"),
        (main_build_dir, "main build dir"),
    ]
    protected.extend(protected_build_dirs)
    build = checked_build_dir(
        raw_build_dir, root, "{0}.build_dir".format(table.where), protected)

    configure_args = table.string_list("configure_args", [])
    build_args = table.string_list("build_args", [])
    reject_jobs_args(build_args, "{0}.build_args".format(table.where))

    return TestProjectConfig(
        source_dir=source,
        build_dir=build,
        build_system=build_system,
        project_file=project_file,
        configure_args=tuple(configure_args),
        build_args=tuple(build_args),
        clean_paths=tuple(_parse_clean_paths(table, root)),
    )
