# -*- coding: utf-8 -*-
"""包格式：一种格式一个模块。

新增一种格式 = 写一个 ``write_<name>(ctx)`` 函数并在 ``FORMATS`` 里登记一条，
不需要动打包流程本身。
"""

from ...common.errors import ConfigError
from .context import PackageContext
from .deb import validate_metadata as validate_deb_metadata
from .deb import write_deb
from .rpm import validate_metadata as validate_rpm_metadata
from .rpm import write_rpm
from .run import write_run
from .tar import write_tar
from .zip import write_zip

__all__ = ["FORMATS", "WINDOWS_FORMATS", "PackageContext", "validate_metadata",
           "write_packages"]

# 格式名 → 生成函数。名即配置里 [package] formats 的取值。
FORMATS = {
    "tar.gz": write_tar,
    "run": write_run,
    "deb": write_deb,
    "rpm": write_rpm,
    "zip": write_zip,
}

# Windows 上可用的格式：deb/rpm/run 依赖 Linux 工具链或 POSIX 布局。
WINDOWS_FORMATS = ("tar.gz", "zip")


def _validate_deb(config):
    """按 deb 规则校验项目/包元数据。"""
    validate_deb_metadata(
        config.name, config.version,
        config.get("package", "maintainer", "unknown"),
        ", ".join(config.get_list("package", "depends")))


def _validate_rpm(config):
    """按 rpm 规则校验项目/包元数据。"""
    validate_rpm_metadata(
        config.name, config.version,
        config.get("package", "license", "Proprietary"))


# 格式名 → 元数据校验函数。只在请求该格式时才校验，tar.gz/zip 等不写
# 包管理元数据的格式不做包名约束。
_METADATA_VALIDATORS = {
    "deb": _validate_deb,
    "rpm": _validate_rpm,
}


def validate_metadata(config, formats):
    """校验本次请求的包格式所需的包名/版本等元数据。

    Args:
        config (Config): 项目配置。
        formats (list[str]): 本次要生成的包格式。

    Raises:
        ConfigError: 包名、版本或单行字段不符合对应格式的要求。
    """
    for name in formats:
        validator = _METADATA_VALIDATORS.get(name)
        if validator is not None:
            validator(config)


def write_packages(ctx, formats):
    """按请求生成所有包。

    Args:
        ctx (PackageContext): 打包上下文。
        formats (list[str]): 需要生成的格式名列表。

    Returns:
        list[str]: 已生成文件的路径列表。

    Raises:
        ConfigError: 请求了不支持的格式。
    """
    created = []
    for name in formats:
        writer = FORMATS.get(name)
        if writer is None:
            raise ConfigError("unsupported package format: %s" % name)
        created.append(writer(ctx))
    return created
