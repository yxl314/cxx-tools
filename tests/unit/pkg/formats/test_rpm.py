# -*- coding: utf-8 -*-
"""``cxx_tools.pkg.formats.rpm`` 的单元测试：spec 载荷与 rpmbuild 调用。"""

import os
import unittest

from tests.support.pkg.fake_command import (tool,
                                        write_rpm_effect)
from tests.support.pkg.fs import ensure_parent, write_text

from tests.support.pkg.formats_case import FormatTestCase

from cxx_tools.pkg import ConfigError, PackError
from cxx_tools.pkg.formats.context import PackageContext
from cxx_tools.pkg.formats.rpm import RPM_SUMMARY_LIMIT, write_rpm

class TestRpm(FormatTestCase):
    """rpm 产物与 spec 的 %files 契约。"""

    prefix = "cxx-pkg-rpm-"
    with_work = True
    with_chain = True

    def _context(self, extra_paths=None, **kwargs):
        """构造打包上下文。"""
        return PackageContext("demo", "1.0.0", self.stage, self.work,
                              self.out, "/opt/demo",
                              ("x86_64", "amd64", "x86_64"),
                              extra_paths=extra_paths, **kwargs, commands=self.chain.runner)

    def _write_and_read_spec(self, context):
        """用假 rpmbuild 生成 spec 并返回文本。"""
        self.chain.runner.expect(
            tool("rpmbuild"),
            effect=write_rpm_effect("x86_64"))
        write_rpm(context)
        return self._spec_text()

    def _spec_text(self):
        """读取生成的 spec 文件文本。"""
        path = os.path.join(self.work, "rpmbuild", "SPECS", "demo.spec")
        with open(path, "r", encoding="utf-8") as stream:
            return stream.read()

    def test_write_rpm_creates_package_and_spec(self):
        """调用 rpmbuild 产出包，spec 含公开元数据。"""
        self.chain.runner.expect(
            tool("rpmbuild"),
            effect=write_rpm_effect("x86_64"))
        output = write_rpm(self._context())
        self.assertTrue(os.path.isfile(output))
        text = self._spec_text()
        self.assertIn("Name: demo", text)
        self.assertIn("Version: 1.0.0", text)
        self.assertIn("/opt/demo", text)

    def test_rpmbuild_tmppath_stays_inside_workdir(self):
        """`_tmppath` 重定向到 work_dir：/var/tmp 只读的容器里也能打包。

        BuildRoot 默认落在 ``%{_tmppath}``（``/var/tmp``）下。容器与沙箱常把
        ``/var/tmp`` 挂成只读，rpmbuild 连构建目录都建不出来，用户看到的只是
        一条笼统的 ``command failed``；rpmdb 不可读不影响 ``-bb``。
        """
        self.chain.runner.expect(
            tool("rpmbuild"),
            effect=write_rpm_effect("x86_64"))
        write_rpm(self._context())
        expected = "_tmppath " + os.path.join(self.work, "rpmbuild", "TMP")
        command = self.chain.runner.command_with("--define")
        self.assertIn(expected, command)
        # rpmbuild 不会自建 _tmppath 的父目录，缺失时先建好再调用。
        self.assertTrue(os.path.isdir(os.path.join(self.work, "rpmbuild",
                                                   "TMP")))

    def test_spec_summary_uses_first_description_line(self):
        """Summary 取 description 首个非空行，不把多行描述塞进单行字段。"""
        text = self._write_and_read_spec(
            self._context(description="demo app\nsecond line ignored"))
        self.assertIn("Summary: demo app\n", text)
        self.assertNotIn("second line ignored", text.split("%description")[0])

    def test_spec_summary_truncates_long_description(self):
        """description 首个非空行过长时按 RPM_SUMMARY_LIMIT 截断。"""
        long_line = "x" * 200
        text = self._write_and_read_spec(
            self._context(description=long_line))
        summary = [line for line in text.splitlines()
                   if line.startswith("Summary: ")][0]
        value = summary[len("Summary: "):]
        self.assertLessEqual(len(value), RPM_SUMMARY_LIMIT)
        self.assertTrue(value.endswith("..."))

    def test_write_rpm_rejects_invalid_metadata(self):
        """非法包名/版本/多行 License 在写 spec 前报配置错误。"""
        self.chain.runner.expect(
            tool("rpmbuild"),
            effect=write_rpm_effect("x86_64"))
        for name, version, license_id in (
                ("bad name", "1.0.0", "MIT"),
                ("demo", "1.0-beta", "MIT"),
                ("demo", "1.0.0", "MIT\nFoo: bar")):
            context = self._context(license=license_id)
            context.name = name
            context.version = version
            with self.assertRaises(ConfigError):
                write_rpm(context)

    def test_spec_uses_lf_newlines(self):
        """spec 是 LF 行尾的文本，不受宿主平台行尾影响。"""
        self._write_and_read_spec(self._context(description="first\nsecond"))
        path = os.path.join(self.work, "rpmbuild", "SPECS", "demo.spec")
        with open(path, "rb") as stream:
            data = stream.read()
        self.assertNotIn(b"\r", data)
        self.assertTrue(data.endswith(b"\n"))

    def test_spec_escapes_percent_in_user_metadata(self):
        """Summary/License/description 里的 % 转义为字面量。"""
        text = self._write_and_read_spec(self._context(
            description="100% {name} fast\nsecond line 50%",
            license="MIT%"))
        self.assertIn("Summary: 100%% {name} fast", text)
        self.assertIn("License: MIT%%", text)
        self.assertIn("100%% {name} fast\nsecond line 50%%", text)
        # 结构指令保持原样，不能被一起转义。
        self.assertIn("\n%description\n", text)
        self.assertIn("\n%files\n", text)
        self.assertIn("%setup -q", text)
        self.assertIn("%{buildroot}", text)

    def test_spec_escapes_percent_in_extra_file_paths(self):
        """%files 里安装目录之外的路径含 % 时同样转义。"""
        text = self._write_and_read_spec(
            self._context(extra_paths=["/opt/100%app/notes.txt"]))
        self.assertIn("/opt/100%%app/notes.txt", text)

    def test_spec_quotes_file_paths_with_spaces(self):
        """R3P-3：%files 里含空格的路径用双引号包裹，rpm 不按空白分词。"""
        text = self._write_and_read_spec(
            self._context(extra_paths=["/share/dir with space"]))
        self.assertIn('"/share/dir with space"', text)
        # 未加引号的裸路径会把 "with"/"space" 变成独立条目（rpmbuild 报
        # "File must begin with \"/\": with"）。
        bare = [line for line in text.splitlines()
                if line == "/share/dir with space"]
        self.assertEqual([], bare)

    def test_spec_quotes_paths_with_quotes_and_percent(self):
        """R3P-3：内部引号按 rpm 规则转义，% 仍先转义成 %% 再进引号。"""
        text = self._write_and_read_spec(
            self._context(extra_paths=['/share/a"b c',
                                       "/share/100%dir with space"]))
        self.assertIn('"/share/a\\"b c"', text)
        self.assertIn('"/share/100%%dir with space"', text)

    def test_spec_license_defaults_to_proprietary(self):
        """未配置许可证时 spec 写 Proprietary，保持既有行为。"""
        text = self._write_and_read_spec(self._context())
        self.assertIn("License: Proprietary\n", text)

    def test_spec_license_uses_context_value(self):
        """配置 [package].license 时写进 spec。"""
        text = self._write_and_read_spec(self._context(license="MIT"))
        self.assertIn("License: MIT\n", text)

    def test_write_rpm_includes_extra_paths_in_files(self):
        """安装目录之外的额外路径写进 %files。"""
        extra = os.path.join(self.stage, "etc", "app.conf")
        ensure_parent(extra)
        write_text(extra, "config\n")
        self.chain.runner.expect(
            tool("rpmbuild"),
            effect=write_rpm_effect("x86_64"))
        write_rpm(self._context(extra_paths=["/etc/app.conf"]))
        self.assertIn("/etc/app.conf", self._spec_text())

    def test_write_rpm_includes_payload_outside_install_dir(self):
        """staging 中安装目录之外的文件同样进 %files。"""
        helper = os.path.join(self.stage, "usr", "bin", "helper")
        ensure_parent(helper)
        write_text(helper, "helper\n")
        self.chain.runner.expect(
            tool("rpmbuild"),
            effect=write_rpm_effect("x86_64"))
        write_rpm(self._context())
        self.assertIn("/usr/bin/helper", self._spec_text())

    def test_write_rpm_includes_empty_directory_outside_install_dir(self):
        """安装目录之外的空目录显式进 %files（文件条目无法隐式创建它）。"""
        os.makedirs(os.path.join(self.stage, "var", "log", "demo"))
        self.chain.runner.expect(
            tool("rpmbuild"),
            effect=write_rpm_effect("x86_64"))
        write_rpm(self._context())
        entries = [line for line in self._spec_text().splitlines()
                   if line.startswith("/")]
        self.assertIn("/var/log/demo", entries)
        # 只收录真正为空的叶子目录，不把上级目录整棵收进 %files。
        self.assertNotIn("/var", entries)
        self.assertNotIn("/var/log", entries)

    def test_write_rpm_does_not_list_non_empty_directory(self):
        """非空目录不需要显式条目：子文件条目已经能隐式创建它。"""
        config_path = os.path.join(self.stage, "etc", "demo", "app.conf")
        ensure_parent(config_path)
        write_text(config_path, "config\n")
        self.chain.runner.expect(
            tool("rpmbuild"),
            effect=write_rpm_effect("x86_64"))
        write_rpm(self._context())
        entries = [line for line in self._spec_text().splitlines()
                   if line.startswith("/")]
        self.assertIn("/etc/demo/app.conf", entries)
        self.assertNotIn("/etc/demo", entries)

    def test_write_rpm_without_output_raises_pack_error(self):
        """rpmbuild 成功但没有产物时按打包失败报出。"""
        with self.assertRaises(PackError):
            write_rpm(self._context())

    def test_write_rpm_missing_tool_raises_config_error(self):
        """缺 rpmbuild 时报配置错误。"""
        self.restrict_path_to_fake_bin()
        self.chain.bin.remove("rpmbuild")
        with self.assertRaises(ConfigError):
            write_rpm(self._context())

if __name__ == "__main__":
    unittest.main()
