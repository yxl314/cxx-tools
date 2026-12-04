# -*- coding: utf-8 -*-
"""头文件内部步骤的纯文本行为。"""

import unittest


from cxx_tools.standardize.header_steps.align_comments import (
    DEFAULT_TAB_WIDTH, transform_with_stats as _align_comments)
from cxx_tools.standardize.header_steps.order_header_sections import (
    transform_with_stats as _order_header_sections)


def order_header_sections(text):
    """执行一次类成员区重排，只返回文本（统计在这里不关心）。"""
    return _order_header_sections(text)[0]


def align_comments(text, tab_width=DEFAULT_TAB_WIDTH, use_tabs=False,
                   column_limit=0):
    """执行一次注释对齐，只返回文本（统计在这里不关心）。"""
    return _align_comments(text, tab_width, use_tabs, column_limit)[0]


class TestHeaderSteps(unittest.TestCase):
    """两个头文件内部步骤的稳定输出。"""

    def test_order_header_sections_groups_access_sections(self):
        source = (
            "class Widget\n{\n"
            "public:\n  void run();\n\n  int value = 0;\n\n"
            "private:\n  void helper();\n\n  int count = 0;\n};\n")
        expected = (
            "class Widget\n{\n"
            "public:\n  void run();\n\n"
            "public:\n  int value = 0;\n\n"
            "private:\n  void helper();\n\n"
            "private:\n  int count = 0;\n};\n")
        self.assertEqual(order_header_sections(source), expected)
        self.assertEqual(order_header_sections(expected), expected)

    def test_order_header_sections_skips_conditional_classes(self):
        source = (
            "class Widget\n{\n"
            "public:\n  void run();\n"
            "#ifdef ENABLE_EXTRA\n  int extra = 0;\n#endif\n"
            "};\n")
        self.assertEqual(order_header_sections(source), source)

    def test_order_header_sections_reorders_mixed_members(self):
        source = (
            "class Widget\n{\n"
            "private:\n  int count = 0;\n  void helper();\n"
            "public:\n  void run();\n  int value = 0;\n};\n")
        expected = (
            "class Widget\n{\n"
            "public:\n  void run();\n\n"
            "public:\n  int value = 0;\n\n"
            "private:\n  void helper();\n\n"
            "private:\n  int count = 0;\n};\n")
        self.assertEqual(order_header_sections(source), expected)
        self.assertEqual(order_header_sections(expected), expected)

    def test_order_header_sections_keeps_comments_with_members(self):
        source = (
            "class Widget\n{\n"
            "public:\n  /// run doc\n  void run();\n"
            "  // data group\n  int a = 0;\n"
            "private:\n  /// helper doc\n  void helper();\n};\n")
        expected = (
            "class Widget\n{\n"
            "public:\n  /// run doc\n  void run();\n\n"
            "public:\n  // data group\n  int a = 0;\n\n"
            "private:\n  /// helper doc\n  void helper();\n};\n")
        self.assertEqual(order_header_sections(source), expected)

    def test_order_header_sections_preserves_access_label_comment(self):
        source = (
            "class Widget\n{\n"
            "public: // public API\n  void run();\n"
            "private:\n  int x;\n};\n")
        expected = (
            "class Widget\n{\n"
            "public:\n  // public API\n  void run();\n\n"
            "private:\n  int x;\n};\n")
        self.assertEqual(order_header_sections(source), expected)

    def test_order_header_sections_handles_qt_sections(self):
        source = (
            "class Widget : public QObject\n{\n"
            "  Q_OBJECT\nprivate:\n  int count;\npublic:\n"
            "  void run();\npublic Q_SLOTS:\n  void slot();\n"
            "Q_SIGNALS:\n  void changed();\n};\n")
        expected = (
            "class Widget : public QObject\n{\n"
            "  Q_OBJECT\n\npublic:\n  void run();\n\n"
            "public Q_SLOTS:\n  void slot();\n\n"
            "Q_SIGNALS:\n  void changed();\n\n"
            "private:\n  int count;\n};\n")
        self.assertEqual(order_header_sections(source), expected)

    def test_order_header_sections_handles_template_and_nested_class(self):
        source = (
            "template <typename T>\nclass Box\n{\n"
            "private:\n  T value_;\npublic:\n  T get() const;\n};\n\n"
            "class Outer\n{\nprivate:\n  class Inner\n  {\n"
            "  private:\n    int inner_;\n  public:\n"
            "    void inner_run();\n  };\npublic:\n  void run();\n};\n")
        result = order_header_sections(source)
        self.assertLess(result.index("public:\n  T get() const;"),
                        result.index("private:\n  T value_;"))
        self.assertIn("class Inner\n  {\n  private:\n    int inner_;\n"
                      "  public:\n    void inner_run();\n  };", result)
        self.assertEqual(order_header_sections(result), result)

    def test_order_header_sections_skips_template_parameter_false_positive(self):
        function_source = (
            "template <class T, class U>\n"
            "void f() {\n  helper();\n  int b = 1;\n  int a = 2;\n}\n")
        self.assertEqual(order_header_sections(function_source), function_source)

        struct_source = (
            "template <class T, class U>\n"
            "struct S {\nprivate:\n  int a;\npublic:\n  void g();\n};\n")
        result = order_header_sections(struct_source)
        self.assertLess(result.index("public:\n  void g();"),
                        result.index("private:\n  int a;"))
        self.assertNotIn("private:\n  void g();", result)

    def test_order_header_sections_skips_local_struct_in_function(self):
        source = (
            "inline void outer() {\n"
            "  struct Local {\nprivate:\n    int a;\npublic:\n"
            "    void g();\n  };\n}\n")
        self.assertEqual(order_header_sections(source), source)

    def test_order_header_sections_keeps_function_pointer_as_data(self):
        source = (
            "class Widget\n{\npublic:\n  void run();\n"
            "private:\n  void (*callback_)(int);\n};\n")
        expected = (
            "class Widget\n{\npublic:\n  void run();\n\n"
            "private:\n  void (*callback_)(int);\n};\n")
        self.assertEqual(order_header_sections(source), expected)

    def test_order_header_sections_keeps_specifier_macro_declaration(self):
        source = (
            "class Widget\n{\nprivate:\n  int count;\n"
            "public:\n  Q_INVOKABLE bool run();\n"
            "  Q_INVOKABLE QVariant value();\n};\n")
        expected = (
            "class Widget\n{\npublic:\n  Q_INVOKABLE bool run();\n"
            "  Q_INVOKABLE QVariant value();\n\n"
            "private:\n  int count;\n};\n")
        self.assertEqual(order_header_sections(source), expected)

    def test_order_header_sections_keeps_wrapped_specifier_declaration(self):
        # clang-format 会在超长时把 Q_INVOKABLE void 与函数名拆到两行，
        # 重排必须仍把两条物理行当成一个声明单元，否则丢返回类型。
        source = (
            "class Widget\n{\nprivate:\n  int count;\n"
            "public:\n  Q_INVOKABLE void\n"
            "  notify(const QString &path, int flags);\n};\n")
        result = order_header_sections(source)
        self.assertIn("Q_INVOKABLE void\n  notify(const QString &path, int flags);",
                      result)
        self.assertEqual(result.count("Q_INVOKABLE"), 1)
        self.assertEqual(result.count("notify("), 1)

    def test_order_header_sections_handles_multiple_classes(self):
        source = (
            "class A\n{\nprivate:\n  int x;\npublic:\n  void f();\n};\n"
            "class B\n{\nprivate:\n  int y;\npublic:\n  void g();\n};\n")
        result = order_header_sections(source)
        self.assertLess(result.index("public:\n  void f();"),
                        result.index("private:\n  int x;"))
        self.assertLess(result.index("public:\n  void g();"),
                        result.index("private:\n  int y;"))
        self.assertEqual(order_header_sections(result), result)

    def test_order_header_sections_treats_unknown_macro_prefix_as_decl(self):
        # 结构判定：宏名之后还有声明内容就不是独立宏，与宏名清单无关。
        source = (
            "class Widget\n{\nprivate:\n  int count;\n"
            "public:\n  Q_DECL_EXPORT void run();\n"
            "  Q_INVOKABLE bool ok();\n};\n")
        result = order_header_sections(source)
        self.assertIn("Q_DECL_EXPORT void run();", result)
        self.assertIn("Q_INVOKABLE bool ok();", result)
        self.assertEqual(result.count("Q_DECL_EXPORT"), 1)
        self.assertEqual(result.count("Q_INVOKABLE"), 1)

    def test_order_header_sections_keeps_standalone_macro_units(self):
        source = (
            "class Widget : public QObject\n{\npublic:\n  void run();\n"
            "  Q_OBJECT\n  Q_PROPERTY(int value READ value)\n"
            "private:\n  int count;\n};\n")
        result = order_header_sections(source)
        self.assertIn("Q_OBJECT", result)
        self.assertIn("Q_PROPERTY(int value READ value)", result)

    def test_align_comments_respects_column_limit(self):
        source = (
            "class Widget\n{\npublic:\n"
            "    int a;                        // 这是一个相当长的中文行尾注释\n"
            "    long long_value;              // 短注释\n"
            "};\n")
        result = align_comments(source, column_limit=60)
        for line in result.splitlines():
            self.assertLessEqual(len(line.encode("utf-8")), 60, line)

    def test_align_comments_aligns_doxygen_and_trailing_comments(self):
        source = (
            "class Widget\n{\n"
            "public:\n"
            "  /// \\brief Do something.\n"
            "  /// \\param value input value.\n"
            "  void run(int value);\n\n"
            "  int a = 0;  // a comment\n"
            "  int longer_name = 1;  // long comment\n"
            "};\n")
        expected = (
            "class Widget\n{\n"
            "public:\n"
            "  /// \\brief                Do something.\n"
            "  /// \\param value          input value.\n"
            "  void run(int value);\n\n"
            "  int a = 0;                    // a comment\n"
            "  int longer_name = 1;          // long comment\n"
            "};\n")
        self.assertEqual(align_comments(source), expected)
        self.assertEqual(align_comments(expected), expected)

    def test_align_comments_keeps_unnamed_brief_description_together(self):
        source = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief 启动处理。\n"
            "  void run();\n"
            "};\n")
        expected = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief            启动处理。\n"
            "  void run();\n"
            "};\n")
        self.assertEqual(align_comments(source), expected)
        self.assertEqual(align_comments(expected), expected)

    def test_align_comments_cleans_already_aligned_unnamed_brief(self):
        source = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief\t\t启动处理。\n"
            "  void run();\n"
            "};\n")
        expected = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief            启动处理。\n"
            "  void run();\n"
            "};\n")
        self.assertEqual(align_comments(source), expected)

    def test_align_comments_aligns_named_brief_after_name(self):
        source = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief run do something.\n"
            "  /// \\param value input value.\n"
            "  void run(int value);\n"
            "};\n")
        expected = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief run            do something.\n"
            "  /// \\param value          input value.\n"
            "  void run(int value);\n"
            "};\n")
        self.assertEqual(align_comments(source), expected)
        self.assertEqual(align_comments(expected), expected)

    def test_align_comments_can_pad_with_spaces(self):
        source = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief run do something.\n"
            "  void run();\n"
            "};\n")
        expected = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief run            do something.\n"
            "  void run();\n"
            "};\n")
        self.assertEqual(
            align_comments(source, tab_width=4, use_tabs=False), expected)
        self.assertEqual(
            align_comments(expected, tab_width=4, use_tabs=False), expected)

    def test_align_comments_can_pad_with_tabs(self):
        source = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief run do something.\n"
            "  void run();\n"
            "};\n")
        expected = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief run\t\t\tdo something.\n"
            "  void run();\n"
            "};\n")
        self.assertEqual(
            align_comments(source, tab_width=4, use_tabs=True), expected)

    def test_align_comments_normalizes_preprocessor_trailing_comments(self):
        source = (
            "#ifndef WIDGET_H\n"
            "#define WIDGET_H\n\n"
            "class Widget\n{\n};\n\n"
            "#endif\t// WIDGET_H\n")
        expected = (
            "#ifndef WIDGET_H\n"
            "#define WIDGET_H\n\n"
            "class Widget\n{\n};\n\n"
            "#endif // WIDGET_H\n")
        self.assertEqual(align_comments(source), expected)
        self.assertEqual(align_comments(expected), expected)

    def test_align_comments_supports_at_commands(self):
        source = (
            "class Widget\n{\npublic:\n"
            "  /// @brief run do something.\n"
            "  /// @param value input.\n"
            "  void run(int value);\n"
            "};\n")
        expected = (
            "class Widget\n{\npublic:\n"
            "  /// @brief run            do something.\n"
            "  /// @param value          input.\n"
            "  void run(int value);\n"
            "};\n")
        self.assertEqual(align_comments(source), expected)
        self.assertEqual(align_comments(expected), expected)

    def test_align_comments_supports_other_doxygen_commands(self):
        source = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief run do something.\n"
            "  /// \\note first note.\n"
            "  /// \\warning careful.\n"
            "  /// \\param value input.\n"
            "  void run(int value);\n"
            "};\n")
        expected = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief run            do something.\n"
            "  /// \\note                 first note.\n"
            "  /// \\warning              careful.\n"
            "  /// \\param value          input.\n"
            "  void run(int value);\n"
            "};\n")
        self.assertEqual(align_comments(source), expected)

    def test_align_comments_supports_single_line_block_doxygen(self):
        source = (
            "class Widget\n{\npublic:\n"
            "  /** @brief run do something. */\n"
            "  void run();\n"
            "};\n")
        expected = (
            "class Widget\n{\npublic:\n"
            "  /** @brief run            do something. */\n"
            "  void run();\n"
            "};\n")
        self.assertEqual(align_comments(source), expected)
        self.assertEqual(align_comments(expected), expected)

    def test_align_comments_skips_code_blocks(self):
        source = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief run.\n"
            "  /// \\code\n"
            "  /// if (x) { y(); }\n"
            "  /// \\endcode\n"
            "  void run();\n"
            "};\n")
        expected = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief            run.\n"
            "  /// \\code\n"
            "  /// if (x) { y(); }\n"
            "  /// \\endcode\n"
            "  void run();\n"
            "};\n")
        self.assertEqual(align_comments(source), expected)
        self.assertEqual(align_comments(expected), expected)

    def test_align_comments_supports_block_doxygen(self):
        source = (
            "class Widget\n{\npublic:\n"
            "  /**\n"
            "   * @brief run do something.\n"
            "   * @param value input.\n"
            "   */\n"
            "  void run(int value);\n"
            "};\n")
        expected = (
            "class Widget\n{\npublic:\n"
            "  /**\n"
            "   * @brief run             do something.\n"
            "   * @param value           input.\n"
            "   */\n"
            "  void run(int value);\n"
            "};\n")
        self.assertEqual(align_comments(source), expected)
        self.assertEqual(align_comments(expected), expected)

    def test_transforms_preserve_crlf(self):
        source = "class Widget\n{\npublic:\n  void run();\n\n  int value = 0;\n};\n".replace(
            "\n", "\r\n")
        result = order_header_sections(source)
        self.assertIn("\r\n", result)
        self.assertNotIn("\n", result.replace("\r\n", ""))

    def test_align_comments_ignores_template_parameter_false_positive(self):
        source = (
            "template <class T, class U>\n"
            "void f() {\n  int b = 1; // b\n  long aa = 2; // a\n}\n")
        self.assertEqual(align_comments(source), source)

    def test_align_comments_accepts_custom_tab_width(self):
        source = (
            "class Widget\n{\npublic:\n  int a = 0;  // a comment\n};\n")
        expected = (
            "class Widget\n{\npublic:\n  int a = 0;            // a comment\n};\n")
        self.assertEqual(align_comments(source, 4), expected)


if __name__ == "__main__":
    unittest.main()
