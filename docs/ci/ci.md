# cxx-ci

C++ / Qt 项目的构建门禁：`clean -> configure -> build -> test`。平台差异见
[Windows 支持](windows.md)。

## 使用

```bash
cxx-ci
cxx-ci -c path/to/ci.toml
cxx-ci --steps clean,configure,build
cxx-ci --check-config
cxx-ci --dry-run
```

| 参数 | 说明 |
| --- | --- |
| `-c, --config FILE` | 配置文件，默认 `ci.toml` |
| `--steps LIST` | 逗号分隔的阶段，默认 `clean,configure,build,test` |
| `--jobs N` | 并行度，默认 4；`0` 表示默认值 |
| `--check-config` | 只校验配置、路径与工具，不执行 |
| `--dry-run` | 校验并打印执行计划，不产生副作用 |
| `--version` | 打印版本号 |

`--check-config` 与 `--dry-run` 互斥。正常执行、`--check-config`、`--dry-run`
都先做同一份只读预检：配置、路径或工具非法时以退出码 2 结束，不会先清理构建
目录。`--dry-run` 额外打印并行度、clean 目标、各阶段命令与 cwd。

配置文件也可以放在工具目录，用顶层 `project_root` 指向实际项目；路径类字段
相对 `project_root` 解析。

## 配置字段

配置文件使用内置的 TOML 子集解析器：支持表（点分/嵌套表名，点号两侧允许
空白，支持带引号的键）、点分键、双引号与单引号字符串（含转义）、布尔、
整数（十进制/十六进制/八进制/二进制，可用下划线分隔）、浮点（含 inf/nan）、
数组（可跨行）和行内表；不支持日期时间、多行字符串和数组表（`[[x]]`）。
支持范围内的写法按 TOML 1.0 严格校验：重复键、重复表头、用表头扩展行内表、
行内表尾逗号、整数前导零等一律报错，错误信息带行号；行内表必须写在同一行。
配置文件为 UTF-8 编码，允许带 BOM。

### 顶层

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `name` | 项目目录名 | 显示名称 |
| `project_root` | 配置文件目录 | 项目根，其他路径相对它解析 |
| `source_dir` | `.` | 源码目录，必须在项目根内 |
| `build_system` | 自动检测 | `cmake` 或 `qmake`；两种入口同时存在时必须显式指定 |
| `build_dir` | `build/ci` | 构建目录，必须在项目根内，不能等于项目根或源码目录 |
| `clean_paths` | `[]` | 构建目录之外的额外清理路径，支持 glob |
| `configure_args` | `[]` | 传给 cmake 或 qmake 的参数 |
| `build_args` | `[]` | 传给原生构建工具的额外参数；不允许 `-jN` |
| `project_file` | 自动查找 | 构建入口文件（CMakeLists.txt 或 `.pro`） |
| `env` | `{}` | 所有阶段共享的环境变量 |
| `tools` | 见下 | 工具命令或绝对路径 |
| `build` | 见下 | 构建模式 |
| `output` | 见下 | 输出过滤与日志目录 |
| `test` | 无 | 测试配置；省略表示不运行测试 |
| `test_project` | 无 | 独立测试工程 |
| `hooks` | 无 | 流水线结束后的后置脚本 |

### `[tools]`

| 键 | 默认值 |
| --- | --- |
| `cmake` | `cmake` |
| `qmake` | `qmake`（Windows 候选链见下） |
| `make` | `make`（Windows 候选链见下） |
| `ctest` | `ctest` |

Windows 候选链：qmake 依次探测 `qmake6`、`qmake`、`qmake-qt5`、`qmake5`；make
依次探测 `mingw32-make`、`make`、`jom`、`nmake`。显式配置优先；Windows 上显式
写 `qmake5`/`qmake6` 时，目标不存在则按 `qmake-qt5`/`qmake` 别名解析。

### `[build]`

| 模式 | 说明 |
| --- | --- |
| `auto`（默认） | 自动 configure + build |
| `script` | 只执行 `script` 指定的可执行文件 |
| `command` | 只执行 `command` 指定的 argv 或 shell 字符串 |

- `script` 与 `command` 互斥，且必须与 `mode` 匹配。
- `script`/`command` 以项目根为 cwd；字符串命令交给 shell，argv 不经过 shell。
- 自定义模式不能与 `test_project` 组合；`configure_args`、`build_args` 不参与执行。
- 自定义模式下 `build_system` 显示为 `custom`，不要求存在 CMakeLists.txt/`.pro`。
- 所有阶段环境变量 `JOBS` 为所选并行度。
- 并行度只由 `--jobs` 提供，`build_args` 中出现 `-jN` 直接报错。
- 自定义脚本/命令产生 `build_dir` 之外的目录时，需要自行加入 `clean_paths`。

### `[output]`

| 键 | 默认值 | 取值 |
| --- | --- | --- |
| `build` | `all` | `all`、`warnings`、`errors` |
| `test` | `all` | `all`、`skipped`、`failures` |
| `dir` | `ci-logs` | 日志目录，相对项目根 |

