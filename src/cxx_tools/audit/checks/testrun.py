# -*- coding: utf-8 -*-
"""ASan / UBSan 测试运行检查。

配置 ``[test]`` 后，``asan-test`` / ``ubsan-test`` 先构建 debug + sanitizer
版本的测试目标，再按 ``[test].framework`` 运行测试，并把命令、工作目录、
退出码、失败摘要与 sanitizer 输出写入 ``[test].report_asan`` /
``report_ubsan``（缺省 ``[reports].dir/test-asan.txt`` / ``test-ubsan.txt``）。

没有 ``[test]``（或 ``framework = "none"``）时只返回 SKIPPED：不构建、不运行、
不写报告。
"""

import glob
import os
from dataclasses import dataclass
from pathlib import Path

from ...common import host
from ...common.test_config import DIRECT_TEST_FRAMEWORKS
from ...common.paths import display_path, ensure_dir, path_key
from ...common.process import CommandResult, run_command, split_args
from ...common.text import truncate
from ..build import Builder, TestBuildResult
from ..config.model import Config
from ..config.validate import check_write_file
from ..errors import BuildError
from ..report import SUMMARY_LIMIT
from ..types import CheckResult
from .builds import unsupported_reason as build_unsupported_reason

# 运行期环境默认值。用户可在 [test].env 里整项覆盖（例如自定义
# ASAN_OPTIONS），覆盖值优先。
DEFAULT_ASAN_OPTIONS = (
    "detect_leaks=1:halt_on_error=1:abort_on_error=0:symbolize=1:"
    "detect_stack_use_after_return=1")
DEFAULT_UBSAN_OPTIONS = "print_stacktrace=1:halt_on_error=1"

# 报告里识别 sanitizer 输出的标记。
_SANITIZER_MARKERS = (
    "AddressSanitizer",
    "LeakSanitizer",
    "UndefinedBehaviorSanitizer",
    "runtime error:",
    "SUMMARY: ",
)

# 失败摘要里识别测试框架失败输出的标记。
_FRAMEWORK_FAILURE_MARKERS = (
    "FAIL!",
    "[  FAILED  ]",
    "Failed",
    "failed",
    "Totals:",
    "tests passed",
)

# 报告里每条 stdout/stderr 最多保留多少行，避免超大日志撑爆报告。
_OUTPUT_LINE_LIMIT = 400
# 失败摘要与 sanitizer 输出最多保留多少行。
_SUMMARY_LINE_LIMIT = 60

# 检查名（同时是 summary 里的名称）。
CHECK_NAMES = {"asan": "asan-test", "ubsan": "ubsan-test"}
TITLES = {"asan": "ASan 测试", "ubsan": "UBSan 测试"}
LABELS = {"asan": "ASan", "ubsan": "UBSan"}


@dataclass
class TestRun:
    """一条测试命令的执行记录。

    Attributes:
        label (str): 报告里显示的名字（可执行文件相对路径 / ctest / custom-N）。
        result (CommandResult): 命令执行结果。
        cwd (Path): 命令的工作目录。
    """

    label: str
    result: CommandResult
    cwd: Path


def _shorten(text: str) -> str:
    """把多行文本压成一行并截断到摘要长度。

    Args:
        text (str): 任意文本。

    Returns:
        str: 单行摘要，超过 :data:`cxx_tools.audit.report.SUMMARY_LIMIT` 时
        截断并以 ``...`` 结尾。
    """
    one_line = " ".join((text or "").split())
    return truncate(one_line, SUMMARY_LIMIT)


def test_skip_reason(cfg: Config) -> str | None:
    """返回"本配置不运行测试"的原因；需要运行测试时返回 None。

    这是配置层面的跳过（没有 ``[test]`` 或显式 ``framework = "none"``），
    与平台无关；``all`` 在没有测试配置时据此给 SKIPPED 原因。

    Args:
        cfg (Config): 完整配置对象。

    Returns:
        str | None: 跳过原因；需要运行测试时为 None。
    """
    if not cfg.test.configured:
        return ("未配置测试：缺少 [test] 段（配置 [test] 后 asan-test/"
                "ubsan-test 会构建并运行测试）")
    if cfg.test.framework == "none":
        return "测试已禁用：test.framework = none"
    return None


