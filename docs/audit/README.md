# cxx-audit

配置驱动的 C++ / Qt 项目审计工具：兼容性扫描、clang-tidy、PMD CPD、ASan、
UBSan、Debug 构建产物，以及在配置了 `[test]` 后自动构建并运行 ASan/UBSan
版本的测试、生成运行期报告。

## 环境要求

- Python 3.11+，运行时只依赖标准库（TOML 解析使用标准库 `tomllib`）。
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
cxx-audit -c audit.toml --check-config      # 校验全部检查的配置与前置条件
cxx-audit -c audit.toml --check-config tidy # 只校验 tidy
cxx-audit -c audit.toml --dry-run all       # 校验并打印全部检查计划
cxx-audit -c audit.toml all                 # 执行全部检查并构建全部变体
cxx-audit -c audit.toml tidy                # 单项检查
cxx-audit -c audit.toml tidy cpd            # 自由组合检查
cxx-audit -c audit.toml debug               # 只构建 Debug 版本
cxx-audit -c audit.toml asan-test ubsan-test  # 配置 [test] 后运行 sanitizer 测试
```

检查报告默认写入 `reports/`；`all` 与多检查组合另生成 `summary.txt` 与
`summary.json`。单项检查不写 summary，并会删除上一次运行残留的 summary
（避免 CI 读到陈旧判定）。报告/产物路径必须在项目根内，且**不能覆盖已存在
的普通文件**：只有明确属于本工具的旧输出可以覆盖——报告位于专用
`[reports].dir` 内、或内容可识别为上一次的报告（首行是检查标题/summary 头），
构建产物则须是上一次的产物（二进制后缀或可执行文件）。因此
`report = "CMakeLists.txt"` / `Makefile` / `.gitignore` / `README.md` 这类
"看起来像普通项目文件"的目标会在写盘前按配置错误拒绝；各检查报告路径必须
唯一。构建变体只输出产物路径，不运行程序、
不写运行期报告；配置 `[test]` 后 `asan-test`/`ubsan-test` 会构建并运行测试，
报告默认写入 `reports/test-asan.txt` / `reports/test-ubsan.txt`，可用
`[test].report_asan` / `report_ubsan` 单独指定（相对项目根）。

`all` 执行注册表里的全部检查；不给 `all` 合并其它检查名。需要只跑其中几项时，
直接列出检查名，例如 `tidy cpd`。

## 检查项

| 检查 | 说明 | 缺工具时 |
| --- | --- | --- |
| compat | 基于正则与花括号结构的 C++98 兼容性候选检查 | 纯本地 |
| tidy | clang-tidy，检查组由 `[tidy.groups]` 生成（临时 JSON 经 `--config-file` 传入），不读项目 `.clang-tidy` | clang-tidy 为必需工具，缺失退出 2 |
| cpd | PMD CPD 重复代码（PMD 6.x/7.x 命令兼容） | pmd 缺失记 SKIPPED |
| asan / ubsan | 只构建 sanitizer 版本（Windows 不构建） | 构建环境必需 |
| asan-test / ubsan-test | 构建 debug + sanitizer 测试目标并运行测试，自动写运行期报告；未配置 `[test]` 时 SKIPPED | 构建环境 + 测试配置必需 |
| debug | 只构建 Debug 版本，供用户自行用 Valgrind 等工具运行 | 构建环境必需 |

配置段只描述参数；本次运行哪些检查完全由命令行决定。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 检查通过，且请求的构建成功（BUILT、SKIPPED 不算失败） |
| 1 | 检查失败 |
| 2 | 配置/用法错误、构建失败、`all`/多检查组合没有任何检查被执行 |
| 130 | 用户中断 |

单项检查被 SKIPPED 仍返回 0；`all` 或多检查组合全部被跳过时返回 2。

## 依赖

| 用途 | 外部工具 |
| --- | --- |
| 构建 / 编译数据库 | cmake 或 qmake + make + 编译器；CMake 由实际生成器调用构建工具，预检只校验 cmake；qmake 可用 bear/compiledb，都不可用时回退内置 `make -n` 解析 |
| clang-tidy | clang-tidy（可用候选列表按序探测） |
| cpd | pmd（需要 Java） |
| asan / ubsan / asan-test / ubsan-test | clang++ / g++（Linux/macOS；Windows 不支持构建，默认参数按编译器家族条件化：clang 系保留 clang 专属 ASan 参数，g++/gcc 只用通用参数；g++ 的 `ubsan.checks` 只支持 `undefined`）；测试运行另需测试框架自带运行时，ctest 框架需 ctest |
| debug | 不要求：audit 只构建 Debug 版本 |

## 文档

- [配置与使用](usage.md)
- [Windows 支持](windows.md)
- [配置示例](../../examples/audit/)
