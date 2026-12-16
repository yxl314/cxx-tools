# -*- coding: utf-8 -*-
"""``[test]`` 解析，以及 ``[test_project]`` 到 cxx-ci 运行期字段的映射。

``[test]`` 的框架与字段组合校验统一在
:mod:`cxx_tools.common.test_config`（与 cxx-audit 共用），本模块只补充 cxx-ci
特有的工作目录策略与 ``test.executables`` 的 ``**`` 拒绝；``[test_project]``
的字段、默认值、路径解析与校验统一在
:mod:`cxx_tools.common.test_project`，本模块补充 cxx-ci 主工程的边界目录，并把
公共结果转成运行期配置。cxx-ci 的差异在于它会真正执行测试与 clean。
"""

from cxx_tools.common.paths import is_within_real, resolve

from .constants import TEST_KEYS
from ..common import test_project as common_test_project
from ..common.config import Reader
from ..common.errors import ConfigError
from ..common.test_config import TEST_FRAMEWORKS, parse_test_section


def parse_test_project(data, root, main):
    """解析独立测试工程 ``[test_project]``。

    公共层负责字段、默认值（``source_dir=tests``、``build_dir=<主 build>-tests``、
    ``build_system=auto``）、根内校验，以及“测试构建目录不能等于项目根/
    测试源码目录/主构建目录”；这里只额外声明主工程源码目录也不能被占用。

    Args:
        data (dict): 根配置表。
        root (str): 项目根目录。
        main (dict): 主项目已解析信息，使用 ``source`` 与 ``build``。

    Returns:
        dict | None: 规范化测试工程配置；未配置时返回 None。

    Raises:
        ConfigError: 测试工程路径或构建配置非法。
    """
    protected = [(main["source"], "main source dir")]
    parsed = common_test_project.parse_test_project(
        data, root, main["build"], protected)
    if parsed is None:
        return None
    return parsed.as_dict()


def parse_test(data, root, build, test_project=None):
    """解析测试配置 ``[test]``。

    Args:
        data (dict): 根配置表。
        root (str): 项目根目录。
        build (str): 主项目构建目录。
        test_project (dict | None): 已解析的独立测试工程；未配置时为 None。

    Returns:
        dict | None: 测试配置；未配置时返回 None。

    Raises:
        ConfigError: 测试框架、字段组合、``executables`` 模式或显式 ``cwd``
            路径非法。
    """
    root_reader = Reader(data, "config")
    if not root_reader.has("test"):
        return None
    test = root_reader.table("test")
    test.check_keys(TEST_KEYS)
    section = parse_test_section(test, TEST_FRAMEWORKS)
    # 文档声明 executables 只支持 `*`、`?`、`[]`，不支持 `**`。glob 模块在
    # recursive=False 时把 `**` 静默当成单个 `*`，会让模式只在运行期报
    # "matched no file"（退出码 1）；这里在加载期按配置错误（退出码 2）拒绝。
    for pattern in section.executables:
        if "**" in pattern:
            raise ConfigError(
                "test.executables does not support '**': {0}".format(pattern))

    cwd_explicit = section.cwd_explicit
    if cwd_explicit:
        # 所有配置路径相对项目根，显式 cwd 也必须位于项目根内。
        cwd = resolve(root, section.raw_cwd)
        if not is_within_real(root, cwd):
            raise ConfigError(
                "test.cwd must be inside project root: {0}".format(cwd))
    elif section.framework == "ctest":
        # ctest 在构建目录里找 CTestTestfile.cmake；独立测试工程用它的构建目录。
        cwd = test_project["build_dir"] if test_project is not None else build
    else:
        cwd = root

    return {
        "framework": section.framework,
        "args": section.args,
        "executables": section.executables,
        "commands": section.commands,
        "cwd": cwd,
        "cwd_explicit": cwd_explicit,
        "env": section.env,
    }
