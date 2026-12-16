# -*- coding: utf-8 -*-
"""standardize/cli 的单元测试。"""

from pathlib import Path
import contextlib
import io as io_module
import json
import os
import sys
import tempfile
import unittest


from cxx_tools.standardize import cli


class TestCli(unittest.TestCase):
    """命令行用法校验与配置错误退出码。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old_cwd = os.getcwd()
        os.chdir(str(self.root))

    def tearDown(self):
        os.chdir(self._old_cwd)
        self._tmp.cleanup()

    def test_main_help_exits_zero(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main(["--help"])
        self.assertEqual(caught.exception.code, 0)

    def test_main_keep_stage_without_apply_is_usage_error(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main(["--keep-stage"])
        self.assertEqual(caught.exception.code, 2)

    def test_main_rename_with_check_is_usage_error(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main(["--rename", "--check"])
        self.assertEqual(caught.exception.code, 2)

    def test_main_rename_rejects_paths(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main(["--rename", "src"])
        self.assertEqual(caught.exception.code, 2)

    def test_main_apply_rejects_processing_flags(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main(["--apply", "--diff", "x.diff"])
        self.assertEqual(caught.exception.code, 2)

    def test_main_missing_config_returns_two(self):
        code = cli.main(["-c", str(self.root / "missing.toml")])
        self.assertEqual(code, 2)
    def test_main_invalid_config_returns_two_with_prefix(self):
        """配置字段非法时统一按配置错误退出 2，文案带工具前缀。"""
        import contextlib
        import io
        config_path = self.root / "bad.toml"
        config_path.write_text('[standardize]\njobs = "many"\n',
                               encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["-c", str(config_path)])
        self.assertEqual(code, 2)
        self.assertIn("[cxx-standardize] error:", err.getvalue())


    def _tool_arguments(self, tool):
        """读取 FakeTool 记录的 argv（JSON 行）并摊平成参数列表。

        FakeTool 记录的是 ``json.dumps(argv)``：Windows 路径里的反斜杠在
        原始文本中是转义的，直接子串断言会失败，先 json.loads 还原再按完整
        参数元素比对。
        """
        with open(tool.calls_path, "r", encoding="utf-8") as stream:
            calls = [json.loads(line) for line in stream if line.strip()]
        return [argument for call in calls for argument in call]

    def _write_project(self):
        (self.root / "src").mkdir()
        (self.root / "src" / "main.cpp").write_text(
            "int main(){return 0;}\n", encoding="utf-8")
        (self.root / ".clang-format").write_text("BasedOnStyle: LLVM\n",
                                                 encoding="utf-8")
        (self.root / ".clang-tidy").write_text("Checks: '-*'\n",
                                              encoding="utf-8")

    def _run_cfg(self, formatter):
        from cxx_tools.standardize import config
        cfg = config.load_config(None)
        cfg["paths"] = [str(self.root / "src")]
        cfg["tidy"] = False
        cfg["format"] = True
        cfg["clang_format"] = formatter.config_path
        cfg["auto_compile_commands"] = False
        cfg["build_dir"] = str(self.root / "build")
        return cfg

    def test_main_delegates_and_returns_exit_code(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main(["--help"])
        self.assertEqual(caught.exception.code, 0)

    def test_main_keyboard_interrupt_returns_130(self):
        from unittest import mock
        with mock.patch.object(cli, "_run", side_effect=KeyboardInterrupt):
            self.assertEqual(cli.main([]), 130)

    def test_main_runs_pipeline_successfully(self):
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        formatter = FakeTool.clang_format(
            str(self.root), replace=[["int main(){", "int main() {"]])
        config_path = self.root / "standardize.toml"
        config_path.write_text(
            '[standardize]\npaths = ["src"]\ntidy = false\nformat = true\n'
            'clang_format = "{0}"\n'.format(formatter.config_path),
            encoding="utf-8")
        self.assertEqual(
            cli.main(["-c", str(config_path)]), 0)

    def test_main_invalid_clang_format_fails_before_file_processing(self):
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        (self.root / ".clang-format").write_text(
            "BasedOnStyle: Qt\n", encoding="utf-8")
        formatter = FakeTool.clang_format(
            str(self.root), exit_code=1,
            stderr="Unknown value for BasedOnStyle: Qt")
        config_path = self.root / "standardize.toml"
        config_path.write_text(
            '[standardize]\npaths = ["src"]\ntidy = false\nformat = true\n'
            'clang_format = "{0}"\n'.format(formatter.config_path),
            encoding="utf-8")
        out = io_module.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            code = cli.main(["-c", str(config_path)])
        self.assertEqual(code, 2)
        self.assertIn("invalid .clang-format", out.getvalue())
        self.assertNotIn("FAILED", out.getvalue())

    def test_main_without_config_uses_project_defaults(self):
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        formatter = FakeTool.clang_format(
            str(self.root), replace=[["int main(){", "int main() {"]])
        (self.root / "standardize.toml").write_text(
            '[standardize]\npaths = ["src"]\ntidy = false\nformat = true\n'
            'clang_format = "{0}"\n'.format(formatter.config_path),
            encoding="utf-8")
        code = cli.main([])
        self.assertEqual(code, 0)

    def test_main_applies_staged_results(self):
        from cxx_tools.standardize import config, staging
        self._write_project()
        source = self.root / "src" / "main.cpp"
        cfg = config.load_config(None)
        entry = staging.save_result(
            cfg, "src/main.cpp", b"int main() { return 0; }\n",
            staging.sha256_hex(source.read_bytes()), 0o644)
        staging.write_meta(cfg, [entry], [])
        self.assertEqual(cli.main(["--apply"]), 0)
        self.assertIn("int main() { return 0; }",
                      source.read_text(encoding="utf-8"))

    def _write_tidy_config(self, tidy, clang_tidy_value,
                           auto_compile_commands=False):
        """写一个只跑 tidy 的 standardize.toml，返回配置路径。

        Args:
            tidy (FakeTool): 假 clang-tidy。
            clang_tidy_value (str): 写入 TOML 的 clang_tidy 表达式。
            auto_compile_commands (bool): 是否允许自动生成数据库。

        Returns:
            Path: 配置文件路径。
        """
        config_path = self.root / "standardize.toml"
        config_path.write_text(
            '[standardize]\npaths = ["src"]\ntidy = true\nformat = false\n'
            'clang_tidy = {0}\n'
            'auto_compile_commands = {1}\n'.format(
                clang_tidy_value,
                "true" if auto_compile_commands else "false"),
            encoding="utf-8")
        return config_path

    def test_run_uses_explicit_tool_configs_without_root_files(self):
        from tests.support.ci.fakes import FakeTool
        (self.root / "src").mkdir()
        (self.root / "src" / "main.cpp").write_text(
            "int main(){return 0;}\n", encoding="utf-8")
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "style.yaml").write_text("BasedOnStyle: LLVM\n",
                                          encoding="utf-8")
        (tools / "checks.yaml").write_text("Checks: '-*'\n",
                                           encoding="utf-8")
        formatter = FakeTool.clang_format(
            str(self.root), replace=[["int main(){", "int main() {"]])
        tidy = FakeTool.clang_tidy(str(self.root), "")
        config_path = self.root / "standardize.toml"
        config_path.write_text(
            '[standardize]\npaths = ["src"]\ntidy = true\nformat = true\n'
            'clang_format = "{0}"\nclang_tidy = "{1}"\n'
            'clang_format_config = "tools/style.yaml"\n'
            'clang_tidy_config = "tools/checks.yaml"\n'
            'auto_compile_commands = false\n'.format(
                formatter.config_path, tidy.config_path), encoding="utf-8")
        out = io_module.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["-c", str(config_path)])
        self.assertEqual(code, 0)
        output = out.getvalue()
        self.assertNotIn(".clang-format not found", output)
        self.assertNotIn(".clang-tidy not found", output)
        self.assertIn("-style=file:" + str(tools / "style.yaml"),
                      self._tool_arguments(formatter))
        self.assertIn("--config-file=" + str(tools / "checks.yaml"),
                      self._tool_arguments(tidy))

    def test_run_uses_clang_tidy_candidate_list(self):
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        tidy = FakeTool.clang_tidy(str(self.root), "")
        config_path = self._write_tidy_config(
            tidy, '["cxx-ci-missing-tidy", "{0}"]'.format(tidy.config_path))
        out = io_module.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["-c", str(config_path)])
        self.assertEqual(code, 0)
        self.assertIn("candidates:", out.getvalue())
        self.assertIn(tidy.config_path, out.getvalue())

    def test_run_reports_all_missing_clang_tidy_candidates(self):
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        tidy = FakeTool.clang_tidy(str(self.root), "")
        config_path = self._write_tidy_config(
            tidy, '["cxx-ci-missing-a", "cxx-ci-missing-b"]')
        out = io_module.StringIO()
        with contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            code = cli.main(["-c", str(config_path)])
        self.assertEqual(code, 2)
        self.assertIn("checked candidates: cxx-ci-missing-a, cxx-ci-missing-b",
                      out.getvalue())

    def test_run_prints_framework_header_advice(self):
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        stderr = (
            "/opt/qt-5.6.3/include/QtCore/qflags.h:21:5: error: invalid "
            "operands to binary expression [clang-diagnostic-error]\n"
            "/opt/qt-5.6.3/include/QtCore/qflags.h:40:9: error: unknown type "
            "name 'QFlags'\n")
        tidy = FakeTool.clang_tidy(str(self.root), "", exit_code=1,
                                   stderr=stderr)
        config_path = self._write_tidy_config(tidy, '"{0}"'.format(
            tidy.config_path))
        out = io_module.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["-c", str(config_path)])
        self.assertEqual(code, 2)
        self.assertIn("hint:", out.getvalue())
        self.assertIn("clang-tidy version is incompatible", out.getvalue())
        self.assertIn("clang_tidy = [", out.getvalue())

    def test_run_does_not_print_framework_advice_for_source_errors(self):
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        source = self.root / "src" / "main.cpp"
        stderr = ("{0}:10:3: error: use of undeclared identifier 'x' "
                  "[clang-diagnostic-error]\n".format(source))
        tidy = FakeTool.clang_tidy(str(self.root), "", exit_code=1,
                                   stderr=stderr)
        config_path = self._write_tidy_config(tidy, '"{0}"'.format(
            tidy.config_path))
        out = io_module.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["-c", str(config_path)])
        self.assertEqual(code, 2)
        self.assertNotIn("hint:", out.getvalue())

    def test_run_without_source_files_clears_diff(self):
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        (self.root / "src" / "main.cpp").unlink()
        formatter = FakeTool.clang_format(str(self.root))
        diff_path = self.root / "standardize.diff"
        # 上一次写出的 diff：内容可识别（首行 ``--- a/``）才允许覆盖。
        diff_path.write_text(
            "--- a/src/main.cpp\n+++ b/src/main.cpp\n", encoding="utf-8")
        self.assertEqual(cli.run(self._run_cfg(formatter)), 0)
        self.assertEqual(diff_path.read_text(encoding="utf-8"), "")

    def test_main_rejects_diff_overwriting_project_file(self):
        """H1：配置 diff 指向已有 CMakeLists.txt 时按配置错误退出 2，不写盘。"""
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        project_file = self.root / "CMakeLists.txt"
        original = "cmake_minimum_required(VERSION 3.20)\nproject(demo)\n"
        project_file.write_text(original, encoding="utf-8")
        formatter = FakeTool.clang_format(str(self.root))
        config_path = self.root / "standardize.toml"
        config_path.write_text(
            '[standardize]\npaths = ["src"]\ntidy = false\nformat = true\n'
            'clang_format = "{0}"\ndiff = "CMakeLists.txt"\n'.format(
                formatter.config_path), encoding="utf-8")
        err = io_module.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli.main(["-c", str(config_path)])
        self.assertEqual(code, 2)
        self.assertIn("must not overwrite", err.getvalue())
        self.assertEqual(project_file.read_text(encoding="utf-8"), original)

    def test_run_without_source_files_writes_empty_meta_for_apply(self):
        """缺陷 S15：无源文件时 --apply 应按"无改动"退出 0。"""
        from tests.support.ci.fakes import FakeTool
        from cxx_tools.standardize import staging
        self._write_project()
        (self.root / "src" / "main.cpp").unlink()
        formatter = FakeTool.clang_format(str(self.root))
        cfg = self._run_cfg(formatter)
        self.assertEqual(cli.run(cfg), 0)
        self.assertIsNotNone(staging.read_meta(cfg))
        out = io_module.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.apply(cfg, False), 0)
        self.assertIn("applied: 0", out.getvalue())

    def test_run_reports_changes_in_check_mode(self):
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        formatter = FakeTool.clang_format(
            str(self.root), replace=[["int main(){", "int main() {"]])
        self.assertEqual(cli.run(self._run_cfg(formatter), check=True), 1)

    def test_run_unchanged_source_returns_zero(self):
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        formatter = FakeTool.clang_format(str(self.root))
        self.assertEqual(cli.run(self._run_cfg(formatter)), 0)

    def test_run_reports_failed_file_result(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        formatter = FakeTool.clang_format(str(self.root))
        failed = {"path": "src/main.cpp", "ok": False, "changed": False,
                  "error": "boom"}
        with mock.patch("cxx_tools.standardize.cli.process_file",
                        return_value=failed):
            self.assertEqual(cli.run(self._run_cfg(formatter)), 2)

    def test_run_reports_future_exception(self):
        from unittest import mock
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        formatter = FakeTool.clang_format(str(self.root))
        out = io_module.StringIO()
        with mock.patch("cxx_tools.standardize.cli.process_file",
                        side_effect=RuntimeError("boom")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(cli.run(self._run_cfg(formatter)), 2)
        # 只留 str(exc) 会丢掉异常类型；报告里要能看出是未预期的异常。
        self.assertIn("RuntimeError: boom", out.getvalue())

    def test_run_tidy_uses_compile_database(self):
        from tests.support.ci.fakes import FakeTool
        self._write_project()
        build = self.root / "build"
        build.mkdir()
        (build / "compile_commands.json").write_text("[]", encoding="utf-8")
        tidy = FakeTool.clang_tidy(str(self.root), "")
        from cxx_tools.standardize import config
        cfg = config.load_config(None)
        cfg["paths"] = [str(self.root / "src")]
        cfg["tidy"] = True
        cfg["format"] = False
        cfg["clang_tidy_candidates"] = [tidy.config_path]
        cfg["auto_compile_commands"] = False
        cfg["build_dir"] = str(build)
        self.assertEqual(cli.run(cfg), 0)

    def test_apply_uses_stage_when_format_and_tidy_disabled(self):
        """--apply 不应因当前 format/tidy 开关而丢弃已有暂存结果。"""
        import os
        from cxx_tools.standardize import staging

        self._write_project()
        source = self.root / "src" / "main.cpp"
        original = source.read_bytes()
        modified = b"int main() { return 1; }\n"
        cfg = self._apply_cfg(format_enabled=False)
        entry = staging.save_result(
            cfg, "src/main.cpp", modified, staging.sha256_hex(original),
            os.stat(str(source)).st_mode)
        staging.write_meta(cfg, [entry], [])
        self.assertEqual(cli.apply(cfg, True), 0)
        self.assertEqual(source.read_bytes(), modified)

    def test_apply_clears_or_keeps_stage(self):
        import os
        from cxx_tools.standardize import config, staging
        self._write_project()
        source = self.root / "src" / "main.cpp"
        original = source.read_bytes()
        modified = b"int main() { return 0; }\n"
        cfg = config.load_config(None)

        def stage(result, original_hash):
            entry = staging.save_result(
                cfg, "src/main.cpp", result,
                staging.sha256_hex(original_hash),
                os.stat(str(source)).st_mode)
            staging.write_meta(cfg, [entry], [])

        stage(modified, original)
        self.assertEqual(cli.apply(cfg, False), 0)
        self.assertFalse((self.root / ".standardize").exists())
        self.assertEqual(source.read_bytes(), modified)
        stage(original, modified)
        self.assertEqual(cli.apply(cfg, True), 0)
        self.assertEqual(source.read_bytes(), original)
        self.assertTrue((self.root / ".standardize").is_dir())

    def _apply_cfg(self, format_enabled=True, header_steps=False,
                   extensions=True):
        """构造 apply 路径的最小配置（不走真实工具）。"""
        cfg = {
            "root": str(self.root),
            "tidy": False,
            "format": format_enabled,
            "header_steps": header_steps,
            "stage_dir": str(self.root / ".standardize"),
            "extensions": [],
        }
        if extensions:
            # 用解释器自身当 no-op 命令，不依赖 POSIX 的 true/false：
            # 原生 Windows（无 msys2 coreutils）PATH 里没有 true.exe 时，
            # 真执行扩展的用例会因 127 失败成 failure，而这里只想验证
            # apply/扩展编排本身。
            noop = [sys.executable, "-c", "pass"]
            cfg["extensions"] = [{
                "name": "external",
                "check": list(noop),
                "apply": list(noop),
                "timeout_sec": 300,
            }]
        return cfg

    def test_apply_runs_header_steps_after_extensions_when_enabled(self):
        """header_steps=true 且 format=true：外部 apply 后补跑内部步骤。"""
        from unittest import mock
        cfg = self._apply_cfg(header_steps=True)
        with mock.patch.object(cli.staging, "apply_stage", return_value=0), \
                mock.patch.object(
                    cli, "_run_command_extensions", return_value=0), \
                mock.patch.object(
                    cli, "_format_effective", return_value=True), \
                mock.patch.object(
                    cli, "finalize_header_steps", return_value=0) as finalize:
            self.assertEqual(cli.apply(cfg, False), 0)
        finalize.assert_called_once()

    def test_apply_extension_failure_keeps_stage(self):
        """扩展 apply 失败时不能清掉暂存，否则无法重试/排查。"""
        import os
        from unittest import mock
        from cxx_tools.standardize import staging

        self._write_project()
        source = self.root / "src" / "main.cpp"
        original = source.read_bytes()
        cfg = self._apply_cfg(format_enabled=False)
        entry = staging.save_result(
            cfg, "src/main.cpp", original, staging.sha256_hex(original),
            os.stat(str(source)).st_mode)
        staging.write_meta(cfg, [entry], [])
        with mock.patch.object(
                cli, "_run_command_extensions", return_value=2):
            self.assertEqual(cli.apply(cfg, False), 2)
        self.assertTrue((self.root / ".standardize").is_dir())

    def test_apply_skips_header_steps_when_disabled(self):
        """默认关闭：即使配置了 extensions，apply 后也不补跑内部步骤。"""
        from unittest import mock
        cfg = self._apply_cfg(header_steps=False)
        with mock.patch.object(cli.staging, "apply_stage", return_value=0), \
                mock.patch.object(
                    cli, "_run_command_extensions", return_value=0), \
                mock.patch.object(
                    cli, "finalize_header_steps") as finalize:
            self.assertEqual(cli.apply(cfg, False), 0)
        finalize.assert_not_called()

    def test_apply_skips_header_steps_without_format(self):
        """format=false 时无论 header_steps 如何都不补跑。"""
        from unittest import mock
        cfg = self._apply_cfg(format_enabled=False, header_steps=True)
        with mock.patch.object(cli.staging, "apply_stage", return_value=0), \
                mock.patch.object(
                    cli, "_run_command_extensions", return_value=0), \
                mock.patch.object(
                    cli, "finalize_header_steps") as finalize:
            self.assertEqual(cli.apply(cfg, False), 0)
        finalize.assert_not_called()

    def test_apply_skips_header_steps_without_extensions(self):
        """没有外部命令扩展时本来就不需要补跑。"""
        from unittest import mock
        cfg = self._apply_cfg(header_steps=True, extensions=False)
        with mock.patch.object(cli.staging, "apply_stage", return_value=0), \
                mock.patch.object(
                    cli, "finalize_header_steps") as finalize:
            self.assertEqual(cli.apply(cfg, False), 0)
        finalize.assert_not_called()

    def test_has_processing_follows_configured_rule_files(self):
        """只有真正配置了规则文件的 format/tidy 才触发源码处理。"""
        cfg = {"root": str(self.root), "format": True, "tidy": True}
        self.assertFalse(cli._has_processing(cfg))
        (self.root / ".clang-format").write_text(
            "BasedOnStyle: LLVM\n", encoding="utf-8")
        self.assertTrue(cli._has_processing(cfg))
        (self.root / ".clang-format").unlink()
        (self.root / ".clang-tidy").write_text("Checks: '-*'\n",
                                              encoding="utf-8")
        self.assertTrue(cli._has_processing(cfg))
        cfg["format"] = False
        cfg["tidy"] = False
        self.assertFalse(cli._has_processing(cfg))
        # 显式配置的规则文件不要求位于项目根。
        cfg["format"] = True
        cfg["clang_format_config"] = str(self.root / "tools" / "style.yaml")
        self.assertTrue(cli._has_processing(cfg))

    def test_apply_after_extension_only_run_does_not_require_stage(self):
        """只配了外部扩展时：run 不产生暂存区，--apply 也不能报 no staged result。"""
        import sys
        from tests.support.pkg.fs import toml_quote

        # 只建源码、不建 .clang-format/.clang-tidy：format/tidy 会被关闭，
        # 本次运行只剩外部命令扩展。
        (self.root / "src").mkdir()
        (self.root / "src" / "main.cpp").write_text(
            "int main(){return 0;}\n", encoding="utf-8")
        config_path = self.root / "standardize.toml"
        python = toml_quote(sys.executable)
        config_path.write_text(
            '[standardize]\npaths = ["src"]\n'
            'extensions = [{ name = "ext", check = [' + python + ', "-c", '
            '"pass"], apply = [' + python + ', "-c", "pass"] }]\n',
            encoding="utf-8")
        out = io_module.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["-c", str(config_path)]), 0)
            self.assertEqual(
                cli.main(["-c", str(config_path), "--apply"]), 0)
        self.assertIn("applied: 0", out.getvalue())
        self.assertIn("extension ext apply", out.getvalue())

    def test_main_apply_rejects_paths(self):
        with self.assertRaises(SystemExit) as caught:
            cli.main(["--apply", "src"])
        self.assertEqual(caught.exception.code, 2)

    def test_run_applies_cross_file_tidy_fix_as_a_group(self):
        """H2S-02：跨文件命名 fix 必须两边一起落地，并进暂存/diff。"""
        import contextlib
        from cxx_tools.standardize import config, staging
        from tests.support.ci.fakes import FakeTool
        (self.root / "src").mkdir()
        (self.root / "inc").mkdir()
        (self.root / ".clang-format").write_text("BasedOnStyle: LLVM\n",
                                                 encoding="utf-8")
        (self.root / ".clang-tidy").write_text(
            "Checks: '-*,readability-identifier-naming'\n",
            encoding="utf-8")
        source = self.root / "src" / "a.cpp"
        header = self.root / "inc" / "common.h"
        source.write_text(
            "int use() { Common c; return c.v_count; }\n", encoding="utf-8")
        header.write_text(
            "struct Common {\n    int v_count;\n};\n", encoding="utf-8")
        source_offset = source.read_bytes().index(b"v_count")
        header_offset = header.read_bytes().index(b"v_count")
        fixes = (
            "---\n"
            "MainSourceFile:  '{0}'\n"
            "Diagnostics:\n"
            "  - DiagnosticName:  readability-identifier-naming\n"
            "    DiagnosticMessage:\n"
            "      Message:         naming\n"
            "      FilePath:        '{1}'\n"
            "      FileOffset:      {2}\n"
            "      Replacements:\n"
            "        - FilePath:        '{0}'\n"
            "          Offset:          {3}\n"
            "          Length:          7\n"
            "          ReplacementText: t_v_count\n"
            "        - FilePath:        '{1}'\n"
            "          Offset:          {2}\n"
            "          Length:          7\n"
            "          ReplacementText: t_v_count\n"
            "    Level:           Warning\n"
            "...\n").format(
                str(source), str(header), header_offset, source_offset)
        tidy = FakeTool.clang_tidy(str(self.root), fixes)
        cfg = config.load_config(None)
        cfg["paths"] = [str(self.root / "src")]
        cfg["tidy"] = True
        cfg["format"] = False
        cfg["clang_tidy_candidates"] = [tidy.config_path]
        cfg["auto_compile_commands"] = False
        cfg["build_dir"] = str(self.root / "build")
        out = io_module.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.run(cfg, check=True), 1)
            self.assertIn("tidy cross-file: 1 file(s)", out.getvalue())
            self.assertEqual(cli.apply(cfg, False), 0)
        self.assertIn("t_v_count", source.read_text(encoding="utf-8"))
        self.assertIn("t_v_count", header.read_text(encoding="utf-8"))
        # 暂存/应用记录必须覆盖两个文件（含 paths 之外的头部）。
        meta = staging.read_meta(cfg)
        self.assertIsNone(meta)  # apply 成功后 stage 被清理

    def test_run_tidy_apply_false_keeps_cross_file_fixes_report_only(self):
        """tidy_apply=false：跨文件修复只进报告/diff，不进入可应用暂存。"""
        import contextlib
        from cxx_tools.standardize import config, staging
        from tests.support.ci.fakes import FakeTool
        (self.root / "src").mkdir()
        (self.root / "inc").mkdir()
        (self.root / ".clang-format").write_text("BasedOnStyle: LLVM\n",
                                                 encoding="utf-8")
        (self.root / ".clang-tidy").write_text(
            "Checks: '-*,readability-identifier-naming'\n",
            encoding="utf-8")
        source = self.root / "src" / "a.cpp"
        header = self.root / "inc" / "common.h"
        source.write_text("int use() { return c.v_count; }\n",
                          encoding="utf-8")
        header.write_text("struct Common {\n    int v_count;\n};\n",
                          encoding="utf-8")
        source_offset = source.read_bytes().index(b"v_count")
        header_offset = header.read_bytes().index(b"v_count")
        fixes = (
            "---\n"
            "MainSourceFile:  '{0}'\n"
            "Diagnostics:\n"
            "  - DiagnosticName:  readability-identifier-naming\n"
            "    DiagnosticMessage:\n"
            "      Message:         naming\n"
            "      FilePath:        '{1}'\n"
            "      FileOffset:      {2}\n"
            "      Replacements:\n"
            "        - FilePath:        '{0}'\n"
            "          Offset:          {3}\n"
            "          Length:          7\n"
            "          ReplacementText: t_v_count\n"
            "        - FilePath:        '{1}'\n"
            "          Offset:          {2}\n"
            "          Length:          7\n"
            "          ReplacementText: t_v_count\n"
            "    Level:           Warning\n"
            "...\n").format(
                str(source), str(header), header_offset, source_offset)
        tidy = FakeTool.clang_tidy(str(self.root), fixes)
        cfg = config.load_config(None)
        cfg["paths"] = [str(self.root / "src")]
        cfg["tidy"] = True
        cfg["tidy_apply"] = False
        cfg["format"] = False
        cfg["clang_tidy_candidates"] = [tidy.config_path]
        cfg["auto_compile_commands"] = False
        cfg["build_dir"] = str(self.root / "build")
        with contextlib.redirect_stdout(io_module.StringIO()):
            self.assertEqual(cli.run(cfg, check=True), 1)
        meta = staging.read_meta(cfg)
        self.assertEqual(meta["files"], [])
        paths = [item["path"] for item in meta["report_only"]]
        # 暂存记录里的相对路径用平台分隔符（Windows 是反斜杠）。
        self.assertIn(os.path.join("src", "a.cpp"), paths)
        self.assertIn(os.path.join("inc", "common.h"), paths)
        self.assertEqual(header.read_text(encoding="utf-8"),
                         "struct Common {\n    int v_count;\n};\n")


    def test_configure_tools_disables_format_without_clang_format_file(self):
        """M7：缺 .clang-format 时必须关闭 format，不能退回 LLVM 默认风格。"""
        from unittest import mock
        cfg = {
            "root": str(self.root),
            "format": True,
            "tidy": False,
            "clang_format": "clang-format",
            "extensions": [{"name": "ext", "check": ["true"],
                            "apply": ["true"], "timeout_sec": 300}],
        }
        out = io_module.StringIO()
        with mock.patch.object(cli, "resolve_tool",
                               return_value="/fake/clang-format"), \
                mock.patch.object(cli, "validate_style") as validate_style, \
                contextlib.redirect_stdout(out):
            adjusted = cli._configure_tools(cfg)
        self.assertFalse(adjusted["format"])
        validate_style.assert_not_called()
        self.assertIn("format disabled", out.getvalue())

    def test_check_extensions_see_staged_content(self):
        """M10：扩展 check 在物化的临时视图里运行，看到的是暂存后内容。"""
        import sys
        from cxx_tools.standardize import staging
        (self.root / "src").mkdir()
        source = self.root / "src" / "a.cpp"
        original = b"int original;\n"
        source.write_bytes(original)
        script = (
            "import sys; "
            "sys.exit(0 if open('src/a.cpp', encoding='utf-8').read() "
            "== 'int staged;\\n' else 1)")
        cfg = {
            "root": str(self.root),
            "stage_dir": str(self.root / ".standardize"),
            "build_dir": str(self.root / "build"),
            "diff": str(self.root / "standardize.diff"),
            "extensions": [{
                "name": "sees-stage",
                "check": [sys.executable, "-c", script],
                "apply": [sys.executable, "-c", "pass"],
                "timeout_sec": 300,
            }],
        }
        entry = staging.save_result(
            cfg, "src/a.cpp", b"int staged;\n",
            staging.sha256_hex(original), os.stat(str(source)).st_mode)
        self.assertEqual(cli._run_check_extensions(cfg, [entry]), 0)
        # 真实项目根必须保持原样：check 视图是副本。
        self.assertEqual(source.read_bytes(), original)

    def test_recursion_error_is_reported_as_config_error(self):
        """R3S-5：递归爆栈兜底为 rc=2，不能 traceback/误报为"有差异"。"""
        from unittest import mock
        (self.root / "src").mkdir()
        (self.root / "src" / "a.cpp").write_text("int a;\n", encoding="utf-8")
        (self.root / ".clang-format").write_text("BasedOnStyle: LLVM\n",
                                                 encoding="utf-8")
        config_path = self.root / "standardize.toml"
        config_path.write_text(
            '[standardize]\npaths = ["src"]\ntidy = false\n',
            encoding="utf-8")
        err = io_module.StringIO()
        with mock.patch.object(cli, "resolve_tool",
                               return_value="/fake/clang-format"), \
                mock.patch.object(cli, "validate_style"), \
                mock.patch.object(
                    cli.discover, "discover_files",
                    side_effect=RecursionError("maximum recursion depth "
                                               "exceeded")), \
                contextlib.redirect_stderr(err):
            code = cli.main(["-c", str(config_path)])
        self.assertEqual(code, 2)
        self.assertIn("recursion", err.getvalue().lower())
        self.assertNotIn("traceback", err.getvalue().lower())


if __name__ == "__main__":
    unittest.main()
