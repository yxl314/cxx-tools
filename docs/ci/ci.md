# cxx-ci 使用参考

配置文件为 TOML（内置子集解析器；格式说明见[仓库根 README](../../README.md)）。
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
都先做同一份只读预检：配置、输出目录、显式测试 cwd、hook 命令或工具非法时
退出 2，不会先清理构建目录。gtest/qtest 的 `executables` 是构建产物，预检
不会声称它们已验证；`--dry-run` 会明确打印这一点。
`--dry-run` 额外打印并行度、clean 目标、各阶段命令与 cwd。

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

不配置时按平台探测（POSIX 为 `qmake`/`make`）；显式配置原样使用，不再做跨名称替换。

### `[build]`

| 模式 | 说明 |
| --- | --- |
| `auto`（默认） | 自动 configure + build |
| `script` | 只执行 `script` 指定的可执行文件 |
| `command` | 只执行 `command` 指定的 argv 或 shell 字符串 |

- `script` 与 `command` 互斥，且必须与 `mode` 匹配。
- `script`/`command` 以项目根为 cwd；字符串命令交给 shell，argv 不经过 shell。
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

失败命令始终打印完整输出，完整输出始终写入日志。构建/配置过滤按文本匹配
warning/error/fatal/failed/failure；测试的 `skipped` 只显示跳过行，`failures`
在成功时不显示输出、失败时完整显示。custom 命令没有统一 skip 语义。
ctest 成功退出但输出 `No tests were found` 时按测试失败处理，不再把零测试
显示成 `ok`。

### `[test]`

| 键 | 说明 |
| --- | --- |
| `framework` | 必填：`none`、`ctest`、`gtest`、`qtest`、`custom` |
| `executables` | gtest/qtest 测试程序，支持 `*`、`?`、`[]`，不支持 `**` |
| `args` | 追加给 ctest 或每个 gtest/qtest 程序 |
| `commands` | custom 命令；字符串走 shell，数组直接执行 argv |
| `cwd` | 显式指定时必须存在；未指定时 ctest 用构建目录（有 `test_project` 时用它），其他框架用项目根 |
| `env` | 测试阶段额外环境变量，覆盖顶层 `[env]`（Windows 按大小写不敏感合并） |

约束：`gtest`/`qtest` 必须有 `executables` 且不能用 `commands`；`custom` 必须有
`commands`，不能用 `executables`/`args`；`ctest` 不能用 `executables`/
`commands`；`none` 不能带测试项（含 `cwd`、`env`）。QTest 未显式设置
`QT_QPA_PLATFORM` 时自动使用 `offscreen`。显式 `cwd` 在测试预检时必须存在。

### `[test_project]`

测试代码有独立构建入口时使用；主项目与测试工程分别在 configure/build 阶段构建。

| 键 | 默认值 | 说明 |
| --- | --- | --- |
| `build_system` | 继承主项目 | `cmake` 或 `qmake` |
| `source_dir` | `tests` | 测试工程源码目录，必须在项目根内 |
| `build_dir` | `<主 build_dir>-tests` | 测试工程构建目录，必须在项目根内，且不能等于主构建/源码目录 |
| `project_file` | 自动查找 | 测试工程入口文件 |
| `configure_args` | `[]` | configure 参数 |
| `build_args` | 同构建系统时继承主项目 | 构建参数 |
| `clean_paths` | `[]` | 额外清理路径；测试构建目录总会清理 |

`test_project` 要求 `test.framework` 存在且不为 `none`；`[tools]` 与顶层
`[env]` 由两者共享。`test_project.build_dir` 还不能等于主构建目录或任一
源码目录。

### `[hooks]`

| 键 | 说明 |
| --- | --- |
| `post` | 必填，非空 argv 数组 |
| `timeout_sec` | 超时秒数，默认 300，正整数 |

流水线结束（成功或失败）后执行一次，cwd 为项目根，不经过 shell。注入环境变量
`CXX_CI_RESULT`、`CXX_CI_EXIT_CODE`、`CXX_CI_ROOT`、`CXX_CI_BUILD_DIR`、
`CXX_CI_LOG_DIR`、`CXX_CI_JOBS`、`CXX_CI_HOOK_NAME`。非 0 退出使门禁失败；
输出写入 `<output.dir>/hooks/post.log`；`--check-config`/`--dry-run` 不执行，
但会预检不带路径分隔符的 hook 命令是否存在。

## 各阶段命令

| 阶段 | 命令 |
| --- | --- |
| configure（CMake） | `cmake <project_file 所在目录> [configure_args]`，cwd 为 build_dir |
| configure（qmake） | `qmake <project_file> [configure_args]`，cwd 为 build_dir |
| build（CMake） | `cmake --build . --parallel N [-- build_args]`，cwd 为 build_dir |
| build（qmake） | `make [build_args] [-jN]`，cwd 为 build_dir；`-jN` 只对 make 系工具（make/gmake/mingw32-make/jom）追加 |
| test（ctest） | `ctest --output-on-failure --parallel N [args]` |
| test（gtest/qtest） | 逐个执行展开后的测试程序并追加 `args` |
| test（custom） | 按 `commands` 逐个执行 |

存在 `test_project` 时，configure/build 先主项目、后测试工程，分别写
`configure.log`/`configure-test.log`、`build.log`/`build-test.log`。其他日志：
`test-ctest.log`、`test-<N>.log`、`hooks/post.log`；目录由 `[output].dir` 指定。

## 路径与 clean

- 配置路径相对 `root`，可用绝对路径。
- clean 总是清理主项目与测试工程的 `build_dir`，并清理 `clean_paths` 中存在的
  文件或目录；不存在的跳过。
- `clean_paths` 必须在项目根内，拒绝项目根、源码目录及其内部内容（构建目录
  除外）、`.git` 元数据以及项目根之外的路径。
- 字面路径存在时按字面路径处理，不做 glob 展开；不存在且含 `*?[` 时按 glob 展开。
- clean 只删除配置列出的路径（文件或目录），不是 `git clean`，不会改动源码。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 全部阶段成功；有阶段因配置原因跳过时汇总会明确标注 skipped |
| 1 | 阶段执行失败：configure/build/test 失败、hook 非 0 |
| 2 | 配置/用法错误：配置、路径或工具非法 |
| 130 | 用户中断 |

构建失败后后续阶段记为 `skipped (previous stage failed)`；因配置不适用的阶段
（例如 `framework="none"` 时的 test）记为 `skipped (原因)`。流水线总是按
clean→configure→build→test 顺序执行全部阶段；测试阶段尽量执行完所有用例再汇总。

## 限制

- 不内置 sanitizer 或 Valgrind 集成；需要时通过 `configure_args`、
  `build_args` 或自定义 `[build]` 命令接入。
- 输出过滤是基于文本的近似规则，不是编译器级分类。
- 除并行度外不推断构建工具参数；`build_args` 原样传给构建工具。
