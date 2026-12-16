# -*- coding: utf-8 -*-
"""ASan / UBSan / Debug 构建产物。

这三种构建只产出可执行文件，不启动程序、不运行测试、不生成运行期报告；
产物如何安装和运行由用户决定。
"""

from ..rules import SANITIZER_KINDS
from ...common import host
from ...common.paths import ensure_dir
from ..build import Builder
from ..config.model import Config, build_section
from ..config.validate import check_write_file
from ..errors import BuildError
from ..types import CheckResult


_BUILD_LABELS = {
    "asan": "ASan",
    "ubsan": "UBSan",
    "debug": "Debug",
}


def unsupported_reason(kind: str) -> str | None:
    """返回当前平台不能构建该变体的原因。

    ASan/UBSan 的 Windows 构建路径未实现；Debug 构建没有平台限制。

    Args:
        kind (str): 构建类型。

    Returns:
        str | None: 不能构建时的原因；可构建时返回 None。
    """
    if kind not in SANITIZER_KINDS:
        return None
    if host.is_windows():
        return "{0} 的 Windows 构建路径未实现".format(
            _BUILD_LABELS[kind])
    return None


def failure_report_path(cfg: Config, kind: str):
    """返回构建失败报告的文件路径。

    构建变体没有可配置的报告路径（``[asan]``/``[ubsan]``/``[debug]`` 只有
    构建目录与产物路径），失败时把完整构建输出写到 ``[reports].dir`` 下的
    固定文件名里；CLI 会打印该路径。

    Args:
        cfg (Config): 完整配置对象。
        kind (str): 构建类型。

    Returns:
        pathlib.Path: 报告路径。
    """
    return cfg.reports.dir / "build-{0}.txt".format(kind)


def _write_failure_report(cfg: Config, kind: str, report, message: str) -> None:
    """把构建失败的完整输出写入报告文件。

    报告写在 ``[reports].dir`` 内并由 :func:`check_write_file` 校验写盘
    路径（与 tidy/compat/cpd 的报告同一护栏）：越界或会覆盖已有普通文件时
    按配置错误报出，而不是静默写到别处。这样用户不会只看到一行"构建失败"
    而丢掉编译器的真实错误。

    Args:
        cfg (Config): 完整配置对象。
        kind (str): 构建类型。
        report (pathlib.Path): 报告路径。
        message (str): 完整构建错误输出。
    """
    check_write_file(cfg.project.root, report,
                     "build.{0} report".format(kind), cfg.reports.dir)
    ensure_dir(report.parent)
    label = _BUILD_LABELS.get(kind, kind)
    text = ("# {0} 构建报告\n\n## 构建失败\n\n{1}\n\n报告: {2}\n").format(
        label, message, report)
    report.write_text(text, encoding="utf-8")


def run_build_check(cfg: Config, kind: str) -> CheckResult:
    """执行构建检查并返回结果。

    构建失败时 ``CheckResult.details`` 保留完整输出，同时把同一份输出写入
    ``[reports].dir/build-<kind>.txt`` 并在摘要里指向它：CLI 只打印摘要与
    报告路径，没有报告文件时编译器的真实错误会被丢掉。

    Args:
        cfg (Config): 完整配置对象。
        kind (str): 构建类型。

    Returns:
        CheckResult: 构建成功时 ``built=True``；构建失败时 ``build_error=True``；
        平台不支持时标记 SKIPPED。
    """
    spec = build_section(cfg, kind)
    reason = unsupported_reason(kind)
    if reason is not None:
        return CheckResult(
            kind, spec.build_dir, False, reason, skipped=True,
            skip_reason=reason)
    builder = Builder(cfg)
    try:
        artifact = builder.run_build(kind)
    except BuildError as exc:
        message = str(exc).strip()
        summary = message.splitlines()[0] if message else "构建失败"
        report = failure_report_path(cfg, kind)
        _write_failure_report(cfg, kind, report, message)
        return CheckResult(kind, report, False, summary + "（详见报告）",
                           details=message, build_error=True)
    summary = "构建成功；产物 {0}".format(artifact)
    details = "\n".join(builder.build_notes)
    return CheckResult(
        kind, artifact, True, summary, details=details, built=True)
