# -*- coding: utf-8 -*-
"""头文件内部步骤（header_steps 开关）在 standardize 流水线中的行为。"""

from pathlib import Path
import contextlib
import io as io_module
import sys
import tempfile
import unittest


from cxx_tools.standardize.cli import main
from tests.support.ci.fakes import FakeTool


def _run(args):
    out = io_module.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(args)
    return code, out.getvalue()


class TestHeaderStepsFlow(unittest.TestCase):
    """显式开启 header_steps 时内部步骤在流水线末尾执行，只通过暂存区生效。"""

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
        (self.root / ".clang-format").write_text(
            "BasedOnStyle: LLVM\n", encoding="utf-8")
        self.formatter = FakeTool.clang_format(str(self.root))

    def tearDown(self):
        self._tmp.cleanup()

    def _write_config(self, extra="", header_steps=True, format_enabled=True):
        if header_steps:
            steps_line = "header_steps = true\n"
        else:
            steps_line = ""
        self.config.write_text(
            '[standardize]\npaths = ["src"]\ntidy = false\n'
            'format = {0}\n{1}clang_format = "{2}"\n{3}'.format(
                "true" if format_enabled else "false", steps_line,
                self.formatter.config_path, extra),
            encoding="utf-8")

    def test_header_steps_check_then_apply(self):
        self._write_config()
        code, output = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 1)
        self.assertIn(
            "header step order_header_sections: classes=1, skipped=0", output)
        self.assertIn("header step align_comments: doxygen=0, members=0", output)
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
        self._write_config()
        code, output = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 1)
        self.assertIn(
            "header step align_comments: doxygen=1, members=0", output)

    def test_external_apply_runs_after_header_steps(self):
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
            'extensions = [\n'
            '  { name = "external", check = ["%s", "%s", "%s"], '
            'apply = ["%s", "%s", "%s"] },\n'
            ']\n' % (
                sys.executable.replace("\\", "/"), script.as_posix(),
                marker.as_posix(), sys.executable.replace("\\", "/"),
                script.as_posix(), marker.as_posix()))
        self.assertEqual(
            _run(["--root", str(self.root), "--check"])[0], 1)
        self.assertEqual(
            _run(["--root", str(self.root), "--apply"])[0], 0)
        self.assertEqual(marker.read_text(encoding="utf-8"), "seen")

    def test_external_check_sees_header_steps_staged_result(self):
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
            'extensions = [\n'
            '  { name = "external", check = ["%s", "%s", "%s"], '
            'apply = ["%s", "%s", "%s"] },\n'
            ']\n' % (
                sys.executable.replace("\\", "/"), script.as_posix(),
                marker.as_posix(), sys.executable.replace("\\", "/"),
                script.as_posix(), marker.as_posix()))
        code, output = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 1)
        self.assertEqual(marker.read_text(encoding="utf-8"), "seen")
        self.assertIn("extension external check", output)


    def test_header_steps_disabled_by_default(self):
        """不写 header_steps 时默认不重排/对齐，也没有内部步骤统计。"""
        self._write_config(header_steps=False)
        code, output = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 0)
        self.assertNotIn("header step", output)
        self.assertEqual(self.header.read_text(encoding="utf-8"), self.original)

    def test_header_steps_skipped_when_format_disabled(self):
        """header_steps=true 但 format=false（配置或 --no-format）时同样跳过。"""
        noop = FakeTool(self.root, name="noop-extension")
        extra = (
            'extensions = [\n'
            '  { name = "noop", check = ["%s", "--check"], '
            'apply = ["%s", "--apply"] },\n'
            ']\n' % (noop.config_path, noop.config_path))
        self._write_config(header_steps=True, format_enabled=False,
                           extra=extra)
        code, output = _run(["--root", str(self.root), "--check"])
        self.assertEqual(code, 0)
        self.assertNotIn("header step", output)
        self.assertEqual(self.header.read_text(encoding="utf-8"), self.original)

        # format 在配置里开启，但被 --no-format 覆盖关闭。
        self._write_config(header_steps=True, extra=extra)
        code, output = _run(
            ["--root", str(self.root), "--no-format", "--check"])
        self.assertEqual(code, 0)
        self.assertNotIn("header step", output)
        self.assertEqual(self.header.read_text(encoding="utf-8"), self.original)

    def test_external_apply_is_not_realigned_when_header_steps_disabled(self):
        """默认关闭时外部 apply 改动头文件后不补跑内部步骤。"""
        broken = (
            "class Widget\n{\npublic:\n  int value = 0;\n\n"
            "  void run();\n};\n")
        script = self.root / "break_layout.py"
        script.write_text(
            "import pathlib\n"
            "pathlib.Path('src/widget.hpp').write_text(\n"
            "    'class Widget\\n{\\npublic:\\n  int value = 0;\\n\\n"
            "  void run();\\n};\\n',\n"
            "    encoding='utf-8')\n",
            encoding="utf-8")
        self._write_config(
            header_steps=False,
            extra=(
                'extensions = [\n'
                '  { name = "external", check = ["%s", "%s"], '
                'apply = ["%s", "%s"] },\n'
                ']\n' % (
                    sys.executable.replace("\\", "/"), script.as_posix(),
                    sys.executable.replace("\\", "/"), script.as_posix())))
        # 先跑一次普通模式生成暂存区（无改动），再走 --apply 触发外部命令。
        self.assertEqual(_run(["--root", str(self.root), "--check"])[0], 0)
        self.assertEqual(_run(["--root", str(self.root), "--apply"])[0], 0)
        self.assertEqual(
            self.header.read_text(encoding="utf-8"), broken)

    def test_external_apply_changes_are_realigned_by_internal_steps(self):
        script = self.root / "break_layout.py"
        script.write_text(
            "import pathlib\n"
            "pathlib.Path('src/widget.hpp').write_text(\n"
            "    'class Widget\\n{\\npublic:\\n  int value = 0;\\n\\n"
            "  void run();\\n};\\n',\n"
            "    encoding='utf-8')\n",
            encoding="utf-8")
        self._write_config(
            'extensions = [\n'
            '  { name = "external", check = ["%s", "%s"], '
            'apply = ["%s", "%s"] },\n'
            ']\n' % (
                sys.executable.replace("\\", "/"), script.as_posix(),
                sys.executable.replace("\\", "/"), script.as_posix()))
        self.assertEqual(_run(["--root", str(self.root), "--check"])[0], 1)
        self.assertEqual(_run(["--root", str(self.root), "--apply"])[0], 0)
        after = self.header.read_text(encoding="utf-8")
        self.assertLess(after.index("public:\n  void run();"),
                        after.index("public:\n  int value"))

if __name__ == "__main__":
    unittest.main()
