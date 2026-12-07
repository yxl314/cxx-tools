# -*- coding: utf-8 -*-
"""dmg：用 macOS 自带的 hdiutil 把整个 staging 打成磁盘镜像。

镜像里保留 staging 的目录结构；如果构建/安装规则已经产出 ``Foo.app``，
它自然会成为镜像里的应用包。这里不重新构造 .app，也不写 codesign/公证。
"""

import shutil

from ...common.errors import ConfigError
from ...common.log import log
from .common import _remove_if_exists, atomic_output, output_path


def write_dmg(ctx):
    """生成 dmg。

    hdiutil 按输出路径的扩展名决定实际产物名：输出名不以 ``.dmg`` 结尾
    时它自己追加 ``.dmg``（``out.tmp`` → ``out.tmp.dmg``）。因此临时文件
    必须以 ``.dmg`` 结尾，writer 实际写出的路径才与 :func:`atomic_output`
    随后 ``os.replace`` 的源路径一致；否则每次 dmg 打包都会在替换阶段
    ``ENOENT``，失败运行还会把 ``.tmp.dmg`` 孤儿留在 out_dir，并连带回滚
    同一次运行里已成功的其它格式。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        str: 生成的 dmg 路径。

    Raises:
        ConfigError: 未找到 hdiutil。
        PackError: hdiutil 执行失败。
    """
    tool = shutil.which("hdiutil")
    if not tool:
        raise ConfigError("hdiutil not found; cannot build dmg")
    output = output_path(ctx, "dmg")
    with atomic_output(ctx, "dmg", suffix=".dmg") as temporary:
        try:
            ctx.commands.run([
                tool, "create", "-volname", ctx.name,
                "-srcfolder", ctx.stage_root, "-ov", "-format", "UDZO",
                temporary,
            ])
        except BaseException:
            # 防御性清理：万一 hdiutil 仍按旧行为追加了 ``.dmg``（包装器/
            # 旧版本），把实际产物一并删掉；正常失败路径的临时文件由
            # atomic_output 清理。失败运行不能在 out_dir 留下孤儿文件。
            _remove_if_exists(temporary + ".dmg")
            raise
    log("created %s" % output)
    return output
