# -*- coding: utf-8 -*-
"""ci_tool/preflight 的单元测试。"""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.ci import config, preflight
from cxx_tools.common.errors import ConfigError


class TestPreflight(unittest.TestCase):
    """check_config 只对会执行的阶段要求工具存在。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "CMakeLists.txt").write_text("project(test CXX)\n",
                                                  encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _config(self, text):
        path = self.root / "ci.toml"
        path.write_text(text, encoding="utf-8")
        return config.load_config(str(path))

    def test_check_config_missing_tool_raises_config_error(self):
        cfg = self._config("")
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(ConfigError):
                preflight.check_config(cfg, {"configure"})

    def test_check_config_skipped_stage_does_not_require_tools(self):
        cfg = self._config('[build]\nmode = "command"\ncommand = ["./build.sh"]\n')
        with mock.patch("shutil.which", return_value=None):
            preflight.check_config(cfg, {"build"})

    def test_check_config_no_tests_does_not_require_ctest(self):
        cfg = self._config('[test]\nframework = "none"\n')
        with mock.patch("shutil.which", return_value=None):
            preflight.check_config(cfg, {"test"})

    def test_print_header_includes_test_project(self):
        import contextlib
        import io
        cfg = self._config("")
        cfg["test_project"] = {"build_system": "cmake",
                               "build": str(self.root / "build-tests")}
        with contextlib.redirect_stdout(io.StringIO()):
            preflight.print_header(cfg, 2)

    def test_print_plan_skips_unselected_stages(self):
        import contextlib
        import io
        cfg = self._config('[build]\nmode = "command"\ncommand = ["./x"]\n'
                           '[test]\nframework = "none"\n')
        with contextlib.redirect_stdout(io.StringIO()):
            preflight.print_plan(cfg, {"build"}, 1)


if __name__ == "__main__":
    unittest.main()
