# 配置与使用

cxx-audit 是配置驱动的 C++ / Qt 项目检查工具，支持 compat、clang-tidy、CPD、
ASan、UBSan 和 Valgrind。Python 3.8+，运行时只依赖标准库。平台差异见
[Windows 支持](windows.md)。

## 命令行

```text
cxx-audit [-c CONFIG] [--jobs N] [--clang-tidy NAME] [--check-config]
cxx-audit [-c CONFIG] [--dry-run] {compat,tidy,cpd,asan,ubsan,valgrind,all}
cxx-audit [-c CONFIG] build --kind {asan,ubsan,debug}
cxx-audit --version
```

| 参数/子命令 | 说明 |
|---|---|
| `-c/--config PATH` | 配置文件，默认 `audit.toml` |
| `--jobs N` | 并行度，覆盖 `[tidy].jobs`；`0` 表示使用配置值 |
| `--clang-tidy NAME` | 覆盖 `[tidy].clang_tidy`，等价单元素候选列表 |
| `--check-config` | 只校验配置与前置条件，不构建、不写报告、不创建 build 目录 |
| `--dry-run <cmd>` | 校验并打印执行计划，不构建、不写报告 |
| `--version` | 打印版本 |

`--check-config` 与 `--dry-run` 互斥；两者之外必须给出子命令，否则用法错误。
全局参数（`-c/--jobs/--clang-tidy/--check-config/--dry-run`）写在子命令之前
或之后都可以：`cxx-audit tidy -c x.toml` 与 `cxx-audit -c x.toml tidy` 等价。

### 退出码

| 退出码 | 含义 |
|---|---|
| 0 | 有检查被执行且全部通过（SKIPPED 不算失败） |
| 1 | 检查执行完成但有失败项（含检查自身的构建/运行失败） |
| 2 | 配置/用法错误、`build` 构建失败、`all` 没有任何检查被执行 |
| 130 | 用户中断（Ctrl-C 打印 `[cxx-audit] interrupted`） |

`all` 中单项构建/运行失败按该项失败记账并继续跑完其余检查；单项检查内部的
构建/运行失败是退出 1，`build` 子命令自身的构建/环境错误是退出 2。
`all` 中所有启用检查都被跳过（执行数为 0）时退出 2，逐条打印原因，summary 标
`"skipped_all": true`、`"ok": false`、`"reason": "all enabled checks skipped"`；
单项子命令全跳过仍退出 0 并明确输出。

### 预检语义

预检只校验当前命令真正会运行的检查及其前置条件（`all`/`--check-config` 校验
启用中的检查，`build` 校验构建环境），问题统一退出 2。可选工具缺失只在运行时
记 SKIPPED（不计失败）；测试门禁探针缺失记 BLOCKED（不算通过）。被禁用的检查
仍可用显式子命令强制运行，其规则级问题（compat 空规则/未知规则、tidy 空检查组）
由检查自身判失败并写报告（退出 1）。

显式 `[tidy].compile_commands` 校验失败（文件不存在/JSON 不可解析/`file` 缺失或
不存在/`-I` 目录不存在/路径乱码/缺 command 或 arguments）同样退出 2，不静默跳过。

## 配置

配置使用 TOML（内置子集解析器：表/点分表/行内表/数组（可跨行）/双引号与单引号字符串/布尔/整数（十进制、十六进制、八进制、二进制、下划线分隔）/浮点；不支持日期时间、多行字符串、数组表；键名可加引号，点分键与点号两侧空白均支持；支持范围内的写法按 TOML 1.0 严格校验，重复键、重复表头、行内表尾逗号、整数前导零一律报错，错误信息带行号，UTF-8 配置允许带 BOM）；未知表/未知键/类型错误/非法范围在加载期直接拒绝。路径基准：

| 相对配置文件目录 | 相对项目根 |
|---|---|
| `project.root`、`project.build_dir`、`[asan/ubsan/valgrind].build_dir`、`tidy.compile_commands`、各检查 `report`、`[reports].dir` | `project.sources`、`project.excludes`、`project.project_file`、`cpd.dirs`、`cpd.excludes` |

