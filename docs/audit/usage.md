# 配置与使用

配置文件为 TOML（内置子集解析器；格式说明见[仓库根 README](../../README.md)）。
平台差异见 [Windows 支持](windows.md)。

## 命令行

```text
cxx-audit [-c CONFIG] CHECK [CHECK ...]
cxx-audit [-c CONFIG] --check-config [CHECK ...]
cxx-audit [-c CONFIG] --dry-run CHECK [CHECK ...]
cxx-audit --version
```

| 参数 | 说明 |
| --- | --- |
| `-c, --config FILE` | 配置文件，默认 `audit.toml` |
| `CHECK ...` | 一个或多个检查名；`all` 表示全部，不能与其它名称混用 |
| `--check-config` | 只校验配置、路径与工具，不构建；不带检查名时校验全部 |
| `--dry-run` | 校验并打印计划，不构建 |
| `--version` | 打印版本 |

检查名：`compat`、`tidy`、`cpd`、`asan`、`asan-test`、`ubsan`、
`ubsan-test`、`debug`。单项与组合直接写在命令行：

```bash
cxx-audit tidy
cxx-audit tidy cpd compat
cxx-audit asan ubsan debug
cxx-audit asan-test ubsan-test
```

组合按注册表顺序执行，重复名称去重。`all` 执行注册表里的**全部**检查并
构建/运行全部变体（配置 `[test]` 时含 asan-test/ubsan-test），不能写成
`all tidy`；平台不支持、可选工具缺失或没有测试配置的项按
SKIPPED 记录。

`asan`、`ubsan`、`debug` 是**只构建**项：构建对应产物后立即结束，不启动程序、
不运行测试、不生成运行期报告。`asan-test`、`ubsan-test` 在配置了 `[test]` 后
先构建 debug + sanitizer 版本的测试目标，再运行测试并自动写运行期报告；没有
`[test]`（或 `framework = "none"`）时这两项记 SKIPPED，保持原有行为。并行度
只来自 `[project].jobs`，clang-tidy 只来自 `[tidy].clang_tidy`（数组按候选
顺序探测）。Windows 上 `asan`/`ubsan`/`asan-test`/`ubsan-test` 按平台不支持记
SKIPPED。

`--check-config` 不带检查名时校验全部检查；带检查名时只校验这些检查：

```bash
cxx-audit --check-config
cxx-audit --check-config tidy cpd
```

`--check-config all` 没有意义，会被拒绝；不写检查名即可校验全部。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 检查通过，且所有请求的构建成功（SKIPPED、BUILT 不算失败） |
| 1 | 检查失败（含运行中的测试失败） |
| 2 | 配置/用法错误、构建失败（含测试构建失败）、`all`/多检查组合没有任何检查被执行 |
| 130 | 用户中断 |

单项检查即使被 SKIPPED 也按 0 返回；`all` 或多检查组合中所有检查都被跳过时
返回 2，不能把“什么都没执行”说成通过。

## 路径规则

所有相对路径统一相对项目根，只有 `project.root` 是引导字段：

- 相对配置文件目录：`project.root`
- 相对项目根：其余全部路径，包括 `project.build_dir`、
  `project.sources`、`project.project_file`、`[asan]`/`[ubsan]`/`[debug]`
  的 `build_dir`/`output`、`tidy.compile_commands`、各检查的 `report`、
  `[reports].dir`、`cpd.dirs`、`cpd.excludes`、`test.cwd`、
  `test_project.source_dir`/`build_dir`；`test_project.project_file` 相对
  `test_project.source_dir`

构建目录必须位于项目根内且不能等于项目根。

## 配置段

