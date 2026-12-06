# -*- coding: utf-8 -*-
"""配置路径的可用性校验：路径是否存在、构建目录是否落在项目内。

格式/类型校验在 parse.py；这里只回答"这份配置里的路径能不能用"。这些校验
由各检查的 ``validate``（registry）和 ``build`` 子命令的预检按需调用，因此
显式运行某个检查时只校验它自己依赖的路径，不会拿其他检查的路径拦路；
``check_build_dir`` 同时被构建器复用，保证真正写盘前还有一道同样的护栏。
"""

from pathlib import Path
from typing import Iterable

from ...common.config import require_file_target
from ...common.errors import ConfigError
from ...common.paths import is_within_real
from .model import Config


def check_project_root(cfg: Config) -> None:
    """要求项目根目录存在且是目录，报告目录可用。

    Args:
        cfg (Config): 已加载配置。

    Raises:
        ConfigError: 项目根目录不存在、不是目录，或 ``[reports].dir`` 不是
            可创建的目录路径。
    """
    if not cfg.project.root.is_dir():
        raise ConfigError(
            "project root is not a directory: {0}".format(cfg.project.root))
    check_report_dir(cfg.reports.dir, "reports.dir")


def check_report_dir(path: Path, label: str) -> None:
    """校验报告目录是"可创建的目录路径"。

    ``[reports].dir`` 是各检查默认报告目录，也是 summary 文件目录；它必须
    是目录（可以尚不存在，写入方会创建），不能是已有文件，且最近的已存在
    祖先必须是目录。否则 --check-config 说 ok、运行时才在 ensure_dir 处抛
    OSError 退出 2，预检与运行期不一致。

    Args:
        path (Path): 报告目录路径。
        label (str): 错误信息里的配置项名。

    Raises:
        ConfigError: 路径是已有文件，或父路径无法创建。
    """
    if path.exists() and not path.is_dir():
        raise ConfigError(
            "{0} must be a directory: {1}".format(label, path))
    ancestor = path.parent
    while ancestor and not ancestor.exists():
        parent = ancestor.parent
        if parent == ancestor:
            break
        ancestor = parent
    if ancestor and ancestor.exists() and not ancestor.is_dir():
        raise ConfigError(
            "{0} parent is not a directory: {1}".format(label, ancestor))


def require_paths(root: Path, items: Iterable[str], label: str) -> None:
    """要求每个相对 ``root`` 的配置路径都存在。

    Args:
        root (Path): 项目根目录。
        items (Iterable[str]): 相对项目根目录的路径。
        label (str): 错误信息里的路径类别，例如 ``source``。

    Raises:
        ConfigError: 任一相对路径不存在。
    """
    for item in items:
        path = root / item
        if not path.exists():
            raise ConfigError("{0} does not exist: {1}".format(label, path))


def require_project_file(cfg: Config) -> None:
    """要求项目入口文件存在。

    Args:
        cfg (Config): 已加载配置。

    Raises:
        ConfigError: ``project.project_file`` 指向的文件不存在。
    """
    path = cfg.project.root / cfg.project.project_file
    if not path.is_file():
        raise ConfigError("project_file not found: {0}".format(path))


def check_build_dir(root: Path, path: Path, label: str) -> None:
    """校验构建目录位于项目根内且不等于项目根。

    构建目录是工具唯一会主动创建并写入的路径；落在项目根或仓库之外会把构建
    产物写进源码树或不受控的位置。预检用它拦截配置，构建器在建目录之前再用
    它兜底（例如绕过预检直接调用构建函数时）。

    Args:
        root (Path): 项目根目录。
        path (Path): 构建目录。
        label (str): 错误信息里的配置项名。

    Raises:
        ConfigError: 目录越界或等于项目根。
    """
    resolved_root = root.resolve()
    resolved = path.resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError:
        raise ConfigError(
            "{0} is outside project root: {1}".format(label, path)) from None
    if resolved == resolved_root:
        raise ConfigError("{0} must not be project root".format(label))


