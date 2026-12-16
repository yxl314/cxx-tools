# -*- coding: utf-8 -*-
"""包格式：一种格式一个模块。

新增一种格式 = 写一个 ``write_<name>(ctx)`` 函数并在 ``FORMATS`` 里登记一条，
不需要动打包流程本身。
"""

import os
import tempfile

from ...common.errors import ConfigError
from ...common.log import warn
from .common import _remove_if_exists, output_path
from .deb import validate_metadata as validate_deb_metadata
from .deb import write_deb
from .dmg import write_dmg
from .rpm import validate_metadata as validate_rpm_metadata
from .rpm import write_rpm
from .run import write_run
from .tar import write_tar
from .zip import write_zip

__all__ = ["FORMATS", "WINDOWS_FORMATS", "MACOS_FORMATS",
           "validate_metadata",
           "write_packages"]

# 格式名 → 生成函数。名即配置里 [package] formats 的取值。
FORMATS = {
    "tar.gz": write_tar,
    "run": write_run,
    "deb": write_deb,
    "rpm": write_rpm,
    "zip": write_zip,
    "dmg": write_dmg,
}

# Windows 上可用的格式：deb/rpm/run 依赖 Linux 工具链或 POSIX 布局。
WINDOWS_FORMATS = ("tar.gz", "zip")

# macOS 上可用的原生格式：纯归档 + 系统 hdiutil 生成的磁盘镜像。
# deb/rpm/run 是 Linux 包语义，不在 macOS 上伪造。
MACOS_FORMATS = ("tar.gz", "zip", "dmg")


