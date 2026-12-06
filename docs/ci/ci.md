# cxx-ci 使用参考

配置文件为 TOML（由标准库 `tomllib` 解析；格式说明见[仓库根 README](../../README.md)）。
平台差异见 [Windows 支持](windows.md)。

## 命令行

```text
cxx-ci [-c CONFIG] [--check-config] [--dry-run]
```

| 参数 | 说明 |
| --- | --- |
| `-c, --config FILE` | 配置文件，默认 `ci.toml` |
| `--check-config` | 只校验配置、路径与工具，不执行 |
| `--dry-run` | 校验并打印执行计划，不产生副作用 |
| `--version` | 打印版本 |

`--check-config` 与 `--dry-run` 互斥。正常执行、`--check-config`、`--dry-run`
都先做同一份只读预检：配置、输出目录、显式测试 cwd、gate 命令、hook 命令或
工具非法时退出 2，不会先清理构建目录。工具预检在合并 `[env]` 后的环境里查找
（test 阶段的工具再合并 `[test].env`），与真实执行一致：只有 `[env] PATH` 里
才有的工具同样能被认到，被 `[env] PATH` 屏蔽的工具也会在预检阶段报错。
gtest/qtest 的 `executables` 与 custom 框架指向 `build_dir` 内路径的 argv 命令
都是构建产物，预检不会声称它们已验证；`--dry-run` 会明确打印这一点。
`--dry-run` 额外打印并行度、clean 目标、gate 命令与超时、各阶段命令与 cwd。

配置文件可放在别处，用 `[project].root` 指向项目根；只有 `root`
本身相对配置文件目录，其余路径统一相对 `root` 解析。

## 配置

### 顶层

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `name` | 项目目录名 | 显示名称；显式空串或纯空白时用项目目录名 |
| `project` | 无 | 项目级配置；目前只有 `root` |
| `source_dir` | `.` | 源码目录，必须在项目根内 |
| `build_system` | 自动检测 | `cmake` 或 `qmake`；两种入口同时存在时必须显式指定 |
| `build_dir` | `build/ci` | 构建目录，必须在项目根内，不能等于或包含源码目录 |
| `jobs` | `4` | 构建与测试并行度；必须是大于等于 1 的整数 |
| `clean_paths` | `[]` | 构建目录之外的额外清理路径，支持 glob |
| `configure_args` | `[]` | 传给 cmake 或 qmake 的参数 |
| `build_args` | `[]` | 传给原生构建工具的额外参数；不允许 `-jN` |
| `project_file` | 自动查找 | 构建入口文件：cmake 必须是 `CMakeLists.txt`，qmake 必须是 `.pro` |
| `env` | `{}` | 所有阶段共享的环境变量 |
| `tools` | 见下 | 工具命令或绝对路径 |
| `build` | 见下 | 构建模式 |
| `output` | 见下 | 输出过滤与日志目录；`dir` 已存在时必须是目录 |
| `test` | 无 | 测试配置；省略表示不运行测试 |
| `test_project` | 无 | 独立测试工程 |
| `gate` | 无 | 流水线开始前执行的门禁脚本 |
| `hooks` | 无 | 流水线结束后的后置脚本 |

可选字符串的空值按"未设置"处理：`name`、`project.root`、`source_dir`、
`build_dir` 以及各配置段的路径字段写成空串或纯空白时回退默认值；枚举型字段
（`build_system`、`build.mode`、`output.build`/`output.test`）、命令字段
（`[tools]`、`script`、`command`）与显式指定的 `project_file` 的空串仍按非法
配置报错。

### `[project]`

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `root` | 配置文件目录 | 项目根；相对配置文件目录解析 |

### `[tools]`

| 键 | 默认值 |
| --- | --- |
| `cmake` | `cmake` |
| `qmake` | 平台探测（Windows 候选链见 Windows 文档） |
| `make` | 平台探测（Windows 候选链见 Windows 文档） |
| `ctest` | `ctest` |

