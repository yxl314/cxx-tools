# -*- coding: utf-8 -*-
"""冒烟：核心完整业务流程（配置 → 检查 → 报告 → 退出码 0）。"""

import subprocess
import sys
import unittest

from tests.support.bootstrap import subprocess_env

from tests.support.audit.cli_flow import read_summary
from tests.support.audit.fakes import write_fake_tool
from tests.support.audit.project import write_text
from tests.support.audit.project import temp_project

BODY = """
[project]
name = "smoke"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
[asan]
[debug]
[ubsan]

[compat]
rules = ["enum_class"]
report = "reports/compat.txt"

[cpd]
dirs = ["src"]
report = "reports/cpd.txt"
"""

class TestAuditFlow(unittest.TestCase):
    """core happy path：组合检查全流程退出码 0。"""

    def test_combined_checks_pass_returns_zero_and_writes_reports(self):
        with temp_project() as root:
            write_text(root / "audit.toml", BODY)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_tool(
                bin_dir, "pmd",
                "printf '<pmd-cpd></pmd-cpd>\\n'\nexit 0\n",
                "echo ^<pmd-cpd^>^</pmd-cpd^>\r\nexit /b 0\r\n")
            # Windows 的 pmd 启动器（.bat/.cmd）要求 PATH 里有 java，否则
            # cpd 按环境缺工具 SKIPPED、不写报告（覆盖后门修复后的既定
            # 行为）。本用例验证"组合检查各自写报告"，因此补一个假 java。
            write_fake_tool(
                bin_dir, "java",
                "exit 0\n",
                "exit /b 0\r\n")
            env = subprocess_env()
            env["PATH"] = str(bin_dir)
            proc = subprocess.Popen(
                [sys.executable, "-m", "cxx_tools.audit", "-c", "audit.toml",
                 "compat", "cpd"],
                cwd=str(root), env=env, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                errors="replace")
            stdout, stderr = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, stderr)
            summary = read_summary(root)
            self.assertTrue(summary["ok"])
            self.assertTrue((root / "reports" / "compat.txt").is_file())
            self.assertTrue((root / "reports" / "cpd.txt").is_file())
            self.assertNotIn("Traceback", stderr)
            self.assertTrue(stdout.strip())

if __name__ == "__main__":
    unittest.main()
