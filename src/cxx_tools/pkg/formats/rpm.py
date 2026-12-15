# -*- coding: utf-8 -*-
"""rpm：rpmbuild 打包。

spec 的公开元数据来自打包上下文：``Summary`` 取 description 首个非空行并
截断成单行，``License`` 取 ``[package].license``（默认 Proprietary）。
"""

import os
import re
import shutil
import tarfile

from ...common.errors import ConfigError
from ..errors import PackError
from ...common.log import log
from ...common.paths import ensure_dir
from ...common.text import truncate
from ..layout import install_path
from .common import (add_stage, atomic_output, output_path,
                     reject_multiline)

# rpm 的 Summary 是单行字段：完整 description（可能多行、可能很长）直接写
# 进 spec 会失真。取首个非空行并截断到常见元数据工具都能处理的长度。
RPM_SUMMARY_LIMIT = 80

# rpm 的 Name 允许字母数字与 . _ + -；Version 不允许 '-'（rpm 用 '-' 分隔
# name-version-release），允许字母数字与 . _ + ~。
_RPM_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
_RPM_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~]*$")


def validate_metadata(name, version, license_id=""):
    """校验 rpm 包名、版本与单行 License，避免生成非法 spec。

    Args:
        name (str): 包名（``[project].name``）。
        version (str): 包版本。
        license_id (str): ``[package].license``。

    Raises:
        ConfigError: 包名/版本不符合 rpm 规则，或 License 含换行。
    """
    if not _RPM_NAME_RE.match(name or ""):
        raise ConfigError(
            "rpm package name must match [A-Za-z0-9][A-Za-z0-9._+-]*: %r"
            % (name,))
    if not _RPM_VERSION_RE.match(version or ""):
        raise ConfigError(
            "rpm version must start with a letter or digit and contain only "
            "alphanumerics and . _ + ~ (no '-', '%%' or spaces): %r"
            % (version,))
    reject_multiline(license_id, "[package].license", "rpm spec field")


def _escape_percent(text):
    """把文本里的 ``%`` 转义成 ``%%``。

    rpm 在解析 spec 时会把 ``%`` 当宏前缀（``%{name}``、``%description``
    等），用户提供的 Summary/License/description 或文件路径里出现 ``%``
    会被展开成宏值甚至让 spec 解析失败。写入 spec 的用户数据都要先转义。

    Args:
        text (str): 用户提供的文本。

    Returns:
        str: 字面 ``%`` 已转义的文本。
    """
    return str(text).replace("%", "%%")


def _files_entry(entry):
    """把一条安装路径写成 rpm ``%files`` 语法。

    ``%files`` 按空白分词，路径里的空格会让 rpm 把后半段当成新条目，报
    ``File must begin with "/": with``。含空白/引号/反斜杠的路径必须用双引
    号包裹，并按 rpm 的引号规则转义内部 ``"`` 与 ``\\``；``%`` 在任何位置
    都先按宏字符转义成 ``%%``（rpm 在引号内同样展开宏）。

    Args:
        entry (str): 安装路径（以 ``/`` 开头）。

    Returns:
        str: 可直接写进 ``%files`` 的条目文本。
    """
    text = _escape_percent(entry)
    needs_quotes = (any(char.isspace() for char in text) or
                    bool(set(text) & {'"', "\\"}))
    if not needs_quotes:
        return text
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return '"%s"' % escaped


def _summary(description):
    """从 description 提取单行 rpm Summary。

    Args:
        description (str): 包描述，可能包含换行。

    Returns:
        str: 首个非空行；超过 ``RPM_SUMMARY_LIMIT`` 时截断并以 ``...``
            结尾；描述为空时返回空字符串，由调用方回退到项目名。
    """
    first = ""
    for line in (description or "").splitlines():
        text = line.strip()
        if text:
            first = text
            break
    return truncate(first, RPM_SUMMARY_LIMIT, rstrip=True)


def _is_covered(path, entries):
    """判断安装路径是否已被 ``%files`` 条目（自身或父目录）覆盖。

    Args:
        path (str): 安装路径。
        entries (list[str]): 已有的 ``%files`` 条目。

    Returns:
        bool: 已被覆盖时返回 True。
    """
    for entry in entries:
        if entry == "/" or path == entry or path.startswith(entry + "/"):
            return True
    return False


def _append_entry(entries, raw):
    """追加一个 ``%files`` 条目，跳过重复和被父子目录覆盖的路径。

    Args:
        entries (list[str]): 已有条目，原地追加。
        raw (str): 待追加的安装路径。
    """
    path = "/" + str(raw).strip("/")
    for entry in entries:
        if path == entry or path.startswith(entry + "/"):
            return      # 已包含在现有条目里
        if entry.startswith(path + "/"):
            return      # 父目录已在条目里，父目录条目已覆盖它
    entries.append(path)


