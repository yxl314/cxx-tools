# -*- coding: utf-8 -*-
"""内置扩展在 standardize 流水线中的 check/apply 行为。"""

from pathlib import Path
import contextlib
import io as io_module
import sys
import tempfile
import unittest

PROJECT_ROOT = str(Path(__file__).resolve().parents[3])
sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.standardize import main


def _run(args):
    out = io_module.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(args)
    return code, out.getvalue()


class TestBuiltinExtensionsFlow(unittest.TestCase):
    """内置头文件扩展只通过暂存区生效。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.header = self.root / "src" / "widget.hpp"
        self.header.parent.mkdir(parents=True)
        self.original = (
            "class Widget\n{\npublic:\n  void run();\n\n"
            "  int value = 0;\n};\n")
        self.header.write_text(self.original, encoding="utf-8")
        self.config = self.root / "standardize.toml"

    def tearDown(self):
        self._tmp.cleanup()

    def _write_config(self, extensions):
        self.config.write_text(
            '[standardize]\npaths = ["src"]\nformat = false\ntidy = false\n'
            'extensions = [' + extensions + ']\n', encoding="utf-8")

    def test_builtin_extension_check_then_apply(self):
        self._write_config('"order_header_sections"')
        code, output = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 1)
        self.assertIn(
            "extension order_header_sections: classes=1, skipped=0", output)
        self.assertEqual(self.header.read_text(encoding="utf-8"), self.original)

        code, _ = _run(["--root", str(self.root), "--apply"])
        self.assertEqual(code, 0)
        after = self.header.read_text(encoding="utf-8")
        self.assertIn("public:\n  int value", after)

        code, _ = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 0)

    def test_align_comments_reports_comment_counts(self):
        self.header.write_text(
            "class Widget\n{\npublic:\n"
            "  /// \\brief run.\n  void run();\n};\n",
            encoding="utf-8")
        self._write_config('"align_comments"')
        code, output = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 1)
        self.assertIn(
            "extension align_comments: doxygen=1, members=0", output)

    def test_external_apply_runs_after_builtin_stage(self):
        marker = self.root / "applied.txt"
        script = self.root / "apply_header.py"
        script.write_text(
            "import pathlib, sys\n"
            "text = pathlib.Path('src/widget.hpp').read_text(encoding='utf-8')\n"
            "pathlib.Path(sys.argv[1]).write_text(\n"
            "    'seen' if 'public:\\n  int value' in text else 'missing',\n"
            "    encoding='utf-8')\n",
            encoding="utf-8")
        self._write_config(
            '"order_header_sections",\n'
            '  { name = "external", check = ["%s", "%s", "%s"], '
            'apply = ["%s", "%s", "%s"] }' % (
                sys.executable.replace("\\", "/"), script.as_posix(),
                marker.as_posix(), sys.executable.replace("\\", "/"),
                script.as_posix(), marker.as_posix()))
        self.assertEqual(
            _run(["--root", str(self.root), "--check"])[0], 1)
        self.assertEqual(
            _run(["--root", str(self.root), "--apply"])[0], 0)
        self.assertEqual(marker.read_text(encoding="utf-8"), "seen")

    def test_external_check_sees_builtin_staged_result(self):
        marker = self.root / "seen.txt"
        script = self.root / "check_header.py"
        script.write_text(
            "import pathlib, sys\n"
            "text = pathlib.Path('src/widget.hpp').read_text(encoding='utf-8')\n"
            "pathlib.Path(sys.argv[1]).write_text(\n"
            "    'seen' if 'public:\\n  int value' in text else 'missing',\n"
            "    encoding='utf-8')\n"
            "sys.exit(0 if 'public:\\n  int value' in text else 1)\n",
            encoding="utf-8")
        self._write_config(
            '"order_header_sections",\n'
            '  { name = "external", check = ["%s", "%s", "%s"], '
            'apply = ["%s", "%s", "%s"] }' % (
                sys.executable.replace("\\", "/"), script.as_posix(),
                marker.as_posix(), sys.executable.replace("\\", "/"),
                script.as_posix(), marker.as_posix()))
        code, output = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 1)
        self.assertEqual(marker.read_text(encoding="utf-8"), "seen")
        self.assertIn("extension external check", output)


if __name__ == "__main__":
    unittest.main()
