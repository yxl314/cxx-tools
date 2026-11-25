# cxx-standardize 使用参考

平台差异见 [Windows 支持](windows.md)。配置文件为 TOML（内置子集解析器；
格式说明见[仓库根 README](../../README.md)）。

## 命令行

```text
cxx-standardize [options] [paths ...]
```

| 参数 | 说明 |
| --- | --- |
| `paths` | 位置参数：要处理的文件或目录，默认项目根 |
| `-c, --config PATH` | `standardize.toml` 路径 |
| `--check` | 存在差异时返回 1；重新生成 diff 与暂存，但不写源文件 |
| `--apply` | 应用暂存结果 |
| `--keep-stage` | apply 后保留暂存区 |
| `--version` | 打印版本 |

`--apply` 只接受 `--config`、`--keep-stage`；`--apply` 与 `--check`
互斥，`--keep-stage` 必须配合 `--apply`。应用时源文件若在暂存后被修改，整体
拒绝并列出冲突。除位置参数 `paths`、`--config` 与三个动作开关外，
所有行为参数（并行度、排除、构建目录、diff/暂存路径、工具、tidy/format
开关）都只来自 `standardize.toml`。

## 配置

`standardize.toml` 可以完全不写。配置文件的位置不参与路径解析；项目根由
主配置的 `[project].root` 指定（相对配置文件目录），未配置时取当前目录。
默认：扫描项目根（`paths = ["."]`），使用 PATH 中的 clang-format/clang-tidy，
读取项目根 `.clang-format`/`.clang-tidy`，需要时自动准备
`compile_commands.json`。允许 `[project]`（仅 `root`）、`[standardize]` 与可选的 `[test_project]`
三个顶层表，未知键报错。`[standardize]` 全部字段可选：

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `paths` | `["."]` | 处理路径，相对项目根 |
| `exclude` | `[]` | 忽略路径：目录名、相对路径或 glob |
| `jobs` | `4` | 并行数，必须是大于等于 1 的整数 |
| `build_dir` | `build/standardize` | 自动生成编译数据库的位置 |
| `diff` | `standardize.diff` | diff 输出 |
| `stage_dir` | `.standardize` | 暂存区，必须在项目根内 |
| `clang_format` | `clang-format` | 命令名或路径 |
| `clang_tidy` | `clang-tidy` | 命令名、路径或候选数组 |
| `clang_format_config` | 不设置 | 显式 `.clang-format` 路径，相对项目根且必须存在 |
| `clang_tidy_config` | 不设置 | 显式 `.clang-tidy` 路径，相对项目根且必须存在 |
| `tidy_extra_args` | `[]` | 追加给 clang-tidy 的参数 |
| `cmake` | `cmake` | 自动生成编译数据库用 |
| `qmake` | 平台探测 | 自动生成编译数据库用 |
| `compiledb` | `compiledb` | 自动生成编译数据库用 |
| `cmake_args` | `[]` | 追加给 cmake 的参数 |
| `qmake_args` | `[]` | 追加给 qmake 的参数，插在工程文件前面 |
| `bear` | `bear` | 自动生成编译数据库用 |
| `make` | 平台探测 | 自动生成编译数据库用（Windows 默认换成 mingw32-make 等） |
| `project_file` | 自动查找 | qmake `.pro` 文件 |
| `auto_compile_commands` | `true` | 是否允许自动生成编译数据库 |
| `tidy` | `true` | 是否运行 clang-tidy |
| `format` | `true` | 是否运行 clang-format |
| `header_steps` | `false` | 是否执行头文件内部步骤；为 `true` 时必须同时 `format = true`，否则配置错误 |
| `tidy_apply` | `true` | tidy 修正是否进入可应用暂存 |
| `extensions` | `[]` | 外部命令扩展列表（按声明顺序执行） |

`make` 的缺省值以及显式写 `make` 时，Windows 上都会映射为平台实际实现
（`mingw32-make`/`make`/`jom`/`nmake`）；其他显式值原样使用。

`clang_tidy` 字符串表示单个命令；数组表示按序用 `shutil.which` 探测 PATH，第一
个存在的生效，全部不存在时报错并列出已试候选。配置 `clang_format_config` 时
clang-format 使用 `-style=file:<path>`；配置 `clang_tidy_config` 时 clang-tidy
使用 `--config-file=<path>`。未显式配置时按项目根是否存在
`.clang-format`/`.clang-tidy` 决定启用，缺失时对应步骤告警并关闭（clang-format
启用后仍由 `--assume-filename` 就近查找配置）。

