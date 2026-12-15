# -*- coding: utf-8 -*-
"""路径解析、边界判断、目录创建与可执行文件定位。

四个工具共用：路径是否绝对/是否在根内、配置值解析、目录创建、相对显示
路径与构建产物定位。文件复制/删除在 :mod:`cxx_tools.common.fs`。
负责平台差异的只有 :mod:`cxx_tools.common.host`。
"""

import glob
import os
import tempfile
from pathlib import Path

from . import host


# 可执行位掩码：构建产物定位/权限判断共用一个常量。
EXECUTABLE_BITS = 0o111


def is_absolute_path(value):
    """判断路径是否为绝对路径（兼容 Python 3.13+ 的 Windows 语义）。

    CPython 3.13 起 ``ntpath.isabs()`` 不再把单分隔符开头的 rooted path
    （``\\foo``、``/foo``）视为绝对路径；但这类路径在 Windows 上的实际语义
    仍是"从当前驱动器根开始"，按相对路径拼接会解析到错误位置。Windows 上
    额外把 ``/``、``\\`` 开头视为绝对；POSIX 上反斜杠是合法文件名字符，
    保持 ``os.path.isabs()`` 的原始语义，不把 ``\\foo`` 当绝对路径。

    Args:
        value (str): 待检查的路径。

    Returns:
        bool: 绝对路径（含 Windows 的 rooted path）返回 True。
    """
    if os.path.isabs(value):
        return True
    if not host.is_windows():
        return False
    if value.startswith(("/", "\\")):
        return True
    return len(value) > 2 and value[1] == ":" and value[2] in ("/", "\\")


def extend_path(path: str | os.PathLike) -> str:
    r"""给 Windows 长路径加 ``\\?\`` 前缀（其它平台原样返回）。

    Windows 的普通 Win32 API 受 ``MAX_PATH``（260）限制；超过后创建/删除/
    复制文件会以 ``ENAMETOOLONG`` 或 ``WinError 3/123`` 失败。``\\?\``
    前缀让路径按长路径处理（不经过 Win32 归一化）。UNC 路径用
    ``\\?\UNC\server\share\...`` 形式。只有绝对路径才能加前缀：
    相对路径与缺少盘符的 rooted path 原样返回，避免拼出非法路径。

    Args:
        path (str | os.PathLike): 任意路径。

    Returns:
        str: Windows 上加了长路径前缀的路径；其它平台/无法加前缀时原样返回。
    """
    value = os.fspath(path)
    if isinstance(value, bytes):
        return value
    text = str(value)
    if not host.is_windows():
        return text
    if text.startswith("\\\\?\\"):
        # 已经是扩展路径（含 \\?\UNC\ 形式），不重复加前缀。
        return text
    normalized = text.replace("/", "\\")
    if not is_absolute_path(normalized):
        return text
    if normalized.startswith("\\\\"):
        # UNC：\\server\share\... → \\?\UNC\server\share\...
        return "\\\\?\\UNC\\" + normalized[2:]
    if len(normalized) > 1 and normalized[1] == ":":
        return "\\\\?\\" + normalized
    # 单前导分隔符的 rooted path 没有盘符，加前缀会得到非法路径。
    return text


def resolve(base, value):
    """把配置中的路径解析为绝对路径。

    Args:
        base (str): 作为基准的目录。
        value (str): 配置中的路径值。

    Returns:
        str: 绝对路径。
    """
    if is_absolute_path(value):
        absolute = os.path.abspath(value)
    else:
        absolute = os.path.abspath(os.path.join(base, value))
    # macOS 的 /tmp、/var、/etc 是指向 /private/... 的系统别名；配置里可能
    # 写 /tmp/proj，而 getcwd() 给出 /private/tmp/proj。这里只吸收这类系统
    # 别名，保持 Linux/Windows 的 abspath 语义。
    #
    # 注意不能无条件 realpath：``clean_paths`` 等配置项本身可以是指向目录的
    # 用户符号链接，解析它会删错目标（CI-5 回归：两个链接解析到同一 build
    # 目录时只留一个）。用户符号链接由写/删边界检查按 realpath 单独判断。
    if host.is_macos():
        return _canonical_posix_alias(absolute)
    return absolute


