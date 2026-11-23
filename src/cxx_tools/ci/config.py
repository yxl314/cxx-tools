# -*- coding: utf-8 -*-
"""TOML 配置加载和主流程校验。"""

import os

from cxx_tools.common.paths import is_within, resolve
from cxx_tools.common.toml import TomlError, load_file

from .constants import BUILD_SYSTEMS, TOP_KEYS
from ..common.errors import ConfigError
from ..common.config import (as_string, check_keys, string_map, reject_jobs_args,
                     string, string_list)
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
    if not os.path.isfile(config_path):
        raise ConfigError('config file not found: {0}'.format(path))
    try:
        data = load_file(config_path)
    except TomlError as exc:
        raise ConfigError('invalid TOML in {0}: {1}'.format(config_path, exc))
    except OSError as exc:
        raise ConfigError('cannot read config {0}: {1}'.format(config_path, exc))
    check_keys(data, TOP_KEYS, "config")

    config_dir = os.path.dirname(config_path)
    project_root = string(data, "project_root", ".", "config")
    root = resolve(config_dir, project_root)
    if not os.path.isdir(root):
        raise ConfigError('project_root is not a directory: {0}'.format(root))

    source = resolve(root, string(data, "source_dir", ".", "config"))
    if not os.path.isdir(source):
        raise ConfigError('source_dir is not a directory: {0}'.format(source))

    root_real = os.path.realpath(root)
    source_real = os.path.realpath(source)
    if not is_within(root_real, source_real):
        raise ConfigError('source_dir must be inside project_root: {0}'.format(source))

    build = checked_build_dir(
        string(data, "build_dir", "build/ci", "config"), root, root_real,
        "build_dir", [(root_real, "project_root"), (source_real, "source_dir")])
    build_real = os.path.realpath(build)

    build_config = parse_build(data, root)
    if build_config["mode"] != "auto":
        if "test_project" in data:
            raise ConfigError(
                "custom build mode cannot be combined with test_project; "
                "the build script/command owns all builds")
        build_system = "custom"
        project_file = None
    else:
        if "build_system" in data:
            build_system = as_string(data["build_system"], "config.build_system")
            if build_system not in BUILD_SYSTEMS:
                raise ConfigError("build_system must be 'cmake' or 'qmake'")
        elif "project_file" in data:
            raw_project = as_string(data["project_file"], "config.project_file")
            if not raw_project:
                raise ConfigError("project_file must not be empty")
            build_system = "qmake" if raw_project.lower().endswith(".pro") else "cmake"
        else:
            build_system = detect_build_system(source)
        project_file = resolve_project_file(data, root, source, build_system, "config")

    default_name = os.path.basename(root.rstrip(os.sep))
    if not default_name:
        default_name = os.path.basename(config_path)

    configure_args = string_list(data, "configure_args", [], "config")
    build_args = string_list(data, "build_args", [], "config")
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

    raw_clean = [build] + string_list(data, "clean_paths", [], "config")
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
        "name": string(data, "name", default_name, "config"),
        "root": root,
        "build": build,
        "build_system": build_system,
        "project_file": project_file,
        "clean_targets": clean_targets,
        "configure_args": configure_args,
        "build_args": build_args,
        "build_config": build_config,
        "output": output_config,
        "env": string_map(data, "env", "config"),
        "tools": parse_tools(data),
        "test": test,
        "test_project": test_project,
        "hooks": parse_hooks(data),
    }
