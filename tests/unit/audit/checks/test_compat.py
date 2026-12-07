# -*- coding: utf-8 -*-
"""``cxx_tools.audit.checks.compat`` 的单元测试。"""

import dataclasses
import tempfile
import unittest
from pathlib import Path

import time

from cxx_tools.audit.checks.compat import (check_file, run_compat,
                                          _line_col, _line_starts)
from cxx_tools.common.errors import ConfigError
from tests.support.audit.project import load_config_text, write_text
from tests.support.audit.project import temp_project

BASE = """
[project]
name = "demo"
root = "."
build_system = "cmake"

[tidy]
[cpd]
[asan]
[debug]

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

class TestLineCol(unittest.TestCase):
    """行号换算的语义与复杂度（bug-hunt NA-5）。"""

    def test_precomputed_starts_match_naive_scan(self):
        text = "first\nsecond line\n\nthird\nlast"
        starts = _line_starts(text)
        for pos in range(len(text) + 1):
            line = text.count("\n", 0, pos) + 1
            last = text.rfind("\n", 0, pos)
            self.assertEqual(_line_col(text, pos, starts), (line, pos - last),
                             pos)

    def test_starts_cover_empty_and_trailing_newline(self):
        self.assertEqual(_line_starts(""), [0])
        self.assertEqual(_line_starts("a\n"), [0, 2])
        self.assertEqual(_line_starts("\n\n"), [0, 1, 2])

    def test_large_file_hit_lines_are_correct_and_linear(self):
        # 旧实现每条命中 text.count 数换行，数据 4×、耗时约 16×；修复后
        # 预计算一次行首偏移，耗时应接近线性（4× 左右）。
        sizes = (10000, 40000)
        elapsed = []
        for count in sizes:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "big.cpp"
                path.write_text(
                    "\n".join("int v{0} = nullptr;".format(i)
                              for i in range(count)) + "\n",
                    encoding="utf-8")
                started = time.perf_counter()
                findings = check_file(path, ["cxx11"])
                elapsed.append(time.perf_counter() - started)
            self.assertEqual(len(findings), count)
            # 行号：第 1 行 / 中间 / 最后一行都要正确。
            self.assertEqual(findings[0].line, 1)
            self.assertEqual(findings[0].column, 10)  # nullptr 起始列
            middle = count // 2
            self.assertEqual(findings[middle].line, middle + 1)
            self.assertEqual(findings[-1].line, count)
        ratio = elapsed[1] / max(elapsed[0], 1e-6)
        self.assertLess(ratio, 9.0,
                        "行号换算超线性：{0:.3f}s -> {1:.3f}s".format(
                            elapsed[0], elapsed[1]))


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
        with temp_project() as root:
            write_text(root / "src" / "a.cpp",
                       "class Outer {\n class Inner {};\n};\n")
            cfg = load_config_text(root, BASE)
            result = run_compat(cfg)
            self.assertFalse(result.ok)
            self.assertTrue((root / "reports/compat.txt").is_file())

    def test_run_compat_clean_project_returns_ok(self):
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            self.assertTrue(run_compat(cfg).ok)

    def test_run_compat_empty_source_dir_returns_failure(self):
        with temp_project() as root:
            (root / "src" / "a.cpp").unlink()
            cfg = load_config_text(root, BASE)
            self.assertFalse(run_compat(cfg).ok)

    def test_run_compat_rejects_report_outside_root_at_runtime(self):
        # 绕过预检直接调用检查：运行期二次防御同样拒绝越界报告路径。
        with temp_project() as root:
            cfg = load_config_text(root, BASE)
            broken = dataclasses.replace(
                cfg, compat=dataclasses.replace(
                    cfg.compat, report=root.parent / "runtime-escape.txt"))
            with self.assertRaises(ConfigError) as raised:
                run_compat(broken)
            escaped = root.parent / "runtime-escape.txt"
            self.assertFalse(escaped.exists())
        self.assertIn("outside project root", str(raised.exception))

    def test_run_compat_rejects_report_overwriting_source_at_runtime(self):
        with temp_project() as root:
            source = write_text(root / "src" / "util.cpp", "int main(){}\n")
            cfg = load_config_text(root, BASE)
            broken = dataclasses.replace(
                cfg, compat=dataclasses.replace(
                    cfg.compat, report=source))
            with self.assertRaises(ConfigError) as raised:
                run_compat(broken)
            self.assertEqual(source.read_text(encoding="utf-8"),
                             "int main(){}\n")
        self.assertIn("must not overwrite", str(raised.exception))

    def test_load_config_rejects_unknown_rule_even_when_disabled(self):
        with temp_project() as root:
            with self.assertRaises(ConfigError):
                load_config_text(
                    root, BASE.replace(
                        'rules = ["nested_class"]',
                        'rules = ["typo_rule"]'))

    def test_load_config_rejects_empty_rules_even_when_disabled(self):
        with temp_project() as root:
            with self.assertRaises(ConfigError):
                load_config_text(
                    root, BASE.replace(
                        'rules = ["nested_class"]',
                        'rules = []'))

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

    def test_check_file_rule_guard_skips_rule_removed_during_check(self):
        # 防御性守卫：门槛判断通过、记录时规则已不在 rules 里（用桩容器注入）。
        from tests.support.audit.fakes import FakeGuardedRuleList
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "a.cpp"
            source.write_text("auto f = [](){ return 1; };\n",
                              encoding="utf-8")
            findings = check_file(source, FakeGuardedRuleList(["lambda"]))
        self.assertEqual(findings, [])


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


class TestLambdaDetection(unittest.TestCase):
    """lambda 捕获列表 vs 数组下标的区分（bug-hunt 2026-12-06）。"""

    def test_array_subscript_call_is_not_lambda(self):
        # C++98 合法：函数指针数组/可调用对象数组的下标调用。
        for text in (
                "int run(int i) { return handlers[i](42); }\n",
                "int run(int i) { return table[idx] (arg); }\n",
                "int run(int i) { return matrix[i][j](arg); }\n",
                "int run() { return (handlers[0])(1); }\n"):
            self.assertEqual(_check(text, ("lambda",)), [], text)

    def test_bare_lambda_without_parameter_list_is_lambda(self):
        for text in (
                "auto handler = []{ return 1; };\n",
                "auto handler = [&]{ return 2; };\n",
                "auto handler = [value]{ return value; };\n",
                "void f() { call([]{ return 1; }); }\n"):
            findings = _check(text, ("lambda",))
            self.assertTrue(findings, text)
            self.assertEqual(findings[0].rule, "lambda")

    def test_bare_lambda_after_return_is_lambda(self):
        self.assertTrue(_check("auto f() { return []{ return 1; }; }\n",
                               ("lambda",)))

    def test_capture_init_with_subscript_is_lambda(self):
        # 捕获列表初始化器里可以有下标表达式，配对扫描不能截断。
        self.assertTrue(_check(
            "auto f = [n = table[0]]{ return n; };\n", ("lambda",)))

    def test_attribute_is_not_lambda(self):
        for text in (
                "class [[nodiscard]] Outer {};\n",
                "void f [[deprecated]]();\n",
                "struct __attribute__((packed)) Outer {};\n"):
            self.assertEqual(_check(text, ("lambda",)), [], text)

    def test_operator_index_overload_is_not_lambda(self):
        self.assertEqual(
            _check("struct A { int &operator[](int i) { return data[i]; } };\n",
                   ("lambda",)), [])

    def test_operator_new_array_is_not_lambda(self):
        # C++98 的 operator new[]/delete[] 声明形如 `new[](size_t)`，不是
        # lambda 捕获列表。
        for text in (
                "void* operator new[](unsigned long n);\n",
                "void operator delete[](void* p);\n",
                "struct A { static void* operator new[](unsigned long); };\n"):
            self.assertEqual(_check(text, ("lambda",)), [], text)


class TestCxx11Facilities(unittest.TestCase):
    """cxx11 规则对常见 C++11 设施的覆盖（bug-hunt 2026-12-06）。"""

    def test_common_cxx11_facilities_are_reported(self):
        cases = {
            "static_assert(sizeof(int) >= 2, \"int\");\n": "static_assert",
            "static thread_local int counter = 0;\n": "thread_local",
            "struct alignas(16) Cell { int v; };\n": "alignas",
            "int n = alignof(Cell);\n": "alignof",
            "char16_t c = u'a';\n": "char16_t",
            "char32_t d = U'a';\n": "char32_t",
            "[[nodiscard]] int f();\n": "C++ 属性",
        }
        for text, label in cases.items():
            findings = _check(text, ("cxx11",))
            self.assertTrue(findings, text)
            self.assertIn(label, findings[0].message)

    def test_cxx98_identifiers_are_not_cxx11(self):
        # 只是名字里含相近前缀的普通标识符不能被当成 C++11 设施。
        for text in ("int aligned = 1;\n",
                     "int alignment_of = 2;\n",
                     "int static_assertions = 3;\n"):
            self.assertEqual(_check(text, ("cxx11",)), [], text)


class TestStdConcurrencyCoverage(unittest.TestCase):
    """std_concurrency 白名单覆盖（bug-hunt 2026-12-06）。"""

    def test_common_concurrency_components_are_reported(self):
        for text in ("void f() { std::this_thread::yield(); }\n",
                     "std::condition_variable_any cv;\n",
                     "std::timed_mutex mu;\n",
                     "std::once_flag once;\n",
                     "void f() { std::call_once(once, g); }\n",
                     "std::recursive_timed_mutex rmu;\n"):
            findings = _check(text, ("std_concurrency",))
            self.assertTrue(findings, text)


if __name__ == "__main__":
    unittest.main()