### extends 配置继承

```toml
[standardize]
extends = "config/standardize-base.toml"   # 示例路径，按项目实际布局填写
jobs = 8
```

- 相对包含该键的配置文件所在目录解析；可写数组，按顺序合并，后者覆盖前者。
- 浅合并：标量、数组、`extensions`（外部命令扩展）整体覆盖，不拼接。
- 继承深度上限 8 层；循环引用报错并列出链路。
- 每层文件允许 `[project]` 与 `[standardize]` 表并校验未知键；路径字段相对
  主配置 `[project].root` 指定的项目根。

## 流水线

```text
clang-tidy -> clang-format
           -> [header_steps = true 且 format = true 时]
              order_header_sections -> clang-format 归一化 -> align_comments
           -> 外部命令扩展
（--apply 时外部 apply 命令之后再补一次头文件内部步骤，保证重排/对齐最后生效）
```

- clang-format 从 stdin 读取，`--assume-filename` 定位配置；最多 3 轮收敛。
- clang-tidy 用 `--export-fixes` 导出 fixit，只把属于当前文件的 replacement
  应用到内存；源文件在 apply 前不写入，也不修改被 include 的头文件。
- 两个头文件内部步骤默认关闭，需显式设置 `header_steps = true`：
  - 只有 `header_steps = true` 且 `format = true` 时才执行；静态配置里
    `header_steps = true` 与 `format = false` 并存会按配置错误拒绝。运行时
    因缺少 `.clang-format` 禁用 format 时，内部步骤仍整体跳过并给出警告。
    只处理 `.h`/`.hpp`。
  - 它们是流水线的最后两步：`order_header_sections` 重排最外层
    class/struct 的成员区（含条件编译的类跳过），重排后再跑一次
    clang-format 归一化（该归一化属于重排的必要环节），最后
    `align_comments` 对齐注释；`align_comments` 之后不再运行 formatter。
  - `order_header_sections` 输出 `classes`/`skipped` 统计，会改变成员顺序，
    可能影响 ABI；公共库等对 ABI 敏感的头文件启用前应人工确认。
  - `align_comments` 对齐成员行尾注释与 Doxygen 注释；预处理指令的行尾注释
    只归一化为一个空格，不参与列对齐。固定 `tab_width = 4, use_tabs = false`，
    不读取配置。
  - 执行统计打印为 `header step <name>: ...`，阶段归因记录在
    `stages.header_steps`（未开启时没有该阶段）。
- 外部命令扩展项：`{ name, check, apply, timeout_sec = 300 }`；`check`/`apply`
  为非空 argv 数组，不经过 shell。`check` 不修改真实文件：存在暂存结果时会
  复制一份项目、把内部步骤后的内容覆盖进去，在该临时视图里执行（所以看到的是
  本次排版/对齐后的文件），临时视图随运行结束丢弃。`apply` 在应用内部步骤
  结果后执行；`check` 退出码 1 表示有差异（`--check` 下计失败），其他非 0
  视为执行错误。
- 外部命令扩展的 `apply` 可能再次改动头文件；开启 `header_steps` 时，执行后会对
  本次处理的头文件重新应用 `order_header_sections -> clang-format ->
  align_comments`，保证布局重排与注释对齐始终是最后生效的改动。默认关闭时既不
  补跑也不改动头文件（即使配置了外部命令扩展）。

## 编译数据库

查找顺序：`build_dir`、项目根、`build/`、`build/ci/`。找不到且
`auto_compile_commands = true` 时：

- CMake：执行 `cmake -S <root> -B <build_dir>
  -DCMAKE_EXPORT_COMPILE_COMMANDS=ON [cmake_args]`（需要 CMake 3.13+）。
- qmake：先执行 `qmake [qmake_args] <project_file>`，再依次尝试：
  1. `compiledb -n -f make -c <make>`（最新 CLI，不实际构建，覆盖旧库）；
  2. 内置原生解析：`make -n -B` 输出按 UTF-8 解析生成数据库；
  3. `bear -- make`（会真实构建一次）。
- 都不适用：告警后继续，clang-tidy 使用默认编译参数。

