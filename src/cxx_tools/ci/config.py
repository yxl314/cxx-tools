# -*- coding: utf-8 -*-
"""TOML 配置加载和主流程校验。"""

import os

from cxx_tools.common.cli import DEFAULT_JOBS
from cxx_tools.common.paths import is_within, resolve

from ..common import host
from ..common.buildtools import BUILD_SYSTEMS
from .constants import PROJECT_KEYS, TOP_KEYS
from ..common.config import Reader, load_toml, reject_jobs_args
from ..common.errors import ConfigError
from .env import validate_env_map
from .generator import split_config_args
from .hooks import parse_hooks
from .gate import parse_gate
from .paths import is_unc_path, resolve_clean_patterns
from ..common.test_project import (checked_build_dir, detect_build_system,
                                   resolve_project_file)
from .project import parse_build, parse_output, parse_tools
from .test_config import parse_test, parse_test_project


def _resolve_directories(root_reader, config_path):
    """解析项目根、源码目录与构建目录，并做根内校验。

    可选字符串统一口径：显式空串/纯空白视同未设置，回退该字段默认值。
    """
    config_dir = os.path.dirname(config_path)
    project = root_reader.table("project")
    project.check_keys(PROJECT_KEYS)
    raw_root = project.string("root", ".")
    if not raw_root.strip():
        raw_root = "."
    root = resolve(config_dir, raw_root)
    # UNC 项目根下 CMake 的 try_compile 经 cmd.exe 启动必然失败（cmd 不支持
    # UNC 工作目录，CI3-11）。根因在外部工具，提前给出带 workaround 的错误
    # 比让用户在 configure 日志里猜要好；判断放在 isdir 之前，UNC 共享不可
    # 访问时也能得到同一条提示。
    if host.is_windows() and (is_unc_path(raw_root) or is_unc_path(root)):
        raise ConfigError(
            "project.root must not be a UNC path: {0}; CMake cannot run "
            "from a UNC working directory (cmd.exe limit). Map a drive "
            'letter (net use X: "\\\\server\\share") or use a local path'
            .format(root))
    if not os.path.isdir(root):
        raise ConfigError('project.root is not a directory: {0}'.format(root))

    source_dir = root_reader.string("source_dir", ".")
    if not source_dir.strip():
        source_dir = "."
    source = resolve(root, source_dir)
    if not os.path.isdir(source):
        raise ConfigError('source_dir is not a directory: {0}'.format(source))

    root_real = os.path.realpath(root)
    source_real = os.path.realpath(source)
    if not is_within(root_real, source_real):
        raise ConfigError(
            'source_dir must be inside project root: {0}'.format(source))

    build_dir = root_reader.string("build_dir", "build/ci")
    if not build_dir.strip():
        build_dir = "build/ci"
    build = checked_build_dir(
        build_dir, root, "build_dir",
        [(root, "project root"), (source, "source_dir")])
    return root, source, build


def _resolve_build_entry(root_reader, data, root, source):
    """解析构建模式与入口文件，返回 ``(build_config, 构建系统, 入口)``。

    ``custom`` 模式下构建入口完全由 script/command 决定；此时再写
    ``project_file``/``build_system`` 等键说明配置意图矛盾，明确报错而不是
    静默忽略。
    """
    build_config = parse_build(data, root)
    if build_config["mode"] != "auto":
        if root_reader.has("test_project"):
            raise ConfigError(
                "custom build mode cannot be combined with test_project; "
                "the build script/command owns all builds")
        for key in ("project_file", "build_system", "configure_args",
                    "build_args"):
            if root_reader.has(key):
                raise ConfigError(
                    "custom build mode cannot be combined with {0}; "
                    "the build script/command owns all builds".format(key))
        return build_config, "custom", None

    if root_reader.has("build_system"):
        build_system = root_reader.string("build_system", "")
        if build_system not in BUILD_SYSTEMS:
            raise ConfigError("build_system must be 'cmake' or 'qmake'")
    elif root_reader.has("project_file"):
        raw_project = root_reader.string("project_file", "")
        if not raw_project:
            raise ConfigError("project_file must not be empty")
        build_system = ("qmake" if raw_project.lower().endswith(".pro")
                        else "cmake")
    else:
        build_system = detect_build_system(source)
    project_file = resolve_project_file(
        root_reader, root, source, build_system)
    return build_config, build_system, project_file