- 失败命令始终打印完整输出；完整输出始终写入日志。
- 构建/配置过滤按文本匹配 warning/error/fatal/failed/failure；测试的 `skipped`
  只显示跳过行，`failures` 在成功时不显示输出、失败时完整显示。
- 跳过行识别基于 ctest/gtest/QTest 常见输出格式；custom 命令没有统一 skip 语义。

### `[test]`

| 键 | 说明 |
| --- | --- |
| `framework` | 必填：`none`、`ctest`、`gtest`、`qtest`、`custom` |
| `executables` | gtest/qtest 测试程序，支持 `*`、`?`、`[]`，不支持递归 `**` |
| `args` | 追加给 ctest 或每个 gtest/qtest 程序 |
| `commands` | custom 命令；字符串走 shell，数组直接执行 argv |
| `cwd` | ctest 默认构建目录（有 `test_project` 时用它）；其他框架默认项目根 |
| `env` | 测试阶段额外环境变量，覆盖顶层 `[env]` |

约束：`gtest`/`qtest` 必须有 `executables` 且不能用 `commands`；`custom` 必须有
`commands`，不能用 `executables` 和 `args`；`ctest` 不能用 `executables`/
`commands`；`none` 不能带测试项。QTest 未显式设置 `QT_QPA_PLATFORM` 时自动使用
`offscreen`。

### `[test_project]`

测试代码有独立构建入口时使用；主项目与测试工程分别在 configure/build 阶段构建。

| 键 | 默认值 | 说明 |
| --- | --- | --- |
| `build_system` | 继承主项目 | `cmake` 或 `qmake` |
| `source_dir` | `tests` | 测试工程源码目录，必须在项目根内 |
| `build_dir` | `<主 build_dir>-tests` | 测试工程构建目录，必须在项目根内 |
| `project_file` | 自动查找 | 测试工程入口文件 |
| `configure_args` | `[]` | configure 参数 |
| `build_args` | 同构建系统时继承主项目 | 构建参数 |
| `clean_paths` | `[]` | 额外清理路径；测试构建目录总会清理 |

`test_project` 要求 `test.framework` 存在且不为 `none`；`[tools]` 与顶层
`[env]` 由两者共享。

### `[hooks]`

| 键 | 说明 |
| --- | --- |
| `post` | 必填，非空 argv 数组 |
| `timeout_sec` | 超时秒数，默认 300，正整数 |

流水线结束（成功或失败）后执行一次，cwd 为项目根，不经过 shell。注入环境变量
`CXX_CI_RESULT`（`success`/`failure`）、`CXX_CI_EXIT_CODE`（`0`/`1`）、
`CXX_CI_ROOT`、`CXX_CI_BUILD_DIR`、`CXX_CI_LOG_DIR`、`CXX_CI_JOBS`、
`CXX_CI_HOOK_NAME`。非 0 退出使门禁失败；输出写入
`<output.dir>/hooks/post.log`；`--check-config`/`--dry-run` 不执行 hook。

## 各阶段命令

| 阶段 | 命令 |
| --- | --- |
| configure（CMake） | `cmake <project_file 所在目录> [configure_args]`，cwd 为 build_dir |
| configure（qmake） | `qmake <project_file> [configure_args]`，cwd 为 build_dir |
| build（CMake） | `cmake --build . --parallel N [-- build_args]`，cwd 为 build_dir |
| build（qmake） | `make [-jN] [build_args]`，cwd 为 build_dir；只有 make 系工具追加 `-jN` |
| test（ctest） | `ctest --output-on-failure --parallel N [args]` |
| test（gtest/qtest） | 逐个执行展开后的测试程序并追加 `args` |
| test（custom） | 按 `commands` 逐个执行 |

存在 `test_project` 时，configure/build 先主项目、后测试工程，分别写
`configure.log`/`configure-test.log`、`build.log`/`build-test.log`。其他日志：
`test-ctest.log`、`test-<N>.log`、`hooks/post.log`；目录由 `[output] dir` 指定。

## 路径与 clean 规则

- 配置路径都相对 `project_root`，可用绝对路径。
- clean 阶段总是清理主项目和测试工程的 `build_dir`，并清理 `clean_paths` 中
  字面存在或 glob 匹配到的路径；不存在的路径跳过。
- `clean_paths` 必须在项目根内，拒绝项目根、包含源码目录的路径、`.git` 元数据
  以及项目根之外的路径。
- 字面路径存在时按字面路径处理，不做 glob 展开；不存在且含 `*?[` 时按 glob 展开。
- clean 只删除配置列出的目录，不是 `git clean`，不会改动源码。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 所有阶段成功 |
| 1 | 阶段执行失败：configure/build/test 失败、运行期前提不满足、hook 非 0 |
| 2 | 配置/用法错误：配置、路径、工具或 `--steps` 非法 |
| 130 | 用户中断 |

构建阶段失败后后续阶段标记 skipped；测试阶段尽量执行完所有用例再汇总。

## 限制

- 不内置 sanitizer（ASan/UBSan）或 Valgrind 集成；需要时通过 `configure_args`、
  `build_args` 或自定义 `[build]` 命令接入。
- 输出过滤是基于文本的近似规则，不是编译器级分类。
- 除并行度外不推断构建工具参数；`build_args` 原样传给构建工具。
