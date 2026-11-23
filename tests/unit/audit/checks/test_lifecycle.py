# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.lifecycle`` 的单元测试（Popen/命令执行全部用替身）。"""

import dataclasses
import errno
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.checks.lifecycle import (collect_target_sections, pick,
                                        run_program,
                                        resolve_command, run_env,
                                        run_lifecycle, select_hooks,
                                        target_report_path)
from cxx_tools.audit.errors import BuildError
from cxx_tools.common.process import (EXIT_TIMEOUT, CommandResult,
                               EXIT_COMMAND_MISSING)
from tests.support.audit.fakes import FakePopen, FakeTimeoutPopen
from tests.support.audit.project import load_config_text, prepare_project

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"
target = "demo"

[run]
pre = ["echo pre"]
post = ["echo post"]

[tidy]
enabled = false
[compat]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false
"""


class TestLifecycle(unittest.TestCase):
    """运行生命周期参数解析与流程收尾。"""

    def _cfg(self, root):
        """准备工程并加载配置。"""
        prepare_project(root)
        return load_config_text(root, BASE)

    def test_pick_specific_value_overrides_fallback(self):
        self.assertEqual(pick(5, 60), 5)

    def test_pick_missing_value_uses_fallback(self):
        self.assertEqual(pick(None, 60), 60)

    def test_select_hooks_specific_overrides_run_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp))
            spec = dataclasses.replace(cfg.asan, pre=["echo check"])
            self.assertEqual(select_hooks(spec, cfg)[1], ["echo check"])

    def test_select_hooks_inherits_run_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp))
            self.assertEqual(select_hooks(cfg.asan, cfg),
                             ([], ["echo pre"], ["echo post"]))

    def test_select_hooks_disabled_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp))
            self.assertEqual(select_hooks(cfg.asan, cfg, enabled=False),
                             ([], [], []))

    def test_target_report_path_embeds_target_name(self):
        self.assertEqual(target_report_path(Path("/tmp/asan.txt"), "demo"),
                         Path("/tmp/asan-demo.txt"))

    def test_resolve_command_override_appends_run_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp))
            cfg = dataclasses.replace(
                cfg, run=dataclasses.replace(cfg.run, args=["--probe"]))
            self.assertEqual(resolve_command(cfg, ["demo"], None),
                             ["demo", "--probe"])

    def test_resolve_command_missing_target_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp))
            with self.assertRaises(BuildError):
                resolve_command(cfg, [], None)

    def test_run_lifecycle_with_fake_popen_returns_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp))
            report = Path(tmp) / "reports" / "run.txt"
            with mock.patch("cxx_tools.audit.checks.lifecycle.subprocess.Popen",
                            return_value=FakePopen(returncode=0)):
                result = run_lifecycle(cfg, ["demo"], {}, report, 5, 0, 1, 1,
                                       [], [], [])
        self.assertEqual(result.returncode, 0)

    def test_run_lifecycle_timeout_returns_exit_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp))
            report = Path(tmp) / "reports" / "run.txt"
            with mock.patch("cxx_tools.audit.checks.lifecycle.subprocess.Popen",
                            return_value=FakeTimeoutPopen()), \
                 mock.patch("cxx_tools.common.host.terminate_process_tree") as term:
                result = run_lifecycle(cfg, ["demo"], {}, report, 1, 0, 1, 1,
                                       [], [], [])
        self.assertEqual(result.returncode, EXIT_TIMEOUT)
        term.assert_called()

    def test_run_lifecycle_pre_hook_failure_raises_build_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp))
            report = Path(tmp) / "reports" / "run.txt"
            with mock.patch("cxx_tools.audit.checks.lifecycle.subprocess.Popen",
                            return_value=FakePopen()), \
                 mock.patch("cxx_tools.audit.checks.lifecycle.run_shell_command",
                            return_value=CommandResult(
                                ["hook"], 7, "", "", 0.0)):
                with self.assertRaises(BuildError):
                    run_lifecycle(cfg, ["demo"], {}, report, 5, 0, 1, 1,
                                  [], ["exit 7"], [])

    def test_run_lifecycle_post_hook_failure_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp))
            report = Path(tmp) / "reports" / "run.txt"
            with mock.patch("cxx_tools.audit.checks.lifecycle.subprocess.Popen",
                            return_value=FakePopen(returncode=0)), \
                 mock.patch("cxx_tools.audit.checks.lifecycle.run_shell_command",
                            return_value=CommandResult(
                                ["hook"], 7, "", "", 0.0)):
                result = run_lifecycle(cfg, ["demo"], {}, report, 5, 0, 1, 1,
                                       [], [], ["exit 7"])
        self.assertEqual(result.returncode, 0)

    def test_run_lifecycle_cannot_execute_returns_127(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(Path(tmp))
            report = Path(tmp) / "reports" / "run.txt"
            with mock.patch("cxx_tools.audit.checks.lifecycle.subprocess.Popen",
                            side_effect=FileNotFoundError(errno.ENOENT, "missing demo")):
                result = run_lifecycle(cfg, ["demo"], {}, report, 5, 0, 1, 1,
                                       [], [], [])
        self.assertEqual(result.returncode, EXIT_COMMAND_MISSING)

    def test_collect_target_sections_records_build_failure(self):
        def runner(target_name, report):
            """模拟构建失败。"""
            raise BuildError("boom")

        sections, failed = collect_target_sections(
            ["a"], Path("/tmp/asan.txt"), runner, "empty")
        self.assertEqual(failed, ["a"])
        self.assertEqual(len(sections), 1)

    def test_run_env_merges_config_and_extra(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.replace("[run]\npre",
                                   '[run]\nenv = { CFG = "1" }\npre'))
            env = run_env(cfg, {"EXTRA": "2"})
        self.assertEqual(env["CFG"], "1")
        self.assertEqual(env["EXTRA"], "2")


    def test_run_env_windows_merges_case_insensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            cfg = self._cfg(root)
            cfg.run.env["Path"] = "custom-path"
            with mock.patch("cxx_tools.common.host.is_windows", return_value=True):
                env = run_env(cfg, {})
        self.assertEqual(env["PATH"], "custom-path")
        self.assertNotIn("Path", env)

    def test_resolve_command_existing_target_returns_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._cfg(root)
            target = root / "demo"
            target.write_text("#!/bin/sh\n", encoding="utf-8")
            self.assertEqual(resolve_command(cfg, [], target), [str(target)])

    def test_run_lifecycle_removes_stale_run_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._cfg(root)
            report = root / "reports" / "run.txt"
            report.parent.mkdir(parents=True)
            stale = root / "reports" / "run-run.log"
            stale.write_text("old\n", encoding="utf-8")
            with mock.patch("cxx_tools.audit.checks.lifecycle.subprocess.Popen",
                            return_value=FakePopen()):
                run_lifecycle(cfg, ["demo"], {}, report, 5, 0, 1, 1,
                              [], [], [])
            self.assertFalse(stale.exists())

    def test_run_lifecycle_warmup_waits_then_returns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._cfg(root)
            report = root / "reports" / "run.txt"
            # Windows 收尾会走 taskkill/subprocess.run，而 Popen 已被替换；
            # 这里把进程树收尾也换成替身，保持用例只测生命周期主流程。
            with mock.patch("cxx_tools.audit.checks.lifecycle.subprocess.Popen",
                            return_value=FakePopen(poll_value=None)), \
                 mock.patch("cxx_tools.common.host.terminate_process_tree"):
                result = run_lifecycle(cfg, ["demo"], {}, report, 5, 1, 1, 1,
                                       [], [], [])
        self.assertEqual(result.returncode, 0)

    def test_run_lifecycle_stop_hooks_success_returns_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._cfg(root)
            report = root / "reports" / "run.txt"
            with mock.patch("cxx_tools.audit.checks.lifecycle.subprocess.Popen",
                            return_value=FakePopen(poll_value=None)), \
                 mock.patch("cxx_tools.audit.checks.lifecycle.run_shell_command",
                            return_value=CommandResult(["h"], 0, "", "", 0.0)), \
                 mock.patch("cxx_tools.common.host.terminate_process_tree"):
                result = run_lifecycle(cfg, ["demo"], {}, report, 5, 0, 1, 1,
                                       ["true"], [], [])
        self.assertEqual(result.returncode, 0)

    def test_run_lifecycle_stop_hook_failure_raises_build_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._cfg(root)
            report = root / "reports" / "run.txt"
            with mock.patch("cxx_tools.audit.checks.lifecycle.subprocess.Popen",
                            return_value=FakePopen(poll_value=None)), \
                 mock.patch("cxx_tools.audit.checks.lifecycle.run_shell_command",
                            return_value=CommandResult(["h"], 7, "", "", 0.0)), \
                 mock.patch("cxx_tools.common.host.terminate_process_tree"):
                with self.assertRaises(BuildError):
                    run_lifecycle(cfg, ["demo"], {}, report, 5, 0, 1, 1,
                                  ["exit 7"], [], [])

    def test_run_program_executes_and_returns_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._cfg(root)
            report = root / "reports" / "asan.txt"
            with mock.patch("cxx_tools.audit.checks.lifecycle.subprocess.Popen",
                            return_value=FakePopen()), \
                 mock.patch("cxx_tools.audit.checks.lifecycle.run_shell_command",
                            return_value=CommandResult(["h"], 0, "", "", 0.0)):
                result = run_program(cfg, cfg.asan, ["demo"], {}, report)
        self.assertEqual(result.returncode, 0)

    def test_run_program_hooks_disabled_skips_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._cfg(root)
            report = root / "reports" / "asan.txt"
            with mock.patch("cxx_tools.audit.checks.lifecycle.subprocess.Popen",
                            return_value=FakePopen()), \
                 mock.patch("cxx_tools.audit.checks.lifecycle.run_shell_command",
                            side_effect=AssertionError("不应执行钩子")):
                result = run_program(cfg, cfg.asan, ["demo"], {}, report,
                                     hooks_enabled=False)
        self.assertEqual(result.returncode, 0)

    def test_collect_target_sections_failed_target_is_recorded(self):
        def runner(target_name, report):
            """返回非零退出码。"""
            return CommandResult(["c"], 1, "", "", 0.0), Path("/tmp/x"), "", False

        sections, failed = collect_target_sections(
            ["a", "b"], Path("/tmp/asan.txt"), runner, "empty")
        self.assertEqual(failed, ["a", "b"])
        self.assertEqual(len(sections), 2)

    def test_collect_target_sections_empty_details_uses_placeholder(self):
        def runner(target_name, report):
            """返回成功但没有详情。"""
            return CommandResult(["c"], 0, "", "", 0.0), Path("/tmp/x"), "", False

        sections, failed = collect_target_sections(
            ["a"], Path("/tmp/asan.txt"), runner, "placeholder")
        self.assertEqual(failed, [])
        self.assertIn("placeholder", sections[0])


if __name__ == "__main__":
    unittest.main()