不配置时按平台候选链探测：qmake 依次试 `qmake`、`qmake6`、`qmake-qt5`、
`qmake5`，make 依次试 `make`、`gmake`（Windows 候选链见 [Windows 支持](windows.md)）；
都找不到时使用候选链第一个名字并在预检报缺失。显式配置原样使用，不做跨名称替换。
值只能是命令名或绝对路径；含路径分隔符的相对路径在配置加载阶段报错——命令
执行的 cwd 是构建目录，相对路径没有稳定含义（预检的 cwd 与执行时不同）。

### `[build]`

| 模式 | 说明 |
| --- | --- |
| `auto`（默认） | 自动 configure + build |
| `script` | 只执行 `script` 指定的可执行文件 |
| `command` | 只执行 `command` 指定的 argv 或 shell 字符串 |

- `script` 与 `command` 互斥，且必须与 `mode` 匹配。
- `script`/`command` 以项目根为 cwd；字符串命令交给 shell，argv 不经过 shell。
  argv 中带路径分隔符的相对命令按该 cwd 解析成绝对路径再执行，与预检使用
  同一基准（见 [Windows 支持](windows.md) 的 CreateProcess 说明）。
- 自定义模式不能与 `test_project` 组合，也不接受顶层 `build_system`、
  `project_file`、`configure_args`、`build_args`；这些键显式出现即配置错误，
  构建入口与参数完全由 `script`/`command` 负责。
- 自定义模式下 `build_system` 显示为 `custom`，不要求存在 CMakeLists.txt/`.pro`。
- 所有阶段环境变量 `JOBS` 为顶层 `jobs` 配置的并行度；`build_args` 中出现 `-jN`、`-j`、
  `--jobs`、`--jobs=N` 直接报错；并行度只来自顶层 `jobs`。
- 自定义脚本/命令产生 `build_dir` 之外的目录时，需自行加入 `clean_paths`。

### `[output]`

| 键 | 默认值 | 取值 |
| --- | --- | --- |
| `build` | `all` | `all`、`warnings`、`errors` |
| `test` | `all` | `all`、`skipped`、`failures` |
| `dir` | `ci-logs` | 日志目录，相对项目根；已存在时必须是目录 |

日志目录允许位于构建目录内，但**不建议**：gate 在 clean 之前写日志，clean
会删除构建目录。为不丢本次运行的 gate 日志，clean 检测到 `dir` 严格位于某个
清理目标内时只保留该日志目录子树、照常删除其余构建产物（输出
`removed ... (kept log dir ...)`）；`dir` 正好等于 clean 目标（如等于
`build_dir`）时无法既清理又保留，仍会被删除并打印警告。

失败命令始终打印完整输出，完整输出始终写入日志。构建/配置过滤按文本匹配
warning/error/fatal/failed/failure；测试的 `skipped` 只显示跳过行，`failures`
在成功时不显示输出、失败时完整显示。custom 命令没有统一 skip 语义。
ctest 成功退出但输出 `No tests were found` 时按测试失败处理，零测试不会
显示成 `ok`。

### `[test]`

| 键 | 说明 |
| --- | --- |
| `framework` | 必填：`none`、`ctest`、`gtest`、`qtest`、`custom` |
| `executables` | gtest/qtest 测试程序，支持 `*`、`?`、`[]`，不支持 `**`（含 `**` 在配置加载阶段报错） |
| `args` | 追加给 ctest 或每个 gtest/qtest 程序 |
| `commands` | custom 命令；字符串走 shell，数组直接执行 argv。argv 中带路径分隔符的命令按 `cwd` 解析；位于 `build_dir` 内的视为构建产物，`--check-config` 不要求已存在，Windows 上写基名自动补 `.exe` |
| `cwd` | 显式指定时相对项目根且必须在根内，执行时必须存在；未指定时 ctest 用构建目录（有 `test_project` 时用它），其他框架用项目根 |
| `env` | 测试阶段额外环境变量，覆盖顶层 `[env]`（Windows 按大小写不敏感合并） |

约束：`gtest`/`qtest` 必须有 `executables` 且不能用 `commands`；`custom` 必须有
`commands`，不能用 `executables`/`args`；`ctest` 不能用 `executables`/
`commands`；`none` 不能带测试项（含 `cwd`、`env`）。QTest 未显式设置
`QT_QPA_PLATFORM` 时自动使用 `offscreen`。显式 `cwd` 在测试预检时必须存在。

