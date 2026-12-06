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

    def test_order_header_sections_keeps_trailing_multiline_block_comment(self):
        # 端到端缺陷 S1：成员声明行尾开始的跨行块注释曾被拆成两个单元，
        # 注释续行随下一条声明进了函数桶，重排后 "*/" 跑到 "/*" 前面。
        source = (
            "class Foo : public QObject {\n"
            "    Q_OBJECT\n"
            "public:\n"
            "    int m_x; /* note\n"
            "                more note */\n"
            "    void bar();\n"
            "private:\n"
            "    int m_y;\n"
            "};\n")
        expected = (
            "class Foo : public QObject {\n"
            "    Q_OBJECT\n\n"
            "public:\n"
            "    void bar();\n\n"
            "public:\n"
            "    int m_x; /* note\n"
            "                more note */\n\n"
            "private:\n"
            "    int m_y;\n"
            "};\n")
        result = order_header_sections(source)
        self.assertEqual(result, expected)
        # 块注释必须保持完整且顺序正确：/* 在 */ 之前，续行不会被搬走。
        self.assertLess(result.index("/* note"), result.index("more note */"))
        self.assertEqual(result.count("/*"), 1)
        self.assertEqual(result.count("*/"), 1)
        # 幂等：对重排结果再跑一次不再变化。
        self.assertEqual(order_header_sections(result), result)

    def test_order_header_sections_keeps_standalone_block_comment_without_star(
            self):
        # 续行不以 "*" 开头的独立块注释也不能被当成下一条声明的一部分。
        source = (
            "class Foo\n{\npublic:\n"
            "  /* data group\n"
            "     second line\n"
            "     third line */\n"
            "  int m_x;\n"
            "  void run();\n};\n")
        result = order_header_sections(source)
        self.assertEqual(result.count("/*"), 1)
        self.assertEqual(result.count("*/"), 1)
        # 注释块的三行必须仍是一个整体，紧随其后的数据成员不能被拆开。
        self.assertIn("  /* data group\n     second line\n     third line */\n"
                      "  int m_x;", result)
        self.assertLess(result.index("/* data group"), result.index("*/"))
        self.assertEqual(order_header_sections(result), result)

    def test_order_header_sections_keeps_block_comment_after_macro(self):
        # 独立宏行尾开始的跨行块注释：旧实现把注释续行拆进下一条声明，
        # 重排后 "*/" 落在别的访问区，"void run();" 被卷进注释里。
        source = (
            "class Foo\n{\npublic:\n"
            "  Q_PROPERTY(int value) /* property note\n"
            "                            more */\n"
            "  int m_x;\n"
            "  void run();\n};\n")
        result = order_header_sections(source)
        self.assertEqual(result.count("/*"), 1)
        self.assertEqual(result.count("*/"), 1)
        # 注释必须闭在自己所属的宏单元里，不能把后面的函数声明吞进注释。
        self.assertLess(result.index("*/"), result.index("void run();"))
        self.assertIn(
            "  Q_PROPERTY(int value) /* property note\n"
            "                            more */", result)
        self.assertEqual(order_header_sections(result), result)

    def test_order_header_sections_skips_class_when_self_check_fails(self):
        # 写回前自检兜底：类体代码区的括号不配平时（例如宏里塞了半个
        # 括号），声明单元切分不可信，整个类保持原样并计入 skipped。
        source = (
            "class Widget\n{\npublic:\n"
            "#define BEGIN_CALL (\n"
            "  void run();\n"
            "private:\n"
            "  int count = 0;\n};\n")
        result, stats = _order_header_sections(source)
        self.assertEqual(result, source)
        self.assertEqual(stats["classes"], 0)
        self.assertEqual(stats["skipped"], 1)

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

    def test_align_comments_keeps_slash_slash_inside_raw_string(self):
        # 端到端缺陷 S3：原始字符串里以 /// 开头的行不是 Doxygen 注释，
        # 不得被重排/插入对齐空格（否则字符串常量内容改变）。
        source = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief run.\n"
            "  void run();\n};\n\n"
            "static const char kUsage[] = R\"(\n"
            "/// \\brief embedded example\n"
            "  run --help\n"
            ")\";\n")
        result = align_comments(source)
        self.assertIn(
            "/// \\brief embedded example\n  run --help\n)\";", result)
        self.assertIn("/// \\brief            run.", result)
        self.assertEqual(align_comments(result), result)

    def test_align_comments_keeps_block_comment_markers_inside_raw_string(self):
        # 原始字符串里形如 Doxygen 块注释的内容同样不是注释。
        source = (
            "class Widget\n{\npublic:\n"
            "  /// \\brief run.\n"
            "  void run();\n};\n\n"
            "static const char kDoc[] = R\"(\n"
            "/**\n"
            " * \\brief example\n"
            " */\n"
            ")\";\n")
        result = align_comments(source)
        self.assertIn("/**\n * \\brief example\n */\n)\";", result)
        self.assertEqual(align_comments(result), result)

    def test_align_comments_keeps_slash_slash_inside_plain_block_comment(self):
        """普通块注释里以 /// 开头的行不是 Doxygen 行注释，不得改写。"""
        source = (
            "class Widget\n{\npublic:\n"
            "  /*\n"
            "/// \\brief not a doxygen line\n"
            "   */\n"
            "  void run();\n};\n")
        result = align_comments(source)
        self.assertIn("  /*\n/// \\brief not a doxygen line\n   */\n", result)
        self.assertEqual(align_comments(result), result)

    def test_align_comments_keeps_block_continuation_star_prefix(self):
        # 缺陷 S12：块注释里的标签续行不能被改写成 "///"，必须保留 "*"。
        source = (
            "class Widget\n{\npublic:\n"
            "  /**\n"
            "   * \\param x the value\n"
            "   *   more details about x.\n"
            "   */\n"
            "  void run(int x);\n};\n")
        result = align_comments(source)
        self.assertNotIn("///", result)
        self.assertIn("   *                    more details about x.\n", result)
        self.assertIn("   * \\param x           the value\n", result)
        self.assertEqual(align_comments(result), result)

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