def unsupported_reason(cfg: Config, kind: str) -> str | None:
    """返回平台不支持该测试变体的原因；支持时返回 None。

    ASan/UBSan 的 Windows 构建路径与主程序构建检查保持同一判断：Windows 上
    这两个测试检查同样记 SKIPPED。

    Args:
        cfg (Config): 完整配置对象。
        kind (str): ``asan`` 或 ``ubsan``。

    Returns:
        str | None: 平台不支持时的原因。
    """
    if test_skip_reason(cfg) is not None:
        # 没有测试配置时，Windows 平台限制没有意义；让调用方优先报告
        # "未配置测试"，而不是把平台不支持当成唯一原因。
        return None
    return build_unsupported_reason(kind)


def report_path(cfg: Config, kind: str) -> Path:
    """返回测试运行报告路径。

    Args:
        cfg (Config): 完整配置对象。
        kind (str): ``asan`` 或 ``ubsan``。

    Returns:
        Path: 报告路径；默认在 ``[reports].dir`` 下。
    """
    return cfg.test.report_asan if kind == "asan" else cfg.test.report_ubsan


def check_name(kind: str) -> str:
    """返回检查名。

    Args:
        kind (str): ``asan`` 或 ``ubsan``。

    Returns:
        str: ``asan-test`` 或 ``ubsan-test``。
    """
    return CHECK_NAMES[kind]


def test_env(cfg: Config, kind: str) -> dict[str, str]:
    """返回测试命令的环境变量。

    默认值：ASan 设置 ``ASAN_OPTIONS``，UBSan 设置 ``UBSAN_OPTIONS``；qtest
    另设 ``QT_QPA_PLATFORM=offscreen``。``[test].env`` 里同名键整项覆盖默认值。

    Args:
        cfg (Config): 完整配置对象。
        kind (str): ``asan`` 或 ``ubsan``。

    Returns:
        dict[str, str]: 追加到子进程环境里的变量（与 os.environ 合并）。
    """
    env: dict[str, str] = {}
    if kind == "asan":
        env["ASAN_OPTIONS"] = DEFAULT_ASAN_OPTIONS
    else:
        env["UBSAN_OPTIONS"] = DEFAULT_UBSAN_OPTIONS
    if cfg.test.framework == "qtest":
        env["QT_QPA_PLATFORM"] = "offscreen"
    env.update(cfg.test.env)
    return env


def default_cwd(cfg: Config, build: TestBuildResult) -> Path:
    """返回测试命令的默认工作目录。

    ctest 在构建目录里找 ``CTestTestfile.cmake``；其余框架默认在项目根运行，
    与 cxx-ci 的语义一致。显式 ``test.cwd`` 优先。

    Args:
        cfg (Config): 完整配置对象。
        build (TestBuildResult): 测试构建记录。

    Returns:
        Path: 工作目录。
    """
    if cfg.test.cwd is not None:
        return cfg.test.cwd
    if cfg.test.framework == "ctest":
        return build.build_dir
    return cfg.project.root


