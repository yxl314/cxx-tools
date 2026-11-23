# -*- coding: utf-8 -*-
"""``tools/quality.py arch`` 的单元测试：import 图与兼容壳规则。"""

import os
from pathlib import Path
import sys
import tempfile
import unittest


from tests.support.quality_gate import REPO_ROOT, load_tool

quality = load_tool("quality")


class TestArchGate(unittest.TestCase):
    """规则命中、放行与仓库自检。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, rel_path, text=""):
        """在临时仓库里写一个文件。"""
        path = self.root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def rules(self, violations):
        """返回违规规则名集合。"""
        return {item["rule"] for item in violations}

    def test_repository_arch_gate_passes(self):
        """仓库自身满足 arch 门禁。"""
        self.assertEqual([], quality.arch_metrics(REPO_ROOT))

    def test_common_importing_business_is_violation(self):
        """common 不得 import 业务模块。"""
        self.write("src/cxx_tools/common/bad.py", "from ..ci import main\n")
        violations = quality.arch_metrics(str(self.root))
        self.assertIn("common-imports-business", self.rules(violations))

    def test_business_cross_import_is_violation(self):
        """业务模块之间不得互相 import。"""
        self.write("src/cxx_tools/audit/bad.py", "from ..pkg import core\n")
        violations = quality.arch_metrics(str(self.root))
        self.assertIn("business-cross-import", self.rules(violations))

    def test_src_third_party_import_is_violation(self):
        """src 只允许标准库与 cxx_tools 自身。"""
        self.write("src/cxx_tools/common/bad.py", "import requests\n")
        violations = quality.arch_metrics(str(self.root))
        self.assertIn("third-party-import", self.rules(violations))

    def test_unused_import_is_violation(self):
        """src 里导入了但没使用的名字是违规。"""
        self.write("src/cxx_tools/common/bad.py",
                   "import json\n\n\nVALUE = 1\n")
        violations = quality.arch_metrics(str(self.root))
        self.assertIn("unused-import", self.rules(violations))

    def test_used_import_passes(self):
        """被使用的导入与 __all__ 导出不算未使用。"""
        self.write("src/cxx_tools/common/good.py",
                   "import json\n\nfrom os import path\n\n"
                   "def dump(value, name):\n"
                   "    return path.join(name, json.dumps(value))\n")
        self.write("src/cxx_tools/common/pkg.py",
                   "from .good import dump\n\n__all__ = [\"dump\"]\n")
        violations = quality.arch_metrics(str(self.root))
        self.assertNotIn("unused-import", self.rules(violations))

    def test_tests_allowed_modules_pass(self):
        """tests 允许标准库、cxx_tools、tests 与仓库根 check。"""
        self.write("tests/unit/ok.py",
                   "import os\nimport check\n"
                   "from tests.support import bootstrap\n"
                   "from cxx_tools.common import paths\n")
        self.assertEqual([], quality.arch_metrics(str(self.root)))

    def test_tests_third_party_import_is_violation(self):
        """tests 不允许第三方依赖。"""
        self.write("tests/unit/bad.py", "import requests\n")
        violations = quality.arch_metrics(str(self.root))
        self.assertIn("tests-third-party-import", self.rules(violations))

    def test_compat_shim_is_violation(self):
        """已删除的兼容壳不得重新加入。"""
        self.write("src/cxx_tools/audit/process.py", "X = 1\n")
        violations = quality.arch_metrics(str(self.root))
        self.assertIn("compat-shim-present", self.rules(violations))

    def test_cmd_arch_returns_zero_for_repository(self):
        """arch 子命令在仓库上以 0 退出。"""
        self.assertEqual(0, quality.main(["arch"]))


if __name__ == "__main__":
    unittest.main()