def load_config(path):
    """读取并校验 TOML 配置。

    Args:
        path (str): 配置文件路径。

    Returns:
        dict: 完整流水线配置。

    Raises:
        ConfigError: 文件不存在、TOML 非法或字段校验失败。
    """
    config_path = os.path.abspath(path)
    data = load_toml(config_path)
    root_reader = Reader(data, "config")
    root_reader.check_keys(TOP_KEYS)

    root, source, build = _resolve_directories(
        root_reader, config_path)
    build_config, build_system, project_file = _resolve_build_entry(
        root_reader, data, root, source)

    default_name = os.path.basename(root.rstrip(os.sep))
    if not default_name:
        default_name = os.path.basename(config_path)

    # 显示名允许不写；显式写成空串/纯空白也算未设置，回退项目目录名。
    name = root_reader.string("name", default_name)
    if not name.strip():
        name = default_name

    configure_args = root_reader.string_list("configure_args", [])
    build_args = root_reader.string_list("build_args", [])
    reject_jobs_args(build_args, "build_args")
    # [build].config 与 build_args 里的 --config 是同一件事的两个入口：
    # 两者都写且不一致时直接报配置错误，避免 build 用 Release、test 用
    # Debug 的静默错配。
    arg_config = split_config_args(build_args)[0]
    if (build_config["mode"] == "auto"
            and build_config.get("config_explicit")
            and arg_config is not None
            and arg_config != build_config["config"]):
        raise ConfigError(
            "build.config ({0!r}) conflicts with --config in build_args "
            "({1!r}); set only one".format(
                build_config["config"], arg_config))
    main_info = {"source": source, "build": build}
    test_project = parse_test_project(data, root, main_info)
    test = parse_test(data, root, build, test_project)
    # [test].env 与顶层 [env] 同一口径（CI3-9）：非法变量名/值在加载期按配置
    # 错误报出。漏掉这一层时，坏键要到 test 阶段合并进子进程环境才以
    # "illegal environment variable name"/127 失败，退出码变成 1。
    if test is not None:
        validate_env_map(test["env"], "test.env")
    output_config = parse_output(data, root)

    # clean 目标：主构建目录 + 顶层 clean_paths + 测试工程构建目录与
    # test_project.clean_paths。test_project 的路径已在公共解析中做过根内
    # 校验，这里再统一做 clean 特有的源码目录/.git 保护。glob 只保留模式串，
    # 由 clean 阶段在执行前展开（门禁等会生成新文件）。
    raw_clean = [build] + root_reader.string_list("clean_paths", [])
    protected_sources = [source]
    allowed_clean = [build]
    if test_project is not None:
        if test is None or test["framework"] == "none":
            raise ConfigError(
                "test_project requires test.framework other than 'none'")
        raw_clean.extend(test_project["clean_paths"])
        raw_clean.append(test_project["build_dir"])
        protected_sources.append(test_project["source_dir"])
        allowed_clean.append(test_project["build_dir"])
    clean_targets = resolve_clean_patterns(
        raw_clean, root, protected_sources, allowed_clean)

    # test_project 保留规范化后的只读字段（source_dir/build_dir/...），
    # 与 cxx-standardize 的同名字段含义一致；clean/build 边界已在加载期校验。
    env_config = root_reader.string_map("env")
    # [env] 的非法变量名/值（含 = 或 NUL）会让子进程启动直接抛 ValueError，
    # 运行期表现为 127 而不是配置错误（CI3-9）；加载期按 subprocess 的口径
    # 校验，退出码回到 2。
    validate_env_map(env_config)
    # 默认工具探测（Windows 的 qmake/make 候选链）必须与预检、执行使用同一份
    # PATH：[env] 可能提供或屏蔽工具目录。
    tools_env = host.merge_env(dict(os.environ), env_config)
    return {
        "name": name,
        "root": root,
        "source": source,
        "build": build,
        "build_system": build_system,
        "project_file": project_file,
        "clean_targets": clean_targets,
        "configure_args": configure_args,
        "build_args": build_args,
        "build_config": build_config,
        "jobs": root_reader.integer("jobs", DEFAULT_JOBS, minimum=1),
        "output": output_config,
        "env": env_config,
        "tools": parse_tools(data, env=tools_env),
        "test": test,
        "test_project": test_project,
        "hooks": parse_hooks(data),
        "gate": parse_gate(data),
    }
