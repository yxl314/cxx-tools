# -*- coding: utf-8 -*-
"""自解压 .run：脚本头 + tar 载荷。"""

import os
import shutil
import stat

from ...common.log import log
from .common import atomic_output, output_path, payload_tar


def write_run(ctx):
    """生成自解压 .run 安装包。

    Args:
        ctx (PackageContext): 打包上下文。

    Returns:
        str: 生成的 .run 文件路径。
    """
    output = output_path(ctx, "run")
    payload = payload_tar(ctx)
    header = (
        "#!/bin/sh\n"
        "set -e\n"
        "LINE=$(awk '/^__CXX_PKG_PAYLOAD__$/ {print NR + 1; exit 0;}' \"$0\")\n"
        "DESTDIR=${DESTDIR:-/}\n"
        "mkdir -p \"$DESTDIR\"\n"
        "tail -n +$LINE \"$0\" | tar -xzf - -C \"$DESTDIR\"\n"
        "echo \"installed payload under ${DESTDIR}\"\n"
        "exit 0\n"
        "__CXX_PKG_PAYLOAD__\n"
    )
    with atomic_output(ctx, "run") as temporary:
        with open(temporary, "wb") as stream:
            stream.write(header.encode("utf-8"))
            with open(payload, "rb") as source:
                shutil.copyfileobj(source, stream)
        mode = os.stat(temporary).st_mode
        os.chmod(temporary, mode | stat.S_IXUSR | stat.S_IXGRP
                 | stat.S_IXOTH)
    log("created %s" % output)
    return output