def expand_executables(patterns: list[str], build_dir: Path,
                       root: Path) -> tuple[list[Path], list[str]]:
    """把 qtest/gtest 的可执行文件模式展开成实际文件。

    相对模式先按本变体的测试构建目录解析（测试程序是构建产物），再回退到
    项目根；绝对路径原样使用。Windows 上模式命不中时再补 ``.exe`` 后缀。

    "命中"只按可执行文件判定：glob 会同时命中构建目录里的 ``.o``/``.d`` 等
    中间产物，若把它们算作命中，构建目录里的中间产物就会挡住"回退到项目
    根"的查找，真正的测试程序反而报"没有执行权限"。因此按候选顺序取第一个
    含有可执行文件的目录；只有所有候选都没有可执行文件时才算问题。

    Args:
        patterns (list[str]): 配置里的可执行文件路径或 glob 模式。
        build_dir (Path): 本变体的测试构建目录。
        root (Path): 项目根目录。

    Returns:
        tuple[list[Path], list[str]]: 展开后的可执行文件与问题描述列表。
    """
    executables: list[Path] = []
    problems: list[str] = []
    seen: set[str] = set()
    suffix = host.exe_suffix()

    def _matches(candidate: Path, pattern: str) -> list[str]:
        """返回单个候选路径的 glob 匹配（必要时补可执行文件后缀）。"""
        found = sorted(glob.glob(str(candidate)))
        if not found and suffix and not pattern.lower().endswith(
                suffix.lower()):
            found = sorted(glob.glob(str(candidate) + suffix))
        return found

    for pattern in patterns:
        if os.path.isabs(pattern):
            candidates = [Path(pattern)]
        else:
            candidates = [build_dir / pattern, root / pattern]
        runnable: list[Path] = []
        matched: list[Path] = []
        for candidate in candidates:
            files = [Path(item) for item in _matches(candidate, pattern)
                     if Path(item).is_file()]
            matched.extend(files)
            runnable = [path for path in files
                        if host.is_executable(str(path))]
            if runnable:
                break
        if not runnable:
            if matched:
                problems.append(
                    "测试程序没有执行权限：匹配到 {0}，但没有可执行文件".format(
                        "、".join(display_path(path, root)
                                  for path in matched)))
            else:
                problems.append(
                    "测试程序不存在：构建后未找到 {0}（已尝试 {1}）".format(
                        pattern,
                        "、".join(display_path(candidate, root)
                                  for candidate in candidates)))
            continue
        for path in runnable:
            key = path_key(path)
            if key in seen:
                continue
            seen.add(key)
            executables.append(path)
    return executables, problems


def _ctest_found_no_tests(run: TestRun) -> bool:
    """判断 ctest 输出是否表示"一个测试都没找到"。

    ctest 在零用例时返回 0，但这种情况不能算测试通过。

    Args:
        run (TestRun): ctest 执行记录。

    Returns:
        bool: 输出里出现 "no tests were found" 时返回 True。
    """
    return "no tests were found" in run.result.output.lower()


def _matching_lines(runs: list[TestRun], markers: tuple[str, ...],
                    only_failed: bool = False) -> list[str]:
    """从测试输出里提取匹配标记的行（去重、限量）。

    Args:
        runs (list[TestRun]): 测试执行记录。
        markers (tuple[str, ...]): 行内需要出现的标记。
        only_failed (bool): 只扫描非零退出码的命令。

    Returns:
        list[str]: 匹配到的行，最多 :data:`_SUMMARY_LINE_LIMIT` 行。
    """
    result: list[str] = []
    seen: set[str] = set()
    for run in runs:
        if only_failed and run.result.returncode == 0:
            continue
        for line in run.result.output.splitlines():
            stripped = line.strip()
            if not stripped or stripped in seen:
                continue
            if any(marker in stripped for marker in markers):
                seen.add(stripped)
                result.append(stripped)
                if len(result) >= _SUMMARY_LINE_LIMIT:
                    return result
    return result


def _append_output(lines: list[str], result: CommandResult) -> None:
    """把命令 stdout/stderr 追加到报告行里（限量）。

    Args:
        lines (list[str]): 报告行列表（原地追加）。
        result (CommandResult): 命令执行结果。
    """
    for label, text in (("stdout", result.stdout), ("stderr", result.stderr)):
        if not text.strip():
            continue
        output_lines = text.rstrip("\n").splitlines()
        lines.append("--- {0} ---".format(label))
        lines.extend(output_lines[:_OUTPUT_LINE_LIMIT])
        if len(output_lines) > _OUTPUT_LINE_LIMIT:
            lines.append("...（{0} 输出已截断，共 {1} 行）".format(
                label, len(output_lines)))


def _append_command(lines: list[str], title: str, command: list[str],
                    cwd: Path, result: CommandResult,
                    include_output: bool = True) -> None:
    """把一条命令的记录写进报告行。

    Args:
        lines (list[str]): 报告行列表（原地追加）。
        title (str): 小节标题。
        command (list[str]): 执行的命令。
        cwd (Path): 工作目录。
        result (CommandResult): 执行结果。
        include_output (bool): 是否附带 stdout/stderr。
    """
    lines.append("### {0}".format(title))
    lines.append("命令: {0}".format(" ".join(command)))
    lines.append("cwd: {0}".format(cwd))
    lines.append("退出码: {0}".format(result.returncode))
    lines.append("耗时: {0:.2f}s".format(result.duration_sec))
    if include_output:
        _append_output(lines, result)
    lines.append("")


