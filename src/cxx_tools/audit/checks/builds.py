# -*- coding: utf-8 -*-
"""ASan / UBSan / Debug 构建产物。

这三种构建只产出可执行文件，不启动程序、不运行测试、不生成运行期报告；
产物如何安装和运行由用户决定。
"""

from __future__ import annotations

from pathlib import Path

from ...common import host
from ..build import Builder
from ..config.model import Config
from ..errors import BuildError
from ..types import CheckResult


_BUILDERS = {
    "asan": ("ASan", "build_asan"),
    "ubsan": ("UBSan", "build_ubsan"),
    "valgrind": ("Debug", "build_debug"),
}


def _spec(cfg: Config, kind: str):
    """返回对应构建配置段。"""
    if kind == "asan":
        return cfg.asan
    if kind == "ubsan":
        return cfg.ubsan
    if kind == "valgrind":
        return cfg.valgrind
    raise KeyError(kind)


def build_variant(cfg: Config, kind: str) -> Path:
    """构建一种检查变体的产物。

    Args:
        cfg (Config): 完整配置对象。
        kind (str): ``asan``、``ubsan`` 或 ``valgrind``（Debug 构建）。

    Returns:
        Path: 构建产物路径。

    Raises:
        BuildError: 构建失败或产物不存在。
    """
    builder = Builder(cfg)
    method = getattr(builder, _BUILDERS[kind][1])
    return method(cfg.project.target)


def unsupported_reason(cfg: Config, kind: str) -> str | None:
    """返回当前平台不能构建该变体的原因。

    ASan/UBSan 的 Windows 构建路径未实现；Debug 构建没有平台限制。

    Args:
        cfg (Config): 完整配置对象。
        kind (str): 构建类型。

    Returns:
        str | None: 不能构建时的原因；可构建时返回 None。
    """
    if kind not in ("asan", "ubsan"):
        return None
    if host.is_windows():
        return "{0} 的 Windows 构建路径未实现".format(
            _BUILDERS[kind][0])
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
    spec = _spec(cfg, kind)
    reason = unsupported_reason(cfg, kind)
    if reason is not None:
        return CheckResult(
            kind, spec.build_dir, False, reason, skipped=True,
            skip_reason=reason)
    try:
        artifact = build_variant(cfg, kind)
    except BuildError as exc:
        message = str(exc).strip()
        summary = message.splitlines()[0] if message else "构建失败"
        return CheckResult(kind, spec.build_dir, False, summary,
                           details=message, build_error=True)
    return CheckResult(
        kind, artifact, True, "构建成功；产物 {0}".format(artifact),
        built=True)
