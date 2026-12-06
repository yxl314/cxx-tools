# -*- coding: utf-8 -*-
"""ASan / UBSan / Debug 构建产物。

这三种构建只产出可执行文件，不启动程序、不运行测试、不生成运行期报告；
产物如何安装和运行由用户决定。
"""

from ..rules import SANITIZER_KINDS
from ...common import host
from ..build import Builder
from ..config.model import Config, build_section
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


def run_build_check(cfg: Config, kind: str) -> CheckResult:
    """执行构建检查并返回结果。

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
        return CheckResult(kind, spec.build_dir, False, summary,
                           details=message, build_error=True)
    summary = "构建成功；产物 {0}".format(artifact)
    details = "\n".join(builder.build_notes)
    return CheckResult(
        kind, artifact, True, summary, details=details, built=True)