def render_report(kind: str, cfg: Config, build: TestBuildResult,
                  runs: list[TestRun], ok: bool, notes: list[str]) -> str:
    """渲染测试运行报告文本。

    纯格式化函数：不执行命令、不写文件，便于单元测试直接断言内容。

    Args:
        kind (str): ``asan`` 或 ``ubsan``。
        cfg (Config): 完整配置对象。
        build (TestBuildResult): 测试构建记录。
        runs (list[TestRun]): 测试命令执行记录。
        ok (bool): 本次测试是否通过。
        notes (list[str]): 配置/展开阶段的额外问题说明。

    Returns:
        str: 报告文本。
    """
    title = TITLES[kind]
    layout = ("集成主工程" if build.layout == "main" else "独立测试工程")
    lines = [
        "# {0}运行报告".format(title),
        "",
        "项目: {0}".format(cfg.project.name),
        "项目根: {0}".format(cfg.project.root),
        "测试框架: {0}".format(cfg.test.framework),
        "测试布局: {0}（{1}）".format(layout, build.build_system),
        "构建入口: {0}".format(display_path(build.project_file,
                                          cfg.project.root)),
        "测试构建目录: {0}".format(display_path(build.build_dir,
                                             cfg.project.root)),
        "报告: {0}".format(display_path(report_path(cfg, kind),
                                      cfg.project.root)),
        "",
    ]
    lines.append("## 构建")
    if build.steps:
        for index, step in enumerate(build.steps, start=1):
            _append_command(
                lines, "构建步骤 {0}: {1}".format(index, step.label),
                step.result.command, step.cwd, step.result,
                include_output=not step.result.ok)
    else:
        lines.append("（没有构建步骤记录）")
    lines.append("")

    lines.append("## 测试运行")
    for note in notes:
        lines.append("[问题] {0}".format(note))
    if not runs:
        lines.append("（没有执行任何测试命令）")
    for index, run in enumerate(runs, start=1):
        _append_command(
            lines, "{0}. {1}".format(index, run.label), run.result.command,
            run.cwd, run.result)
    lines.append("")

    failed = [run for run in runs if run.result.returncode != 0]
    no_tests = [run for run in runs
                if cfg.test.framework == "ctest" and _ctest_found_no_tests(run)]
    lines.append("## 汇总")
    lines.append("- 执行测试命令: {0}".format(len(runs)))
    lines.append("- 失败: {0}".format(len(failed)))
    if no_tests and not any(
            "ctest 没有找到任何测试" in note for note in notes):
        # 同一句提示已经在"测试运行"的 [问题] 与汇总的 notes 里出现过，
        # 不再单独追加一行，避免报告重复。
        lines.append("- ctest 没有找到任何测试（0 个用例）")
    for note in notes:
        lines.append("- {0}".format(note))
    lines.append("- 结果: {0}".format("OK" if ok else "FAIL"))
    failure_lines = _matching_lines(
        runs, _FRAMEWORK_FAILURE_MARKERS, only_failed=True)
    if failed:
        lines.append("")
        lines.append("失败摘要:")
        for run in failed:
            lines.append("- {0}（退出码 {1}）".format(
                run.label, run.result.returncode))
        lines.extend("- " + line for line in failure_lines)
    sanitizer_lines = _matching_lines(runs, _SANITIZER_MARKERS)
    if sanitizer_lines:
        lines.append("")
        lines.append("Sanitizer 输出:")
        lines.extend("- " + line for line in sanitizer_lines)
    lines.append("")
    return "\n".join(lines)


def _write_report(path: Path, text: str) -> None:
    """写报告文件（自动建目录）。

    Args:
        path (Path): 报告路径。
        text (str): 报告文本。
    """
    ensure_dir(path.parent)
    path.write_text(text, encoding="utf-8")


