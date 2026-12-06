# -*- coding: utf-8 -*-
"""tar.gz：整个 staging 打成归档。"""

import tarfile

from ...common.log import log
from .common import add_stage, atomic_output, output_path


def write_tar(ctx):
    """生成 tar.gz 包。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        str: 生成的包路径。
    """
    output = output_path(ctx, "tar.gz")
    with atomic_output(ctx, "tar.gz") as temporary:
        with tarfile.open(temporary, "w:gz") as archive:
            add_stage(ctx, archive)
    log("created %s" % output)
    return output
