# -*- coding: utf-8 -*-
"""POSIX 薄壳 check.sh 的探针：需要真实 sh，工具缺失时 blocked 失败。"""

from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from tests.support.ci.fakes import FakeTool
from tests.support.requirements import needs_tool


class TestCheckSh(unittest.TestCase):
    """check.sh 在真实 POSIX shell 下能从其它目录定位项目根。"""

    @unittest.skipIf(os.name == "nt", "check.sh 是 POSIX 薄壳")
    @needs_tool("sh")
    def test_check_sh_runs_pipeline_from_other_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "project"
            project.mkdir()
            elsewhere = Path(tmp) / "elsewhere"
            elsewhere.mkdir()
            tool = FakeTool(str(project), name="fake-build")
            (project / "ci.toml").write_text(
                '[build]\nmode = "command"\ncommand = ["{0}"]\n'
                '[test]\nframework = "none"\n'.format(tool.config_path),
                encoding="utf-8")
            for name in ("check.py", "check.sh"):
                shutil.copy(str(Path(PROJECT_ROOT) / name),
                            str(project / name))
            environment = dict(os.environ)
            environment["CXX_TOOLS_HOME"] = PROJECT_ROOT
            process = subprocess.Popen(
                ["sh", str(project / "check.sh"), "ci"],
                cwd=str(elsewhere), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=environment)
            _stdout, stderr = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0,
                         (stderr or b"").decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main()
