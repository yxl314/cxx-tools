# -*- coding: utf-8 -*-
"""tar.gz：整个 staging 打成归档。"""

import os
import tarfile

from ..support.command import log
from .common import add_stage, output_path


def write_tar(ctx):
    """生成 tar.gz 包。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        str: 生成的包路径。
    """
    output = output_path(ctx, "tar.gz")
    with tarfile.open(output, "w:gz") as archive:
        add_stage(ctx, archive)
    log("created %s" % output)
    return output
