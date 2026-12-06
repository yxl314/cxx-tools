# -*- coding: utf-8 -*-
"""dmg：用 macOS 自带的 hdiutil 把整个 staging 打成磁盘镜像。

镜像里保留 staging 的目录结构；如果构建/安装规则已经产出 ``Foo.app``，
它自然会成为镜像里的应用包。这里不重新构造 .app，也不写 codesign/公证。
"""

import shutil

from ...common.errors import ConfigError
from ...common.log import log
from .common import atomic_output, output_path


def write_dmg(ctx):
    """生成 dmg。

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
    with atomic_output(ctx, "dmg") as temporary:
        ctx.commands.run([
            tool, "create", "-volname", ctx.name,
            "-srcfolder", ctx.stage_root, "-ov", "-format", "UDZO", temporary,
        ])
    log("created %s" % output)
    return output