def _canonical_posix_alias(path):
    """吸收 macOS 系统顶层别名（``/tmp``、``/var``、``/etc``）的 ``/private`` 前缀。

    ``os.getcwd()`` 在 macOS 上返回的是解析后的路径（``/private/tmp/...``），
    而用户配置常写 ``/tmp/...``；两者必须能比较相等。这里只处理"真实路径
    等于 ``/private`` + 原路径"这一种情况，用户目录里的任意符号链接保持原样。

    Args:
        path (str): 绝对路径。

    Returns:
        str: 规范化后的绝对路径。
    """
    real = os.path.realpath(path)
    if real == path:
        return path
    if real == os.sep + "private" + path:
        return real
    return path


def is_within(root, path):
    """判断路径是否位于根目录内（包含根目录本身）。

    Args:
        root (str): 根目录。
        path (str): 待检查路径。

    Returns:
        bool: path 在 root 内或等于 root 时返回 True。
    """
    root = os.path.abspath(root)
    path = os.path.abspath(path)
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        return False
    if is_absolute_path(rel):
        return False
    return rel == os.curdir or not (
        rel == os.pardir or rel.startswith(os.pardir + os.sep))


def is_within_real(root, path):
    """判断路径解析符号链接后是否仍位于根目录真实路径内。

    ``is_within`` 只比较 abspath：项目内一个指向项目外的符号链接会让校验
    通过，但写文件/删除目录实际发生在项目外。写、删类边界检查需要先解析
    ``realpath`` 再比较。项目内合法的符号链接（解析后仍在项目内）不受影响；
    path 不存在时也按已存在父目录解析，可安全用于"即将创建的文件"。

    Args:
        root (str): 根目录。
        path (str): 待检查路径。

    Returns:
        bool: 解析符号链接后位于根内（含根本身）时返回 True。
    """
    try:
        root_real = os.path.realpath(root)
        path_real = os.path.realpath(path)
    except OSError:
        return False
    return is_within(root_real, path_real)


#: 大小写不敏感文件系统探测结果缓存：键是目录绝对路径。
_CASE_INSENSITIVE_CACHE: dict[str, bool] = {}

#: 探测用临时文件前缀。带大写字符，才能用大小写变体访问同一路径。
_CASE_PROBE_PREFIX = ".CxxCaseProbe-"


def _probe_case_insensitive(directory):
    """在目录里创建临时文件，用大小写变体访问判断文件系统是否大小写不敏感。

    Args:
        directory (str): 已存在的目录。

    Returns:
        bool | None: 不敏感为 True、敏感为 False；目录不可写/探测出错时为
        None，由调用方保守按敏感处理。
    """
    path = None
    try:
        handle, path = tempfile.mkstemp(
            prefix=_CASE_PROBE_PREFIX, suffix=".tmp", dir=directory)
        os.close(handle)
        parent, name = os.path.split(path)
        variant = name.swapcase()
        if variant == name:
            return None
        return os.path.exists(os.path.join(parent, variant))
    except (OSError, ValueError):
        return None
    finally:
        if path is not None:
            try:
                os.unlink(path)
            except OSError:
                pass


def _detect_case_insensitive(directory: str) -> bool:
    """在目录（或最近的已存在祖先）上探测文件系统大小写语义。

    探测失败（只读目录、权限不足、目录全部不存在等）保守返回 False，
    与"大小写敏感"的保守语义一致。

    Args:
        directory (str): 绝对目录路径。

    Returns:
        bool: 文件系统大小写不敏感时返回 True。
    """
    candidate = directory
    while True:
        if os.path.isdir(candidate):
            try:
                return _probe_case_insensitive(candidate) is True
            except Exception:  # 探测绝不能影响路径判断：失败按敏感处理
                return False
        parent = os.path.dirname(candidate)
        if not parent or parent == candidate:
            return False
        candidate = parent


def is_case_insensitive(directory=None) -> bool:
    """判断目录所在文件系统是否大小写不敏感（结果按目录缓存）。

    Windows 恒为 True（NTFS 默认不敏感，``os.path.normcase`` 也按此语义）。
    其它平台在目录里创建临时文件、再用大小写变体访问来判断：macOS 默认
    APFS 不敏感，Linux ext4 敏感。目录不存在时用最近的已存在祖先探测；
    探测失败保守视为敏感。缓存按目录绝对路径生效，避免每个文件都探测。

    Args:
        directory (str | os.PathLike | None): 目录；None 表示当前目录。

    Returns:
        bool: 文件系统大小写不敏感时返回 True。
    """
    if host.is_windows():
        return True
    if directory is None or str(directory) == "":
        key = os.getcwd()
    else:
        key = os.path.abspath(os.fspath(directory))
    if key in _CASE_INSENSITIVE_CACHE:
        return _CASE_INSENSITIVE_CACHE[key]
    result = _detect_case_insensitive(key)
    _CASE_INSENSITIVE_CACHE[key] = result
    return result


