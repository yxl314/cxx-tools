# 配置与使用

配置文件为 TOML（由标准库 `tomllib` 解析；格式说明见[仓库根 README](../../README.md)）。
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
`[test]`（或 `framework = "none"`）时这两项记 SKIPPED。并行度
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
  `test.report_asan`/`report_ubsan`、
  `test_project.source_dir`/`build_dir`/`project_file`

工具**主动写盘**的路径与构建目录同一口径：`[reports].dir`、各检查的
`report`、`[test].report_asan`/`report_ubsan`、`[asan]`/`[ubsan]`/`[debug]`
的 `output` 必须（解析符号链接后）位于项目根内；`..`、项目根之外的绝对
路径、项目内指向项目外的符号链接都按配置错误拒绝，`--check-config` 与
运行期结论一致。`report`/`output` 另外**不允许覆盖项目里已有的普通文件**，
只有明确属于本工具的旧输出例外：

- 报告：文件位于专用 `[reports].dir` 内（该目录不能配置成项目根本身），
  或内容可识别为上一次的报告（首行是 `# 兼容性检查` / `# clang-tidy` /
  `# CPD` / `# ...运行报告` / `cxx-audit summary`，或 summary 形态的 JSON，
  或空文件）；
- 构建产物 `output`：已有文件须是上一次的产物（二进制后缀如 `.exe`，
  或 POSIX 可执行文件）；源码/配置后缀一律拒绝。

因此 `report = "src/util.cpp"`、`report = "CMakeLists.txt"`、
`report = "Makefile"`、`report = ".gitignore"`、`report = "README.md"` 都会
在写盘前按配置错误拒绝（不会把项目文件覆盖成报告）；正常重跑覆盖上一次的
`reports/*.txt` 不受影响。

