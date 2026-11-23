# -*- coding: utf-8 -*-
"""tar.gz：整个 staging 打成归档。"""

import os
import tarfile

from ..layout import package_name
from ..support.command import log
from .common import add_stage


def write_tar(ctx):
    """生成 tar.gz 包。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        str: 生成的包路径。
    """
    output = os.path.join(
        ctx.out_dir, package_name("tar.gz", ctx.name, ctx.version, ctx.arch))
    with tarfile.open(output, "w:gz") as archive:
        add_stage(ctx, archive)
    log("created %s" % output)
    return output
