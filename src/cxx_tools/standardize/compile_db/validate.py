# -*- coding: utf-8 -*-
"""编译数据库查找、校验、告警与顶层准备编排。

职责边界：本模块负责判断一份 compile_commands.json 是否可信（JSON 可读、
条目引用的文件与 ``-I``/``-isystem`` 目录存在、无 latin-1 乱码特征）、
与工程文件/源文件比较新鲜度、为 clang-tidy 生成清洗后的副本，并编排
``prepare_*`` 顶层流程（查找 → 校验/告警 → 必要时生成 → 损坏时恢复）。
真正的生成器选择在 :mod:`cxx_tools.standardize.compile_db.generate`，损坏
恢复在 :mod:`cxx_tools.standardize.compile_db.recover`。
"""

import os

from cxx_tools.common.compile_db.constants import (CMAKE_EXPORT_ARGUMENT,
                                                   DB_FILENAME)
from cxx_tools.common.compile_db.database import (database_path,
                                                  find_database,
                                                  inspect_database,
                                                  load_entries,
                                                  write_database)
from cxx_tools.common.compile_db.staleness import find_stale_input
from cxx_tools.common.compile_db.tidy import clean_database_entries
from cxx_tools.common.test_project import pro_files

from .generate import (build_test_project, find_test_project_database,
                       generate_compile_commands,
                       generate_test_project_compile_commands,
                       merge_compile_commands, test_project_config)
from .recover import print_database_damage_hint, recover_compile_commands


def prepare_tidy_compile_commands(compile_dir):
    """返回 clang-tidy 可直接使用的编译数据库目录。

    clang-tidy 基于 clang，不认 GCC 专有参数和 qmake ``precompile_header``
    生成的 ``-include <TARGET>``（gcc ``.gch`` 目录）。这类内容会让整份编译
    命令以 clang-diagnostic-error 失败。这里在**两个平台**上都尝试清洗：需要
    清洗时在 ``clang-tidy-db/`` 生成一份副本给 clang-tidy 用，原始
    ``compile_commands.json`` 保持不动；没有需要清洗的参数时直接返回原目录，
    不产生副作用。

    Args:
        compile_dir (str | None): 原始 compile_commands.json 所在目录。

    Returns:
        str | None: 供 clang-tidy 使用的目录；无需处理时原样返回。
    """
    if compile_dir is None:
        return compile_dir
    source = database_path(compile_dir)
    if not source.is_file():
        return compile_dir
    entries = load_entries(source)
    if entries is None:
        return compile_dir
    prepared, changed, _compilers = clean_database_entries(
        entries, source)
    if not changed:
        return compile_dir

    target_dir = os.path.join(compile_dir, "clang-tidy-db")
    target = os.path.join(target_dir, DB_FILENAME)
    try:
        write_database(target, prepared)
    except OSError as exc:
        print("[cxx-standardize] cannot write {0}: {1}".format(target, exc))
        return compile_dir
    return target_dir


def find_compile_commands(cfg):
    """查找 compile_commands.json 并返回所在目录。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 文件所在目录；未找到时为 None。
    """
    root = cfg["root"]
    candidates = [
        cfg["build_dir"],
        root,
        os.path.join(root, "build"),
        os.path.join(root, "build", "ci"),
    ]
    return find_database(candidates)


# 编译数据库新鲜度：外部预生成的 compile_commands.json 可能滞后于工程
# 文件 / 源文件。比较对象是 .pro / CMakeLists.txt 与本次发现的源文件；
# 严格"比数据库新"才算陈旧，相等不算，避免文件系统时间精度或生成顺序造成
# 每次都误报。
def _database_input_paths(cfg, sources):
    """返回参与编译数据库新鲜度比对的输入文件。

    Args:
        cfg (dict): 完整配置。
        sources (list[str] | None): 本次发现的待处理源文件列表。

    Returns:
        list[str]: 存在的工程文件（.pro/CMakeLists.txt）与源文件路径。
    """
    paths = []
    project_file = cfg.get("project_file")
    if project_file:
        paths.append(project_file)
    root = cfg.get("root")
    if isinstance(root, str) and root:
        paths.extend(pro_files(root))
        cmake = os.path.join(root, "CMakeLists.txt")
        if os.path.isfile(cmake):
            paths.append(cmake)
    paths.extend(sources or [])
    return [path for path in paths if os.path.isfile(path)]


