# 配置与使用

平台差异见 [Windows 支持](windows.md)。配置文件为 TOML（内置子集解析器；
格式说明见[仓库根 README](../../README.md)）。

## 命令行

```text
cxx-audit [-c CONFIG] [--jobs N] [--clang-tidy NAME] {compat,tidy,cpd,asan,ubsan,valgrind,all}
cxx-audit [-c CONFIG] --check-config
cxx-audit [-c CONFIG] --dry-run <command>
cxx-audit [-c CONFIG] build --kind {asan,ubsan,debug}
cxx-audit --version
```

| 参数 | 说明 |
| --- | --- |
| `-c, --config PATH` | 配置文件，默认 `audit.toml` |
| `--jobs N` | 并行度，覆盖 `[tidy].jobs`；`0` 表示使用配置值 |
| `--clang-tidy NAME` | 覆盖 `[tidy].clang_tidy`（等价单元素候选列表） |
| `--check-config` | 只校验配置与前置条件，不构建、不写报告 |
| `--dry-run` | 校验并打印执行计划，不构建、不写报告 |
| `--version` | 打印版本 |

`--check-config` 与 `--dry-run` 互斥；除 `--check-config`/`--version` 外必须给出
子命令。全局参数写在子命令前后均可：`cxx-audit tidy -c x.toml` 与
`cxx-audit -c x.toml tidy` 等价。

### 退出码与预检

| 退出码 | 含义 |
| --- | --- |
| 0 | 有检查执行且全部通过（SKIPPED 不算失败） |
| 1 | 检查失败（含检查内部的构建/运行失败） |
| 2 | 配置/用法错误、`build` 构建失败、`all` 没有任何检查被执行 |
| 130 | 用户中断 |

预检只校验当前命令会运行的检查：必需工具缺失、路径非法、显式编译数据库
无效等统一退出 2；可选工具缺失在运行时记 SKIPPED。`all` 全部跳过时退出 2；
单项子命令全部跳过仍退出 0 并输出明确信息。

## 路径规则

| 相对配置文件目录 | 相对项目根 |
| --- | --- |
| `project.root`、`project.build_dir`、`[asan/ubsan/valgrind].build_dir`、`tidy.compile_commands`、各检查 `report`、`[reports].dir` | `project.sources`、`project.excludes`、`project.project_file`、`cpd.dirs`、`cpd.excludes` |

构建目录必须位于项目根内且不能等于项目根。

## 公共配置

