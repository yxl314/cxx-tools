# -*- coding: utf-8 -*-
"""构建工具参数：不同 make 对并行参数的支持并不一致。"""

import os


# 支持的构建系统：配置里 ``build_system`` 的取值（``auto`` 由检测层处理）。
BUILD_SYSTEMS = ("cmake", "qmake")

#: 工具名比较前要剥掉的可执行文件/脚本后缀。Windows 上 ``[tools] make`` 常
#: 写成 ``...\make.cmd``（MSYS2/包装脚本），不剥后缀会被当成"非 make 系"
#: 而丢掉 -jN 并行参数。
_TOOL_SUFFIXES = (".exe", ".cmd", ".bat")

# 接受 -jN 的构建工具。nmake 与 MSBuild 不认这个参数：Windows 上把 -j4
# 追加上去会让构建直接失败（cmake --build . -- -j4 在 VS 生成器下同样把
# -j4 透传给 MSBuild）。
JOBS_FLAG_TOOLS = frozenset(("make", "gmake", "mingw32-make", "jom"))


def jobs_args(args, jobs, tool):
    """按并行度追加 make 风格的 -jN 参数。

    Args:
        args (list): 构建工具已有的参数列表。
        jobs (int): 并行度；0 或负数表示不追加并行参数，交给构建工具的
            默认行为（不是"不限并行度"）。
        tool (str): 构建工具名或路径。

    Returns:
        list: 追加了并行参数的新列表；工具不接受该参数时原样返回。
    """
    result = list(args)
    if not jobs or jobs <= 0:
        return result
    name = os.path.basename(tool or "").lower()
    for suffix in _TOOL_SUFFIXES:
        if name.endswith(suffix):
            name = name[:-len(suffix)]
            break
    if name and name not in JOBS_FLAG_TOOLS:
        return result
    result.append("-j{0}".format(jobs))
    return result