def find_stale_database_input(cfg, compile_dir, sources=None):
    """返回比编译数据库更新的输入文件，用于判断数据库是否陈旧。

    只比较工程文件与本次发现的源文件，并且严格大于数据库修改时间才算陈旧；
    mtime 相等（同秒内生成、文件系统精度有限）不判陈旧，避免每次运行都误报。

    Args:
        cfg (dict): 完整配置。
        compile_dir (str): compile_commands.json 所在目录。
        sources (list[str] | None): 本次发现的待处理源文件列表。

    Returns:
        str | None: 比数据库新的最新一个输入文件；数据库不存在或不陈旧时
        为 None。
    """
    stale = find_stale_input(
        database_path(compile_dir), _database_input_paths(cfg, sources))
    if stale is None:
        return None
    return str(stale)


def _database_regeneration_command(cfg):
    """返回重新生成编译数据库的建议命令。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 建议命令；推断不出构建系统时为 None。
    """
    root = cfg.get("root", ".")
    project_file = cfg.get("project_file")
    if project_file:
        return "qmake -after CONFIG-=precompile_header {0} && make -n -B".format(
            project_file)
    if isinstance(root, str):
        projects = pro_files(root)
        if len(projects) == 1:
            return ("qmake -after CONFIG-=precompile_header {0} && "
                    "make -n -B".format(projects[0]))
        if os.path.isfile(os.path.join(root, "CMakeLists.txt")):
            return ("cmake -S {0} -B {1} {2}".format(
                root, cfg.get("build_dir", "build"), CMAKE_EXPORT_ARGUMENT))
    return None


def _warn_stale_database(cfg, compile_dir, newer):
    """打印编译数据库陈旧警告和建议命令。

    Args:
        cfg (dict): 完整配置。
        compile_dir (str): compile_commands.json 所在目录。
        newer (str): 比数据库新的输入文件。
    """
    database = os.path.join(compile_dir, DB_FILENAME)
    print("[cxx-standardize] WARNING: compile database may be stale: "
          "{0} is older than {1}".format(database, newer))
    suggestion = _database_regeneration_command(cfg)
    if suggestion:
        print("[cxx-standardize]   regenerate it with: {0}".format(suggestion))
    else:
        print("[cxx-standardize]   regenerate it with your build system")


def _report_database_problems(report):
    """输出 file / include 目录校验的警告，不阻止继续使用数据库。

    Args:
        report (DatabaseReport):
            :func:`cxx_tools.common.compile_db.database.inspect_database`
            的结果。
    """
    if report.missing_file_count:
        print("[cxx-standardize] warning: compile_commands.json has {0} "
              "entries whose file does not exist (e.g. {1})".format(
                  report.missing_file_count,
                  report.missing_files[0]))
    if report.missing_include_dir_count:
        print("[cxx-standardize] warning: compile_commands.json has {0} "
              "missing -I/-isystem directories (e.g. {1})".format(
                  report.missing_include_dir_count,
                  report.missing_include_dirs[0]))


def _checked_compile_commands(cfg, directory):
    """校验数据库；编码损坏时尝试原生回退。

    Args:
        cfg (dict): 完整配置。
        directory (str): 数据库所在目录。

    Returns:
        str | None: 可用的数据库目录；不可用且回退失败时为 None。
    """
    report = inspect_database(database_path(directory))
    if report.readable and not report.encoding_damaged:
        _report_database_problems(report)
        return directory
    if report.readable:
        print_database_damage_hint(directory)
    else:
        print("[cxx-standardize] compile_commands.json is not valid JSON: {0}"
              .format(directory))
    return recover_compile_commands(cfg)


