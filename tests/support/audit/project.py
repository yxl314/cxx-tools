# -*- coding: utf-8 -*-
"""测试用临时工程与配置文本构造（非替身，供单元/集成共用）。"""

import contextlib
from pathlib import Path
import shutil
import tempfile
import time

from cxx_tools.audit.config.parse import load_config

# 临时目录清理重试：Windows（Defender/索引器）可能瞬时独占测试刚写出的
# 文件（例如 tidy 的 clang-tidy-db/*.tmp），cleanup 抛 WinError 32。
_CLEANUP_ATTEMPTS = 5
_CLEANUP_DELAY_SEC = 0.1


def write_text(path: Path, text: str) -> Path:
    """写文本文件并创建父目录。

    Args:
        path (Path): 目标路径。
        text (str): 文件内容。

    Returns:
        Path: 写入的路径。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def load_config_text(root: Path, body: str):
    """在 root 下写 audit.toml 并加载。

    Args:
        root (Path): 临时项目根目录。
        body (str): TOML 内容。

    Returns:
        Config: 解析后的配置。
    """
    return load_config(write_text(root / "audit.toml", body))


def prepare_project(root: Path) -> Path:
    """准备一个最小 CMake 工程目录（源码、CMakeLists）。

    Args:
        root (Path): 临时项目根目录。

    Returns:
        Path: 同一个根目录。
    """
    write_text(root / "src" / "a.cpp", "int main() { return 0; }\n")
    write_text(root / "CMakeLists.txt", "project(demo CXX)\n")
    return root


@contextlib.contextmanager
def temp_dir():
    """创建临时目录；清理时对 Windows 瞬时占用做有限重试。

    ``tempfile.TemporaryDirectory`` 在 Windows 上会因 Defender/索引器瞬时
    独占刚写出的文件而抛 ``WinError 32``（audit 的 tidy 会把清洗后的数据库
    写到 ``clang-tidy-db/`` 下，清理阶段最易命中）。单跑无法复现，属环境
    瞬时占用；重试几次后仍失败时用 ``ignore_errors`` 收尾——宁可让系统临时
    目录留残留，也不让用例随机变红。

    Yields:
        Path: 已创建的空临时目录。
    """
    path = Path(tempfile.mkdtemp())
    try:
        yield path
    finally:
        for attempt in range(_CLEANUP_ATTEMPTS):
            try:
                shutil.rmtree(path)
                break
            except FileNotFoundError:
                break
            except OSError:
                if attempt + 1 >= _CLEANUP_ATTEMPTS:
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    time.sleep(_CLEANUP_DELAY_SEC * (attempt + 1))


@contextlib.contextmanager
def temp_project():
    """临时目录 + 最小工程 fixture 的上下文管理器。

    用例只写 ``with temp_project() as root:``，三段式启动样板由本函数完成；
    退出时自动清理临时目录（Windows 瞬时占用时重试，见 :func:`temp_dir`）。

    Yields:
        Path: 已准备好的最小项目根目录。
    """
    with temp_dir() as tmp:
        root = Path(tmp)
        prepare_project(root)
        yield root