生成或找到数据库后校验：JSON 可读、条目 `file` 存在、`-I`/`-isystem` 目录
存在、路径与命令无 latin-1 乱码特征。缺失文件/目录只告警；发现乱码时提示并
回退到内置原生解析（CMake 工程退回重新 configure）。已有数据库与构建入口及
待处理源文件比较 mtime：过期时打印 `WARNING: compile database may be stale`，
`auto_compile_commands = true` 时自动重新生成（不改写 `build_dir` 之外的
外部数据库；数据库本来就在 `build_dir` 内时会被重新生成覆盖），`false` 时只告警。

### 交给 clang-tidy 前的清洗

- 剔除 clang 不认的 GCC 参数（`-fno-keep-inline-dllexport`、`-mthreads`、
  `-Wa,*`）。
- 保守剔除 qmake `precompile_header` 生成的 `-include <TARGET>`：值指向 `.gch`、
  同级存在 `<值>.gch`，或值不存在且基名无扩展名时判定为 PCH；真实头文件保留。
- 需要清洗时在数据库目录生成 `clang-tidy-db/compile_commands.json` 副本。

## 分阶段暂存与 tidy_apply

`--apply` 使用 `<stage_dir>/stage/<相对路径>` 与 `meta.json`（含内容 hash）。
`tidy_apply = false` 时 tidy 修正只进 diff/报告，不进入可应用暂存；format 与
显式开启的头文件内部步骤仍可 apply。只被 tidy 修改的文件进入 `meta.json` 的
`report_only`，`--apply` 不写回并提示 "report-only changes not applied"。
因此 `standardize.diff` 是**报告差异**，不是 `--apply` 的逐字预览：开启
`tidy_apply = false` 时 diff 里的 tidy 改动不会被 apply。需要确认实际写入内容
时看 `meta.json`/暂存区，不能只看 diff。
`meta.json` 的 `stages` 记录 tidy/format/header_steps 各自的 `changed`、
`before_sha256`、`after_sha256`、`applied`（只有开启 `header_steps` 时才记录
该阶段）。apply 前校验源文件原始 hash 与暂存内容 hash，任一冲突整体拒绝；
暂存内容被篡改或上次运行有失败文件也拒绝。

## 忽略与禁改区

- `exclude`：普通名称匹配任意层级同名目录或文件；含 `/` 的相对路径匹配该
  路径及其下内容；带前导/尾随 `/` 的模式也按路径处理（`build/` 只匹配根下
  `build`，不退化成任意层级的同名目录）；glob（`*`、`?`、`[…]`）匹配相对
  路径并覆盖其下内容；绝对路径匹配自身及子树。
- 扫描不跟随符号链接；固定排除 `build_dir`、`stage_dir`，以及任意层级的
  `.git`、`.svn`、`.hg` 元数据目录。
- clang-tidy 侧用 `.clang-tidy` 的 `HeaderFilterRegex`/`SystemHeaders` 限制报告范围。
- 不支持按代码行范围禁改；用 `// clang-format off/on` 或 `NOLINT`。

## clang-tidy 版本与框架兼容

`clang_tidy = ["clang-tidy-17", "clang-tidy"]` 按序探测。tidy 失败的错误集中在
项目外系统/框架头文件（项目外 error 严格多于项目内）时，额外打印定向建议，
提示固定较低版本 clang-tidy；项目内源码错误不触发该提示。

clang-tidy ≥ 16 对 Qt 5.6 的 `QFlags`/`Q_DECLARE_FLAGS` 宏展开报错，应固定
< 16 或实测可用版本；Qt 6.12 用 clang-tidy 21 正常。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 无需修改；非 `--check` 模式生成 diff 也返回 0 |
| 1 | `--check` 发现差异（含扩展 check 退出码 1） |
| 2 | 工具、配置、文件处理或扩展执行失败 |
| 130 | 用户中断 |

## 限制

- 不提供按阶段选择 apply 的参数；用 `tidy_apply` 与配置中的 `tidy`/`format`
  组合。
- `order_header_sections` 默认不执行（`header_steps = false`），且为文本启发式：
  公共库等对 ABI 敏感的头文件需要显式开启 `header_steps = true` 前评估；重排会
  改变成员顺序，可能影响 ABI，无法接受时保持默认关闭即可。
- `align_comments` 的结果可能不满足单独的 `clang-format --dry-run`。
- `--apply` 使用已有暂存区，不要求源码路径仍存在；纯外部命令扩展且没有暂存区时仍会执行 apply 命令。
- 开启 `header_steps` 时，头文件内部步骤处理混合行尾（同一文件 CRLF 与 LF
  并存）会把全文统一为 CRLF；纯 LF 或纯 CRLF 文件保持原行尾。