| 段 | 作用 |
| --- | --- |
| `[project]` | 项目根、源码目录、构建系统、目标、编译数据库 configure 参数 |
| `[tidy]` | clang-tidy、编译数据库策略、检查组与报告 |
| `[cpd]` | PMD CPD 语言/目录/阈值/报告 |
| `[compat]` | 兼容性规则与报告 |
| `[asan]` | ASan 构建参数 |
| `[ubsan]` | UBSan 构建参数 |
| `[debug]` | Debug 构建参数 |
| `[test]` | 测试框架、测试程序、参数、工作目录与环境 |
| `[test_project]` | 独立测试工程的构建系统、入口与构建目录 |
| `[tools]` | 外部工具覆盖（make、ctest） |
| `[reports]` | 检查报告目录（不含构建产物） |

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
jobs = 4                      # 构建与 clang-tidy 共用
```

`build_system` 缺省：`CMakeLists.txt` → cmake，`*.pro` → qmake，两者同时存在取
CMake。`sources` 缺省 `["src"]`，该目录不存在时退回项目根。
`excludes` 支持目录名、相对路径与 glob（由公共 pathmatch 实现）。不含 `/` 的
普通名称只匹配项目根下的同名路径；glob 可匹配任意层级。
`configure_args` 只用于自动生成 `compile_commands.json`，不影响
ASan/UBSan/Debug 构建。

### [tidy]

```toml
[tidy]
clang_tidy = "clang-tidy"                           # 命令名/路径，或候选数组
compile_commands = "path/to/compile_commands.json"  # 可选，显式数据库
extra_args = []
report = "reports/clang-tidy.txt"
fail_on_warnings = true
db_stale_policy = "warn"                            # warn | regenerate | ignore

[tidy.groups]
null_pointer = true
uninitialized = true
memory = true
common_bugs = true
```

`clang_tidy` 字符串=单个命令；数组=按序探测，第一个可用生效。`extra_args`
不允许覆盖 `--config`/`--checks`/`--header-filter`。显式 `compile_commands`
必须是名为 `compile_commands.json` 的文件。

检查组：`null_pointer`、`uninitialized`、`memory`、`lifetime`、`integer`、
`common_bugs`、`bounds_ub`、`performance`、`compiler_warnings`、`modernize`、
`style`。不写 `[tidy.groups]` 时只开 `common_bugs`；显式写出后未列出的组关闭，
且至少打开一个。

编译数据库来源：`tidy.compile_commands` → 自动生成（CMake 用
`-DCMAKE_EXPORT_COMPILE_COMMANDS=ON`；qmake 依次尝试 bear、compiledb，
都不可用时回退内置 `make -n` 解析器）。显式数据库只校验并提示过期，绝不
自动重写；`db_stale_policy` 只作用于自动生成路径：

| 取值 | 行为 |
| --- | --- |
| `warn`（默认） | 自动路径输出显著 WARNING 并重新生成；显式数据库只警告 |
| `regenerate` | 自动生成路径下不复用，总是重新生成 |
| `ignore` | 不检查新鲜度，直接复用（仍做健全性校验） |

### [cpd]

```toml
[cpd]
language = "cpp"
dirs = ["src"]
excludes = ["build", ".git"]
min_tokens = 70
ignore_identifiers = false
ignore_literals = false
report = "reports/cpd.txt"
```

通过 PMD CPD 文本输出判断重复代码块；缺 pmd 时 SKIPPED。

### [compat]

```toml
[compat]
rules = ["enum_class", "nested_class", "lambda", "rvalue_ref",
         "move", "variadic_template", "std_concurrency", "cxx11"]