构建目录必须位于项目根内且不能等于项目根。

| 配置段 | 作用 |
|---|---|
| `[project]` | 项目根、源码目录、构建系统、目标、编译数据库 configure 参数 |
| `[run]` | 运行参数、环境变量、超时与生命周期 hook |
| `[tools]` | 外部工具覆盖（`make`） |
| `[compat]` | 兼容性规则与报告 |
| `[tidy]` | clang-tidy、编译数据库策略、检查组与报告 |
| `[cpd]` | PMD CPD 语言/目录/阈值/报告 |
| `[asan]` `[ubsan]` `[valgrind]` | 运行期检查的构建/运行参数与报告 |
| `[reports]` | 各项默认报告目录（summary 也写这里） |

### [project]

```toml
[project]
root = "."
sources = ["src"]
excludes = ["build", ".git", "third_party"]
build_system = "cmake"        # cmake | qmake
project_file = "CMakeLists.txt"
build_dir = "build/audit"
target = "my_app"
qmake = "qmake"
configure_args = []           # 自动生成编译数据库时追加给 cmake/qmake
```

`build_system` 缺省按入口文件识别（`CMakeLists.txt`→cmake、`*.pro`→qmake，两者
同时存在时取 CMake）。`target` 是运行期检查的产物名，可被各检查 `targets` 覆盖。
`configure_args` 只用于自动生成 compile_commands.json（如 qmake 关闭 PCH：
`["-after", "CONFIG-=precompile_header"]`），不参与 asan/ubsan/valgrind 构建，
且不允许覆盖 `CMAKE_EXPORT_COMPILE_COMMANDS`。

### [run]

```toml
[run]
command = []                  # 空则运行构建产物
args = []
env = {}
timeout_sec = 60
warmup_sec = 0                # GUI 启动后等待时间
pre = []
post = []
stop = []                     # 触发正常退出的 hook
stop_timeout_sec = 20         # stop hook 与 SIGTERM 后的等待上限
```

`pre`/`stop`/`post` 是 shell 命令列表；`pre`/`stop` 失败使检查失败，`post` 失败
只告警。`timeout_sec` 同时是 `pre`/`post` 的超时上限。停止脚本必须让程序正常
退出，不能用 `kill -9`（否则 Valgrind/ASan 拿不到完整泄漏摘要）。

### [tools]

```toml
[tools]
make = "make"   # Windows 缺省值自动探测 mingw32-make → make → jom → nmake
```

### [compat]

```toml
[compat]
enabled = true
rules = ["enum_class", "nested_class", "lambda", "rvalue_ref",
         "move", "variadic_template", "std_concurrency", "cxx11"]
report = "reports/compat.txt"
```

启用时 `rules` 不能为空、规则名必须是内置之一；禁用时允许留空/写错，强制运行
时按失败处理。检查基于注释/字符串剥离、正则与花括号结构扫描，是候选检查，
不替代编译器。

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
|---|---|
| `clang_tidy` | 字符串=单个命令名/路径；数组=按序 `shutil.which` 探测，第一个可用生效；全部不可用时退出 2 并列出所有已试候选。`--clang-tidy` 可覆盖 |
| `compile_commands` | 显式编译数据库（文件名必须是 compile_commands.json）；不存在/校验失败退出 2 |
| `extra_args` | 追加给 clang-tidy；不允许覆盖 `--config`/`--checks`/`--header-filter` |
| `jobs` | 并行度，构建与 clang-tidy 共用 |
| `fail_on_warnings` | `warning:` 诊断是否判失败 |
| `db_stale_policy` | 既有数据库过期策略，见"编译数据库" |