构建目录必须位于项目根内且不能等于项目根；`test.cwd` 与
`test_project.source_dir`、`test_project.project_file` 也必须在项目根内。
`test.executables` 是构建产物定位规则（先按变体构建目录、再按项目根），
不属于普通配置路径。各检查的写盘目标还必须互不相同：两个检查（或构建
`output`）指向同一路径、或指向 `summary.json`/`summary.txt` 时，加载配置即
报配置错误（报告会静默互相覆盖）。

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
timeout_sec = 1800            # 构建/测试等外部命令超时（秒，正整数）
```

`build_system` 缺省：`CMakeLists.txt` → cmake，`*.pro` → qmake，两者同时存在取
CMake。`sources` 缺省 `["src"]`，该目录不存在时退回项目根。
`excludes` 支持目录名、相对路径与 glob（由公共 pathmatch 实现）。不含 `/` 的
普通名称只匹配项目根下的同名路径；不含 `/` 的 glob 匹配任意层级的同名项，
含 `/` 的 glob 按项目根锚定逐段匹配（`**` 可跨层级）。
`project_file` 缺省：cmake 取 `CMakeLists.txt`，qmake 取项目根下唯一的
`*.pro`（没有或多个时报配置错误）。`configure_args` 只用于自动生成
`compile_commands.json`，不影响 ASan/UBSan/Debug 构建，且不允许覆盖
`CMAKE_EXPORT_COMPILE_COMMANDS`（编译数据库由工具负责导出）。
`timeout_sec` 缺省 1800，作用于构建/测试/编译数据库生成等外部命令，也覆盖
`tidy` 的 clang-tidy 与 `cpd` 的 PMD（含 PMD 版本探测）调用；命令超时按失败
处理（退出码 124）并写进报告，挂起的构建工具、分析器或测试不会让 audit 永久
阻塞。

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

`clang_tidy` 字符串=单个命令；数组=按序探测，第一个可用生效。检查组展开出的
配置由 audit 写成**系统临时目录**里的 JSON 文件，再以 `--config-file=<path>`
传给 clang-tidy，运行结束（含失败/中断）即删除。不用内联 `--config=<JSON>`：
Windows 上 npm 安装的 clang-tidy 是 `.cmd`/`.bat` 启动器，`cmd.exe` 无法按
CRT 规则还原 JSON 里的双引号/反斜杠，整条命令会以「文件名、目录名或卷标语法
不正确」失败且检查根本没执行（见 [Windows 支持](windows.md)）。`extra_args`
不允许覆盖 `--config`/`--config-file`/`--checks`/`--header-filter`，也不允许写盘类参数
（`--fix`/`--fix-errors`/`--fix-notes`/`--export-fixes`）：`tidy` 检查是只读
的，这些参数会让 clang-tidy 在无提示的情况下原地改写项目源码；需要自动修复
请使用 `cxx-standardize`。显式 `compile_commands` 必须是名为
`compile_commands.json` 的文件。

检查组：`null_pointer`、`uninitialized`、`memory`、`lifetime`、`integer`、
`common_bugs`、`bounds_ub`、`performance`、`compiler_warnings`、`modernize`、
`style`。不写 `[tidy.groups]` 时只开 `common_bugs`；显式写出后未列出的组关闭，
且至少打开一个。

`compiler_warnings` 组输出 clang 编译器诊断（`clang-diagnostic-*`）。clang-tidy
21/22 的检查注册表里没有 `clang-diagnostic-*` 条目，单独启用该组时工具会自动
补一个默认不产生诊断的内置检查项，保证 clang-tidy 正常运行；若某个工具版本
仍拒绝检查集，检查会以可操作的错误信息失败（而不是把 usage 文本当诊断）。
建议与至少一个其它检查组同时启用。

头文件诊断：`HeaderFilterRegex` 覆盖 `project.sources`、编译数据库里落在
项目根内且真实存在的 `-I` 目录（相对 `-I` 按条目 `directory` 解析；构建目录下
的生成头目录与 `-isystem` 头目录不收）、以及项目根下按惯例存在的
`include/`、`inc/` 目录。正则同时匹配相对路径（`^(./|../)*(src|include)/`）
与项目根绝对路径（编译数据库里的 `-I` 通常是绝对路径，clang-tidy 对头文件的
诊断也打印绝对路径）。因此标准 CMake 布局（`sources = ["src"]`、头文件在
`include/`）下头文件诊断也会被报告，不会因 HeaderFilterRegex 被静默丢弃。

"第三方头不告警"的边界是**项目根之外**：项目根外的框架/系统头（如
`/usr/include`、Qt 安装目录）不会匹配。若 vendored 第三方头放在**项目根内**
（如 `third_party/vendor.h`）并通过普通 `-I third_party`（如 CMake 的
`target_include_directories(... third_party)`）引入，audit 无法从普通 `-I`
区分"项目自有头目录"与"根内 vendored 目录"，因此这些头文件的诊断会被计入
告警。想让根内 vendored 头不进入审计，请用 `-isystem third_party` 引入
（编译数据库里记录为 `-isystem` 的目录不收进 HeaderFilterRegex），或把
vendored 源码放到项目根之外。

Ctrl-C 中断：并行 clang-tidy 运行期间按一次 Ctrl-C 会结束正在跑的 clang-tidy
进程树并尽快退出 130，不等待最慢的任务。该取消能力仅在 POSIX 上实现；
Windows 上 clang-tidy 退回公共执行器（批处理启动器的引号/进程树清理不能复制
到 audit），走不可取消路径：中断仍退出 130，但可能要等正在跑的 clang-tidy
结束（见 [Windows 支持](windows.md)）。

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

CPD 优先请求 PMD 的结构化 XML 输出（PMD 7 用 `-f xml`，PMD 6 用
`--format xml`）并解析重复组：每组包含
`lines`、`tokens` 和带文件/起始行的 `occurrences`。XML 无法解析（例如 PMD
包装脚本改用了文本渲染）时回退到锚定的文本格式解析——逐行匹配
`Found a N line (M tokens) duplication in the following files:` 与
`Starting at line X of Y`。判定只认结构化数据或"组头句式 + 紧随其后的
occurrences"；`Found a` 出现在任意位置都不作为重复证据，因此重复代码片段
本身含同样字样（包括行首恰好是组头句式）不会造成误报或虚增组数。

判定依据是"解析出的重复组数量 + PMD 退出码"：

| 情况 | 结果 |
| --- | --- |
| 解析成功且重复组为 0 | 通过 |
| 解析出重复组（含 PMD 退出码 4"发现违规"） | 失败 |
| PMD 命令失败（非 0 且非 4/5） | 失败，未判定 |
| PMD 退出码 4 但未解析到重复组 | 失败，未判定 |
| PMD 退出码 5（可恢复错误，PMD 7.3+ 部分文件未能分析） | 按解析出的重复组判定（无重复即通过），摘要/报告记 WARNING（结果可能不完整）；输出完全无法识别时仍失败 |
| 输出为空或无法识别（渲染器格式变化） | 失败，未判定 |
| PMD 未分析任何文件（`dirs` 无文件，或 XML 报告文件清单为空） | 失败，未判定 |

报告自动写盘：头部给出摘要（重复组数、最大 tokens/行、涉及文件），正文按
`tokens` 降序、`lines` 降序排序并逐组列出 `occurrences`，末尾附录保留原始
PMD 输出。`summary` 是同一份信息的一行摘要；`summary.json` 中该项的
`details` 保存结构化 JSON（`duplicate`、`duplicate_groups`、`max_tokens`、
`max_lines`、`files`、`parse_mode`、`returncode`、`groups` 等），便于机器读取。
PMD 版本兼容：`cpd` 运行前探测 PMD 主版本（`pmd --version`，失败时用
`pmd cpd --help` 的用法行区分 6.x/7.x）。PMD 7 使用 `-l`/`-f` 短选项与
`--no-fail-on-violation`，门禁由解析结果决定；PMD 6 只接受
`--language`/`--format` 长选项且没有 `--no-fail-on-violation`（发现重复时
退出码为 4，审计侧按"发现违规"处理而不是命令失败），`--exclude` 也改用空格
分隔形式。PMD 7.3+ 的退出码 5 表示"可恢复错误"（部分文件词法/解析失败，报告
仍写出）：审计侧不把它当命令失败，保留已解析出的重复组并记 WARNING；没有
重复组时通过但提示结果可能不完整。`details` JSON 的 `recoverable_error`
记录该状态。探测不出主版本时按 PMD 7 的命令构造（保持原有行为）。缺 `pmd`
（以及 Windows `.bat` 启动器缺 `java`）时 SKIPPED，且**不写报告**、不在
`cpd.report` 路径上产生任何副作用（避免"检查被跳过"反而覆盖项目文件）。

报告结构（有重复组时）：

```text
# CPD

