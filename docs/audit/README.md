# cxx-audit

配置驱动的 C++ / Qt 项目审计工具：兼容性扫描、clang-tidy、PMD CPD、ASan、
UBSan、Valgrind。

## 环境要求

- Python 3.8+，运行时只依赖标准库（内置 TOML 解析器）。
- 构建类检查需要项目自身的 CMake/qmake、编译器；运行期检查需要对应工具。

## 安装

```bash
python3 -m pip install .
```

从源码运行：

```bash
PYTHONPATH=src python3 -m cxx_tools.audit --help
```

## 快速开始

```toml
# audit.toml
[project]
name = "demo"
build_system = "cmake"   # 自动识别时可省略
target = "demo"
```

```bash
cxx-audit -c audit.toml --check-config      # 只校验配置与前置条件
cxx-audit -c audit.toml --dry-run all       # 校验并打印执行计划
cxx-audit -c audit.toml all                 # 运行所有启用的检查
cxx-audit -c audit.toml tidy                # 单项检查
cxx-audit -c audit.toml build --kind asan   # 只构建
```

报告默认写入 `reports/`；`all` 另生成 `summary.txt` 与 `summary.json`。

## 检查项

| 检查 | 说明 | 缺工具时 |
| --- | --- | --- |
| compat | 基于正则与花括号结构的 C++98 兼容性候选检查 | 纯本地 |
| tidy | clang-tidy，检查组由 `[tidy.groups]` 生成，不读项目 `.clang-tidy` | clang-tidy 为必需工具，缺失退出 2 |
| cpd | PMD CPD 重复代码 | pmd 缺失记 SKIPPED |
| asan / ubsan | 构建、运行并解析 sanitizer 日志（Windows 不支持） | 构建环境必需 |
| valgrind | Memcheck / Helgrind / DRD（Windows 不支持） | valgrind 缺失记 SKIPPED |

各项默认开启；不需要时在对应配置段写 `enabled = false`。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 有检查执行且全部通过（SKIPPED 不算失败） |
| 1 | 有检查失败（含检查内部的构建/运行失败） |
| 2 | 配置/用法错误、`build` 构建失败、`all` 没有任何检查被执行 |
| 130 | 用户中断 |

## 依赖

| 用途 | 外部工具 |
| --- | --- |
| 构建 / 编译数据库 | cmake 或 qmake + make + 编译器；qmake 可用 bear/compiledb，都不可用时回退内置 `make -n` 解析 |
| clang-tidy | clang-tidy（可用候选列表按序探测） |
| cpd | pmd（需要 Java） |
| asan / ubsan | clang++ / g++（Linux） |
| valgrind | valgrind |

## 文档

- [配置与使用](usage.md)
- [Windows 支持](windows.md)
- [配置示例](../../examples/audit/)

## 许可证

MIT，见 [LICENSE](../../LICENSE)。
