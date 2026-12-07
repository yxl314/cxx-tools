# -*- coding: utf-8 -*-
"""配置路径的可用性校验：路径是否存在、写盘路径是否落在项目内。

格式/类型校验在 parse.py；这里只回答"这份配置里的路径能不能用"。这些校验
由各检查的 ``validate``（registry）和 ``build`` 子命令的预检按需调用，因此
显式运行某个检查时只校验它自己依赖的路径，不会拿其他检查的路径拦路；
``check_build_dir``/``check_write_file`` 同时被构建器与各检查复用，保证真正
写盘前还有一道同样的护栏。

工具主动写盘的路径一律按"项目根内 + realpath（防符号链接穿透）"约束：
构建目录、报告文件、构建产物 ``output``、``[reports].dir``。报告与产物另外
拒绝覆盖项目里已有的普通文件——``report = "src/util.cpp"`` 会把源码覆盖成
报告，``report = "CMakeLists.txt"`` 会毁掉构建入口，这是数据破坏而不只是
路径越界。唯一允许覆盖的是明确属于本工具的旧输出（专用报告目录内的文件、
内容可识别的旧报告、可执行位/二进制后缀的旧产物）。
"""

import json
import os
from pathlib import Path
from typing import Iterable

from ...common.config import require_file_target
from ...common import host
from ...common.errors import ConfigError
from ...common.paths import is_within_real
from .model import Config

#: 报告文件可能使用的后缀。只有后缀在这里、且**内容可识别为报告**（或文件
#: 位于专用报告目录内）时才允许覆盖，避免 ``report = "CMakeLists.txt"`` 把
#: 项目文件写成报告（bug-hunt NA-1 的残留缺口）。
REPORT_SUFFIXES = frozenset({".txt", ".json", ".xml", ".html", ".log"})

#: 构建产物 ``output`` 的后缀：上一次构建复制出的产物允许被重跑覆盖。
ARTIFACT_SUFFIXES = frozenset({
    ".exe", ".dll", ".so", ".dylib", ".a", ".lib", ".bin", ".out", ".com",
})

#: 本工具写出的报告首行（检查标题 / summary 头）。用于识别"已存在文件是
#: 上一次的报告"，从而允许正常重跑覆盖；源码/构建文件不会以这些标题开头。
PRIOR_REPORT_HEADERS = (
    "# 兼容性检查",
    "# clang-tidy",
    "# CPD",
    "# ASan 测试",
    "# UBSan 测试",
    "cxx-audit summary",
)

# 报告/构建产物不允许覆盖的项目文件后缀。报告与构建产物是工具自己的输出，
# 目标路径若已存在且是源码/配置/数据文件，说明配置写错了（例如把 report
# 指到 src/util.cpp）。报告覆盖判定见 :func:`looks_like_prior_report`；
# 该后缀集合用于构建产物，保证 ``output`` 不会覆盖源码/配置文件。
PROTECTED_WRITE_SUFFIXES = frozenset({
    # C/C++/Objective-C 源码与头文件
    ".c", ".cc", ".cp", ".cpp", ".cxx", ".c++", ".h", ".hh", ".hpp", ".hxx",
    ".h++", ".ipp", ".inl", ".tpp", ".tcc", ".m", ".mm",
    # 构建/项目配置
    ".cmake", ".mk", ".mak", ".pro", ".pri", ".prf", ".qrc", ".ui", ".toml",
    ".ini", ".cfg", ".conf", ".yml", ".yaml", ".json", ".xml",
    # 脚本
    ".py", ".sh", ".bash", ".bat", ".cmd", ".ps1",
})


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
    check_report_dir(cfg.project.root, cfg.reports.dir, "reports.dir")


def check_report_dir(root: Path, path: Path, label: str) -> None:
    """校验报告目录是"项目根内可创建的目录路径"。

    ``[reports].dir`` 是各检查默认报告目录，也是 summary 文件目录；它必须
    在项目根内（realpath 语义，防符号链接穿透），是目录（可以尚不存在，
    写入方会创建），不能是已有文件，且最近的已存在祖先必须是目录。否则
    --check-config 说 ok、运行时才在 ensure_dir 处抛 OSError 退出 2，预检
    与运行期不一致。

    Args:
        root (Path): 项目根目录。
        path (Path): 报告目录路径。
        label (str): 错误信息里的配置项名。

    Raises:
        ConfigError: 路径越出项目根、是已有文件，或父路径无法创建。
    """
    require_within_project_root(root, path, label)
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
    """校验报告路径是"可写出的文件路径"（只看文件系统形态）。

    报告是工具主动写出的文件：路径本身不能已经是目录；父目录允许不存在，
    由写入方用 ``ensure_dir`` 创建，但如果最近的已存在祖先不是目录，父目录
    根本创建不出来，必须在预检阶段就报配置错误。``dry-run``/``--check-config``
    只校验、不创建任何目录。实现与 standardize 的写文件路径校验共用
    :func:`cxx_tools.common.config.require_file_target`。

    项目根包含关系与"不覆盖源码"的校验见 :func:`check_write_file`；这个函数
    只保留文件系统形态校验，供需要单独校验形态的调用方使用。

    Args:
        path (Path): 报告路径。
        label (str): 错误信息里的配置项名。

    Raises:
        ConfigError: 报告路径是已有目录，或父路径无法创建。
    """
    require_file_target(path, label)