def _prepare_single_compile_commands(cfg, sources=None):
    """查找或生成 compile_commands.json，校验健全性并检查新鲜度。

    找到或生成数据库后都校验：JSON 可读、条目 ``file`` 存在、
    ``-I``/``-isystem`` 目录存在、路径与命令不含 latin-1 乱码特征。文件/
    include 目录缺失只告警；编码损坏说明数据库不可信（clang-tidy 会表现为
    框架头文件大面积 file not found），此时输出明确提示并回退到内置原生
    解析器重新生成。``auto_compile_commands = false`` 时不擅自生成：损坏
    数据库被拒绝使用并明确报错。

    已有的数据库还要和工程文件/源文件比较 mtime：过期时打印显著 WARNING；
    ``auto_compile_commands = true`` 时自动重新生成，false 时只告警、不改
    数据库文件。

    Args:
        cfg (dict): 完整配置。
        sources (list[str] | None): 本次发现的待处理源文件，用于新鲜度比对。

    Returns:
        str | None: compile_commands.json 所在目录；不可用时为 None。
    """
    found = find_compile_commands(cfg)
    if found:
        stale_input = find_stale_database_input(cfg, found, sources)
        if stale_input is not None:
            _warn_stale_database(cfg, found, stale_input)
            if cfg["auto_compile_commands"]:
                print("[cxx-standardize] auto_compile_commands is enabled; "
                      "regenerating the compile database")
                generated = generate_compile_commands(cfg)
                if generated:
                    checked = _checked_compile_commands(cfg, generated)
                    if checked:
                        print("[cxx-standardize] compile_commands: {0}"
                              .format(checked))
                        return checked
                print("[cxx-standardize] could not regenerate the compile "
                      "database; using the existing one")
        checked = _checked_compile_commands(cfg, found)
        if checked:
            print("[cxx-standardize] compile_commands: {0}".format(checked))
            return checked
        print("[cxx-standardize] compile_commands.json unusable; continuing "
              "without it")
        return None
    if not cfg["auto_compile_commands"]:
        print("[cxx-standardize] compile_commands.json not found; continuing "
              "without it")
        return None
    generated = generate_compile_commands(cfg)
    if not generated:
        print("[cxx-standardize] continuing without compile_commands.json")
        return None
    checked = _checked_compile_commands(cfg, generated)
    if checked:
        print("[cxx-standardize] compile_commands: {0}".format(checked))
        return checked
    print("[cxx-standardize] generated compile_commands.json is unusable; "
          "continuing without it")
    return None


def _prepare_test_project_compile_commands(cfg):
    """生成或复用测试工程的编译数据库。

    已有的数据库先校验；没有或不可用时按 ``build_system`` 重新生成。复用
    多配置生成器写在配置子目录里的数据库时，返回的实际目录会被合并阶段
    使用。生成或构建失败都会明确报错并返回 None——调用方不会拿主工程数据库
    顶替测试工程数据库。

    Args:
        cfg (dict): 完整配置。

    Returns:
        str | None: 测试工程数据库目录；未配置或生成失败时为 None。
    """
    child = test_project_config(cfg)
    if child is None:
        return None
    found = find_test_project_database(child)
    if found is not None:
        report = inspect_database(database_path(found))
        if report.readable and not report.encoding_damaged:
            checked = _checked_compile_commands(child, found)
            if checked:
                if not build_test_project(child):
                    return None
                print("[cxx-standardize] test compile_commands: {0}".format(
                    checked))
                return checked
        else:
            print("[cxx-standardize] test_project compile_commands.json is "
                  "unusable; regenerating: {0}".format(found))
    generated = generate_test_project_compile_commands(child)
    if not generated:
        print("[cxx-standardize] WARNING: test_project compile database is "
              "unavailable; continuing without it")
        return None
    checked = _checked_compile_commands(child, generated)
    if checked:
        if not build_test_project(child):
            return None
        print("[cxx-standardize] test compile_commands: {0}".format(checked))
        return checked
    print("[cxx-standardize] test_project compile database is unusable")
    return None


def prepare_compile_commands(cfg, sources=None):
    """准备主工程与可选测试工程的编译数据库。

    没有 ``[test_project]`` 时与单工程行为完全一致；配置后分别生成/校验
    两个数据库，再合并到一个目录供 clang-tidy 使用。测试工程不能复用主
    工程的 release 编译参数，否则 debug/testlib 等差异会让测试文件失败。

    Args:
        cfg (dict): 完整配置。
        sources (list[str] | None): 本次发现的待处理源文件。

    Returns:
        str | None: 编译数据库所在目录；都不可用时为 None。
    """
    main_dir = _prepare_single_compile_commands(cfg, sources)
    test_dir = _prepare_test_project_compile_commands(cfg)
    if test_dir is None:
        return main_dir
    if main_dir is None:
        return test_dir
    merged = merge_compile_commands(cfg, main_dir, test_dir)
    if merged:
        print("[cxx-standardize] merged compile_commands: {0}".format(merged))
        return merged
    return main_dir