检查组：`null_pointer`、`uninitialized`、`memory`、`lifetime`、`integer`、
`common_bugs`、`bounds_ub`、`performance`、`compiler_warnings`、`modernize`、
`style`。不写 `[tidy.groups]` 时只开 `common_bugs`；显式写出后未列出的组关闭，
且至少打开一个。检查项由组展开、以 JSON 内联 `--config` 传给 clang-tidy，不读取
项目 `.clang-tidy`；`HeaderFilterRegex` 从 `project.sources` 推导，
`SystemHeaders` 固定 false。报告记录实际组、检查项与 header filter；`--dry-run`
另显示 clang-tidy 候选、并行度与数据库策略。

结果判定：clang-tidy 非零退出、出现 `error:` 诊断、或 `fail_on_warnings = true`
时出现 `warning:` 诊断均判失败；`note:` 不计数。

#### 编译数据库

数据库来源：

1. `tidy.compile_commands` 显式指定；
2. 未指定时按构建系统自动生成：CMake 用 `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON`；
   qmake 依次尝试 bear、compiledb，都不可用时回退到内置 `make -n -B` 日志
   解析器（按 UTF-8 自行解析）。

自动生成时 `project.configure_args` 追加到 cmake/qmake 的 configure 命令。

- **qmake PCH 清洗**：`precompile_header` 会给编译命令追加 `-include` 引用
  （POSIX 的 `-include <TARGET>`、win32-g++ 的 `-include release/pch.h` +
  同级 `release/pch.h.gch`）；clang 不认 gcc 的 `.gch` 机制，会报 file not
  found。工具会保守剔除这类引用（值本身/同级存在 `.gch`/`.pch` 产物、与
  `project.target` 相同、或不存在且形如 target/PCH 常见名），真实头文件的
  `-include` 保留；同时剔除 `-mthreads`、`-Wa,...` 等 clang 不认识的 GCC 参数。
  可从源头关闭 PCH：`project.configure_args = ["-after",
  "CONFIG-=precompile_header"]`。
- **健全性校验**：条目 `file` 存在、`-I`/`-isystem` 目录存在、无 latin-1 乱码
  特征。显式数据库失败退出 2；自动生成路径下校验失败则回退内置解析器，提示
  写进 `reports/clang-tidy.txt`。
- **新鲜度**：数据库与构建入口（`.pro`/`.pri`、`CMakeLists.txt`/`*.cmake`）及
  源码清单的 mtime 比对。自动生成路径下与项目文件同步的数据库直接复用，过期则
  重新生成并在报告输出 `WARNING:`；显式指定的数据库过期时只告警并提示重新
  生成（不覆盖用户文件）。策略：`warn`（默认，告警/自动路径重生成）、
  `regenerate`（自动路径不复用、总是重生成）、`ignore`（不检查新鲜度，健全性
  校验仍执行）。
- **非 ASCII 路径**：compiledb 等外部工具可能按非 UTF-8 解码写出乱码路径，
  `PYTHONUTF8=1` 无法纠正；优先让 cxx-audit 自动生成（内置解析器走 UTF-8），
  或删除 `tidy.compile_commands` 后重新生成。

#### clang 版本与框架兼容

| clang-tidy | 框架 | 结论 |
|---|---|---|
| ≥ 16 | Qt 5.6（`QFlags` / `Q_DECLARE_FLAGS`） | 已知不兼容：框架头成片 parse/redeclaration 错误；建议固定旧版 clang-tidy（发行版提供的 ≤15 或实测可用旧版），或用候选列表把旧版放前面 |
| 17–21 | Qt 6.12+ | 实测正常 |
| ≤ 15 | Qt 5.6 | 推荐组合 |
| 其他 | — | 未验证，以项目实测为准 |

错误集中出现在系统/框架头文件（/usr/include、Qt include、MSYS2/MinGW、MSVC/
Windows SDK）且以 parse/undeclared 类为主时，报告头、结果 details 与终端摘要
会追加定向建议；普通源码错误不会触发。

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

通过 PMD CPD 文本输出判断重复代码块；缺 pmd（Windows 上还要求 Java）时该项
SKIPPED。

### [asan]