def _read_head(path: Path, limit: int = 8192) -> str | None:
    """读取文件开头（识别报告内容用）；读不出来时返回 None。"""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            return stream.read(limit)
    except OSError:
        return None


def looks_like_prior_report(path: Path) -> bool:
    """判断已存在的文件是否像 cxx-audit 上一次写出的报告。

    覆盖保护不能只看后缀：``CMakeLists.txt`` 的后缀是 ``.txt``，按"报告后缀
    白名单"会被误放行（bug-hunt NA-1 的实测缺口）。因此还要求内容可识别：

    - 首行是本工具报告标题（:data:`PRIOR_REPORT_HEADERS`）；
    - 或 ``.json`` 且是可解析的 summary（含 ``checks`` 列表）；
    - 或文件为空（上一次写到一半）；空文件覆盖没有数据损失。

    无法识别（例如 ``CMakeLists.txt``、手工写的 ``reports/notes.txt``）时
    返回 False，由调用方报配置错误。

    Args:
        path (Path): 待检查的已有文件路径（内部会解析 realpath）。

    Returns:
        bool: 可安全当作"上一次的报告"覆盖时返回 True。
    """
    real = Path(os.path.realpath(str(path)))
    suffix = real.suffix.lower()
    if suffix not in REPORT_SUFFIXES or not real.is_file():
        return False
    try:
        if real.stat().st_size == 0:
            return True
    except OSError:
        return False
    text = _read_head(real)
    if text is None:
        return False
    first_line = next(
        (line.strip() for line in text.splitlines() if line.strip()), "")
    if any(first_line.startswith(header) for header in PRIOR_REPORT_HEADERS):
        return True
    if suffix == ".json":
        try:
            data = json.loads(real.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(data, dict) and isinstance(data.get("checks"), list)
    return False


def looks_like_prior_artifact(path: Path) -> bool:
    """判断已存在的文件是否像构建变体 ``output`` 的上一次产物。

    构建产物每次运行都会被重新复制，重跑必须能覆盖。可执行文件按平台有
    两种识别方式：二进制后缀（``.exe``/``.so`` 等），或 POSIX 可执行位。
    源码/配置文件后缀（:data:`PROTECTED_WRITE_SUFFIXES`）一律不算产物；
    Windows 上 ``os.access(X_OK)`` 对任何存在文件都成立（无 POSIX 执行位
    语义），因此 Windows 的产物保护只依赖后缀——比旧行为（只按后缀）不弱。

    Args:
        path (Path): 待检查的已有文件路径（内部会解析 realpath）。

    Returns:
        bool: 可安全当作"上一次的构建产物"覆盖时返回 True。
    """
    real = Path(os.path.realpath(str(path)))
    if not real.is_file():
        return False
    suffix = real.suffix.lower()
    if suffix in PROTECTED_WRITE_SUFFIXES:
        return False
    if suffix in ARTIFACT_SUFFIXES:
        return True
    # Windows 没有 POSIX 执行位语义：``os.access(X_OK)`` 对任意存在的文件都
    # 返回 True（会造成 ``output = "Makefile"`` 被误判成旧产物而放行），
    # 因此 Windows 上只认二进制后缀。
    if host.is_windows():
        return False
    return os.access(str(real), os.X_OK)


def _inside_dedicated_reports_dir(path: Path, reports_dir, root: Path) -> bool:
    """判断文件是否位于专用报告目录（``[reports].dir``）内。

    报告目录是本工具的输出目录，正常重跑覆盖其中的文件不会破坏项目内容；
    但当 ``[reports].dir`` 被配置成项目根本身时，这个例外会重新放开
    ``report = "CMakeLists.txt"``，因此要求报告目录必须**不等于**项目根。

    Args:
        path (Path): 待检查的已有文件路径。
        reports_dir (Path | None): 配置的报告目录；None 表示未知。
        root (Path): 项目根目录。

    Returns:
        bool: 文件在专用报告目录内时返回 True。
    """
    if reports_dir is None:
        return False
    try:
        real_reports = Path(os.path.realpath(str(reports_dir)))
        real_root = Path(os.path.realpath(str(root)))
    except OSError:
        return False
    if real_reports == real_root:
        return False
    real = Path(os.path.realpath(str(path)))
    try:
        real.relative_to(real_reports)
    except ValueError:
        return False
    return True


def check_write_file(root: Path, path: Path, label: str,
                     reports_dir: Path | None = None) -> None:
    """校验报告类写盘路径（各检查 ``report`` / ``test.report_*``）。

    三层护栏，预检与运行期共用同一份实现：

    1. 解析符号链接后仍位于项目根内（``..`` 与绝对路径、项目内指向项目外
       的符号链接都拦下）；
    2. 是"可写出的文件路径"（不是已有目录、父目录可创建）；
    3. 不覆盖项目里已有的普通文件——唯一例外是明确属于本工具的旧输出：
       位于专用 ``[reports].dir`` 内，或内容可识别为上一次的报告
       （:func:`looks_like_prior_report`）。这样 ``report = "CMakeLists.txt"``
       / ``Makefile`` / ``.gitignore`` / ``README.md`` 都会在写盘前被拒绝，
       而正常重跑覆盖上次的 ``reports/*.txt`` 不受影响。

    Args:
        root (Path): 项目根目录。
        path (Path): 待写出的文件路径。
        label (str): 错误信息里的配置项名。
        reports_dir (Path | None): ``[reports].dir``；用于识别旧报告目录。

    Raises:
        ConfigError: 路径越出项目根、不是可写文件路径，或会覆盖已有的
            普通文件（非本工具的旧报告）。
    """
    require_within_project_root(root, path, label)
    require_file_target(path, label)
    real = Path(os.path.realpath(str(path)))
    if not real.is_file():
        return
    if _inside_dedicated_reports_dir(real, reports_dir, root):
        return
    if looks_like_prior_report(real):
        return
    raise ConfigError(
        "{0} must not overwrite an existing file: {1} (it is not a previous "
        "cxx-audit report); choose a dedicated report path under "
        "[reports].dir or remove the stale file".format(label, path))


def check_artifact_file(root: Path, path: Path, label: str) -> None:
    """校验构建产物 ``output`` 写盘路径。

    与 :func:`check_write_file` 的区别是"可覆盖什么"：``output`` 每次构建
    都会重新复制，已有产物必须允许覆盖；但源码/配置文件与非产物普通文件
    不能被复制覆盖（bug-hunt NA-1）。识别规则见
    :func:`looks_like_prior_artifact`。

    Args:
        root (Path): 项目根目录。
        path (Path): 待写出的产物路径。
        label (str): 错误信息里的配置项名。

    Raises:
        ConfigError: 路径越出项目根、不是可写文件路径，或会覆盖一个不是
            构建产物的已有文件。
    """
    require_within_project_root(root, path, label)
    require_file_target(path, label)
    real = Path(os.path.realpath(str(path)))
    if real.is_file() and not looks_like_prior_artifact(real):
        raise ConfigError(
            "{0} must not overwrite an existing file: {1} (it is not a "
            "previous build artifact); choose a dedicated artifact path"
            .format(label, path))


def _write_target_key(path: Path) -> str:
    """返回写盘目标去重用的键：绝对化 + realpath + 平台大小写折叠。

    两个配置路径字面不同但指向同一文件（``../reports/x.txt`` 与
    ``reports/x.txt``、项目内符号链接）必须被当作冲突；``realpath`` 对不
    存在的路径也会解析已存在的父目录，配置阶段即可比较。
    """
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


def check_unique_write_targets(cfg: Config) -> None:
    """要求各检查的报告/产物路径互不重复，且不覆盖 summary 文件。

    报告是各检查的独立产物：两个检查配同一路径时后写者会静默覆盖前者，
    ``summary.json`` 里两项还会指向同一份内容（bug-hunt NA-3）。这类冲突
    在加载配置时按配置错误拒绝，避免运行期静默丢报告。

    - 覆盖 ``compat``/``tidy``/``cpd`` 报告、``[test].report_asan``/
      ``report_ubsan``、三个构建变体的 ``output``；
    - ``[reports].dir`` 下的 ``summary.json``/``summary.txt`` 是固定文件名，
      报告/产物也不允许指到它们。

    Args:
        cfg (Config): 已解析的完整配置。

    Raises:
        ConfigError: 两个写盘目标解析后指向同一路径，或报告指到了
            summary 文件。
    """
    targets: list[tuple[str, Path]] = [
        ("compat.report", cfg.compat.report),
        ("tidy.report", cfg.tidy.report),
        ("cpd.report", cfg.cpd.report),
        ("test.report_asan", cfg.test.report_asan),
        ("test.report_ubsan", cfg.test.report_ubsan),
    ]
    for section in ("asan", "ubsan", "debug"):
        output = getattr(cfg, section).output
        if output is not None:
            targets.append((section + ".output", output))
    seen: dict[str, str] = {}
    for label, path in targets:
        key = _write_target_key(path)
        other = seen.get(key)
        if other is not None:
            raise ConfigError(
                "{0} and {1} point to the same path: {2}; "
                "each check must write a distinct report/artifact".format(
                    other, label, path))
        seen[key] = label
    for name in ("summary.json", "summary.txt"):
        reserved = cfg.reports.dir / name
        other = seen.get(_write_target_key(reserved))
        if other is not None:
            raise ConfigError(
                "{0} must not point to the summary file: {1}".format(
                    other, reserved))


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
        ConfigError: 报告路径越出项目根、是已有目录、父路径无法创建，
            或会覆盖已有的源码/配置文件。
    """
    path = cfg.test.report_asan if kind == "asan" else cfg.test.report_ubsan
    check_write_file(cfg.project.root, path, "test.report_" + kind,
                     cfg.reports.dir)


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