重复组=2，最大=120 tokens / 9 行，涉及文件=3（src/a.cpp、src/b.cpp、src/c.cpp）

## 摘要

- 重复组: 2
- 最大重复: 120 tokens / 9 行
- 涉及文件: 3
- 文件列表: src/a.cpp、src/b.cpp、src/c.cpp
- PMD 退出码: 0
- 输出解析: PMD XML 结构化输出
- PMD 分析文件数: 12

## 重复组（按 tokens 降序、lines 降序）

### 1. 120 tokens / 9 行

- src/a.cpp:42
- src/b.cpp:88

## 附录：原始 PMD 输出
```

`details` 里的 `groups` 按同一顺序给出每组 `lines`/`tokens`/`occurrences`；
未判定时 `duplicate` 为 `null`，`parse_mode` 记录实际尝试的解析模式
（输出完全无法识别时为 `none`）。

### [compat]

```toml
[compat]
rules = ["enum_class", "nested_class", "lambda", "rvalue_ref",
         "move", "variadic_template", "std_concurrency", "cxx11"]
report = "reports/compat.txt"
```

`rules` 不能为空且必须全部是内置规则。

`lambda` 规则同时覆盖带参数表（`[](int x){...}`）与省略参数表的写法
（`[]{}`、`[&]{}`）；数组/映射下标调用（`handlers[i](42)`、
`table[idx] (arg)`）、`operator[]` 与 `operator new[]`/`delete[]` 不是 lambda。

`nested_class` 只报**类作用域的直接成员**：`class Outer { struct Inner {}; };`
是嵌套类；成员函数体内的局部类（`void f() { struct Local {}; }`）、lambda
或局部作用域里的类型定义是 C++98 合法写法，不报。`union` 体也作为类型作用域
参与判定（union 里直接定义的结构体算嵌套类型），但 union 自身不属于
"类/结构体"，不报 `nested_class`。

`cxx11` 规则是文本启发式（按规则描述"除 auto 外"扫描常见 C++11 设施）：
覆盖 `nullptr`/`constexpr`/`noexcept`/`override`/`final`、`= delete`/
`= default`、`decltype`、`using` 别名、范围 `for`、常见 C++11 标准库设施，
以及 `static_assert`、`thread_local`、`alignas`/`alignof`、`char16_t`/
`char32_t` 与 `[[属性]]`。字符串/原始字符串字面量在扫描前被剥离，用户自定义
字面量不作为 `cxx11` 证据；扫描是启发式的，不替代编译器。

`std_concurrency` 覆盖 `std::` 下常用并发/时间组件：`thread`、
`this_thread`、`mutex`/`recursive_mutex`/`timed_mutex`/
`recursive_timed_mutex`/`shared_mutex`/`shared_timed_mutex`、
`condition_variable`/`condition_variable_any`、`atomic`、`future`/`promise`/
`async`/`packaged_task`、`chrono`、`semaphore`、`once_flag`/`call_once`、
`latch`/`barrier`，以及对应的 `#include` 头文件。