```toml
[asan]
enabled = true
build_dir = "build/asan"
output = "build/asan/my_app"
compiler = "clang++"
cxxflags = ["-fsanitize=address", "-fsanitize-address-use-after-return=always", "-fno-omit-frame-pointer", "-g"]
ldflags = ["-fsanitize=address"]
checks = ["detect_leaks", "detect_stack_use_after_return"]
options = { halt_on_error = "0", symbolize = "1" }
report = "reports/asan.txt"
```

独立构建目录；`output` 为空时使用构建系统产物，配置后复制到指定路径。ASan 通过
`ASAN_OPTIONS=log_path=...` 写运行日志后汇总到报告；Windows 上按平台不支持记 SKIPPED。

### [ubsan]

```toml
[ubsan]
enabled = true               # 默认开启，与 ASan 同等地位；不需要时显式 false
build_dir = "build/ubsan"
output = "build/ubsan/my_app"
compiler = "clang++"
cxxflags = ["-fno-sanitize-recover=all", "-fno-omit-frame-pointer", "-g"]
ldflags = []
checks = ["undefined"]
options = { halt_on_error = "1", print_stacktrace = "1" }
report = "reports/ubsan.txt"
```

`checks` 可取 `undefined`/`integer`/`implicit-conversion`/`unsigned-integer-overflow`/
`local-bounds`，同时拼成编译与链接的 `-fsanitize=`。诊断从运行期 stdout/stderr
收集，出现 `runtime error` 或 `UndefinedBehaviorSanitizer` 即判失败（recover 下
退出码为 0 也不放过）；Windows 不支持，记 SKIPPED。

### [valgrind]

```toml
[valgrind]
enabled = true
build_dir = "build/debug"
output = "build/debug/my_app"
compiler = "clang++"
tool = "memcheck"            # memcheck | helgrind | drd
checks = ["leaks", "uninitialized"]
extra_args = []
report = "reports/valgrind.txt"
```

普通 Debug 构建；报告通过 `--log-file` 写入运行日志后汇总。多 target 逐个运行
并按 target 分节。缺 valgrind 时 SKIPPED；Windows 无原生版本。

`[asan]`、`[ubsan]`、`[valgrind]` 都接受 `[run]` 的生命周期字段，并共有
`targets`/`target_args`/`output` 与 `build_dir`、`compiler`、`cxxflags`：
- `timeout_sec`/`warmup_sec` 未配置时继承 `[run]`；`command` 覆盖
  `[run].command`（`[run].args` 仍追加）；`env` 按 key 合并（检查段优先）；
  `pre`/`stop`/`post` 非空时整体覆盖 `[run]` 同名列表。
- `targets` 非空时覆盖 `project.target`，仅 CMake 支持多 target；`target_args`
  按 target 追加参数；`output` 只适用于单 target。
- qmake 构建把 `project.target` 作为产物名传给 qmake（`.pro` 写死的 `TARGET`
  优先）；`[valgrind].checks` 只对 `tool = "memcheck"` 生效。

## 报告

报告目录由 `[reports].dir` 控制（默认 `reports`），各项检查的 `report` 可覆盖
具体路径。默认报告：`reports/compat.txt`、`clang-tidy.txt`、`asan.txt`、
`ubsan.txt`、`valgrind.txt`、`cpd.txt`；`all` 额外生成 `summary.txt` 与
`summary.json`。

`summary.json` 顶层字段：`ok`、`skipped_all`、`checks[]`（每项含 `name`、
`report`、`ok`、`summary`、`details`、`skipped`、`skip_reason`）。

| 字段 | 含义 |
|---|---|
| `ok` | 有检查执行且全部通过（SKIPPED 不算失败） |
| `skipped_all` | 所有启用检查都被跳过；此时另有 `reason` |
| `checks[].skipped` | 该检查是否被跳过（缺工具/平台不支持） |
| `checks[].skip_reason` | 跳过原因；未跳过时为空串 |

`summary.txt`、终端摘要与报告正文使用中文；`summary`/`details` 等文本字段为
中文，外部脚本解析时需按当前语言处理。
