# -*- coding: utf-8 -*-
"""common/config 统一配置读取层（load_toml + Reader）的单元测试。"""

import os
import tempfile
import unittest
import unittest.mock as mock


from cxx_tools.common.config import (Reader, _command_value, load_toml,
                                     reject_jobs_args, require_file_target)
from cxx_tools.common.errors import ConfigError
from tests.support.pkg.fs import write_text
from tests.support.pkg.platform import posix_only


class TestLoadToml(unittest.TestCase):
    """load_toml：读文件与错误文案的统一入口。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-config-")
        self.addCleanup(lambda: __import__("shutil").rmtree(
            self.tmp, ignore_errors=True))

    def test_load_toml_parses_utf8_and_bom(self):
        path = write_text(os.path.join(self.tmp, "a.toml"),
                          '[config]\nname= "demo"\n')
        self.assertEqual({"config": {"name": "demo"}}, load_toml(path))
        bom_path = os.path.join(self.tmp, "bom.toml")
        with open(bom_path, "wb") as stream:
            stream.write(b"\xef\xbb\xbf[config]\nname = \"bom\"\n")
        self.assertEqual("bom", load_toml(bom_path)["config"]["name"])

    def test_load_toml_missing_file_message(self):
        with self.assertRaises(ConfigError) as caught:
            load_toml(os.path.join(self.tmp, "missing.toml"))
        self.assertIn("config file not found", str(caught.exception))

    def test_load_toml_invalid_message(self):
        path = write_text(os.path.join(self.tmp, "bad.toml"), "bad = [\n")
        with self.assertRaises(ConfigError) as caught:
            load_toml(path)
        self.assertIn("invalid TOML in", str(caught.exception))

    def test_load_toml_unreadable_message(self):
        path = write_text(os.path.join(self.tmp, "ok.toml"), "")
        with mock.patch("builtins.open",
                        side_effect=OSError("denied")):
            with self.assertRaises(ConfigError) as caught:
                load_toml(path)
        self.assertIn("cannot read config", str(caught.exception))


class TestReader(unittest.TestCase):
    """Reader 字段读取与带位置的错误信息。"""

    def _reader(self, data, where="config"):
        return Reader(data, where)

    def test_string_uses_default_and_rejects_wrong_type(self):
        reader = self._reader({})
        self.assertEqual("d", reader.string("k", "d"))
        with self.assertRaises(ConfigError) as caught:
            self._reader({"k": 1}).string("k", "d")
        self.assertIn("config.k must be a string", str(caught.exception))

    def test_string_rejects_empty_when_required(self):
        with self.assertRaises(ConfigError):
            self._reader({"k": ""}).string("k", "d", empty=False)
        with self.assertRaises(ConfigError):
            self._reader({"k": "   "}).string("k", "d", empty=False)

    def test_string_list_only_accepts_arrays(self):
        reader = self._reader({"k": ["a", "b"]})
        self.assertEqual(["a", "b"], reader.string_list("k"))
        with self.assertRaises(ConfigError):
            self._reader({"k": "a,b"}).string_list("k")
        with self.assertRaises(ConfigError):
            self._reader({"k": ["a", 1]}).string_list("k")

    def test_string_list_rejects_blank_items_and_empty(self):
        with self.assertRaises(ConfigError) as caught:
            self._reader({"k": ["a", ""]}).string_list("k")
        self.assertIn("config.k[1] must not be empty", str(caught.exception))
        with self.assertRaises(ConfigError):
            self._reader({"k": []}).string_list("k", allow_empty=False)

    def test_string_list_copies_default(self):
        default = ["a"]
        result = self._reader({}).string_list("k", default)
        self.assertEqual(["a"], result)
        self.assertIsNot(result, default)

    def test_string_or_list_accepts_single_command(self):
        self.assertEqual(["tidy"],
                         self._reader({"k": "tidy"}).string_or_list("k"))
        self.assertEqual(["a", "b"],
                         self._reader({"k": ["a", "b"]}).string_or_list("k"))
        with self.assertRaises(ConfigError):
            self._reader({"k": "  "}).string_or_list("k")
        with self.assertRaises(ConfigError):
            self._reader({"k": []}).string_or_list("k", allow_empty=False)

    def test_boolean_requires_toml_bool(self):
        self.assertTrue(self._reader({"k": True}).boolean("k", False))
        self.assertFalse(self._reader({}).boolean("k", False))
        with self.assertRaises(ConfigError) as caught:
            self._reader({"k": "true"}).boolean("k", False)
        self.assertIn("config.k must be a boolean", str(caught.exception))

    def test_integer_requires_toml_int(self):
        self.assertEqual(3, self._reader({"k": 3}).integer("k", 0))
        self.assertEqual(0, self._reader({}).integer("k", 0))
        with self.assertRaises(ConfigError):
            self._reader({"k": "3"}).integer("k", 0)
        with self.assertRaises(ConfigError):
            self._reader({"k": True}).integer("k", 0)
        with self.assertRaises(ConfigError) as caught:
            self._reader({"k": 0}).integer("k", 0, minimum=1)
        self.assertIn("config.k must be >= 1", str(caught.exception))

    def test_string_map(self):
        self.assertEqual({"A": "b"},
                         self._reader({"k": {"A": "b"}}).string_map("k"))
        self.assertEqual({}, self._reader({}).string_map("k"))
        with self.assertRaises(ConfigError):
            self._reader({"k": {"A": 1}}).string_map("k")
        with self.assertRaises(ConfigError):
            self._reader({"k": ["A"]}).string_map("k")

    def test_table_returns_context_reader(self):
        reader = self._reader({"sub": {"k": 1}})
        table = reader.table("sub")
        self.assertEqual("config.sub", table.where)
        self.assertEqual({"k": 1}, table.data)
        self.assertEqual("config.missing", reader.table("missing").where)
        with self.assertRaises(ConfigError):
            reader.table("sub", required=True).check_keys(())
        with self.assertRaises(ConfigError):
            self._reader({"sub": []}).table("sub")

    def test_table_required(self):
        with self.assertRaises(ConfigError) as caught:
            self._reader({}).table("sub", required=True)
        self.assertIn("config.sub is required", str(caught.exception))

    def test_check_keys_rejects_unknown_key(self):
        self._reader({"ok": 1}).check_keys(frozenset(("ok",)))
        with self.assertRaises(ConfigError) as caught:
            self._reader({"bad": 1}).check_keys(frozenset(("ok",)))
        self.assertIn("unknown key 'bad' in config", str(caught.exception))

    def test_required(self):
        self.assertEqual(1, self._reader({"k": 1}).required("k"))
        with self.assertRaises(ConfigError):
            self._reader({}).required("k")

    def test_has(self):
        self.assertTrue(self._reader({"k": None}).has("k"))
        self.assertFalse(self._reader({}).has("k"))

    def test_command_value_keeps_string_and_argv(self):
        self.assertEqual("make all", _command_value("make all", "where"))
        self.assertEqual(["make", "-j2"], _command_value(["make", "-j2"], "where"))
        with self.assertRaises(ConfigError):
            _command_value("", "where")
        with self.assertRaises(ConfigError):
            _command_value([], "where")
        with self.assertRaises(ConfigError):
            _command_value(["a", 1], "where")
        with self.assertRaises(ConfigError):
            _command_value(42, "where")

    def test_command_value_rejects_empty_argv_element(self):
        """argv 里的空字符串不是合法命令参数，在加载期报配置错误。"""
        with self.assertRaises(ConfigError) as caught:
            _command_value(["make", ""], "config.build.command")
        self.assertIn("config.build.command[1] must not be empty",
                      str(caught.exception))

    def test_command_and_commands(self):
        self.assertEqual(["sh", "-c", "true"],
                         self._reader({"c": ["sh", "-c", "true"]}).command("c"))
        self.assertEqual("make", self._reader({"c": "make"}).command("c"))
        with self.assertRaises(ConfigError):
            self._reader({}).command("c")
        self.assertEqual([], self._reader({}).commands("c"))
        self.assertEqual(["sh", ["make", "all"]],
                         self._reader({"c": ["sh", ["make", "all"]]}).commands("c"))
        with self.assertRaises(ConfigError):
            self._reader({"c": "sh"}).commands("c")
        with self.assertRaises(ConfigError):
            self._reader({"c": ["  "]}).commands("c")
        with self.assertRaises(ConfigError):
            self._reader({"c": [42]}).commands("c")

    def test_commands_rejects_empty_argv_element(self):
        """commands 里的 argv 数组同样不允许空字符串元素。"""
        with self.assertRaises(ConfigError) as caught:
            self._reader({"c": [["sh", ""]]}).commands("c")
        self.assertIn("config.c[0][1] must not be empty",
                      str(caught.exception))

    def test_reject_jobs_args_raises(self):
        reject_jobs_args(["--", "all"], "build_args")
        for value in ("-j", "-j4", "-j=4", "--jobs", "--jobs=4"):
            with self.assertRaises(ConfigError):
                reject_jobs_args([value], "build_args")


class TestRequireFileTarget(unittest.TestCase):
    """require_file_target：无法写出的文件路径要在 --check-config 阶段报出。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cxx-target-")
        self.addCleanup(lambda: __import__("shutil").rmtree(
            self.tmp, ignore_errors=True))

    def test_missing_parent_is_allowed(self):
        """父目录还不存在是允许的（写方会创建）。"""
        require_file_target(os.path.join(self.tmp, "out", "report.txt"),
                            "reports.dir")

    def test_existing_directory_target_is_rejected(self):
        with self.assertRaises(ConfigError) as caught:
            require_file_target(self.tmp, "reports.dir")
        self.assertIn("must be a file path", str(caught.exception))

    def test_file_ancestor_is_rejected(self):
        blocker = write_text(os.path.join(self.tmp, "blocked"), "x")
        with self.assertRaises(ConfigError) as caught:
            require_file_target(os.path.join(blocker, "report.txt"),
                                "reports.dir")
        self.assertIn("parent is not a directory", str(caught.exception))

    @posix_only("符号链接是 POSIX 语义")
    def test_dangling_symlink_ancestor_is_rejected(self):
        """悬空符号链接祖先 exists() 为 False 但占着路径，必须报配置错误。"""
        dangling = os.path.join(self.tmp, "dangling")
        os.symlink(os.path.join(self.tmp, "missing-target"), dangling)
        with self.assertRaises(ConfigError) as caught:
            require_file_target(os.path.join(dangling, "report.txt"),
                                "reports.dir")
        self.assertIn("parent is not a directory", str(caught.exception))

    @posix_only("符号链接是 POSIX 语义")
    def test_directory_symlink_ancestor_is_allowed(self):
        """指向目录的符号链接祖先可以正常创建父目录，不报错。"""
        real = os.path.join(self.tmp, "real")
        os.makedirs(real)
        link = os.path.join(self.tmp, "link")
        os.symlink(real, link)
        require_file_target(os.path.join(link, "out", "report.txt"),
                            "reports.dir")

    @posix_only("符号链接是 POSIX 语义")
    def test_dangling_symlink_target_is_rejected(self):
        """目标本身是悬空链接：链接目标的父目录不存在 → 写不出来（V11 回归）。

        旧实现只检查祖先，``report.md -> missing-dir/out.md`` 会通过
        ``--check-config``，运行期 ``open(..., "w")`` 才 ``FileNotFoundError``。
        """
        link = os.path.join(self.tmp, "report.md")
        os.symlink(os.path.join(self.tmp, "missing-dir", "out.md"), link)
        with self.assertRaises(ConfigError) as caught:
            require_file_target(link, "audit.report")
        message = str(caught.exception)
        self.assertIn("dangling symbolic link", message)
        self.assertIn("audit.report", message)

    @posix_only("符号链接是 POSIX 语义")
    def test_dangling_symlink_with_existing_target_dir_is_allowed(self):
        """链接目标的父目录已存在时写入可行，不应误报。"""
        target_dir = os.path.join(self.tmp, "reports")
        os.makedirs(target_dir)
        link = os.path.join(self.tmp, "report.md")
        os.symlink(os.path.join(target_dir, "out.md"), link)
        require_file_target(link, "audit.report")
        # 写方 open(..., "w") 会经链接创建目标文件。
        with open(link, "w", encoding="utf-8") as stream:
            stream.write("report\n")
        self.assertTrue(os.path.isfile(os.path.join(target_dir, "out.md")))


if __name__ == "__main__":
    unittest.main()
