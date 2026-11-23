# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.compat`` 的单元测试。"""

import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tests.support.bootstrap import setup

setup()

from cxx_tools.audit.checks.compat import check_file, run_compat
from tests.support.audit.project import load_config_text, prepare_project, write_text

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
enabled = false
[cpd]
enabled = false
[asan]
enabled = false
[valgrind]
enabled = false

[compat]
rules = ["nested_class"]
report = "reports/compat.txt"
"""


def _check(text, rules=("nested_class",)):
    """对一段源码执行检查并返回命中列表。"""
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "a.cpp"
        source.write_text(text, encoding="utf-8")
        return check_file(source, list(rules))


class TestCompat(unittest.TestCase):
    """兼容性规则检测与检查流程。"""

    def test_check_file_clean_source_returns_no_findings(self):
        self.assertEqual(
            _check("int main() { auto x = 1; return x; }\n",
                   ("enum_class", "lambda", "move", "cxx11")), [])

    def test_check_file_nested_class_returns_finding(self):
        findings = _check("class Outer {\n  class Inner {};\n};\n")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].rule, "nested_class")

    def test_check_file_nested_enum_class_is_not_reported(self):
        self.assertEqual(
            _check("class Outer {\n  enum class State { A };\n};\n"), [])

    def test_check_file_boolean_and_is_not_rvalue_reference(self):
        self.assertEqual(
            _check("bool f(int a, int b) { return a && b; }\n",
                   ("rvalue_ref",)), [])

    def test_check_file_rvalue_references_are_detected(self):
        for text in ("void f(int&& x);\n", "void f(std::string&& s);\n",
                     "void f(Foo&& foo);\n",
                     "void f(std::vector<int>&& v);\n"):
            self.assertTrue(_check(text, ("rvalue_ref",)), text)

    def test_check_file_member_template_is_not_reported(self):
        self.assertEqual(
            _check("class Outer {\n  template <class T> void f() {}\n};\n"),
            [])

    def test_check_file_template_parameter_name_does_not_leak(self):
        findings = _check(
            "class Outer {\n  template <class T> class Inner {};\n};\n")
        self.assertEqual(len(findings), 1)
        self.assertIn("Inner", findings[0].message)

    def test_check_file_export_macro_before_class_name(self):
        for text in (
                "class Q_CORE_EXPORT Outer : Base { struct Impl {}; };\n",
                "class MYLIB_EXPORT Outer { class Inner {}; };\n"):
            findings = _check(text)
            self.assertEqual(len(findings), 1, text)
            self.assertIn("Outer", findings[0].message)

    def test_check_file_attributes_before_class_name(self):
        for text in (
                "class [[nodiscard]] Outer { class Inner {}; };\n",
                "class alignas(16) Outer { class Inner {}; };\n",
                "struct __attribute__((packed)) Outer { struct Inner {}; };\n",
                "class __declspec(dllexport) Outer { class Inner {}; };\n"):
            findings = _check(text)
            self.assertEqual(len(findings), 1, text)
            self.assertIn("Outer", findings[0].message)

    def test_check_file_explicit_template_specialization(self):
        findings = _check(
            "template <> class Outer<int> { class Inner {}; };\n")
        self.assertEqual(len(findings), 1)
        self.assertIn("Outer", findings[0].message)

    def test_check_file_partial_template_specialization(self):
        findings = _check(
            "template <typename T> class Outer<T*> { class Inner {}; };\n")
        self.assertEqual(len(findings), 1)
        self.assertIn("Outer", findings[0].message)

    def test_check_file_cxx11_hit_returns_findings(self):
        findings = _check("int main() { auto p = nullptr; return 0; }\n",
                          ("cxx11",))
        self.assertTrue(findings)

    def test_run_compat_violation_returns_failure_and_writes_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            write_text(root / "src" / "a.cpp",
                       "class Outer {\n class Inner {};\n};\n")
            cfg = load_config_text(root, BASE)
            result = run_compat(cfg)
            self.assertFalse(result.ok)
            self.assertTrue((root / "reports/compat.txt").is_file())

    def test_run_compat_clean_project_returns_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(root, BASE)
            self.assertTrue(run_compat(cfg).ok)

    def test_run_compat_empty_source_dir_returns_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            (root / "src" / "a.cpp").unlink()
            cfg = load_config_text(root, BASE)
            self.assertFalse(run_compat(cfg).ok)

    def test_run_compat_unknown_rule_returns_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.replace('rules = ["nested_class"]',
                                   'enabled = false\nrules = ["typo_rule"]'))
            self.assertFalse(run_compat(cfg).ok)

    def test_run_compat_empty_rules_returns_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_project(root)
            cfg = load_config_text(
                root, BASE.replace('rules = ["nested_class"]',
                                   'enabled = false\nrules = []'))
            self.assertFalse(run_compat(cfg).ok)


    def test_check_file_all_rules_enabled_reports_constructs(self):
        text = ("enum class Color { Red };\n"
                "class Outer { class Inner {}; };\n"
                "void f() { auto g = [](){ return 1; }; std::move(g); }\n"
                "template <typename... Args> void h(Args...);\n"
                "#include <thread>\n"
                "void k() { std::thread t; }\n"
                "int main() { auto p = nullptr; return 0; }\n")
        findings = _check(text, ["enum_class", "nested_class", "lambda",
                                 "move", "variadic_template",
                                 "std_concurrency", "cxx11", "rvalue_ref"])
        rules = {item.rule for item in findings}
        for expected in ("enum_class", "nested_class", "lambda", "move",
                         "variadic_template", "std_concurrency", "cxx11"):
            self.assertIn(expected, rules)


    def test_check_file_rule_guard_skips_disabled_rule(self):
        # 防御性守卫：门槛判断通过、记录时规则已不在 enabled 里（用桩容器注入）。
        from tests.support.audit.fakes import FakeGuardedRuleList
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "a.cpp"
            source.write_text("auto f = [](){ return 1; };\n",
                              encoding="utf-8")
            findings = check_file(source, FakeGuardedRuleList(["lambda"]))
        self.assertEqual(findings, [])


if __name__ == "__main__":
    unittest.main()


class TestCompatRegressions(unittest.TestCase):
    """bug-hunt 2026-11-21 发现的规则误报/漏报回归。"""

    def test_operator_index_is_not_lambda(self):
        text = ("struct A {\n"
                "    int &operator[](int i) { return data[i]; }\n"
                "    int data[4];\n"
                "};\n")
        self.assertEqual(_check(text, ("lambda",)), [])

    def test_lambda_in_expression_still_detected(self):
        self.assertTrue(_check("auto f = [](){ return 1; };\n",
                               ("lambda",)))

    def test_raw_string_content_is_not_scanned(self):
        text = ('const char* s = R"(a " b std::move(x))";\n'
                'const char* t = u8R"d(alpha "beta")d";\n')
        self.assertEqual(_check(text, ("move", "lambda", "cxx11")), [])

    def test_variadic_template_with_nested_angle_brackets(self):
        text = ("template <typename T, template <typename> class C,\n"
                "          typename... Args>\n"
                "void f();\n")
        self.assertTrue(_check(text, ("variadic_template",)))

    def test_nested_template_parameter_is_not_variadic(self):
        text = "template <template <class...> class C> class Wrapper {};\n"
        self.assertEqual(_check(text, ("variadic_template",)), [])

    def test_identifier_named_final_is_not_cxx11(self):
        self.assertEqual(_check("int final = 1;\n", ("cxx11",)), [])

    def test_class_final_specifier_is_cxx11(self):
        self.assertTrue(_check("class Foo final : public Base {};\n",
                               ("cxx11",)))

    def test_identifier_named_override_is_not_cxx11(self):
        self.assertEqual(_check("int override = 1;\n", ("cxx11",)), [])

    def test_method_override_specifier_is_cxx11(self):
        for text in ("struct B { void f() override; };\n",
                     "struct B { void f() const override; };\n"):
            self.assertTrue(_check(text, ("cxx11",)), text)