def same_path(left, right):
    """判断两个路径是否等价。

    Windows 用 ``normcase`` 折叠大小写；POSIX 上若所在文件系统不区分大小写
    （macOS 默认 APFS），同样把大小写差异视为同一路径，避免同一文件在
    大小写写法不同时被当成两个路径（去重/边界判断会漏）。

    Args:
        left (str | os.PathLike): 第一个路径。
        right (str | os.PathLike): 第二个路径。

    Returns:
        bool: 规范化大小写后相同返回 True。
    """
    if host.is_windows():
        return os.path.normcase(left) == os.path.normcase(right)
    left_text = os.fspath(left)
    right_text = os.fspath(right)
    if isinstance(left_text, bytes) or isinstance(right_text, bytes):
        return left_text == right_text
    if is_case_insensitive(os.path.dirname(os.path.abspath(left_text))):
        return left_text.casefold() == right_text.casefold()
    return left_text == right_text


def path_key(path) -> str:
    """返回路径去重/比较用的键：绝对化并折叠平台大小写。

    同一份路径可能以相对/绝对、``str``/``Path`` 两种形态出现；去重集合与
    大小写不敏感的平台比较都要先归一。与 ``same_path`` 的区别是它只做
    规范化、不比较；与 ``realpath`` 的区别是不解析符号链接（去重要保留
    用户给出的路径形态时不该跟着链接走）。

    Args:
        path (str | os.PathLike): 任意路径形态。

    Returns:
        str: 规范化后的路径键。
    """
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def ensure_dir(path: str | os.PathLike) -> Path:
    """创建目录并返回该目录。

    Args:
        path (str | os.PathLike): 待创建的目录；配置层给的是 ``str``，内部
            调用方给的是 ``Path``，两种都接受。

    Returns:
        Path: 同一个目录路径。
    """
    target = Path(path)
    # Windows 长路径（≥260）的目录创建同样需要 \\?\ 前缀，否则深目录树
    # 在半路就以 ENAMETOOLONG 失败；返回值仍是原路径形态。
    Path(extend_path(target)).mkdir(parents=True, exist_ok=True)
    return target


def display_path(path: str | os.PathLike, root: str | os.PathLike) -> str:
    """将路径转换为相对项目根目录的显示路径。

    Args:
        path (str | os.PathLike): 待显示的路径。配置层给出的是 ``str``，
            内部调用方多用 ``Path``，两种都接受。
        root (str | os.PathLike): 项目根目录。

    Returns:
        str: 相对路径；不在根目录内时返回原路径。
    """
    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve()))
    except ValueError:
        return str(path)


def find_executable(build_dir: Path, target: str) -> Path | None:
    """在构建目录中查找目标可执行文件。

    Windows 的构建产物是 ``<target>.exe``；候选名因此按 :func:`host.exe_suffix`
    补一次后缀（target 已带 ``.exe`` 时不重复补）。POSIX 上后缀为空串，
    候选只有原始目标名。``target`` 是字面文件名（可以含相对路径），即使它
    带 ``[]*?`` 之类的字符也不按 glob 解释：``demo[1]`` 只找名为
    ``demo[1]`` 的产物，不会匹配到 ``demo1``。

    Args:
        build_dir (Path): 构建目录。
        target (str): 目标可执行文件名。

    Returns:
        Path | None: 找到的可执行文件路径；找不到时为 None。
    """
    suffixes = [""]
    suffix = host.exe_suffix()
    if target and suffix and not target.lower().endswith(suffix):
        suffixes.append(suffix)
    candidates: list[Path] = []
    if target:
        for sub in ("", "bin", "app", "release", "debug"):
            for name_suffix in suffixes:
                candidates.append(
                    (build_dir / sub / (target + name_suffix)).resolve())
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    if target:
        matches = []
        for name_suffix in suffixes:
            # rglob 的模式语法会把 target 里的 []*? 当通配符；按字面文件名
            # 转义后再递归查找。
            pattern = glob.escape(target + name_suffix)
            matches.extend(
                path for path in build_dir.rglob(pattern)
                if path.is_file() and os.access(path, os.X_OK))
        if matches:
            return sorted(matches, key=lambda path: len(path.parts))[0]
    return None