def require_within_project_root(root: Path, path: Path, label: str) -> None:
    """要求配置路径解析符号链接后仍位于项目根内。

    Args:
        root (Path): 项目根目录。
        path (Path): 待校验的路径（可以尚不存在）。
        label (str): 错误信息里的配置项名。

    Raises:
        ConfigError: 路径越出项目根。
    """
    if not is_within_real(str(root), str(path)):
        raise ConfigError(
            "{0} is outside project root: {1}".format(label, path))


def check_report_file(path: Path, label: str) -> None:
    """校验报告路径是"可写出的文件路径"。

    报告是工具主动写出的文件：路径本身不能已经是目录；父目录允许不存在，
    由写入方用 ``ensure_dir`` 创建，但如果最近的已存在祖先不是目录，父目录
    根本创建不出来，必须在预检阶段就报配置错误。``dry-run``/``--check-config``
    只校验、不创建任何目录。实现与 standardize 的写文件路径校验共用
    :func:`cxx_tools.common.config.require_file_target`。

    Args:
        path (Path): 报告路径。
        label (str): 错误信息里的配置项名。

    Raises:
        ConfigError: 报告路径是已有目录，或父路径无法创建。
    """
    require_file_target(path, label)


def require_test_cwd(cfg: Config) -> None:
    """要求显式配置的 ``test.cwd`` 存在、是目录且在项目根内。

    未配置 ``test.cwd`` 时工作目录由框架/构建布局在运行期决定，这里不做校验。

    Args:
        cfg (Config): 已加载配置。

    Raises:
        ConfigError: ``test.cwd`` 指向的路径不存在、不是目录或越出项目根。
    """
    cwd = cfg.test.cwd
    if cwd is None:
        return
    if not cwd.is_dir():
        raise ConfigError("test.cwd is not a directory: {0}".format(cwd))
    require_within_project_root(cfg.project.root, cwd, "test.cwd")


def require_test_report(cfg: Config, kind: str) -> None:
    """校验某种测试变体的运行期报告路径。

    只校验本次真正会执行的变体自己的报告路径：运行 ``asan-test`` 时
    ``report_ubsan`` 配错不应拦路。

    Args:
        cfg (Config): 已加载配置。
        kind (str): ``asan`` 或 ``ubsan``。

    Raises:
        ConfigError: 报告路径是已有目录或父路径无法创建。
    """
    path = cfg.test.report_asan if kind == "asan" else cfg.test.report_ubsan
    check_report_file(path, "test.report_" + kind)


def require_test_project(cfg: Config) -> None:
    """校验独立测试工程的路径、构建目录与入口文件。

    ``[test_project]`` 的入口文件是配置的一部分：缺少入口无法构建，必须在
    预检阶段报配置错误（退出 2），而不是等到构建时才失败。``project_file``
    与 ``project.project_file`` 一样相对项目根，因此入口文件本身也必须位于
    项目根内。

    Args:
        cfg (Config): 已加载配置。

    Raises:
        ConfigError: 测试工程目录/构建目录/入口文件不合法。
    """
    test_project = cfg.test_project
    if test_project is None:
        return
    root = cfg.project.root
    source = test_project.source_dir
    if not source.is_dir():
        raise ConfigError(
            "test_project.source_dir is not a directory: {0}".format(source))
    require_within_project_root(
        root, source, "test_project.source_dir")
    check_build_dir(root, test_project.build_dir, "test_project.build_dir")
    if test_project.build_dir.resolve() == source.resolve():
        raise ConfigError(
            "test_project.build_dir must not be project root of the test "
            "project: {0}".format(test_project.build_dir))
    entry = test_project.project_file
    if entry is None:
        raise ConfigError(
            "test_project.project_file is required: set the test project "
            "entry file (no unique *.pro found in {0})".format(source))
    require_within_project_root(
        root, entry, "test_project.project_file")
    if not entry.is_file():
        raise ConfigError(
            "test_project project_file not found: {0}".format(entry))