def _failure_summary(label: str, runs: list[TestRun], notes: list[str],
                     failed: list[TestRun], no_tests: bool) -> str:
    """生成一行失败摘要。

    Args:
        label (str): ``ASan`` / ``UBSan``。
        runs (list[TestRun]): 测试执行记录。
        notes (list[str]): 额外问题说明。
        failed (list[TestRun]): 失败的命令。
        no_tests (bool): ctest 是否零用例。

    Returns:
        str: 单行摘要（未截断）。
    """
    if notes:
        return "{0} 测试失败：{1}".format(label, notes[0])
    if no_tests:
        return "{0} 测试失败：ctest 没有找到任何测试".format(label)
    return "{0} 测试失败：{1}/{2} 个测试命令失败".format(
        label, len(failed), len(runs))


def run_test_check(cfg: Config, kind: str) -> CheckResult:
    """执行一种测试变体的构建 + 运行，并写运行期报告。

    Args:
        cfg (Config): 完整配置对象。
        kind (str): ``asan`` 或 ``ubsan``。

    Returns:
        CheckResult: 通过时 ``ok=True``；构建失败时 ``build_error=True``
        （退出码 2）；配置/平台不适用时 ``skipped=True``；测试失败时
        ``ok=False``（退出码 1）。
    """
    name = check_name(kind)
    title = TITLES[kind]
    report = report_path(cfg, kind)
    reason = test_skip_reason(cfg)
    if reason is not None:
        return CheckResult(
            name, report, False, reason, skipped=True, skip_reason=reason)
    reason = unsupported_reason(cfg, kind)
    if reason is not None:
        return CheckResult(
            name, report, False, reason, skipped=True, skip_reason=reason)
    # 运行期二次防御：运行报告路径必须仍在项目根内且不覆盖源码（与预检
    # 同一实现）。
    check_write_file(cfg.project.root, report,
                     "test.report_" + kind, cfg.reports.dir)

    try:
        build = Builder(cfg).build_tests(kind)
    except BuildError as exc:
        message = str(exc).strip()
        text = ("# {0}运行报告\n\n## 构建失败\n\n{1}\n\n报告: {2}\n").format(
            title, message, report)
        _write_report(report, text)
        return CheckResult(
            name, report, False,
            _shorten("测试构建失败：" + message) + "（详见报告）",
            details=message, build_error=True)

    framework = cfg.test.framework
    env = test_env(cfg, kind)
    cwd = default_cwd(cfg, build)
    # 测试命令同样受 project.timeout_sec 保护：挂起的测试会让检查失败并写
    # 报告，而不是把 audit 永久阻塞。
    timeout = cfg.project.timeout_sec
    runs: list[TestRun] = []
    notes: list[str] = []
    if framework in DIRECT_TEST_FRAMEWORKS:
        executables, problems = expand_executables(
            cfg.test.executables, build.build_dir, cfg.project.root)
        notes.extend(problems)
        for executable in executables:
            command = [str(executable)] + list(cfg.test.args)
            runs.append(TestRun(
                display_path(executable, cfg.project.root),
                run_command(command, cwd=cwd, env=env, timeout=timeout), cwd))
    elif framework == "ctest":
        command = [cfg.tools.ctest, "--output-on-failure"] + list(
            cfg.test.args)
        runs.append(TestRun(
            "ctest", run_command(command, cwd=cwd, env=env,
                                 timeout=timeout), cwd))
    else:
        for index, item in enumerate(cfg.test.commands, start=1):
            argv = split_args(item) if isinstance(item, str) else list(item)
            runs.append(TestRun(
                "custom-{0}".format(index),
                run_command(argv, cwd=cwd, env=env, timeout=timeout), cwd))

    failed = [run for run in runs if run.result.returncode != 0]
    no_tests = framework == "ctest" and any(
        _ctest_found_no_tests(run) for run in runs)
    if no_tests:
        notes.append("ctest 没有找到任何测试（0 个用例）")
    ok = not failed and not notes and bool(runs)
    if not runs and not notes:
        notes.append("没有展开出任何测试命令")
        ok = False
    text = render_report(kind, cfg, build, runs, ok, notes)
    _write_report(report, text)
    if ok:
        return CheckResult(
            name, report, True,
            "{0} 测试通过：{1} 个测试命令全部通过".format(
                LABELS[kind], len(runs)))
    summary = _failure_summary(LABELS[kind], runs, notes, failed, no_tests)
    return CheckResult(
        name, report, False, _shorten(summary) + "（详见报告）",
        details="\n".join(notes))
