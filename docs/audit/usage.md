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

检查名：`compat`、`tidy`、`cpd`、`asan`、`ubsan`、`debug`。单项与组合直接写
在命令行：

```bash
cxx-audit tidy
cxx-audit tidy cpd compat
cxx-audit asan ubsan debug
```

组合按注册表顺序执行，重复名称去重。`all` 执行注册表里的**全部**检查并构建
全部变体，不能写成 `all tidy`；平台不支持或可选工具缺失的项按 SKIPPED 记录。

`asan`、`ubsan`、`debug` 是**只构建**项：构建对应产物后立即结束，不启动程序、
不运行测试、不生成运行期报告。并行度只来自 `[project].jobs`，clang-tidy 只来自
`[tidy].clang_tidy`（数组按候选顺序探测）。Windows 上 `asan`/`ubsan` 按平台不
支持记 SKIPPED。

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
| 1 | 检查失败 |
| 2 | 配置/用法错误、构建失败、`all`/多检查组合没有任何检查被执行 |
| 130 | 用户中断 |

单项检查即使被 SKIPPED 也按 0 返回；`all` 或多检查组合中所有检查都被跳过时
返回 2，不能把“什么都没执行”说成通过。

## 路径规则

所有相对路径统一相对项目根，只有 `project.root` 是引导字段：

- 相对配置文件目录：`project.root`
- 相对项目根：其余全部路径，包括 `project.build_dir`、
  `project.sources`、`project.project_file`、`[asan]`/`[ubsan]`/`[debug]`
  的 `build_dir`/`output`、`tidy.compile_commands`、各检查的 `report`、
  `[reports].dir`、`cpd.dirs`、`cpd.excludes`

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
| `[tools]` | 外部工具覆盖 |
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
```

Windows 缺省自动探测 `mingw32-make` → `make` → `jom` → `nmake`。

### [reports]

```toml
[reports]
dir = "reports"
```

`compat`、`tidy`、`cpd` 的默认报告目录，也是 `all` 与多检查组合的
`summary.txt` / `summary.json` 目录。构建变体不写报告。

## ASan / UBSan / Debug 构建

这三项**只生成可执行文件，不运行程序**，也不生成运行期报告。产物由用户自行
安装、替换、启动和收集日志。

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

## 报告与产物

- 检查项报告写入 `[reports].dir` 或各检查的 `report`；
- 构建变体只输出产物路径，`all` 与多检查组合的 summary 用 `BUILT` 标记；
- `all` 与多检查组合生成 `summary.txt` 与 `summary.json`；单项检查不写 summary；
- `summary.json` 的每项含 `built`、`ok`、`skipped`、`report`（构建项为产物路径）。

## 限制

- 不自动运行软件或测试，不生成启动脚本；
- 不收集、合并或判定手动运行的 sanitizer/Valgrind 日志；
- 运行期报告路径不在可执行文件内；仅配置 `[reports]` 不会让拷贝后的产物自动
  写报告。
