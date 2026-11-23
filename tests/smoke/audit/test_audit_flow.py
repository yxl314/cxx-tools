# -*- coding: utf-8 -*-
"""冒烟：核心完整业务流程（配置 → 检查 → 报告 → 退出码 0）。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.bootstrap import subprocess_env

from tests.support.audit.cli_flow import read_summary
from tests.support.audit.fakes import write_fake_tool
from tests.support.audit.project import prepare_project, write_text
from tests.support.audit.project import temp_project

BODY = """
[project]
name = "smoke"
root = "."
build_system = "cmake"
target = "demo"

[tidy]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false
[ubsan]
enabled = false

[compat]
rules = ["enum_class"]
report = "reports/compat.txt"

[cpd]
enabled = true
dirs = ["src"]
report = "reports/cpd.txt"
"""

class TestAuditFlow(unittest.TestCase):
    """core happy path：all 全流程退出码 0。"""

    def test_all_checks_pass_returns_zero_and_writes_reports(self):
        with temp_project() as root:
            write_text(root / "audit.toml", BODY)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            write_fake_tool(bin_dir, "pmd",
                            'echo "No duplicates found"\nexit 0\n')
            env = subprocess_env()
            env["PATH"] = str(bin_dir)
            proc = subprocess.Popen(
                [sys.executable, "-m", "cxx_tools.audit", "-c", "audit.toml", "all"],
                cwd=str(root), env=env, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True)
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
