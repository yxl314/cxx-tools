# -*- coding: utf-8 -*-
"""common/test_config.py 的直接单元测试。

cxx-audit 与 cxx-ci 共用 ``[test]`` 的框架/字段校验；这里直接对
``parse_test_section`` 断言每种框架的必填项、非法组合与错误文案，
不依赖两个工具各自的封装。
"""

import unittest

from cxx_tools.common.config import Reader
from cxx_tools.common.errors import ConfigError
from cxx_tools.common.test_config import TEST_FRAMEWORKS, parse_test_section


def _parse(data, frameworks=TEST_FRAMEWORKS):
    """用 ``[test]`` 表构造 Reader 并调用公共解析。"""
    return parse_test_section(Reader(data, "config.test"), frameworks)


class TestParseTestSection(unittest.TestCase):
    """[test] 框架与字段组合校验。"""

    def test_framework_is_required(self):
        with self.assertRaises(ConfigError) as ctx:
            _parse({})
        self.assertEqual(str(ctx.exception), "test.framework is required")

    def test_empty_framework_is_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            _parse({"framework": ""})
        self.assertEqual(
            str(ctx.exception), "config.test.framework must not be empty")

    def test_unknown_framework_lists_allowed_names(self):
        with self.assertRaises(ConfigError) as ctx:
            _parse({"framework": "bogus"})
        self.assertEqual(
            str(ctx.exception),
            "test.framework must be one of: none, qtest, gtest, ctest, custom")

    def test_qtest_and_gtest_require_executables(self):
        for framework in ("qtest", "gtest"):
            with self.subTest(framework=framework):
                with self.assertRaises(ConfigError) as ctx:
                    _parse({"framework": framework})
                self.assertEqual(
                    str(ctx.exception),
                    "test.executables is required for {0}".format(framework))

    def test_qtest_and_gtest_reject_commands(self):
        for framework in ("qtest", "gtest"):
            with self.subTest(framework=framework):
                with self.assertRaises(ConfigError) as ctx:
                    _parse({"framework": framework,
                            "executables": ["tst_app"],
                            "commands": ["tst_app --fast"]})
                self.assertEqual(
                    str(ctx.exception),
                    "test.commands is not valid for {0}".format(framework))

    def test_custom_requires_commands(self):
        with self.assertRaises(ConfigError) as ctx:
            _parse({"framework": "custom"})
        self.assertEqual(str(ctx.exception),
                         "test.commands is required for custom")

    def test_custom_rejects_executables(self):
        with self.assertRaises(ConfigError) as ctx:
            _parse({"framework": "custom",
                    "commands": [["run-tests"]],
                    "executables": ["tst_app"]})
        self.assertEqual(str(ctx.exception),
                         "test.executables is not valid for custom")

    def test_custom_rejects_args(self):
        with self.assertRaises(ConfigError) as ctx:
            _parse({"framework": "custom",
                    "commands": [["run-tests"]],
                    "args": ["--fast"]})
        self.assertEqual(
            str(ctx.exception),
            "test.args is not valid for custom; put arguments in commands")

    def test_ctest_rejects_executables_or_commands(self):
        for key, value in (("executables", ["tst_app"]),
                           ("commands", ["ctest --output-on-failure"])):
            with self.subTest(key=key):
                with self.assertRaises(ConfigError) as ctx:
                    _parse({"framework": "ctest", key: value})
                self.assertEqual(
                    str(ctx.exception),
                    "test.executables/commands are not valid for ctest")

    def test_ctest_accepts_args(self):
        section = _parse({"framework": "ctest", "args": ["-j4"]})
        self.assertEqual(section.framework, "ctest")
        self.assertEqual(section.args, ["-j4"])

    def test_none_rejects_any_test_setting(self):
        cases = (
            {"args": ["-x"]},
            {"commands": [["run-tests"]]},
            {"cwd": "sub"},
            {"env": {"ASAN_OPTIONS": "detect_leaks=0"}},
        )
        for settings in cases:
            with self.subTest(settings=settings):
                data = {"framework": "none"}
                data.update(settings)
                with self.assertRaises(ConfigError) as ctx:
                    _parse(data)
                self.assertEqual(
                    str(ctx.exception),
                    "test settings are not valid for framework=none")

    def test_none_allows_blank_cwd_as_unset(self):
        section = _parse({"framework": "none", "cwd": "   "})
        self.assertFalse(section.cwd_explicit)

    def test_valid_section_returns_normalized_fields(self):
        section = _parse({
            "framework": "gtest",
            "executables": ["tst_app"],
            "args": ["-v"],
            "cwd": "tests",
            "env": {"GTEST_COLOR": "no"},
        })
        self.assertEqual(section.framework, "gtest")
        self.assertEqual(section.executables, ["tst_app"])
        self.assertEqual(section.args, ["-v"])
        self.assertEqual(section.commands, [])
        self.assertEqual(section.raw_cwd, "tests")
        self.assertTrue(section.cwd_explicit)
        self.assertEqual(section.env, {"GTEST_COLOR": "no"})

    def test_commands_keep_shell_string_and_argv_forms(self):
        section = _parse({
            "framework": "custom",
            "commands": ["run-tests --fast", ["sh", "-c", "true"]],
        })
        self.assertEqual(section.commands,
                         ["run-tests --fast", ["sh", "-c", "true"]])

    def test_caller_framework_list_is_honored(self):
        section = _parse({"framework": "solo"}, frameworks=("solo",))
        self.assertEqual(section.framework, "solo")


if __name__ == "__main__":
    unittest.main()