report = "reports/compat.txt"
```

`rules` 不能为空且必须全部是内置规则。

### [tools]

```toml
[tools]
make = "make"
ctest = "ctest"     # test.framework = "ctest" 时使用
```

Windows 缺省自动探测 `mingw32-make` → `make` → `jom` → `nmake`。

### [reports]

```toml
[reports]
dir = "reports"
```

`compat`、`tidy`、`cpd` 的默认报告目录，也是 `asan-test`/`ubsan-test` 的
`test-asan.txt` / `test-ubsan.txt` 与 `all`/多检查组合的 `summary.txt` /
`summary.json` 目录。构建变体（asan/ubsan/debug）不写报告。

### [test]

不写 `[test]`（或 `framework = "none"`）时 `asan-test`/`ubsan-test` 记
SKIPPED：不构建、不运行、不写运行期报告。

```toml
[test]
framework = "qtest"               # qtest | gtest | ctest | custom | none
executables = ["tst_*"]           # qtest/gtest：测试程序路径或 glob
args = ["-v1"]                    # 追加给每个测试程序 / ctest
# commands = [["tst_a", "-v"], "tst_b --fast"]  # custom 专用
# cwd = "tests"                   # 可选；默认 ctest 用构建目录，其余用项目根
# env = { ASAN_OPTIONS = "detect_leaks=0" }     # 覆盖默认 sanitizer 环境
```

框架语义：

| framework | 行为 |
| --- | --- |
| `qtest` / `gtest` | 展开 `executables` 后逐个运行并追加 `args` |
| `ctest` | 在 ctest 默认工作目录执行 `<tools.ctest> --output-on-failure [args]`；零用例算失败 |
| `custom` | 逐条执行 `commands`；数组=argv，字符串按平台规则拆成 argv（不经 shell） |
| `none` | 关闭测试 |

- `qtest`/`gtest` 必须有 `executables`，`custom` 必须有 `commands`；写错的键
  （例如 custom 的 `args`）按配置错误处理。
- `executables` 的相对模式先按本变体的测试构建目录解析（测试程序是构建产物），
  找不到再按项目根解析；绝对路径原样使用。
- 显式 `cwd` 必须在预检时存在；qtest 默认设置 `QT_QPA_PLATFORM=offscreen`。

### [test_project]

测试是独立工程时写 `[test_project]`；不写表示测试集成在主工程里（测试目标是
主工程构建的一部分）。

```toml
[test_project]
source_dir = "tests"              # 相对项目根，必须存在且在项目根内
build_system = "cmake"            # cmake | qmake；缺省继承主工程
project_file = "CMakeLists.txt"   # 缺省按构建系统推导；qmake 自动探测唯一 *.pro
build_dir = "build/audit-tests"   # 基准目录；变体构建目录为其下的 asan/ubsan
configure_args = []
```

- `source_dir` 必须存在；`project_file` 必须存在，缺入口按配置错误处理。
- `build_dir` 必须在项目根内、不能等于项目根，也不能等于 `source_dir`。
- ASan/UBSan 两个变体分别构建到 `<build_dir>/asan`、`<build_dir>/ubsan`，避免
  两套 sanitizer 参数共用同一份构建缓存。

## ASan / UBSan / Debug 构建

`asan`、`ubsan`、`debug` 三项**只生成可执行文件，不运行程序**，也不生成运行期
报告。产物由用户自行安装、替换、启动和收集日志。需要 audit 自动构建并运行
测试时使用 `asan-test` / `ubsan-test`（见下一节）。

```toml
[asan]
build_dir = "build/asan"
# output = "build/asan/demo"     # 可选：复制产物到指定路径
compiler = "clang++"
cxxflags = ["-fsanitize=address",
            "-fsanitize-address-use-after-return=always",
            "-fno-omit-frame-pointer", "-g"]
ldflags = ["-fsanitize=address"]

[ubsan]
build_dir = "build/ubsan"
compiler = "clang++"
cxxflags = ["-fno-sanitize-recover=all", "-fno-omit-frame-pointer", "-g"]
ldflags = []
checks = ["undefined"]            # undefined / integer / implicit-conversion
                                  # unsigned-integer-overflow / local-bounds

