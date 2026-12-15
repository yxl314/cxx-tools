# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.cpd`` 的单元测试（run_command/which 全部用替身）。

覆盖：XML 结构化解析与文本锚定回退、无重复/单组/多组、排序、摘要与报告、
命令失败、无输入、输出格式变化，以及缺 pmd/java 的降级路径。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cxx_tools.audit.checks.cpd import (_parse_text_report, _parse_xml_report,
                                        pmd_major_version, run_cpd)
from cxx_tools.common.process import CommandResult
from tests.support.audit.project import load_config_text, prepare_project
from tests.support.audit.project import temp_project, write_text

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
[compat]
[asan]
[debug]

[cpd]
dirs = ["src"]
report = "reports/cpd.txt"
"""

PMD = "/fake/pmd"


def _xml(body="", *, version=True):
    """构造 PMD 7 风格（默认带命名空间）的 XML 报告。

    Args:
        body (str): 根节点内部的 XML 片段。
        version (bool): 是否写 ``version`` 属性；False 时模拟不带该属性的旧版报告。

    Returns:
        str: XML 报告文本。
    """
    attrs = ' xmlns="https://pmd-code.org/schema/cpd-report"'
    if version:
        attrs += ' version="1.0.0"'
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            "<pmd-cpd{0}>{1}</pmd-cpd>\n".format(attrs, body))


def _listed_files(*paths):
    """构造 XML 根节点下的"被分析文件"清单（PMD 7 报告 schema）。

    Args:
        *paths (str): 文件路径。

    Returns:
        str: ``<file>`` 元素串。
    """
    return "".join('<file path="{0}" totalNumberOfTokens="10"/>'.format(path)
                   for path in paths)


def _duplication(lines, tokens, occurrences):
    """构造 XML 的一个 ``<duplication>`` 元素。

    Args:
        lines (int): 行数。
        tokens (int): token 数。
        occurrences (list[tuple[str, int]]): (文件, 起始行) 列表。

    Returns:
        str: XML 片段。
    """
    files = "".join('<file path="{0}" line="{1}"/>'.format(path, line)
                    for path, line in occurrences)
    return '<duplication lines="{0}" tokens="{1}">{2}</duplication>'.format(
        lines, tokens, files)


def _text_group(lines, tokens, occurrences):
    """构造 PMD 文本渲染器的一段重复组输出。

    Args:
        lines (int): 行数。
        tokens (int): token 数。
        occurrences (list[tuple[str, int]]): (文件, 起始行) 列表。

    Returns:
        str: 文本片段。
    """
    body = ["Found a {0} line ({1} tokens) duplication in the following "
            "files: ".format(lines, tokens)]
    body.extend("Starting at line {0} of {1}".format(line, path)
                for path, line in occurrences)
    return "\n".join(body) + "\n"


def _run(root, output, returncode=0, *, body=BASE, stderr=""):
    """用替身命令运行一次 CPD 检查。

    Args:
        root (Path): 临时项目根目录。
        output (str): 假 PMD 的 stdout。
        returncode (int): 假 PMD 的退出码。
        body (str): 配置文本。
        stderr (str): 假 PMD 的 stderr。

    Returns:
        CheckResult: 检查结果。
    """
    cfg = load_config_text(root, body)
    command = CommandResult(["pmd"], returncode, output, stderr, 0.0)
    with mock.patch("cxx_tools.audit.checks.cpd.which", return_value=PMD), \
         mock.patch("cxx_tools.audit.checks.cpd.run_command",
                    return_value=command):
        return run_cpd(cfg)


def _details(result):
    """解析 CheckResult.details 里的结构化 JSON。

    Args:
        result (CheckResult): 检查结果。

    Returns:
        dict: 结构化结果。
    """
    return json.loads(result.details)


def _report(root):
    """读取 CPD 报告文本。

    Args:
        root (Path): 项目根目录。

    Returns:
        str: 报告内容。
    """
    return (root / "reports" / "cpd.txt").read_text(encoding="utf-8")


class TestCpdTooling(unittest.TestCase):
    """工具探测、前置校验与传给 pmd 的 argv 契约。"""

    def test_run_cpd_missing_pmd_returns_skipped(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which", return_value=None):
                result = run_cpd(cfg)
        self.assertTrue(result.skipped)
        self.assertFalse(result.ok)

    def test_run_cpd_windows_bat_without_java_returns_skipped(self):
        def fake_which(name):
            """pmd.bat 存在但 java 缺失。"""
            return r"C:\pmd\bin\pmd.BAT" if name == "pmd" else None

        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            side_effect=fake_which):
                result = run_cpd(cfg)
        self.assertTrue(result.skipped)

    def test_run_cpd_windows_native_pmd_needs_no_java(self):
        def fake_which(name):
            """原生 pmd.exe 存在、java 缺失。"""
            return r"C:\pmd\bin\pmd.exe" if name == "pmd" else None

        with tempfile.TemporaryDirectory() as tmp, mock.patch(
                "cxx_tools.common.host.is_windows", return_value=True):
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            side_effect=fake_which), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            return_value=CommandResult(
                                ["pmd"], 0,
                                _xml(_listed_files("src/a.cpp")), "", 0.0)):
                result = run_cpd(cfg)
        self.assertFalse(result.skipped)
        self.assertTrue(result.ok)

    def test_run_cpd_skipped_does_not_write_report_or_overwrite_cmakelists(self):
        """NA-1 残留绕过：SKIPPED 不写报告，不能把 report 指向的项目文件覆盖掉。"""
        with temp_project() as root:
            original = (root / "CMakeLists.txt").read_text(encoding="utf-8")
            cfg = load_config_text(
                root,
                BASE.replace('report = "reports/cpd.txt"',
                             'report = "CMakeLists.txt"'))
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value=None):
                result = run_cpd(cfg)
            self.assertTrue(result.skipped)
            self.assertEqual(
                original,
                (root / "CMakeLists.txt").read_text(encoding="utf-8"))
            self.assertFalse((root / "reports" / "cpd.txt").is_file())

    def test_run_cpd_pmd_disappears_after_precheck_returns_skipped(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            side_effect=[PMD, None]):
                result = run_cpd(cfg)
        self.assertTrue(result.skipped)

    def test_run_cpd_empty_source_dir_returns_failure_and_report(self):
        with temp_project() as root:
            (root / "src" / "a.cpp").unlink()
            result = _run(root, "")
            report_exists = (root / "reports" / "cpd.txt").is_file()
        self.assertFalse(result.ok)
        self.assertFalse(result.skipped)
        self.assertTrue(report_exists)
        self.assertIn("没有可分析文件", result.summary)

    def test_run_cpd_requests_structured_xml_output(self):
        # 结构化输出是解析契约：必须请求 -f xml（PMD 7 路径）。
        with temp_project() as root:
            commands = []

            def fake_run(command, **kwargs):
                """记录 argv 后返回普通文本。"""
                commands.append(list(command))
                return CommandResult(command, 0, "No duplicates found.\n", "", 0.0)

            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value=PMD), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            side_effect=fake_run):
                run_cpd(cfg)
        cmd = commands[-1]
        self.assertIn("-f", cmd)
        self.assertEqual(cmd[cmd.index("-f") + 1], "xml")
        self.assertIn("--no-fail-on-violation", cmd)

    def test_run_cpd_glob_excludes_expand_to_matched_paths(self):
        with temp_project() as root:
            write_text(root / "src" / "skip" / "x.cpp", "int x;\n")
            body = BASE.replace(
                '[cpd]\ndirs = ["src"]\n',
                '[cpd]\ndirs = ["src"]\n'
                'excludes = ["src/skip/*.cpp"]\n')
            commands = []

            def fake_run(command, **kwargs):
                """记录 argv 后返回无重复标记。"""
                commands.append(list(command))
                return CommandResult(command, 0, "No duplicates found.\n", "", 0.0)

            cfg = load_config_text(root, body)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value=PMD), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            side_effect=fake_run):
                result = run_cpd(cfg)
        excluded = [item for item in commands[-1]
                    if item.startswith("--exclude=")]
        self.assertEqual(len(excluded), 1)
        self.assertTrue(excluded[0].endswith("x.cpp"))
        self.assertTrue(result.ok)

    def test_run_cpd_ignore_flags_and_excludes_are_passed(self):
        # 传给 pmd 的 argv 是外部工具调用契约（忽略标识符/字面量、排除路径）。
        with temp_project() as root:
            body = BASE.replace(
                '[cpd]\ndirs = ["src"]\n',
                '[cpd]\ndirs = ["src"]\n'
                'ignore_identifiers = true\nignore_literals = true\n'
                'excludes = ["src/skip"]\n')
            commands = []

            def fake_run(command, **kwargs):
                """记录 argv 后返回无重复标记。"""
                commands.append(list(command))
                return CommandResult(command, 0, "No duplicates found.\n", "", 0.0)

            cfg = load_config_text(root, body)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value=PMD), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            side_effect=fake_run):
                result = run_cpd(cfg)
        cmd = commands[-1]
        self.assertIn("--ignore-identifiers", cmd)
        self.assertIn("--ignore-literals", cmd)
        self.assertTrue(any(item.startswith("--exclude=") for item in cmd))
        self.assertTrue(result.ok)


_PMD7_VERSION_OUTPUT = "\n  PMD 7.29.0 (47b3135b, 2026-10-30T08:20:47Z)\n"
_PMD6_VERSION_FAIL = CommandResult(
    ["pmd", "--version"], 1, "",
    "--version is NOT a valid application name, valid options are: pmd, cpd\n",
    0.0)
_PMD6_HELP_OUTPUT = (
    "Usage: cpd [options]\n  Options:\n"
    "    --language\n    --format\n")


def _versioned_run(commands, output="No duplicates found.\n",
                   *, major=7, returncode=0):
    """构造按 PMD 版本应答的假 run_command。

    Args:
        commands (list): 调用记录列表。
        output (str): 假 PMD 的正式运行输出。
        major (int): 模拟的 PMD 主版本。
        returncode (int): 正式运行的退出码。

    Returns:
        callable: 可传给 mock.patch 的 side_effect。
    """
    def fake_run(command, **kwargs):
        """按命令形态返回版本探测或正式运行结果。"""
        commands.append(list(command))
        tail = list(command[1:])
        if tail == ["--version"]:
            if major >= 7:
                return CommandResult(command, 0, _PMD7_VERSION_OUTPUT, "", 0.0)
            return _PMD6_VERSION_FAIL
        if tail[:2] == ["cpd", "--help"]:
            if major >= 7:
                return CommandResult(
                    command, 0,
                    "Usage: pmd cpd [-Dh] [--ignore-annotations]\n", "", 0.0)
            return CommandResult(command, 0, _PMD6_HELP_OUTPUT, "", 0.0)
        return CommandResult(command, returncode, output, "", 0.0)
    return fake_run


class TestPmdVersionProbe(unittest.TestCase):
    """``pmd_major_version`` 的探测顺序与兜底（不依赖真实 6.55 二进制）。"""

    def _probe(self, version_result, help_result=None):
        """用假 run_command 执行一次版本探测。"""
        results = [version_result]
        if help_result is not None:
            results.append(help_result)
        with mock.patch("cxx_tools.audit.checks.cpd.run_command",
                        side_effect=results):
            return pmd_major_version(PMD, timeout=5)

    def test_pmd7_version_output(self):
        result = CommandResult([PMD, "--version"], 0,
                               _PMD7_VERSION_OUTPUT, "", 0.0)
        self.assertEqual(self._probe(result), 7)

    def test_pmd6_help_usage_line_detected_after_version_failure(self):
        self.assertEqual(
            self._probe(
                _PMD6_VERSION_FAIL,
                CommandResult([PMD, "cpd", "--help"], 0,
                             _PMD6_HELP_OUTPUT, "", 0.0)),
            6)

    def test_pmd7_help_usage_line_detected_after_version_failure(self):
        self.assertEqual(
            self._probe(
                CommandResult([PMD, "--version"], 1, "", "boom", 0.0),
                CommandResult([PMD, "cpd", "--help"], 0,
                             "Usage: pmd cpd [-Dh] [options]\n", "", 0.0)),
            7)

    def test_unrecognized_output_returns_none(self):
        self.assertIsNone(
            self._probe(
                CommandResult([PMD, "--version"], 1, "", "boom", 0.0),
                CommandResult([PMD, "cpd", "--help"], 0, "unknown\n", "", 0.0)))


class TestCpdPmdVersionCompat(unittest.TestCase):
    """PMD 6.x/7.x 命令行兼容（bug-hunt A-2）。"""

    def _run(self, root, body, commands, *, major=7, output="No duplicates found.\n",
             returncode=0):
        """用按版本应答的假 PMD 运行一次 CPD。"""
        cfg = load_config_text(root, body)
        with mock.patch("cxx_tools.audit.checks.cpd.which",
                        return_value=PMD), \
             mock.patch("cxx_tools.audit.checks.cpd.run_command",
                        side_effect=_versioned_run(
                            commands, output, major=major,
                            returncode=returncode)):
            return run_cpd(cfg)

    def test_pmd7_keeps_short_options_and_no_fail_flag(self):
        with temp_project() as root:
            commands = []
            result = self._run(root, BASE, commands, major=7)
        cmd = commands[-1]
        self.assertEqual(cmd[:3], [PMD, "cpd", "-l"])
        self.assertIn("-f", cmd)
        self.assertIn("--no-fail-on-violation", cmd)
        self.assertTrue(result.ok)

    def test_pmd6_uses_long_options_and_no_no_fail_flag(self):
        with temp_project() as root:
            commands = []
            result = self._run(root, BASE, commands, major=6)
        cmd = commands[-1]
        self.assertIn("--language", cmd)
        self.assertIn("--format", cmd)
        self.assertEqual(cmd[cmd.index("--format") + 1], "xml")
        # 6.x 没有 -l/-f 短选项与 --no-fail-on-violation。
        self.assertNotIn("-l", cmd)
        self.assertNotIn("-f", cmd)
        self.assertNotIn("--no-fail-on-violation", cmd)
        self.assertTrue(result.ok)

    def test_pmd6_exclude_uses_separate_value_form(self):
        with temp_project() as root:
            write_text(root / "src" / "skip" / "x.cpp", "int x;\n")
            body = BASE.replace(
                '[cpd]\ndirs = ["src"]\n',
                '[cpd]\ndirs = ["src"]\n'
                'excludes = ["src/skip"]\n')
            commands = []
            result = self._run(root, body, commands, major=6)
        cmd = commands[-1]
        # 6.55 不接受 --exclude=<path>，必须空格分隔。
        self.assertNotIn("-l", cmd)
        self.assertTrue(any(item == "--exclude" for item in cmd))
        excluded = cmd[cmd.index("--exclude") + 1]
        self.assertTrue(excluded.replace("\\", "/").endswith("skip"))
        self.assertTrue(result.ok)

    def test_pmd6_violation_exit_is_recognized(self):
        with temp_project() as root:
            commands = []
            output = _xml(
                _listed_files("src/a.cpp", "src/b.cpp")
                + _duplication(5, 20, [("src/a.cpp", 3), ("src/b.cpp", 9)]))
            result = self._run(root, BASE, commands, major=6,
                               output=output, returncode=4)
        self.assertFalse(result.ok)
        self.assertIn("重复组=1", result.summary)
        self.assertNotIn("命令失败", result.summary)

    def test_unknown_version_defaults_to_new_command(self):
        # 无法识别版本时保持原有 PMD 7 行为（探测输出不匹配任何版本标记）。
        with temp_project() as root:
            commands = []

            def fake_run(command, **kwargs):
                commands.append(list(command))
                return CommandResult(command, 0, "No duplicates found.\n", "", 0.0)

            cfg = load_config_text(root, BASE)
            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value=PMD), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            side_effect=fake_run):
                run_cpd(cfg)
        cmd = commands[-1]
        self.assertIn("-l", cmd)
        self.assertIn("--no-fail-on-violation", cmd)

    def test_pmd6_dir_option_matches_upstream_documented_form(self):
        # 上游 6.55 文档：--dir/-d、--language、--format 都是合法选项，
        # 发现重复退出码 4。锁住 legacy 命令构造（不依赖 6.55 二进制）。
        with temp_project() as root:
            commands = []
            result = self._run(root, BASE, commands, major=6)
        cmd = commands[-1]
        self.assertIn("-d", cmd)
        self.assertEqual(
            cmd[cmd.index("-d") + 1],
            ",".join(str((root / name).resolve()) for name in ["src"]))
        self.assertIn("--language", cmd)
        self.assertEqual(cmd[cmd.index("--language") + 1], "cpp")
        self.assertIn("--minimum-tokens", cmd)
        self.assertEqual(cmd[cmd.index("--minimum-tokens") + 1], "70")
        self.assertIn("--format", cmd)
        self.assertEqual(cmd[cmd.index("--format") + 1], "xml")
        self.assertNotIn("--no-fail-on-violation", cmd)
        self.assertTrue(result.ok)

    def test_pmd_version_probe_falls_back_to_cpd_help(self):
        # pmd --version 在 6.x 启动脚本上失败 → 用 pmd cpd --help 的用法行
        # 判定 6.x，再按 legacy 构造命令。
        with temp_project() as root:
            commands = []
            result = self._run(root, BASE, commands, major=6)
        self.assertEqual(commands[0][1:], ["--version"])
        self.assertEqual(commands[1][1:3], ["cpd", "--help"])
        self.assertIn("--language", commands[-1])
        self.assertTrue(result.ok)

    def test_cpd_commands_use_project_timeout(self):
        with temp_project() as root:
            body = BASE.replace(
                'build_system = "cmake"',
                'build_system = "cmake"\ntimeout_sec = 30')
            cfg = load_config_text(root, body)
            timeouts = []

            def fake_run(command, **kwargs):
                timeouts.append(kwargs.get("timeout"))
                if list(command[1:]) == ["--version"]:
                    return CommandResult(command, 0, _PMD7_VERSION_OUTPUT, "", 0.0)
                return CommandResult(command, 0, "No duplicates found.\n", "", 0.0)

            with mock.patch("cxx_tools.audit.checks.cpd.which",
                            return_value=PMD), \
                 mock.patch("cxx_tools.audit.checks.cpd.run_command",
                            side_effect=fake_run):
                run_cpd(cfg)
        # 版本探测与正式运行都必须受 timeout_sec 约束。
        self.assertGreaterEqual(len(timeouts), 2)
        self.assertTrue(all(item == 30 for item in timeouts), timeouts)


class TestCpdStructuredResult(unittest.TestCase):
    """XML 结构化解析、摘要、报告与排序。"""

    def test_xml_single_group_is_reported(self):
        with temp_project() as root:
            output = _xml(
                _listed_files("src/a.cpp", "src/b.cpp")
                + _duplication(5, 20, [("src/a.cpp", 3), ("src/b.cpp", 9)]))
            result = _run(root, output)
            report = _report(root)
        self.assertFalse(result.ok)
        self.assertIn("重复组=1", result.summary)
        self.assertIn("20 tokens / 5 行", result.summary)
        self.assertIn("涉及文件=2", result.summary)
        data = _details(result)
        self.assertTrue(data["duplicate"])
        self.assertEqual(data["parse_mode"], "xml")
        self.assertEqual(data["duplicate_groups"], 1)
        self.assertEqual(data["max_tokens"], 20)
        self.assertEqual(data["max_lines"], 5)
        self.assertEqual(data["groups"][0]["occurrences"],
                         [{"file": "src/a.cpp", "start_line": 3},
                          {"file": "src/b.cpp", "start_line": 9}])
        # 报告包含摘要、排序后的组与 occurrences，以及原始输出附录。
        self.assertIn("## 摘要", report)
        self.assertIn("### 1. 20 tokens / 5 行", report)
        self.assertIn("- src/a.cpp:3", report)
        self.assertIn("- src/b.cpp:9", report)
        self.assertIn("## 附录：原始 PMD 输出", report)
        self.assertIn("<pmd-cpd", report)

    def test_xml_root_file_list_is_not_treated_as_occurrences(self):
        # PMD 7 报告根下的 <file> 是被分析文件清单，不能混进重复组 occurrences。
        with temp_project() as root:
            output = _xml(
                _listed_files("src/a.cpp", "src/b.cpp", "src/c.cpp")
                + _duplication(3, 10, [("src/a.cpp", 1), ("src/b.cpp", 2)]))
            data = _details(_run(root, output))
        self.assertEqual(len(data["groups"][0]["occurrences"]), 2)
        self.assertEqual(data["analyzed_files"], 3)

    def test_xml_multiple_groups_sorted_by_tokens_then_lines(self):
        with temp_project() as root:
            output = _xml(
                _listed_files("src/a.cpp", "src/b.cpp", "src/c.cpp")
                + _duplication(2, 10, [("src/c.cpp", 1), ("src/b.cpp", 5)])
                + _duplication(9, 50, [("src/b.cpp", 1), ("src/a.cpp", 4)])
                + _duplication(4, 10, [("src/a.cpp", 9), ("src/c.cpp", 2)]))
            result = _run(root, output)
            report = _report(root)
            commands = [line for line in report.splitlines()
                        if line.startswith("### ")]
        self.assertFalse(result.ok)
        self.assertEqual(len(_details(result)["groups"]), 3)
        # tokens 降序；同 tokens 时 lines 降序。
        self.assertEqual(commands, [
            "### 1. 50 tokens / 9 行",
            "### 2. 10 tokens / 4 行",
            "### 3. 10 tokens / 2 行",
        ])
        self.assertIn("重复组=3", result.summary)
        self.assertIn("最大=50 tokens / 9 行", result.summary)
        self.assertIn("涉及文件=3", result.summary)

    def test_xml_tie_break_uses_file_then_start_line(self):
        with temp_project() as root:
            output = _xml(
                _duplication(3, 15, [("src/b.cpp", 1), ("src/c.cpp", 2)])
                + _duplication(3, 15, [("src/a.cpp", 4), ("src/c.cpp", 1)]))
            groups = _details(_run(root, output))["groups"]
        first_files = [group["occurrences"][0]["file"] for group in groups]
        self.assertEqual(first_files, ["src/a.cpp", "src/b.cpp"])

    def test_xml_no_duplicates_passes(self):
        with temp_project() as root:
            output = _xml(_listed_files("src/a.cpp"))
            result = _run(root, output)
            report = _report(root)
        self.assertTrue(result.ok)
        self.assertFalse(result.skipped)
        self.assertIn("重复组=0", result.summary)
        self.assertIn("无重复代码", result.summary)
        data = _details(result)
        self.assertFalse(data["duplicate"])
        self.assertEqual(data["groups"], [])
        self.assertIn("## 附录：原始 PMD 输出", report)

    def test_xml_zero_analyzed_files_is_undetermined(self):
        # PMD 7 报告根下有文件清单且为 0，说明 PMD 没有分析任何文件。
        with temp_project() as root:
            result = _run(root, _xml(""))
        self.assertFalse(result.ok)
        self.assertIn("未分析任何文件", result.summary)
        self.assertIn("未判定", result.summary)
        self.assertTrue(_details(result)["no_input"])

    def test_pmd_violation_exit_code_with_groups_fails(self):
        # PMD 的"发现违规"退出码 4：有解析结果时按重复判定，不当作命令失败。
        with temp_project() as root:
            output = _xml(_duplication(5, 20, [("src/a.cpp", 1), ("src/b.cpp", 2)]))
            result = _run(root, output, returncode=4)
        self.assertFalse(result.ok)
        self.assertFalse(_details(result)["command_failed"])
        self.assertIn("重复组=1", result.summary)

    def test_pmd_violation_exit_code_without_groups_is_undetermined(self):
        with temp_project() as root:
            result = _run(root, _xml(_listed_files("src/a.cpp")), returncode=4)
        self.assertFalse(result.ok)
        self.assertIn("未判定", result.summary)
        self.assertIsNone(_details(result)["duplicate"])

    def test_command_failure_is_undetermined_not_no_duplicates(self):
        with temp_project() as root:
            result = _run(root, "", returncode=2,
                          stderr="[error] cannot start JVM")
            report = _report(root)
        self.assertFalse(result.ok)
        self.assertFalse(result.skipped)
        self.assertIn("PMD 命令失败", result.summary)
        self.assertIn("未判定", result.summary)
        data = _details(result)
        self.assertTrue(data["command_failed"])
        self.assertFalse(data["recoverable_error"])
        self.assertIsNone(data["duplicate"])
        self.assertIn("cannot start JVM", report)

    def test_pmd_recoverable_error_without_duplicates_passes_with_warning(self):
        # PMD 7.3+ 退出码 5（可恢复错误）不是命令失败：无重复时通过并记
        # WARNING（结果可能不完整）。
        with temp_project() as root:
            result = _run(root, _xml(_listed_files("src/a.cpp")), returncode=5)
            report = _report(root)
        self.assertTrue(result.ok)
        self.assertFalse(result.skipped)
        self.assertIn("WARNING", result.summary)
        self.assertIn("退出码 5", result.summary)
        data = _details(result)
        self.assertFalse(data["command_failed"])
        self.assertTrue(data["recoverable_error"])
        self.assertFalse(data["duplicate"])
        self.assertIn("WARNING: PMD 报告可恢复错误", report)

    def test_pmd_recoverable_error_with_duplicates_still_fails(self):
        # 退出码 5 不是命令失败，但解析出的重复组仍然让检查失败。
        with temp_project() as root:
            output = _xml(
                _duplication(5, 20, [("src/a.cpp", 1), ("src/b.cpp", 2)]))
            result = _run(root, output, returncode=5)
        self.assertFalse(result.ok)
        self.assertIn("重复组=1", result.summary)
        self.assertIn("WARNING", result.summary)
        data = _details(result)
        self.assertFalse(data["command_failed"])
        self.assertTrue(data["recoverable_error"])
        self.assertTrue(data["duplicate"])

    def test_recoverable_exit_with_unparsable_output_is_undetermined(self):
        # 退出码 5 但输出完全无法识别：仍不能猜成"没有重复"，按未判定失败。
        with temp_project() as root:
            result = _run(root, "garbage output", returncode=5)
        self.assertFalse(result.ok)
        self.assertIn("无法解析", result.summary)
        data = _details(result)
        self.assertFalse(data["command_failed"])
        self.assertTrue(data["recoverable_error"])
        self.assertIsNone(data["duplicate"])

    def test_unrecognized_output_is_undetermined(self):
        # 渲染器格式变到无法识别时不能猜成"没有重复"。
        with temp_project() as root:
            result = _run(root, "renderer v9: 3 duplications somewhere\n")
            report = _report(root)
        self.assertFalse(result.ok)
        self.assertIn("无法解析", result.summary)
        self.assertIsNone(_details(result)["duplicate"])
        self.assertIn("renderer v9", report)

    def test_unparseable_xml_structure_is_undetermined(self):
        # 出现了 duplication 却读不出 lines/tokens：结构变化，不能静默当成 0 组。
        with temp_project() as root:
            output = _xml('<duplication><file path="src/a.cpp" line="1"/></duplication>')
            result = _run(root, output)
        self.assertFalse(result.ok)
        self.assertIn("无法解析", result.summary)

    def test_report_is_written_for_every_outcome(self):
        with temp_project() as root:
            _run(root, _xml(_listed_files("src/a.cpp")))
            empty_ok = (root / "reports" / "cpd.txt").is_file()
            _run(root, "garbage output", returncode=5)
            failure_written = (root / "reports" / "cpd.txt").is_file()
        self.assertTrue(empty_ok)
        self.assertTrue(failure_written)


class TestCpdTextFallback(unittest.TestCase):
    """XML 不可解析时的锚定文本回退，以及含 ``Found a`` 文本的误报场景。"""

    def test_text_fallback_single_group(self):
        with temp_project() as root:
            output = _text_group(7, 40, [("/proj/src/a.cpp", 1),
                                         ("/proj/src/b.cpp", 12)])
            result = _run(root, output)
            report = _report(root)
        self.assertFalse(result.ok)
        self.assertEqual(_details(result)["parse_mode"], "text")
        self.assertEqual(_details(result)["duplicate_groups"], 1)
        self.assertIn("40 tokens / 7 行", result.summary)
        self.assertIn("src/a.cpp:1", report)
        self.assertIn("src/b.cpp:12", report)
        self.assertIn("## 附录：原始 PMD 输出", report)

    def test_text_fallback_multiple_groups_sorted(self):
        with temp_project() as root:
            output = "\n".join([
                _text_group(2, 9, [("src/a.cpp", 1), ("src/b.cpp", 3)]),
                _text_group(8, 60, [("src/a.cpp", 20), ("src/c.cpp", 5)]),
                _text_group(1, 9, [("src/c.cpp", 1), ("src/b.cpp", 1)]),
            ])
            result = _run(root, output)
            report = _report(root)
        orders = [line for line in report.splitlines() if line.startswith("### ")]
        self.assertFalse(result.ok)
        self.assertEqual(orders, [
            "### 1. 60 tokens / 8 行",
            "### 2. 9 tokens / 2 行",
            "### 3. 9 tokens / 1 行",
        ])
        self.assertIn("重复组=3", result.summary)

    def test_text_no_duplicates_marker_passes(self):
        with temp_project() as root:
            result = _run(root, "No duplicates found.\n")
        self.assertTrue(result.ok)
        self.assertIn("重复组=0", result.summary)

    def test_found_a_inside_code_does_not_create_duplicates(self):
        # 重复代码/诊断文本里出现 "Found a" 字样时不应被当成重复：只有行首
        # 完整句式才是组头，这段文本不是组头。
        with temp_project() as root:
            write_text(
                root / "src" / "a.cpp",
                'const char* hint = "Found a 5 line (20 tokens) duplication '
                'in the following files:";\n')
            output = ('No duplicates found.\n'
                      'std::string hint = "Found a 5 line (20 tokens) '
                      'duplication in the following files:";\n')
            result = _run(root, output)
        self.assertTrue(result.ok)
        self.assertEqual(_details(result)["duplicate_groups"], 0)

    def test_empty_output_is_undetermined_not_no_duplicates(self):
        # 请求的是 XML：没有任何输出说明渲染器异常，不能猜成"没有重复"。
        with temp_project() as root:
            write_text(root / "src" / "a.cpp",
                       'const char* marker = "Found a duplication";\n')
            result = _run(root, "")
        self.assertFalse(result.ok)
        self.assertIn("无法解析", result.summary)
        self.assertIsNone(_details(result)["duplicate"])


class TestCpdParsers(unittest.TestCase):
    """解析器本身的边界行为（不经过命令替身）。"""

    def test_parse_xml_accepts_pmd6_style_report_without_namespace(self):
        output = ('<?xml version="1.0" encoding="UTF-8"?>'
                  "<pmd-cpd><duplication lines=\"2\" tokens=\"9\">"
                  '<file path="src/a.cpp" line="1"/>'
                  '<file path="src/b.cpp" line="4"/>'
                  "</duplication></pmd-cpd>")
        parsed = _parse_xml_report(output)
        self.assertIsNotNone(parsed)
        groups, analyzed = parsed
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].tokens, 9)
        self.assertEqual(len(groups[0].occurrences), 2)
        # 报告没有文件清单时，无法判断分析文件数。
        self.assertIsNone(analyzed)

    def test_parse_xml_returns_none_on_malformed_or_foreign_output(self):
        self.assertIsNone(_parse_xml_report("<pmd-cpd><duplication"))
        self.assertIsNone(_parse_xml_report("Found a 2 line (9 tokens) duplication"))
        self.assertIsNone(_parse_xml_report("<other-report/>"))

    def test_parse_xml_returns_none_when_group_size_is_missing(self):
        parsed = _parse_xml_report(
            _xml('<duplication><file path="src/a.cpp" line="1"/></duplication>'))
        self.assertIsNone(parsed)

    def test_parse_text_requires_anchored_group_header(self):
        self.assertEqual(_parse_text_report("some text Found a 5 line "
                                            "(20 tokens) duplication elsewhere"), [])
        groups = _parse_text_report(_text_group(5, 20, [("src/a.cpp", 1),
                                                        ("src/b.cpp", 2)]))
        self.assertEqual(len(groups), 1)
        self.assertEqual((groups[0].lines, groups[0].tokens), (5, 20))
        self.assertEqual([(item.file, item.start_line)
                          for item in groups[0].occurrences],
                         [("src/a.cpp", 1), ("src/b.cpp", 2)])

    def test_parse_text_handles_singular_line_and_extra_whitespace(self):
        output = ('Found a 1 line (10 tokens) duplication in the following files:   \n'
                  "Starting at line 1 of src/a.cpp   \n"
                  "Starting at line 1 of src/b.cpp\t\n")
        groups = _parse_text_report(output)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].lines, 1)
        self.assertEqual([item.file for item in groups[0].occurrences],
                         ["src/a.cpp", "src/b.cpp"])

    def test_parse_text_ignores_trailing_code_fragment_lines(self):
        output = (_text_group(2, 9, [("src/a.cpp", 1), ("src/b.cpp", 3)])
                  + "\nint alpha() {\n    return 1;\n}\n"
                  + _text_group(3, 12, [("src/c.cpp", 1), ("src/d.cpp", 2)]))
        groups = _parse_text_report(output)
        self.assertEqual(len(groups), 2)

    def test_parse_text_ignores_header_like_line_inside_code_fragment(self):
        # PMD 文本渲染器会在 occurrences 之后原样打印重复代码片段；片段里
        # 如果有一行列 0 恰好是组头句式（注释/字符串文本），旧实现会新建
        # 一个 0 occurrences 的重复组、虚增组数。
        output = (_text_group(2, 9, [("src/a.cpp", 1), ("src/b.cpp", 3)])
                  + "\n// duplicated snippet follows\n"
                  + "Found a 2 line (9 tokens) duplication in the following "
                    "files: \n"
                  + "    return 1;\n")
        groups = _parse_text_report(output)
        self.assertEqual(len(groups), 1)
        self.assertEqual([(item.file, item.start_line)
                          for item in groups[0].occurrences],
                         [("src/a.cpp", 1), ("src/b.cpp", 3)])

    def test_parse_text_ignores_header_between_groups_without_occurrences(self):
        # 两个真实组之间的代码片段里出现组头句式，不能多出一组。
        output = (_text_group(2, 9, [("src/a.cpp", 1), ("src/b.cpp", 3)])
                  + "\nFound a 2 line (9 tokens) duplication in the following "
                    "files: \n"
                  + "code();\n"
                  + "=====================================================\n"
                  + _text_group(3, 12, [("src/c.cpp", 1), ("src/d.cpp", 2)]))
        groups = _parse_text_report(output)
        self.assertEqual(len(groups), 2)


if __name__ == "__main__":
    unittest.main()