def _uncovered_payload(stage_root, entries):
    """返回 staging 中未被 ``%files`` 条目覆盖的文件/目录安装路径。

    非空目录不需要显式条目：列出目录里的文件时 rpm 会隐式创建目录。但空
    目录没有任何子条目可以"顺带"创建它，必须自己成为 ``%files`` 条目，
    否则 rpm 安装后不存在（tar.gz/deb 里仍然存在，三种格式内容不一致）。
    只收录真正为空的叶子目录：非空目录的子文件条目已经能隐式创建它；
    整个空目录子树里，最深的叶子目录条目也足以让安装器建出中间目录。

    Args:
        stage_root (str): staging 根目录。
        entries (list[str]): 已有的 ``%files`` 条目。

    Returns:
        list[str]: 尚未被覆盖的文件/空目录安装路径。
    """
    missing = []
    for base, dirs, files in os.walk(stage_root):
        kept = []
        for name in sorted(dirs):
            path = os.path.join(base, name)
            installed = install_path(stage_root, path)
            if _is_covered(installed, entries):
                continue        # 整个子树已被条目覆盖
            if os.path.islink(path):
                # os.walk 不跟随目录链接，链接本身也是载荷的一部分。
                missing.append(installed)
                continue
            if not os.listdir(path):
                # 空目录无法由任何子条目隐式创建，必须显式收录。
                missing.append(installed)
                continue
            kept.append(name)
        dirs[:] = kept
        for name in sorted(files):
            installed = install_path(stage_root, os.path.join(base, name))
            if not _is_covered(installed, entries):
                missing.append(installed)
    return missing


def _file_entries(ctx):
    """返回 rpm ``%files`` 要收录的安装路径。

    staging 根目录就是完整载荷：安装目录、``package.files`` / ``package.dirs``
    的额外目标，以及项目安装规则写到安装目录之外的文件（例如 qmake 的
    ``target.path = /usr/bin`` 和可执行文件旁的 ``qt.conf``）。只写
    ``install_dir`` 会让这些文件在 tar/deb 里有、在 rpm 里静默消失。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        list[str]: 去重后的绝对安装路径，安装目录在前。
    """
    entries = []
    _append_entry(entries, ctx.install_dir)
    for raw in ctx.extra_paths:
        _append_entry(entries, raw)
    for path in _uncovered_payload(ctx.stage_root, entries):
        _append_entry(entries, path)
    return entries


def write_rpm(ctx):
    """生成 rpm 安装包。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        str: 生成的 rpm 文件路径。

    Raises:
        ConfigError: 未找到 rpmbuild。
        PackError: 打包命令失败或没有产物。
    """
    rpmbuild = shutil.which("rpmbuild")
    if not rpmbuild:
        raise ConfigError("rpmbuild not found; cannot build rpm")
    validate_metadata(ctx.name, ctx.version, ctx.license or "Proprietary")
    top = os.path.join(ctx.work_dir, "rpmbuild")
    # _tmppath 也必须搬进 work_dir：默认值是 /var/tmp，容器/沙箱里常是只读挂载，
    # rpmbuild 连 BuildRoot 都建不出来（"只读文件系统"），包却离工作目录只差一步。
    # rpmdb 不可读（容器里常见）不影响 -bb，只有 _tmppath 是硬依赖。
    tmppath = os.path.join(top, "TMP")
    for sub in ("BUILD", "BUILDROOT", "RPMS", "SOURCES", "SPECS", "SRPMS"):
        ensure_dir(os.path.join(top, sub))
    ensure_dir(tmppath)
    source_tar = os.path.join(
        top, "SOURCES", "%s-%s.tar.gz" % (ctx.name, ctx.version))
    prefix = "%s-%s" % (ctx.name, ctx.version)
    with tarfile.open(source_tar, "w:gz") as archive:
        add_stage(ctx, archive, prefix=prefix + "/")
    spec = os.path.join(top, "SPECS", ctx.name + ".spec")
    file_entries = _file_entries(ctx)
    summary = _summary(ctx.description) or ctx.name
    license_id = ctx.license or "Proprietary"
    # spec 是 LF 行尾的文本格式：显式 LF 避免宿主平台改写行尾。
    with open(spec, "w", encoding="utf-8", newline="\n") as stream:
        # 关闭 rpm 自动生成的 debuginfo 子包：探针程序没有可提取的调试信息时，
        # 新版 rpm 会因空 debugfiles.list 直接失败。
        stream.write("%global debug_package %{nil}\n")
        stream.write("Name: %s\n" % ctx.name)
        stream.write("Version: %s\n" % ctx.version)
        stream.write("Release: 1\n")
        stream.write("Summary: %s\n" % _escape_percent(summary))
        stream.write("License: %s\n" % _escape_percent(license_id))
        stream.write("BuildArch: %s\n" % ctx.arch[2])
        stream.write("Source0: %s-%s.tar.gz\n" % (ctx.name, ctx.version))
        stream.write("%description\n")
        stream.write("%s\n\n" % _escape_percent(ctx.description))
        stream.write("%prep\n%setup -q\n\n")
        stream.write("%install\nrm -rf %{buildroot}\n")
        stream.write("mkdir -p %{buildroot}\ncp -a . %{buildroot}/\n\n")
        stream.write("%%files\n%s\n" % "\n".join(
            _files_entry(entry) for entry in file_entries))
    ctx.commands.run(
        [rpmbuild, "-bb",
         "--define", "_topdir " + top,
         "--define", "_tmppath " + tmppath, spec])
    directory = os.path.join(top, "RPMS", ctx.arch[2])
    candidates = sorted(os.listdir(directory)) if os.path.isdir(directory) else []
    if not candidates:
        raise PackError("rpmbuild produced no package")
    # 产物名按统一的 package_name 规则（与 --dry-run/计划输出一致），
    # 不用 rpmbuild 生成的文件名：后者随 rpmbuild 的 release/arch 宏变化，
    # 会让计划与实际产物名不一致。
    output = output_path(ctx, "rpm")
    source = os.path.join(directory, candidates[-1])
    with atomic_output(ctx, "rpm") as temporary:
        shutil.move(source, temporary)
    log("created %s" % output)
    return output