[debug]
build_dir = "build/debug"         # Debug 构建
compiler = "clang++"
cxxflags = ["-g"]
```

- `[asan]`、`[ubsan]`、`[debug]` 支持 `build_dir`、`output`、`compiler`、
  `cxxflags`；ASan/UBSan 另支持 `ldflags`，UBSan 还支持 `checks`。
- 构建目标固定为 `project.target`；不配置 `target` 时配置错误。
- `output` 只用于复制产物到指定路径，不改变运行方式。
- 构建完成后命令结束，不启动软件、不运行测试。

### 手动运行时的报告

cxx_tools 不运行产物，也不解析运行期日志。需要 ASan/UBSan/Valgrind 报告时，
由用户自己设置输出位置：

```bash
ASAN_OPTIONS=log_path=/abs/logs/asan ./产物
UBSAN_OPTIONS=log_path=/abs/logs/ubsan ./产物
valgrind --tool=memcheck --log-file=/abs/logs/valgrind.log ./产物
```

## ASan / UBSan 测试运行

配置 `[test]` 后，`asan-test` / `ubsan-test` 各做三件事：

1. **构建**测试目标的 debug + sanitizer 版本：编译器与
   `[asan]`/`[ubsan]` 的 `compiler`、`cxxflags`、`ldflags`（UBSan 还含
   `checks`）共用，编译与链接都带 sanitizer；CMake 固定
   `-DCMAKE_BUILD_TYPE=Debug`，qmake 追加 `CONFIG+=debug`。
   - 测试集成主工程：在 `[asan]`/`[ubsan]` 的 `build_dir` 构建**全部目标**；
   - 独立测试工程：用 `[test_project]` 自己的构建系统与入口，构建到
     `<test_project.build_dir>/<asan|ubsan>`。
2. **设置运行环境**（默认值可被 `[test].env` 里的同名键整项覆盖）：
   - ASan：`ASAN_OPTIONS=detect_leaks=1:halt_on_error=1:abort_on_error=0:symbolize=1:detect_stack_use_after_return=1`
   - UBSan：`UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1`
   - qtest：`QT_QPA_PLATFORM=offscreen`
3. **运行测试并写报告**：收集每条命令的 stdout/stderr 与退出码，报告自动写入
   `[reports].dir`（默认 `reports/`）：`test-asan.txt`、`test-ubsan.txt`，
   包含构建/运行命令、工作目录、退出码、失败摘要和 sanitizer 输出。

测试失败退出码 1；测试构建失败退出码 2。

测试集成主工程（CMake 主工程，qtest 测试目标是主工程的一部分）：

```toml
[test]
framework = "qtest"
executables = ["tst_*"]           # 在 [asan]/[ubsan].build_dir 下查找
```

独立测试工程（主工程可以是 CMake，测试工程用 qmake）：

```toml
[test]
framework = "qtest"
executables = ["tst_*"]

[test_project]
source_dir = "tests"
build_system = "qmake"
build_dir = "build/audit-tests"
```

ctest 与 custom 示例：

```toml
[test]
framework = "ctest"
args = ["-j4"]                    # ctest 参数

# 或者：[test]
# framework = "custom"
# commands = [["run-tests.sh", "--fast"]]
```

## 报告与产物

- 检查项报告写入 `[reports].dir` 或各检查的 `report`；
- `asan-test`/`ubsan-test` 的 `test-asan.txt`/`test-ubsan.txt` 写入
  `[reports].dir`；没有测试配置时不写；
- 构建变体只输出产物路径，`all` 与多检查组合的 summary 用 `BUILT` 标记；
- 测试运行项用 `OK`/`FAIL` 标记，`summary.json` 的 `ok` 随测试结果变化；
- `all` 与多检查组合生成 `summary.txt` 与 `summary.json`；单项检查不写 summary；
- `summary.json` 的每项含 `built`、`ok`、`skipped`、`build_error`、`report`
  （构建项为产物路径，测试项为报告路径）。

## 限制

- 自动运行测试仅限 `asan-test`/`ubsan-test`（需要 `[test]` 配置）；不启动主程序，
  不生成启动脚本；
- 不收集、合并或判定手动运行的 sanitizer/Valgrind 日志；
- 运行期报告路径不在可执行文件内；仅配置 `[reports]` 不会让拷贝后的产物自动
  写报告。