### [tools]

```toml
[tools]
make = "make"
ctest = "ctest"     # test.framework = "ctest" 时使用
```

Windows 缺省自动探测 `mingw32-make` → `make` → `jom` → `nmake`。

`[tools]` 写**绝对路径**时（走 `require_tool` 预检），Windows 上按可执行后缀
判定：`.exe/.bat/.cmd/.com`（`PATHEXT` 优先）通过，`.txt`/`.md` 等普通文件在
预检阶段就按配置错误拒绝；无扩展名的路径按 `CreateProcess` 语义补 `.exe` 后
接受（或本身就是可执行文件）。POSIX 上仍按可执行位判定。`[tidy].clang_tidy`
的候选按 `shutil.which` 探测（与 PATH 查找同口径），不适用这条后缀规则。

### [reports]

```toml
[reports]
dir = "reports"
```

`compat`、`tidy`、`cpd` 的默认报告目录，也是 `asan-test`/`ubsan-test` 的
`test-asan.txt` / `test-ubsan.txt` 与 `all`/多检查组合的 `summary.txt` /
`summary.json` 目录。`dir` 必须位于项目根内（解析符号链接后，可与项目根相同）。
`[test].report_asan` / `report_ubsan` 可以覆盖测试运行报告的默认路径。
构建变体（asan/ubsan/debug）不写报告。

各检查的 `report`（含 `[reports].dir` 派生的默认路径）与 `test.report_*`
必须唯一：两个检查配同一路径、或指向 `summary.json`/`summary.txt` 时加载
配置即报配置错误。`summary.json`/`summary.txt` 由 `all` 与多检查组合统一
生成；单项检查不写 summary，并会在运行前删除上一次运行残留的 summary，
避免 CI 读到陈旧判定。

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
# report_asan = "logs/test-asan.txt"   # 可选；缺省 [reports].dir/test-asan.txt
# report_ubsan = "logs/test-ubsan.txt" # 可选；缺省 [reports].dir/test-ubsan.txt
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
- 显式 `cwd` 必须在预检时存在且位于项目根内；qtest 默认设置
  `QT_QPA_PLATFORM=offscreen`。
- `report_asan` / `report_ubsan` 相对项目根解析，必须是文件路径而不是已有
  目录，且解析符号链接后位于项目根内、不覆盖已有源码/配置文件；父目录可以
  不存在，写报告时自动创建。构建失败、测试失败与运行期工具不可用
  （command not found）都会写入配置的路径，`summary.json`/`summary.txt`
  引用实际文件路径。

### [test_project]

测试是独立工程时写 `[test_project]`；不写表示测试集成在主工程里（测试目标是
主工程构建的一部分）。

```toml
[test_project]
source_dir = "tests"                    # 相对项目根，必须存在且在项目根内
build_system = "cmake"                  # cmake | qmake；缺省继承主工程
project_file = "tests/CMakeLists.txt"   # 相对项目根；缺省按构建系统推导
build_dir = "build/audit-tests"         # 基准目录；变体目录为其下 asan/ubsan
configure_args = []
```

- `project_file` 与 `project.project_file`、cxx-ci/cxx-standardize 语义一致，
  都相对项目根；必须位于项目根内且存在（预检阶段校验），缺入口按配置错误
  处理。不写时 cmake 取 `source_dir/CMakeLists.txt`，qmake 自动探测
  `source_dir` 下唯一的 `*.pro`。
- `build_dir` 必须在项目根内、不能等于项目根，也不能等于 `source_dir`。
- ASan/UBSan 两个变体分别构建到 `<build_dir>/asan`、`<build_dir>/ubsan`，避免
  两套 sanitizer 参数共用同一份构建缓存。
- 与 cxx-ci/cxx-standardize 的 `[test_project]` 共用"相对项目根"语义，但
  audit 只读取构建 sanitizer 测试所需的字段：`source_dir`、`build_system`、
  `project_file`、`build_dir`、`configure_args`；没有 `build_args` 与
  `clean_paths`（写出即配置错误）。