custom 的 argv 命令与 gtest/qtest 的 `executables` 一样是"构建产物定位规则"：
位于构建目录内的路径在 `--check-config` 阶段只解析不校验存在（干净树也能
通过预检），`--dry-run` 显示配置里的字面命令，执行时才按产物补 `.exe`；
构建目录外的 argv 命令（脚本、解释器）仍在预检阶段要求存在。字符串命令
交给平台的 shell，需要写成该 shell 的路径语法（Windows 为 `cmd.exe`）。

### `[test_project]`

测试代码有独立构建入口时使用；主项目与测试工程分别在 configure/build 阶段构建。

`[test_project]` 的解析由 cxx-ci 与 cxx-standardize 共用
（`cxx_tools.common.test_project`）：同一份配置在两个工具中含义一致。所有
路径相对 `[project].root` 解析，且必须位于项目根内；越界路径、
`source_dir`/`project_file` 缺失或目录/文件类型错误在配置加载阶段报错
（`clean_paths` 允许尚不存在，clean 时跳过）。

| 键 | 默认值 | 说明 |
| --- | --- | --- |
| `build_system` | `auto` | `auto`/`cmake`/`qmake`；`auto` 先按 `project_file` 文件名判断，否则按 `source_dir` 里的 `CMakeLists.txt` 或唯一 `.pro` 检测；两种入口同时存在或都没有时报错 |
| `source_dir` | `tests` | 测试工程源码目录，相对项目根且必须在根内 |
| `build_dir` | `<主 build_dir>-tests` | 测试工程构建目录，相对项目根且必须在根内；不能等于项目根、测试源码目录或主构建/主源码目录 |
| `project_file` | 自动查找 | 测试工程入口文件，相对项目根且必须在根内；cmake 必须是 `CMakeLists.txt`，qmake 必须是 `.pro` |
| `configure_args` | `[]` | configure 参数 |
| `build_args` | `[]` | 构建参数；不继承主工程，且不允许 `-jN`（并行度只来自 `jobs`） |
| `clean_paths` | `[]` | 额外清理路径，相对项目根且必须在根内；测试构建目录总会清理 |

`test_project` 要求 `test.framework` 存在且不为 `none`；`[tools]` 与顶层
`[env]` 由两者共享。`configure_args` 在 cmake/qmake 下含义相同，没有 qmake
专用的 `qmake_args`。

### `[gate]`

| 键 | 说明 |
| --- | --- |
| `commands` | 必填，非空数组；每项是一个非空 argv 数组 |
| `timeout_sec` | 每条门禁命令的超时秒数，默认 300，正整数 |

门禁命令按声明顺序执行，所有命令都会跑完再汇总；任一命令退出码非 0 时
不执行 clean/configure/build/test，也不执行 post hook，最终退出码为 1。
命令以项目根为 cwd，不经过 shell；带路径分隔符的相对命令按项目根解析成
绝对路径后执行（预检与执行同一基准，Windows 上也不会因启动目录不同而
`WinError 2`）。Windows 上命令是 `.bat`/`.cmd` 时由 `cmd.exe` 执行，参数按
cmd 规则显式引号化，`|`、`&`、括号等元字符不会被二次解析。每条命令的完整
输出写入 `<output.dir>/gate/gate-<序号>.log`。

注入环境变量：`CXX_CI_ROOT`、`CXX_CI_BUILD_DIR`、`CXX_CI_LOG_DIR`、
`CXX_CI_JOBS`、`CXX_CI_GATE_INDEX`、`CXX_CI_GATE_TOTAL`。没有 `[gate]`
段表示不启用门禁。`--check-config`/`--dry-run` 只校验和展示，不执行命令。

```toml
[gate]
commands = [
    ["scripts/check-version.sh"],
    ["python3", "scripts/check-license.py", "--strict"],
]
timeout_sec = 300
```

### `[hooks]`

| 键 | 说明 |
| --- | --- |
| `post` | 必填，非空 argv 数组 |
| `timeout_sec` | 超时秒数，默认 300，正整数 |

