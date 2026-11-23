# -*- coding: utf-8 -*-
"""common/config 配置字段校验的单元测试。"""

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common import config as fields
from cxx_tools.common.errors import ConfigError


class TestFields(unittest.TestCase):
    """字段读取与类型校验的公开行为。"""

    def test_string_uses_default_and_rejects_wrong_type(self):
        self.assertEqual(fields.string({}, "k", "d", "where"), "d")
        with self.assertRaises(ConfigError):
            fields.string({"k": 1}, "k", "d", "where")

    def test_check_keys_rejects_unknown_key(self):
        fields.check_keys({"ok": 1}, frozenset(("ok",)), "where")
        with self.assertRaises(ConfigError):
            fields.check_keys({"bad": 1}, frozenset(("ok",)), "where")

    def test_command_value_keeps_string_and_tuple(self):
        self.assertEqual(fields.command_value("make all", "where"), "make all")
        self.assertEqual(fields.command_value(["make", "-j2"], "where"),
                         ["make", "-j2"])

    def test_reject_jobs_args_raises(self):
        with self.assertRaises(ConfigError):
            fields.reject_jobs_args(["--", "-j4"], "build_args")

    def test_env_map_requires_string_values(self):
        self.assertEqual(fields.env_map({"env": {"A": "b"}}, "env", "config"),
                         {"A": "b"})
        with self.assertRaises(ConfigError):
            fields.env_map({"env": {"A": 1}}, "env", "config")

    def test_string_list_copies_default_and_validates_items(self):
        default = ["a"]
        result = fields.string_list({}, "k", default, "where")
        self.assertEqual(result, ["a"])
        self.assertIsNot(result, default)
        self.assertEqual(fields.string_list({"k": ["x"]}, "k", [], "w"), ["x"])
        with self.assertRaises(ConfigError):
            fields.string_list({"k": "x"}, "k", [], "w")
        with self.assertRaises(ConfigError):
            fields.string_list({"k": ["x", 1]}, "k", [], "w")

    def test_env_map_rejects_non_table(self):
        with self.assertRaises(ConfigError):
            fields.env_map({"env": ["A=b"]}, "env", "config")

    def test_command_value_rejects_invalid_shapes(self):
        with self.assertRaises(ConfigError):
            fields.command_value("", "where")
        with self.assertRaises(ConfigError):
            fields.command_value([], "where")
        with self.assertRaises(ConfigError):
            fields.command_value(["a", 1], "where")
        with self.assertRaises(ConfigError):
            fields.command_value(42, "where")

    def test_commands_validates_list_and_items(self):
        self.assertEqual(fields.commands({}, "test"), [])
        self.assertEqual(fields.commands({"commands": [["sh", "-c", "true"]]},
                                         "test"), [["sh", "-c", "true"]])
        with self.assertRaises(ConfigError):
            fields.commands({"commands": "sh"}, "test")
        with self.assertRaises(ConfigError):
            fields.commands({"commands": ["  "]}, "test")
        with self.assertRaises(ConfigError):
            fields.commands({"commands": [42]}, "test")


if __name__ == "__main__":
    unittest.main()