class TestOrderHeaderSectionsAccessLabels(unittest.TestCase):
    """H2S-01：注释/原始字符串里的假访问标签不得切开 section。"""

    def test_block_comment_fake_label_does_not_swallow_real_label(self):
        source = (
            "class Widget\n{\n"
            "public:\n  int value() const\n  {\n    return m_value;\n  }\n"
            "  /*\n  private:\n  */\n"
            "private:\n  int m_value = 0;\n};\n")
        result = order_header_sections(source)
        # 真 private: 标签必须留作独立标签行，m_value 仍在它之后。
        self.assertIn("private:\n  int m_value = 0;", result)
        self.assertIn("  /*\n  private:\n  */", result)
        # 注释仍是一整块（/* 在 */ 之前），代码没被搬进注释。
        self.assertLess(result.index("/*"), result.index("*/"))
        self.assertIn("return m_value;", result)
        self.assertEqual(order_header_sections(result), result)

    def test_raw_string_fake_label_keeps_literal_and_members(self):
        source = (
            "class Widget\n{\n"
            "public:\n"
            '  static constexpr const char* kHelp = R"(\n'
            "private:\n"
            '  )";\n'
            "  int value() const;\n"
            "private:\n  int m_value = 0;\n};\n")
        result = order_header_sections(source)
        self.assertIn('R"(\nprivate:\n  )";', result)
        self.assertIn("  int value() const;", result)
        self.assertIn("private:\n  int m_value = 0;", result)
        self.assertEqual(order_header_sections(result), result)

    def test_trailing_comment_stays_in_its_own_access_section(self):
        source = (
            "class W\n{\npublic:\n  void run();\n"
            "public slots:\n  void slot();\n  // slot note\n"
            "private:\n  int v;\n};\n")
        result = order_header_sections(source)
        self.assertIn("public Q_SLOTS:\n  void slot();\n  // slot note\n",
                      result)
        self.assertEqual(order_header_sections(result), result)

    def test_self_check_rejects_code_moved_into_comment(self):
        from cxx_tools.standardize.header_steps.order_header_sections import (
            _reordered_body_is_safe)
        original = (
            "public:\n  int a;\n  /*\n  private:\n  */\n"
            "private:\n  int b;\n")
        corrupted = (
            "public:\n  /*\n  int a;\n  */\nprivate:\n  int b;\n")
        self.assertFalse(_reordered_body_is_safe(original, corrupted))
        self.assertFalse(
            _reordered_body_is_safe("public:\n  int a;\n", "public:\n"))
        self.assertTrue(_reordered_body_is_safe(
            "private:\n  int b;\npublic:\n  int a;\n",
            "public:\n  int a;\nprivate:\n  int b;\n"))

    def test_many_classes_use_original_offsets(self):
        """H2S-03：类数很多时单次扫描/单次拼接也不能错位。"""
        parts = ["#pragma once\n"]
        for index in range(120):
            parts.append(
                "class C{0} {{\nprivate:\n  int b{0};\n"
                "public:\n  void f{0}();\n}};\n".format(index))
        source = "".join(parts)
        result = order_header_sections(source)
        for index in range(120):
            self.assertIn(
                "class C{0} {{\npublic:\n  void f{0}();\n\n"
                "private:\n  int b{0};\n}};\n".format(index), result)
        self.assertEqual(order_header_sections(result), result)


if __name__ == "__main__":
    unittest.main()