流水线结束（成功或失败）后执行一次，cwd 为项目根，不经过 shell；相对路径命令
的解析与批处理参数引号化规则与 `[gate]` 相同。注入环境变量
`CXX_CI_RESULT`、`CXX_CI_EXIT_CODE`、`CXX_CI_ROOT`、`CXX_CI_BUILD_DIR`、
`CXX_CI_LOG_DIR`、`CXX_CI_JOBS`、`CXX_CI_HOOK_NAME`。非 0 退出使门禁失败；
输出写入 `<output.dir>/hooks/post.log`；`--check-config`/`--dry-run` 不执行，
但会预检不带路径分隔符的 hook 命令是否存在。

## 各阶段命令

| 阶段 | 命令 |
| --- | --- |
| gate | 按 `[gate].commands` 顺序执行用户脚本 |
| configure（CMake） | `cmake <project_file 所在目录> [configure_args]`，cwd 为 build_dir |
| configure（qmake） | `qmake <project_file> [configure_args]`，cwd 为 build_dir |
| build（CMake） | `cmake --build . --parallel N [-- build_args]`，cwd 为 build_dir；`--parallel` 要求 CMake ≥ 3.12 |
| build（qmake） | `make [build_args] [-jN]`，cwd 为 build_dir；`-jN` 只对 make 系工具（make/gmake/mingw32-make/jom）追加 |
| test（ctest） | `ctest --output-on-failure --parallel N [args]` |
| test（gtest/qtest） | 逐个执行展开后的测试程序并追加 `args` |
| test（custom） | 按 `commands` 逐个执行 |

存在 `test_project` 时，configure/build 先主项目、后测试工程，分别写
`configure.log`/`configure-test.log`、`build.log`/`build-test.log`。其他日志：
`test-ctest.log`、`test-<N>.log`、`hooks/post.log`；目录由 `[output].dir` 指定。

CMake 项目的 build 阶段固定使用 `cmake --build --parallel`，该选项自
CMake 3.12 起提供；更旧的 CMake 请用 `[build].mode = "command"` 直接调用
原生构建工具（或省略并行参数）。

## 路径与 clean

- 配置路径相对 `root` 解析，可用绝对路径。`[test_project]` 的各路径与
  `test.cwd` 必须位于项目根内；`test.executables` 是构建产物定位规则，见
  `[test]` 表。
- clean 总是清理主项目与测试工程的 `build_dir`，并清理 `clean_paths` 中存在的
  文件或目录；不存在的跳过。`test_project.clean_paths` 与顶层 `clean_paths`
  语义相同。
- `clean_paths` 必须在项目根内，拒绝项目根、源码目录及其内部内容（构建目录
  除外）、`.git` 元数据以及项目根之外的路径。
- 字面路径存在时按字面路径处理，不做 glob 展开；不存在且含 `*?[` 时按 glob 展开。
  glob 在 clean 执行前重新展开（门禁等步骤在配置加载之后生成的文件同样会被
  清理），每个匹配都重新做边界校验；`--dry-run` 显示模式串与当前匹配数。
- clean 只删除配置列出的路径（文件或目录），不是 `git clean`，不会改动源码。
  `[output].dir` 严格位于某个清理目标内时，clean 保留该日志目录（gate 日志
  是 clean 之前写的），其余内容照常删除。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 全部阶段成功；有阶段因配置原因跳过时汇总会明确标注 skipped |
| 1 | 阶段执行失败：gate、configure/build/test 失败、hook 非 0 |
| 2 | 配置/用法错误：配置、路径或工具非法 |
| 130 | 用户中断 |

构建失败后后续阶段记为 `skipped (previous stage failed)`；因配置不适用的阶段
（例如 `framework="none"` 时的 test）记为 `skipped (原因)`。流水线总是按
gate→clean→configure→build→test 顺序执行；门禁全部通过才进入构建阶段，测试阶段尽量执行完所有用例再汇总。

## 限制

- CMake 项目要求 CMake ≥ 3.12：build 阶段使用 `cmake --build --parallel`；
  更旧版本请用自定义 `[build]` 命令。
- 不内置 sanitizer 或 Valgrind 集成；需要时通过 `configure_args`、
  `build_args` 或自定义 `[build]` 命令接入。
- 输出过滤是基于文本的近似规则，不是编译器级分类。
- 除并行度外不推断构建工具参数；`build_args` 原样传给构建工具。
