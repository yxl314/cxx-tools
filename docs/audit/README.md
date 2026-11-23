# cxx-audit

配置驱动的 C++ / Qt 项目审计工具：兼容性规则、clang-tidy、PMD CPD、ASan、UBSan、Valgrind。

## 环境要求

- Python 3.8+，运行时只依赖标准库（内置 TOML 解析器）
- 构建检查需要项目自身的 CMake/qmake、编译器与对应外部工具

## 安装

```bash
pip install .
```

从源码运行：

```bash
PYTHONPATH=src python3 -m cxx_tools.audit --help
```

## 快速开始

项目根目录创建 `audit.toml`（最少指定 `target` 即可，其余用默认值）：

```toml
[project]
name = "demo"
target = "demo"
```

```bash
cxx-audit -c audit.toml --check-config      # 只校验配置与前置条件
cxx-audit -c audit.toml --dry-run all       # 校验并打印执行计划
cxx-audit -c audit.toml all                 # 运行所有启用的检查
cxx-audit -c audit.toml tidy                # 单项：compat/tidy/cpd/asan/ubsan/valgrind
cxx-audit -c audit.toml build --kind asan   # 只构建：asan/ubsan/debug
```

报告默认写入 `reports/`；`all` 另外生成 `summary.txt` 与 `summary.json`。

## 检查项

| 检查 | 说明 | 缺工具时 |
|---|---|---|
| compat | 基于正则/花括号结构的 C++98 兼容性候选检查 | 纯本地，无外部工具 |
| tidy | clang-tidy，检查集由 `[tidy.groups]` 生成，不读项目 `.clang-tidy` | clang-tidy 必需，缺失退出 2 |
| cpd | PMD CPD 重复代码 | pmd 缺失 → SKIPPED |
| asan / ubsan | 构建、运行并解析 sanitizer 日志（Windows 不支持） | 编译器/构建环境必需 |
| valgrind | Memcheck / Helgrind / DRD（Windows 不支持） | valgrind 缺失 → SKIPPED |

各项均默认开启；某台机器或工程不需要时在对应配置段写 `enabled = false`。
运行时缺可选工具记 SKIPPED（不计失败）；测试门禁中的外部工具探针缺失记
BLOCKED（不算通过）。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 有检查执行且全部通过（SKIPPED 不算失败） |
| 1 | 有检查失败（含检查内部的构建/运行失败） |
| 2 | 配置/用法错误、`build` 构建失败、`all` 没有任何检查被执行 |
| 130 | 用户中断 |

## 依赖

| 用途 | 外部工具 |
|---|---|
| 构建 / 编译数据库 | cmake 或 qmake + make + 编译器；qmake 可选 bear/compiledb（都不可用时回退内置 `make -n` 解析） |
| clang-tidy | clang-tidy（支持候选列表按序探测） |
| asan / ubsan | clang++ / g++（Linux；Windows 不支持） |
| valgrind | valgrind |
| cpd | pmd（需要 Java） |

## 文档

- [配置与使用](usage.md)
- [Windows 支持](windows.md)
- [配置示例](../../../examples/audit/)

## 许可证

MIT License，见 [LICENSE](../../../LICENSE)。
