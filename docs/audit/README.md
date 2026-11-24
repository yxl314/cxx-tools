# cxx-audit

配置驱动的 C++ / Qt 项目审计工具：兼容性扫描、clang-tidy、PMD CPD，以及
ASan、UBSan、Debug 三种构建产物。

## 环境要求

- Python 3.8+，运行时只依赖标准库（内置 TOML 解析器）。
- 检查与构建都需要项目自身的 CMake/qmake、编译器；ASan/UBSan 由编译器
  提供，不要求安装 Valgrind 等运行期工具。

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
cxx-audit -c audit.toml --check-config      # 只校验启用中的检查、路径与工具
cxx-audit -c audit.toml --dry-run all       # 校验并打印全部检查计划
cxx-audit -c audit.toml all                 # 执行全部检查并构建全部变体
cxx-audit -c audit.toml enabled             # 只执行 enabled = true 的检查
cxx-audit -c audit.toml tidy                # 单项检查
cxx-audit -c audit.toml debug               # 只构建 Debug 版本
```

检查报告默认写入 `reports/`；`all`、`enabled` 另生成 `summary.txt` 与
`summary.json`。构建变体只输出产物路径，不运行程序、不写运行期报告。

`all` 不读取各配置段的 `enabled`，注册表里的检查全部执行；需要“只跑配置启用的
检查”时使用 `enabled`。

## 检查项

| 检查 | 说明 | 缺工具时 |
| --- | --- | --- |
| compat | 基于正则与花括号结构的 C++98 兼容性候选检查 | 纯本地 |
| tidy | clang-tidy，检查组由 `[tidy.groups]` 生成，不读项目 `.clang-tidy` | clang-tidy 为必需工具，缺失退出 2 |
| cpd | PMD CPD 重复代码 | pmd 缺失记 SKIPPED |
| asan / ubsan | 只构建 sanitizer 版本（Windows 不构建） | 构建环境必需 |
| debug | 只构建 Debug 版本，供用户自行用 Valgrind 等工具运行 | 构建环境必需 |

各项默认开启；`enabled = false` 只把该检查从 `enabled` 命令中移除，
`all` 仍会执行它。只跑启用项时请用 `enabled` 子命令。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 检查通过，且请求的构建成功（BUILT、SKIPPED 不算失败） |
| 1 | 检查失败 |
| 2 | 配置/用法错误、构建失败、`all`/`enabled` 没有任何检查被执行 |
| 130 | 用户中断 |

## 依赖

| 用途 | 外部工具 |
| --- | --- |
| 构建 / 编译数据库 | cmake 或 qmake + make + 编译器；CMake 由实际生成器调用构建工具，预检只校验 cmake；qmake 可用 bear/compiledb，都不可用时回退内置 `make -n` 解析 |
| clang-tidy | clang-tidy（可用候选列表按序探测） |
| cpd | pmd（需要 Java） |
| asan / ubsan | clang++ / g++（Linux） |
| debug | 不要求：audit 只构建 Debug 版本 |

## 文档

- [配置与使用](usage.md)
- [Windows 支持](windows.md)
- [配置示例](../../examples/audit/)
