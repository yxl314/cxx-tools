# -*- coding: utf-8 -*-
"""ci 文档与示例的最低版本声明（CI-9）。

build（CMake）阶段固定使用 ``cmake --build --parallel``，该选项自 CMake
3.12 起提供；文档与示例必须声明同一最低版本，否则用户在旧版 CMake 上会
遇到运行期失败。本测试保证"代码行为 / 文档 / 示例"三者不漂移。
"""

import os
import re
import unittest


from tests.support.bootstrap import REPO_ROOT


#: build 阶段使用的 ``cmake --build --parallel`` 所需的最低 CMake 版本。
MINIMUM_CMAKE_VERSION = (3, 12)

_VERSION_RE = re.compile(r"cmake_minimum_required\s*\(\s*VERSION\s+([\d.]+)")


def _read(relative):
    with open(os.path.join(REPO_ROOT, relative), encoding="utf-8") as stream:
        return stream.read()


def _version_tuple(text):
    return tuple(int(part) for part in text.split("."))


class TestCmakeMinimumVersion(unittest.TestCase):
    """CI-9：文档与示例都声明 CMake >= 3.12。"""

    def test_readme_declares_minimum_cmake_version(self):
        text = _read(os.path.join("docs", "ci", "README.md"))
        self.assertIn("3.12", text)
        self.assertIn("--parallel", text)

    def test_reference_documents_parallel_build_requirement(self):
        text = _read(os.path.join("docs", "ci", "ci.md"))
        self.assertIn("3.12", text)
        self.assertIn("--parallel", text)

    def test_example_projects_require_documented_minimum(self):
        """cxx-ci 自动构建的 CMake 示例不得声称支持更旧的 CMake。"""
        projects = os.path.join("examples", "ci", "projects")
        checked = 0
        for name in sorted(os.listdir(os.path.join(REPO_ROOT, projects))):
            project_dir = os.path.join(REPO_ROOT, projects, name)
            config_path = os.path.join(project_dir, "ci.toml")
            if not os.path.isfile(config_path):
                continue
            config = _read(os.path.join(projects, name, "ci.toml"))
            if 'mode = "custom"' in config or 'mode = "script"' in config:
                # 自定义构建模式不经过 cxx-ci 的 --parallel 命令。
                continue
            for root, _dirs, files in os.walk(project_dir):
                if "CMakeLists.txt" not in files:
                    continue
                relative = os.path.relpath(
                    os.path.join(root, "CMakeLists.txt"), REPO_ROOT)
                text = _read(relative)
                match = _VERSION_RE.search(text)
                if match is None:
                    continue
                checked += 1
                with self.subTest(example=relative):
                    self.assertGreaterEqual(
                        _version_tuple(match.group(1)),
                        MINIMUM_CMAKE_VERSION,
                        "{0} 声明的最低 CMake 版本低于 {1}".format(
                            relative, ".".join(
                                str(part) for part in MINIMUM_CMAKE_VERSION)))
        self.assertGreaterEqual(checked, 3)


if __name__ == "__main__":
    unittest.main()
