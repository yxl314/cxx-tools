# -*- coding: utf-8 -*-
"""测试用临时工程与配置文本构造（非替身，供单元/集成共用）。"""

import contextlib
from pathlib import Path
import tempfile

from cxx_tools.audit.config.parse import load_config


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
def temp_project():
    """临时目录 + 最小工程 fixture 的上下文管理器。

    用例只写 ``with temp_project() as root:``，三段式启动样板由本函数完成；
    退出时自动清理临时目录。

    Yields:
        Path: 已准备好的最小项目根目录。
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        prepare_project(root)
        yield root