### `[test_project]`

测试工程使用独立编译数据库。标准化的文件同时来自主工程和测试工程时配置它；
standardize 会分别生成/校验两个数据库，合并到主工程 `build_dir` 下的
`compile-db/` 后交给 clang-tidy。支持 qmake 与 CMake，字段与 cxx-ci 的
`[test_project]` 一致；qmake 的旧配置（`build_system = "qmake"` +
`qmake_args`）行为不变。

CMake 测试工程：

```toml
[test_project]
build_system = "cmake"
source_dir = "tests"
build_dir = "build/standardize-tests"
# 可省略：默认 source_dir/CMakeLists.txt
project_file = "tests/CMakeLists.txt"
configure_args = ["-DCMAKE_BUILD_TYPE=Debug", "-DBUILD_TESTING=ON"]
# cmake --build 的参数；多配置生成器用它选择配置
build_args = ["--config", "Debug"]
build = true
```

qmake 测试工程（保持原有写法）：

```toml
[test_project]
build_system = "qmake"
source_dir = "tests"
build_dir = "build/standardize-tests"
project_file = "tests/tests.pro"
qmake_args = []
build = true
```

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `build_system` | `auto` | `auto`/`qmake`/`cmake`；`auto` 先按 `project_file` 文件名判断，未配置时按 `source_dir` 里的 `CMakeLists.txt` 或唯一 `.pro` 检测；两种入口同时存在或都没有时报错 |
| `source_dir` | `.` | 测试源码目录，相对项目根；`project_file` 省略时从这里查找入口 |
| `build_dir` | `build/standardize-tests` | 测试工程构建目录与编译数据库位置，相对项目根 |
| `project_file` | 自动检测 | 构建入口，相对项目根；CMake 必须是 `CMakeLists.txt`，qmake 必须是 `.pro` |
| `configure_args` | `[]` | configure 阶段参数：CMake 追加在 `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON` 之后；qmake 追加在 `qmake_args` 之后、工程文件之前 |
| `qmake_args` | `[]` | 历史字段，仅 qmake；排在 `configure_args` 之前（保留 `-after` 顺序语义） |
| `build_args` | `[]` | build 阶段参数：CMake 原样追加给 `cmake --build`（可直接写 `["--config", "Debug"]`；透传给底层构建工具时自己加 `--`）；qmake 原样传给 `make` |
| `clean_paths` | `[]` | 与 cxx-ci 配置对齐的可选清理路径；standardize 没有 clean 阶段，只校验（必须在项目根内且不能是项目根）而不会删除 |
| `build` | `true` | 生成编译数据库后构建测试工程，生成 moc/rcc 等 clang-tidy 解析所需文件 |

CMake 数据库生成细节：

- 执行 `cmake -S <project_file 所在目录> -B <build_dir>
  -DCMAKE_EXPORT_COMPILE_COMMANDS=ON <configure_args>`；生成前会删除旧测试
  工程 `compile_commands.json`，配置失败时不会静默沿用旧数据库。
- 生成后校验 JSON 可读、条目数非空、每条含 `file` 与
  `command`/`arguments`、路径编码未损坏；失败时明确报错并继续不带测试工程
  数据库，不会把主工程数据库套用到测试文件。
- 兼容多配置生成器：数据库可能落在 `build_dir` 或 `Debug`/`Release`/
  `RelWithDebInfo`/`MinSizeRel` 等配置子目录，`build_dir` 下一级自定义配置
  目录也会查找。Visual Studio 生成器不支持
  `CMAKE_EXPORT_COMPILE_COMMANDS`，会明确报错；请改用 Makefile/Ninja 生成器。
- `build = true` 时执行 `cmake --build <build_dir> --parallel <jobs>
  <build_args>`；`build_args` 原样追加，多配置生成器用
  `build_args = ["--config", "Debug"]` 指定要构建的配置，需要透传给底层
  构建工具时自己写 `--` 前缀。
- 路径按 argv 传递，不经过 shell，工作区路径含空格或中文时不受影响。

测试工程默认使用自己的 debug/test 配置（CMake `CMAKE_BUILD_TYPE` 或
`tests.pro` 中的 `CONFIG += debug`/`QT += testlib`），不复用主工程的 release
编译参数。