## ASan / UBSan / Debug 构建

`asan`、`ubsan`、`debug` 三项**只生成可执行文件，不运行程序**，也不生成运行期
报告文件。产物由用户自行安装、替换、启动和收集日志。构建失败时 CLI 在摘要
后回显构建输出的最后 20 行（完整输出仍保存在结果的 `details` 与
`summary.json` 中，构建变体不写独立报告文件）。需要 audit 自动构建并运行
测试时使用 `asan-test` / `ubsan-test`（见下一节）。

```toml
[asan]
build_dir = "build/asan"
# output = "build/asan/demo"     # 可选：复制产物到指定路径
compiler = "clang++"
# 不写 cxxflags 时按编译器家族取默认值：
#   clang++/clang 系：
#     ["-fsanitize=address", "-fsanitize-address-use-after-return=always",
#      "-fno-omit-frame-pointer", "-g"]
#   g++/gcc 系：
#     ["-fsanitize=address", "-fno-omit-frame-pointer", "-g"]
# 显式写出的 cxxflags 原样使用。
ldflags = ["-fsanitize=address"]

[ubsan]
build_dir = "build/ubsan"
compiler = "clang++"
cxxflags = ["-fno-sanitize-recover=all", "-fno-omit-frame-pointer", "-g"]
ldflags = []
checks = ["undefined"]            # undefined / integer / implicit-conversion
                                  # unsigned-integer-overflow / local-bounds
                                  # 后四组是 clang 扩展；g++/gcc 只支持
                                  # checks = ["undefined"]

[debug]
build_dir = "build/debug"         # Debug 构建
compiler = "clang++"
cxxflags = ["-g"]
```

- `[asan]`、`[ubsan]`、`[debug]` 支持 `build_dir`、`output`、`compiler`、
  `cxxflags`；ASan/UBSan 另支持 `ldflags`，UBSan 还支持 `checks`。
- 默认参数按编译器家族条件化：clang 系的 `[asan]` 默认带
  `-fsanitize-address-use-after-return=always`（clang 专属），g++/gcc 使用
  通用 ASan 参数；因此 README 声明的 g++ 支持在默认配置下可用。显式配置
  gcc 系编译器不认的 clang 专属参数、或给 g++ 配非 `undefined` 的
  `ubsan.checks` 组时，`--check-config` 与运行期都按配置/构建错误拒绝。
- 构建目标固定为 `project.target`；不配置 `target` 时配置错误。
- `output` 只用于复制产物到指定路径，不改变运行方式；必须位于项目根内且
  不能覆盖已有源码/配置文件（预检与复制前各校验一次）。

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
3. **运行测试并写报告**：收集每条命令的 stdout/stderr 与退出码，报告写入
   `[test].report_asan`/`report_ubsan`；未显式配置时默认写入 `[reports].dir`
   （默认 `reports/`）的 `test-asan.txt`、`test-ubsan.txt`，包含构建/运行
   命令、工作目录、退出码、失败摘要和 sanitizer 输出。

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
# project_file = "tests/tests.pro"   # 相对项目根；缺省自动探测 source_dir 下的 *.pro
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
- `asan-test`/`ubsan-test` 的 `test-asan.txt`/`test-ubsan.txt` 默认写入
  `[reports].dir`，可用 `[test].report_asan`/`report_ubsan` 覆盖；没有测试
  配置时不写；
- 测试运行项用 `OK`/`FAIL` 标记，`summary.json` 的 `ok` 随测试结果变化；
- `all` 与多检查组合生成 `summary.txt` 与 `summary.json`（构建变体标记
  `BUILT`）；单项检查不写 summary，并在运行前删除上一次运行残留的
  `summary.txt`/`summary.json`（避免 CI 读到陈旧判定）；
- `summary.json` 的每项含 `built`、`ok`、`skipped`、`build_error`、`report`
  （构建变体成功时为产物路径、失败时为构建目录，测试运行项为报告路径）与
  `details`（构建失败时的完整输出、CPD 的结构化 JSON 等附加信息）。

## 限制

- 自动运行测试仅限 `asan-test`/`ubsan-test`（需要 `[test]` 配置）；不启动主程序，
  不生成启动脚本；
- 不收集、合并或判定手动运行的 sanitizer/Valgrind 日志，也不让拷贝后的产物
  自动写报告（运行期报告路径不在可执行文件内）。
