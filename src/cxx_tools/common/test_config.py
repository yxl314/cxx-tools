# -*- coding: utf-8 -*-
"""``[test]`` 段的框架与字段组合校验（cxx-audit 与 cxx-ci 共用）。

``[test]`` 的字段名、每种框架接受哪些键、非法组合的错误文案在两个工具里
必须一致：cxx-audit 用它构建并运行 sanitizer 测试，cxx-ci 用它跑流水线的
test 阶段。框架与字段组合规则只在这里维护一份，避免两边漂移。

两个工具对 ``cwd`` 的后处理不同（audit 留空由运行期决定，ci 按框架提前
算出默认目录并在配置期校验），因此这里只返回原始 ``cwd`` 与"是否显式
配置"，工作目录策略由调用方决定。
"""

from dataclasses import dataclass

from .errors import ConfigError


# 测试框架。语义在两个工具中一致：
#   none   —— 显式关闭测试；
#   qtest  —— 逐个运行 test.executables，静默平台默认 offscreen；
#   gtest  —— 逐个运行 test.executables；
#   ctest  —— 在构建目录执行 ctest --output-on-failure；
#   custom —— 逐条运行 test.commands。
TEST_FRAMEWORKS = ("none", "qtest", "gtest", "ctest", "custom")

#: 由工具逐个运行可执行文件的框架（其余框架走 ctest 或自定义命令）。
DIRECT_TEST_FRAMEWORKS = ("qtest", "gtest")


@dataclass(frozen=True)
class TestSection(object):
    """已通过框架/字段组合校验的 ``[test]`` 原始字段。

    Attributes:
        framework (str): 测试框架名。
        executables (list[str]): ``test.executables``。
        args (list[str]): ``test.args``。
        commands (list): ``test.commands``（每项是 shell 字符串或 argv）。
        raw_cwd (str): ``test.cwd`` 的原始配置值，未解析成绝对路径。
        env (dict[str, str]): ``test.env``。
    """

    framework: str
    executables: list
    args: list
    commands: list
    raw_cwd: str
    env: dict

    @property
    def cwd_explicit(self):
        """返回 ``test.cwd`` 是否显式配置（纯空白视同未配置）。

        Returns:
            bool: 有非空白 ``cwd`` 时返回 True。
        """
        return bool(self.raw_cwd.strip())


def parse_test_section(table, frameworks=TEST_FRAMEWORKS):
    """校验 ``[test]`` 的框架与字段组合，返回规范化字段。

    每种框架只接受自己用得到的键：qtest/gtest 不执行 commands，custom 的
    参数必须写进 commands，ctest 自己发现用例。写错的键不能悄悄无效。

    Args:
        table (Reader): ``[test]`` 表。
        frameworks (Iterable[str]): 允许的框架名；默认 :data:`TEST_FRAMEWORKS`。
            调用方传入自己的模块级名单，便于按需扩展/测试。

    Returns:
        TestSection: 已校验的字段。

    Raises:
        ConfigError: 缺 framework、framework 未知，或该框架的字段组合非法。
    """
    if not table.has("framework"):
        raise ConfigError("test.framework is required")
    framework = table.string("framework", "", empty=False)
    if framework not in frameworks:
        raise ConfigError(
            "test.framework must be one of: {0}".format(
                ", ".join(frameworks)))
    executables = table.string_list("executables", [])
    args = table.string_list("args", [])
    commands = table.commands("commands")
    raw_cwd = table.string("cwd", "")
    env = table.string_map("env")
    _check_framework_fields(
        framework, executables, commands, args, bool(raw_cwd.strip()), env)
    return TestSection(
        framework=framework,
        executables=executables,
        args=args,
        commands=commands,
        raw_cwd=raw_cwd,
        env=env,
    )


def _check_framework_fields(framework, executables, commands, args,
                            cwd_explicit, env):
    """按框架校验字段组合。

    Args:
        framework (str): 已确认合法的框架名。
        executables (list[str]): ``test.executables``。
        commands (list): ``test.commands``。
        args (list[str]): ``test.args``。
        cwd_explicit (bool): ``test.cwd`` 是否显式配置。
        env (dict[str, str]): ``test.env``。

    Raises:
        ConfigError: 该框架不允许的键被配置，或必需键缺失。
    """
    if framework in DIRECT_TEST_FRAMEWORKS:
        if not executables:
            raise ConfigError(
                "test.executables is required for {0}".format(framework))
        if commands:
            raise ConfigError(
                "test.commands is not valid for {0}".format(framework))
    elif framework == "custom":
        if not commands:
            raise ConfigError("test.commands is required for custom")
        if executables:
            raise ConfigError(
                "test.executables is not valid for custom")
        if args:
            raise ConfigError(
                "test.args is not valid for custom; put arguments in commands")
    elif framework == "ctest":
        if executables or commands:
            raise ConfigError(
                "test.executables/commands are not valid for ctest")
    elif framework == "none":
        if executables or commands or args or cwd_explicit or env:
            raise ConfigError("test settings are not valid for framework=none")