与 `audit.toml` 同目录的 `cxx_tools.toml` 可为以下键提供默认值（`audit.toml`
显式配置优先，公共值只补缺省）：`[project].build_dir`、`[project].qmake`、
`[project].configure_args`（cmake 项目来自公共 `cmake_args`，qmake 项目来自
公共 `qmake_args`）、`[tools].make`、`[tidy].clang_tidy`、`[tidy].jobs`。
公共配置是平铺、无分节的文件，数组整体替换、不拼接；规则与键表见
[仓库根 README](../../README.md#公共配置-cxx_toolstoml)。

## 配置段

| 段 | 作用 |
| --- | --- |
| `[project]` | 项目根、源码目录、构建系统、目标、编译数据库 configure 参数 |
| `[run]` | 运行参数、环境变量、超时与生命周期 hook |
| `[tools]` | 外部工具覆盖 |
| `[compat]` | 兼容性规则与报告 |
| `[tidy]` | clang-tidy、编译数据库策略、检查组与报告 |
| `[cpd]` | PMD CPD 语言/目录/阈值/报告 |
| `[asan]` `[ubsan]` `[valgrind]` | 运行期检查的构建/运行参数与报告 |
| `[reports]` | 默认报告目录（summary 也写这里） |

### [project]

```toml
[project]
name = "demo"
root = "."
sources = ["src"]
excludes = ["build", ".git"]
build_system = "cmake"        # cmake | qmake，缺省按入口文件识别
project_file = "CMakeLists.txt"
build_dir = "build/audit"
target = "demo"
qmake = "qmake"
configure_args = []           # 自动生成编译数据库时追加给 cmake/qmake
```

`build_system` 缺省：`CMakeLists.txt` → cmake，`*.pro` → qmake，两者同时存在取
CMake。`sources` 缺省 `["src"]`，该目录不存在时退回项目根。
`target` 是运行期检查的产物名，可被各检查的 `targets` 覆盖。
`configure_args` 只用于自动生成 `compile_commands.json`，不参与
asan/ubsan/valgrind 构建，且不允许覆盖 `CMAKE_EXPORT_COMPILE_COMMANDS`。

### [run]

```toml
[run]
command = []                  # 空则运行构建产物；可写字符串（单命令）或数组（argv）
args = []
env = {}
timeout_sec = 60
warmup_sec = 0
pre = []
post = []
stop = []
stop_timeout_sec = 20
```

`pre`/`stop`/`post` 是 shell 命令列表；`pre`/`stop` 失败使检查失败，`post` 失败
只告警。`timeout_sec` 同时是 `pre`/`post` 的超时上限。停止脚本应让程序正常
退出，不要用 `kill -9`，否则拿不到完整的泄漏摘要。

### [tools]

```toml
[tools]
make = "make"   # Windows 缺省自动探测 mingw32-make → make → jom → nmake
```

### [compat]

```toml
[compat]
enabled = true
rules = ["enum_class", "nested_class", "lambda", "rvalue_ref",
         "move", "variadic_template", "std_concurrency", "cxx11"]
report = "reports/compat.txt"
```

启用时 `rules` 不能为空、规则名必须是内置之一；禁用时允许留空。检查基于
注释/字符串剥离、正则与花括号结构，是候选检查，不替代编译器。

### [tidy]

```toml
[tidy]
enabled = true
clang_tidy = "clang-tidy"                           # 命令名/路径，或候选数组
compile_commands = "path/to/compile_commands.json"  # 可选，显式数据库
extra_args = []
jobs = 4
report = "reports/clang-tidy.txt"
fail_on_warnings = true
db_stale_policy = "warn"                            # warn | regenerate | ignore

[tidy.groups]
null_pointer = true
uninitialized = true
memory = true
common_bugs = true
```

| 字段 | 说明 |
| --- | --- |
| `clang_tidy` | 字符串=单个命令；数组=按序探测，第一个可用生效；全部不可用退出 2 并列出候选。`--clang-tidy` 可覆盖 |
| `compile_commands` | 显式编译数据库（文件名必须为 `compile_commands.json`）；不存在或校验失败退出 2 |
| `extra_args` | 追加给 clang-tidy；不允许覆盖 `--config`/`--checks`/`--header-filter` |
| `jobs` | 并行度，构建与 clang-tidy 共用 |
| `fail_on_warnings` | `warning:` 诊断是否判失败 |
| `db_stale_policy` | 既有数据库的过期策略，见下 |

检查组：`null_pointer`、`uninitialized`、`memory`、`lifetime`、`integer`、
`common_bugs`、`bounds_ub`、`performance`、`compiler_warnings`、`modernize`、
`style`。不写 `[tidy.groups]` 时只开 `common_bugs`；显式写出后未列出的组关闭，
且至少打开一个。检查项由组展开，以 JSON 内联 `--config` 传给 clang-tidy，
不读取项目 `.clang-tidy`；`HeaderFilterRegex` 从 `project.sources` 推导，
`SystemHeaders` 固定 false。

判定：clang-tidy 非零退出、出现 `error:`、或 `fail_on_warnings = true` 时出现
`warning:` 均判失败；`note:` 不计数。

#### 编译数据库

来源：

1. `tidy.compile_commands` 显式指定；
2. 未指定时按构建系统自动生成：CMake 用 `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON`；
   qmake 依次尝试 bear、compiledb，都不可用时回退内置 `make -n -B` 解析器。

自动生成时 `project.configure_args` 追加到 cmake/qmake 的 configure 命令。

- **qmake PCH 清洗**：剔除 `precompile_header` 生成的 `-include <TARGET>`
  （POSIX 的 `-include <TARGET>`、win32-g++ 的 `-include release/pch.h`），
  保留真实头文件；同时剔除 `-mthreads`、`-Wa,...` 等 clang 不认识的参数。
  可从源头关闭 PCH：`project.configure_args = ["-after",
  "CONFIG-=precompile_header"]`。
- **健全性校验**：`file` 存在、`-I`/`-isystem` 目录存在、无 latin-1 乱码特征。
  显式数据库失败退出 2；自动生成路径下失败则回退内置解析器。
- **新鲜度**：与 `.pro`/`.pri`/`.prf`、`CMakeLists.txt`/`*.cmake` 及源码清单的
  mtime 比较。同步的数据库直接复用，过期时：`warn` 告警（自动路径重新生成）、
  `regenerate` 自动路径总是重新生成、`ignore` 不检查新鲜度（健全性仍校验）。
- **非 ASCII 路径**：compiledb 等外部工具可能写出乱码路径，优先使用内置解析器
  自动生成，或删除 `tidy.compile_commands` 后重新生成。

#### clang-tidy 与框架兼容

clang-tidy ≥ 16 对 Qt 5.6 的 `QFlags`/`Q_DECLARE_FLAGS` 头文件成片报错，建议
固定旧版（≤ 15 或实测可用版本）；Qt 6.12 用 clang-tidy 21 正常。错误集中在
系统/框架头文件且以 parse/undeclared 为主时，报告与终端摘要会给出定向建议。

### [cpd]

```toml
[cpd]
enabled = true
language = "cpp"
dirs = ["src"]
excludes = ["build", ".git"]
min_tokens = 70
ignore_identifiers = false
ignore_literals = false
report = "reports/cpd.txt"
```

通过 PMD CPD 文本输出判断重复代码块；缺 pmd 时 SKIPPED。

### [asan]

```toml
[asan]
enabled = true
build_dir = "build/asan"
output = "build/asan/demo"
compiler = "clang++"
cxxflags = ["-fsanitize=address", "-fsanitize-address-use-after-return=always",
            "-fno-omit-frame-pointer", "-g"]
ldflags = ["-fsanitize=address"]
checks = ["detect_leaks", "detect_stack_use_after_return"]
options = {}
report = "reports/asan.txt"
```

独立构建目录；`output` 为空时使用构建系统产物，配置后复制到指定路径。运行日志
经 `ASAN_OPTIONS=log_path=...` 写出后汇总到报告；Windows 记 SKIPPED。

### [ubsan]

```toml
[ubsan]
enabled = true
build_dir = "build/ubsan"
output = "build/ubsan/demo"
compiler = "clang++"
cxxflags = ["-fno-sanitize-recover=all", "-fno-omit-frame-pointer", "-g"]
ldflags = []
checks = ["undefined"]
options = {}
report = "reports/ubsan.txt"
```

`checks` 可取 `undefined`/`integer`/`implicit-conversion`/
`unsigned-integer-overflow`/`local-bounds`，同时拼成编译与链接的
`-fsanitize=`。出现 `runtime error` 或 `UndefinedBehaviorSanitizer` 即判失败；
Windows 记 SKIPPED。

### [valgrind]

```toml
[valgrind]
enabled = true
build_dir = "build/debug"
output = "build/debug/demo"
compiler = "clang++"
tool = "memcheck"            # memcheck | helgrind | drd
checks = ["leaks", "uninitialized"]
extra_args = []
report = "reports/valgrind.txt"
```

普通 Debug 构建；报告经 `--log-file` 写出后汇总。多 target 逐个运行并按 target
分节。缺 valgrind 时 SKIPPED；Windows 无原生版本。

### 运行期检查的公共字段

`[asan]`、`[ubsan]`、`[valgrind]` 共享 `[run]` 的生命周期字段，并共有
`targets`/`target_args`/`output`、`build_dir`、`compiler`、`cxxflags`：

- `timeout_sec`/`warmup_sec` 未配置时继承 `[run]`；`command` 覆盖
  `[run].command`（`[run].args` 仍追加）；`env` 按 key 合并（检查段优先）；
  `pre`/`stop`/`post` 非空时整体覆盖 `[run]` 同名列表。
- `targets` 非空时覆盖 `project.target`，仅 CMake 支持多 target；`target_args`
  按 target 追加参数；`output` 只适用于单 target。
- qmake 构建把 `project.target` 作为产物名传给 qmake（`.pro` 的 `TARGET`
  优先）；`[valgrind].checks` 只对 `tool = "memcheck"` 生效。

## 报告

报告目录由 `[reports].dir` 控制（默认 `reports`），各检查的 `report` 可覆盖
具体路径。`all` 额外生成 `summary.txt` 与 `summary.json`。

`summary.json` 顶层字段：`ok`、`skipped_all`、`checks[]`（`name`、`report`、
`ok`、`summary`、`details`、`skipped`、`skip_reason`）；全部检查被跳过时另有
`reason`。文本字段为中文。
