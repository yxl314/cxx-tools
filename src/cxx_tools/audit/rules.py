# -*- coding: utf-8 -*-
"""检查项可选值的单一来源。

配置校验（哪些名字合法）和检查实现（名字对应什么行为）都从这里取，
避免两边各写一份名单后漂移。
"""

# 兼容性规则名 → 报告里的一句话说明。
COMPAT_RULES = {
    "enum_class": "禁止 enum class / enum struct，使用普通 enum",
    "nested_class": "禁止嵌套类/结构体，改用命名空间级类型 + 前置声明",
    "lambda": "禁止 lambda 表达式，改用命名函数或函数对象",
    "rvalue_ref": "禁止右值引用 T&&，改用 const T& / 拷贝语义",
    "move": "禁止 std::move / std::forward 和移动语义",
    "variadic_template": "禁止可变参数模板，改用固定参数重载",
    "std_concurrency": "禁止 std 并发/时间组件，改用 Qt 对应组件",
    "cxx11": "除 auto 外禁用 C++11/14/17 设施",
}

# clang-tidy 组开关：组内检查项由 cxx_tools.audit 维护，用户只打开/关闭组。
# 这里用检查族/通配符而不是逐条精确名，降低 clang-tidy 版本升级时的维护量；
# 组之间允许有少量重叠，生成时取并集。
TIDY_GROUPS = {
    "null_pointer": (
        "clang-analyzer-core.NullDereference",
    ),
    "uninitialized": (
        "clang-analyzer-core.uninitialized.*",
        "cppcoreguidelines-init-variables",
    ),
    "memory": (
        "clang-analyzer-cplusplus.NewDelete*",
        "clang-analyzer-unix.Malloc",
    ),
    "lifetime": (
        "bugprone-use-after-move",
        "bugprone-dangling-handle",
    ),
    "integer": (
        "bugprone-narrowing-conversions",
        "bugprone-integer-division",
        "bugprone-signed-char-misuse",
        "cppcoreguidelines-narrowing-conversions",
    ),
    "common_bugs": (
        "bugprone-*",
    ),
    "bounds_ub": (
        "cppcoreguidelines-pro-bounds-*",
        "clang-analyzer-security.*",
    ),
    "performance": (
        "performance-*",
    ),
    "compiler_warnings": (
        "clang-diagnostic-*",
    ),
    "modernize": (
        "modernize-*",
    ),
    "style": (
        "readability-*",
        "misc-*",
        "portability-*",
    ),
}

# 不写 [tidy.groups] 时只开这个保守组；显式写 groups 表时未列出的组默认关闭。
DEFAULT_TIDY_GROUPS = ("common_bugs",)

# 编译数据库过期策略（[tidy].db_stale_policy）：
#   warn       —— 过期时输出显著 WARNING 并重新生成；
#   regenerate —— 自动生成路径下不复用现有数据库、总是重新生成；
#   ignore     —— 不检查新鲜度，直接复用（仍做健全性校验）。
DB_STALE_POLICIES = ("warn", "regenerate", "ignore")


# UBSan 的编译期 sanitizer 组。``undefined`` 覆盖大部分语言级 UB；
# 其余组是 Clang 的扩展检查，按需追加，最终拼成 ``-fsanitize=a,b``。
UBSAN_CHECKS = frozenset((
    "undefined",
    "integer",
    "implicit-conversion",
    "unsigned-integer-overflow",
    "local-bounds",
))

# 测试框架。语义与 cxx-ci 的 [test].framework 保持一致：
#   none   —— 显式关闭测试，asan-test/ubsan-test 记 SKIPPED；
#   qtest  —— 逐个运行 test.executables，静默平台默认 offscreen；
#   gtest  —— 逐个运行 test.executables；
#   ctest  —— 在构建目录执行 ctest --output-on-failure；
#   custom —— 逐条运行 test.commands。
TEST_FRAMEWORKS = ("none", "qtest", "gtest", "ctest", "custom")
