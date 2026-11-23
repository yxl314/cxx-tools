"""计划的步骤与命令构造：不执行、不建目录、不读配置之外的东西。"""

import glob
import os
from collections import namedtuple

from cxx_tools.common.paths import resolve

from ..common import host
from .command import display_path
from .errors import StageError


# 接受 -jN 的构建工具。nmake 与 MSBuild 不认这个参数：Windows 上把 -j4 追加上去
# 会让构建直接失败（cmake --build . -- -j4 在 VS 生成器下同样把 -j4 透传给
# MSBuild）。缺省的并行度不该成为"换一个平台就跑不起来"的原因。
_JOBS_FLAG_TOOLS = frozenset(("make", "gmake", "mingw32-make", "jom"))


def jobs_args(args, jobs, tool):
    """按并行度追加并行参数。

    Args:
        args (list): 构建工具已有的参数列表。
        jobs (int): 并行度；0 或负数表示不限。
        tool (str): 构建工具名（取可执行文件的基本名）。

    Returns:
        list: 追加了并行参数的新列表；工具不接受该参数时原样返回。
    """
    result = list(args)
    if not jobs or jobs <= 0:
        return result
    name = os.path.basename(tool or "").lower()
    # Windows 上 tools.make 常被写成完整路径（.../mingw32-make.exe），
    # 去掉后缀才能和工具名的白名单对上；POSIX 后缀为空，行为不变。
    suffix = host.exe_suffix()
    if suffix and name.endswith(suffix):
        name = name[:-len(suffix)]
    if name and name not in _JOBS_FLAG_TOOLS:
        return result
    result.append("-j{0}".format(jobs))
    return result


def command_executable(command):
    """返回命令中需要从 PATH 查找的可执行文件。

    shell 字符串、空命令和带目录分隔符的命令没有统一的查找语义：它们可能是
    项目内相对路径（相对项目根解析，而预检时进程 cwd 不一定是项目根），也可
    能是 build 阶段才产出的绝对路径。这类命令留给执行阶段自行报告，预检不
    要求它们此刻存在。

    Args:
        command (str | tuple): 单个命令。

    Returns:
        str | None: 需要查找的命令名；无需查找时返回 None。
    """
    if isinstance(command, str) or not command:
        return None
    name = command[0]
    if os.sep in name or (os.altsep and os.altsep in name):
        return None
    return name


Step = namedtuple("Step", "label command cwd log_name mode")


def as_command(command):
    """把配置里的命令统一成 Step 能用的形态。

    配置允许两种写法：argv 列表，或一段交给 shell 的字符串。字符串必须原样
    保留——``tuple("echo hi")`` 会得到十个字符的 argv，命令变成跑 ``e``。

    Args:
        command (str | list): 列表或字符串形式的命令。

    Returns:
        str | tuple: 字符串原样返回，列表转成元组。
    """
    if isinstance(command, str):
        return command
    return tuple(command)


def build_units(cfg):
    """返回参与构建的单元：主项目，以及可选的测试工程。

    Args:
        cfg (dict): 完整配置。

    Returns:
        list: ``(标签, 单元配置)`` 列表。
    """
    units = [("main", cfg)]
    if cfg["test_project"] is not None:
        units.append(("test_project", cfg["test_project"]))
    return units


def unit_tool_names(cfg, cmake_key, fallback_key):
    """按单元构建系统返回要用的工具名列表。

    Args:
        cfg (dict): 完整配置。
        cmake_key (str): cmake 单元使用的 ``[tools]`` 键名。
        fallback_key (str): qmake 单元使用的 ``[tools]`` 键名。

    Returns:
        list[str]: 每个构建单元对应的工具名。
    """
    names = []
    for _label, unit in build_units(cfg):
        names.append(cfg["tools"][cmake_key]
                     if unit["build_system"] == "cmake"
                     else cfg["tools"][fallback_key])
    return names


def _executable_pattern(path):
    """返回补充可执行文件后缀后的匹配模式。

    glob 通配符本身能命中带后缀的文件（``tst_*`` 会匹配 ``tst_a.exe``），
    只有把可执行文件基名写死（``build/ci/tst_app``）时才需要补后缀。

    Args:
        path (str): 已解析为绝对路径的匹配模式。

    Returns:
        str | None: 需要补充时返回新模式；不需要或已是带后缀名时返回 None。
    """
    suffix = host.exe_suffix()
    if not suffix or path.lower().endswith(suffix.lower()):
        return None
    return path + suffix


def expand_executables(patterns, root, required):
    """把测试可执行文件的 glob 展开成具体路径。

    ``required`` 为 False 时直接返回配置中的模式串，不访问文件系统：
    ``Stage.plan`` 必须是纯函数，dry-run 显示的内容不能随构建产物是否已经
    存在而变化。执行时 ``required`` 为 True，才展开 glob 并校验可执行权限。

    Args:
        patterns (list[str]): 配置里的可执行文件模式列表。
        root (str): 项目根目录，用于解析相对模式。
        required (bool): 为 True 时展开 glob；为 False 时原样返回模式。

    Returns:
        list: 展开后的路径列表，或配置中的模式串列表。

    Raises:
        StageError: ``required`` 为 True 时模式没有匹配到可执行文件，或匹配到
            的文件没有执行权限。这是构建产物的运行期问题，不是配置错误。
    """
    if not required:
        return list(patterns)
    result = []
    seen = set()
    for pattern in patterns:
        absolute = resolve(root, pattern)
        matches = sorted(glob.glob(absolute))
        if not matches:
            suffixed = _executable_pattern(absolute)
            if suffixed is not None:
                matches = sorted(glob.glob(suffixed))
        files = [item for item in matches if os.path.isfile(item)]
        if not files:
            raise StageError(
                "test executable pattern matched no file: {0}".format(pattern))
        for path in files:
            if not host.is_executable(path):
                raise StageError(
                    "test executable is not executable: {0}".format(
                        display_path(path, root)))
            key = os.path.normcase(os.path.abspath(path))
            if key in seen:
                continue
            seen.add(key)
            result.append(path)
    return result
