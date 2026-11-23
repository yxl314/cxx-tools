# -*- coding: utf-8 -*-
"""``cxx_tools.common.cli`` 的单元测试：通用参数、校验与入口收口。"""

import argparse
import sys
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.common import cli
from cxx_tools.common.exit_codes import EXIT_INTERRUPTED


def _parser():
    """返回一个只注册通用项的空解析器。"""
    return argparse.ArgumentParser(prog="demo")


class TestArguments(unittest.TestCase):
    """通用参数的注册与解析。"""

    def test_version_argument_prints_prog_and_version(self):
        parser = _parser()
        cli.add_version_argument(parser, "cxx-demo", "1.2.3")
        with mock.patch("sys.stdout") as stream:
            with self.assertRaises(SystemExit) as raised:
                parser.parse_args(["--version"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("cxx-demo 1.2.3", "".join(
            str(call.args[0]) for call in stream.write.call_args_list))

    def test_config_argument_uses_default(self):
        parser = _parser()
        cli.add_config_argument(parser, "demo.toml", "config file")
        self.assertEqual("demo.toml", parser.parse_args([]).config)

    def test_jobs_argument_parses_int(self):
        parser = _parser()
        cli.add_jobs_argument(parser, None, "jobs")
        self.assertEqual(4, parser.parse_args(["--jobs", "4"]).jobs)

    def test_mode_arguments_exclusive(self):
        parser = _parser()
        cli.add_mode_arguments(parser, "check", "dry", exclusive=True)
        with self.assertRaises(SystemExit) as raised:
            parser.parse_args(["--check-config", "--dry-run"])
        self.assertEqual(raised.exception.code, 2)


class TestValidation(unittest.TestCase):
    """参数校验的错误文案与退出码。"""

    def test_validate_jobs_rejects_negative(self):
        parser = _parser()
        with self.assertRaises(SystemExit) as raised:
            cli.validate_jobs(parser, -1)
        self.assertEqual(raised.exception.code, 2)

    def test_validate_jobs_accepts_none_and_zero(self):
        parser = _parser()
        cli.validate_jobs(parser, None)
        cli.validate_jobs(parser, 0)

    def test_validate_mode_rejects_conflict(self):
        parser = _parser()
        args = argparse.Namespace(check_config=True, dry_run=True)
        with self.assertRaises(SystemExit) as raised:
            cli.validate_mode(parser, args)
        self.assertEqual(raised.exception.code, 2)
        cli.validate_mode(parser, argparse.Namespace(check_config=True,
                                                     dry_run=False))


class TestRunMain(unittest.TestCase):
    """入口收口：stdio 配置、Ctrl-C 与返回值透传。"""

    def test_returns_entry_result(self):
        with mock.patch("cxx_tools.common.cli.host.configure_stdio"):
            self.assertEqual(7, cli.run_main(lambda argv: 7))

    def test_keyboard_interrupt_maps_to_130(self):
        def entry(argv):
            """模拟 Ctrl-C。"""
            raise KeyboardInterrupt

        with mock.patch("cxx_tools.common.cli.host.configure_stdio"), \
                mock.patch("sys.stdout") as stream:
            code = cli.run_main(entry, prefix="[cxx-demo]")
        self.assertEqual(EXIT_INTERRUPTED, code)
        self.assertIn("[cxx-demo] interrupted", "".join(
            str(call.args[0]) for call in stream.write.call_args_list))

    def test_configures_stdio_before_entry(self):
        calls = []

        def entry(argv):
            """记录调用顺序。"""
            calls.append("entry")
            return 0

        with mock.patch("cxx_tools.common.cli.host.configure_stdio",
                        side_effect=lambda: calls.append("stdio")):
            cli.run_main(entry)
        self.assertEqual(["stdio", "entry"], calls)


if __name__ == "__main__":
    unittest.main()
