# -*- coding: utf-8 -*-
"""TOML 配置加载和主流程校验。"""

import os

from cxx_tools.common.paths import is_within, resolve

from .constants import BUILD_SYSTEMS, TOP_KEYS
from ..common.config import Reader, load_common_config, load_toml, reject_jobs_args
from ..common.errors import ConfigError
from .hooks import parse_hooks
from .paths import resolve_clean_targets
from .project import (checked_build_dir, detect_build_system, parse_build,
                      parse_output, parse_tools, resolve_project_file)
from .test_config import parse_test, parse_test_project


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
    # 同目录 cxx_tools.toml 为缺失键提供默认值；文件不存在时是空设置，
    # 行为与没有公共配置完全一致。显式写在本配置里的键始终优先。
    common = load_common_config(config_path)
    root_reader = Reader(data, "config")
    root_reader.check_keys(TOP_KEYS)

    # 可选字符串统一口径：显式空串/纯空白视同未设置，回退该字段默认值。
    config_dir = os.path.dirname(config_path)
    project_root = root_reader.string("project_root", ".")
    if not project_root.strip():
        project_root = "."
    root = resolve(config_dir, project_root)
    if not os.path.isdir(root):
        raise ConfigError('project_root is not a directory: {0}'.format(root))

    source_dir = root_reader.string("source_dir", ".")
    if not source_dir.strip():
        source_dir = "."
    source = resolve(root, source_dir)
    if not os.path.isdir(source):
        raise ConfigError('source_dir is not a directory: {0}'.format(source))

    root_real = os.path.realpath(root)
    source_real = os.path.realpath(source)
    if not is_within(root_real, source_real):
        raise ConfigError('source_dir must be inside project_root: {0}'.format(source))

    build_dir = root_reader.string(
        "build_dir", common.get("build_dir", "build/ci"))
    if not build_dir.strip():
        build_dir = "build/ci"
    build = checked_build_dir(
        build_dir, root, root_real,
        "build_dir", [(root_real, "project_root"), (source_real, "source_dir")])
    build_real = os.path.realpath(build)

    build_config = parse_build(data, root)
    if build_config["mode"] != "auto":
        if root_reader.has("test_project"):
            raise ConfigError(
                "custom build mode cannot be combined with test_project; "
                "the build script/command owns all builds")
        # 自定义模式的构建入口完全由 script/command 决定；显式写这两个键说明
        # 配置意图互相矛盾，明确报错而不是静默忽略。
        for key in ("project_file", "build_system"):
            if root_reader.has(key):
                raise ConfigError(
                    "custom build mode cannot be combined with {0}; "
                    "the build script/command owns all builds".format(key))
        build_system = "custom"
        project_file = None
    else:
        if root_reader.has("build_system"):
            build_system = root_reader.string("build_system", "")
            if build_system not in BUILD_SYSTEMS:
                raise ConfigError("build_system must be 'cmake' or 'qmake'")
        elif root_reader.has("project_file"):
            raw_project = root_reader.string("project_file", "")
            if not raw_project:
                raise ConfigError("project_file must not be empty")
            build_system = "qmake" if raw_project.lower().endswith(".pro") else "cmake"
        else:
            build_system = detect_build_system(source)
        project_file = resolve_project_file(
            root_reader, root, source, build_system)

    default_name = os.path.basename(root.rstrip(os.sep))
    if not default_name:
        default_name = os.path.basename(config_path)

    # 显示名允许不写；显式写成空串/纯空白也算未设置，回退项目目录名。
    name = root_reader.string("name", default_name)
    if not name.strip():
        name = default_name

    # 公共配置的 cmake_args/qmake_args 对应本工具的 configure_args（按项目
    # 构建系统二选一），make_args 对应 build_args；数组整体替换：显式写了
    # （含显式空数组）就不再取公共值。
    common_configure_args = common.string_list(
        "qmake_args" if build_system == "qmake" else "cmake_args", [])
    configure_args = root_reader.string_list(
        "configure_args", common_configure_args)
    build_args = root_reader.string_list(
        "build_args", common.string_list("make_args", []))
    reject_jobs_args(build_args, "build_args")
    main_info = {
        "source": source,
        "source_real": source_real,
        "build": build,
        "build_real": build_real,
        "build_system": build_system,
        "project_file": project_file,
        "build_args": build_args,
    }
    test_project = parse_test_project(data, root, main_info)
    test = parse_test(data, root, build, test_project)
    output_config = parse_output(data, root)

    raw_clean = [build] + root_reader.string_list("clean_paths", [])
    protected_sources = [source]
    if test_project is not None:
        if test is None or test["framework"] == "none":
            raise ConfigError(
                "test_project requires test.framework other than 'none'")
        # source / clean_raw 只在加载期参与边界检查，运行期配置里不保留。
        raw_clean.extend(test_project.pop("clean_raw"))
        protected_sources.append(test_project.pop("source"))
    clean_targets = resolve_clean_targets(raw_clean, root, protected_sources)

    # 返回 dict 只放运行期消费的键：配置路径与源码目录在加载期已用完，不暴露。
    return {
        "name": name,
        "root": root,
        "build": build,
        "build_system": build_system,
        "project_file": project_file,
        "clean_targets": clean_targets,
        "configure_args": configure_args,
        "build_args": build_args,
        "build_config": build_config,
        "output": output_config,
        "env": root_reader.string_map("env"),
        "tools": parse_tools(data, common),
        "test": test,
        "test_project": test_project,
        "hooks": parse_hooks(data),
    }
