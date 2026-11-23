# -*- coding: utf-8 -*-
"""``tools/semantic_dup.py`` 的指纹口径。"""

import os
import tempfile
import unittest


from tests.support.quality_gate import load_tool

semantic = load_tool("semantic_dup")


class TestSemanticFingerprints(unittest.TestCase):
    """抽象占位钩子不算重复实现，长度口径跨 Python 版本稳定。"""

    def write(self, directory, name, text):
        """写一个临时 Python 文件并返回路径。"""
        path = os.path.join(directory, name)
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(text)
        return path

    def test_abstract_hooks_are_not_fingerprinted(self):
        """只有 docstring + raise NotImplementedError 的函数是占位钩子。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(
                tmp, "hooks.py",
                "class Base:\n"
                "    def run(self, cfg):\n"
                "        \"\"\"子类实现。\"\"\"\n"
                "        raise NotImplementedError\n")
            self.assertEqual([], semantic.callable_fingerprints(path))

    def test_real_reimplementation_is_fingerprinted(self):
        """有真实逻辑的函数仍参与比对。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write(
                tmp, "impl.py",
                "def run(cfg):\n"
                "    \"\"\"执行。\"\"\"\n"
                "    value = cfg.get(\"key\") or []\n"
                "    return [item for item in value if item]\n")
            found = semantic.callable_fingerprints(path)
            self.assertEqual(["run"], [name for name, _line, _digest, _size
                                       in found])


if __name__ == "__main__":
    unittest.main()