# 格式名 → 元数据校验函数。只在请求该格式时才校验，tar.gz/zip 等不写
# 包管理元数据的格式不做包名约束。
_METADATA_VALIDATORS = {
    "deb": lambda config: validate_deb_metadata(
        config.name, config.version,
        config.get("package", "maintainer"),
        ", ".join(config.get_list("package", "depends"))),
    "rpm": lambda config: validate_rpm_metadata(
        config.name, config.version,
        config.get("package", "license")),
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


def _discard_packages(paths):
    """删除本次运行已写出的包文件（失败回滚用）。

    删除失败只告警：不能让清理阶段的 OSError 盖掉真正的打包错误。

    Args:
        paths (set[str]): 待删除的文件路径。
    """
    for path in sorted(paths):
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError as exc:
            warn("cannot remove partial package %s: %s" % (path, exc))


def _backup_preexisting(paths, backups):
    """把本次运行开始前就已存在的同名旧产物移到临时备份名。

    各 writer 现在都先写临时文件、成功后原子替换，因此写入过程本身不会截断
    旧产物。但一次运行请求多个格式时，前面的格式成功替换旧文件、后面的格式
    失败，回滚只能删除本次写出的文件——旧产物已经被替换掉，无法恢复。把旧
    文件先移到同目录备份名，失败时移回来，成功时删除备份，才是"运行开始前
    就存在的同名旧产物不动"。

    备份本身也可能中途失败（磁盘满、权限、共享冲突）：已搬到备份名的旧产物
    必须能被调用方移回，因此逐条写进调用方的 ``backups`` 而不是返回一个新
    字典——返回新字典时中途抛错会连同已完成的备份一起丢掉，旧产物永远留在
    隐藏的备份名下。

    Args:
        paths (list[str]): 旧产物路径（调用方已确认存在）。
        backups (dict[str, str]): 旧产物路径 → 备份路径，原地填充。
    """
    for path in paths:
        if not os.path.isfile(path):
            continue
        directory = os.path.dirname(path) or "."
        handle, temporary = tempfile.mkstemp(
            prefix="." + os.path.basename(path) + ".", suffix=".old",
            dir=directory)
        os.close(handle)
        try:
            # mkstemp 创建的空文件会被 os.replace 原子覆盖。
            os.replace(path, temporary)
        except BaseException:
            # 覆盖失败时留一个空的 .old 占位文件，删掉再抛。
            _remove_if_exists(temporary)
            raise
        backups[path] = temporary


def _restore_preexisting(backups):
    """把备份的旧产物移回原路径；失败只告警。

    Args:
        backups (dict[str, str]): ``_backup_preexisting`` 原地填充的映射。
    """
    for path, backup in backups.items():
        try:
            os.replace(backup, path)
        except OSError as exc:
            warn("cannot restore previous package %s: %s" % (path, exc))


def _drop_backups(backups):
    """成功运行后删除旧产物备份；失败只告警。

    Args:
        backups (dict[str, str]): ``_backup_preexisting`` 原地填充的映射。
    """
    for backup in backups.values():
        try:
            os.remove(backup)
        except OSError as exc:
            warn("cannot remove package backup %s: %s" % (backup, exc))


def write_packages(ctx, formats):
    """按请求生成所有包。

    一次运行可能请求多个格式：后面的格式失败时，前面已经写出的包会留在
    ``out_dir`` 里，但本次运行整体失败、``SHA256SUMS`` 也不会生成，自动化
    脚本若只看目录里的文件会把半成品当成成功产物。因此在失败时回滚本次
    新写出的文件（含正在写的当前格式的输出）；本次运行开始前就已存在的
    同名旧产物不动——它们先被移到备份名，失败时移回、成功时删除。

    各 writer 自身先用临时文件写、成功后再原子替换最终路径（见
    :func:`atomic_output`），所以任何一个 writer 中途失败都不会把旧产物截断
    成半成品。

    格式名先整体校验再开始写：``formats=["tar.gz", "msi"]`` 在动手前就报
    配置错误，不会先写出 tar.gz 再失败。

    Args:
        ctx (PackageContext): 打包上下文。
        formats (list[str]): 需要生成的格式名列表。

    Returns:
        list[str]: 已生成文件的路径列表。

    Raises:
        ConfigError: 请求了不支持的格式。
    """
    created, backups = _write_packages_transaction(ctx, formats)
    _commit_packages(backups)
    return created


def _write_packages_transaction(ctx, formats):
    """写包并保留旧产物备份，返回 ``(本次写出的包, 旧产物备份)``。

    公开的 :func:`write_packages` 成功后会立刻丢弃备份；需要把"丢弃备份"
    推迟到后续步骤（例如写 ``SHA256SUMS``）成功之后的调用方（``pkg.core``）
    用这个内部入口，失败时调 :func:`_rollback_packages` 删除本次产物并恢复
    运行前就存在的同名旧产物。

    其余回滚语义与 :func:`write_packages` 的文档一致：写包中途失败时删除本次
    已写出的文件并恢复旧产物。

    Args:
        ctx (PackageContext): 打包上下文。
        formats (list[str]): 需要生成的格式名列表。

    Returns:
        tuple[list[str], dict[str, str]]: ``(本次写出的包路径, 旧产物备份)``。

    Raises:
        ConfigError: 请求了不支持的格式。
    """
    writers = []
    outputs = []
    for name in formats:
        writer = FORMATS.get(name)
        if writer is None:
            raise ConfigError("unsupported package format: %s" % name)
        writers.append(writer)
        # 所有输出路径在任何写出动作之前算好：中途失败时才知道哪些路径是
        # 本次才开始存在的。
        outputs.append(output_path(ctx, name))
    preexisting = [path for path in outputs if os.path.exists(path)]
    backups = {}
    created = []
    try:
        _backup_preexisting(preexisting, backups)
        for writer in writers:
            created.append(writer(ctx))
    except BaseException:
        # created 覆盖已完成的格式；outputs 覆盖"正在写但尚未返回"的当前
        # 格式。旧产物已移到备份名，这里可以安全地删掉本次写出的一切，再把
        # 旧产物移回。
        #
        # 备份阶段可能中途失败：还没轮到备份的旧产物仍是运行开始前的文件，
        # 不能当成本次写出的半成品删掉。
        untouched = set(preexisting) - set(backups)
        _discard_packages((set(created) | set(outputs)) - untouched)
        _restore_preexisting(backups)
        raise
    return created, backups


def _commit_packages(backups):
    """全部后续步骤（如写校验和）成功后丢弃旧产物备份（内部实现）。

    Args:
        backups (dict[str, str]): :func:`_write_packages_transaction` 的备份映射。
    """
    _drop_backups(backups)


def _rollback_packages(created, backups):
    """后续步骤失败时删除本次产物并恢复运行前的同名旧产物（内部实现）。

    删除/恢复失败都只告警，避免清理异常盖掉真正的原因。

    Args:
        created (list[str]): 本次写出的包路径。
        backups (dict[str, str]): :func:`_write_packages_transaction` 的备份映射。
    """
    _discard_packages(created)
    _restore_preexisting(backups)
