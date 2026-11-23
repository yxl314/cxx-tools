# cxx-standardize

基于 clang-format / clang-tidy 对 C/C++ 文件批量排版与风格处理，生成 unified
diff，确认后应用结果。平台差异见 [Windows 支持](../ci/windows.md)。

## 使用

```bash
cxx-standardize                  # 扫描项目根，生成 diff 与暂存结果
cxx-standardize src include      # 只处理指定路径
cxx-standardize --check          # 只检查：有差异返回 1
cxx-standardize --apply          # 应用暂存结果
cxx-standardize --jobs 8 --exclude third_party src
```

`--apply` 只接受 `--root`、`--config`、`--stage-dir`、`--keep-stage`，带其他
处理参数会报用法错误；`--apply` 与 `--check` 互斥，`--keep-stage` 必须配合
`--apply`。应用时源文件若在暂存后被修改，整体拒绝并列出冲突。

| 参数 | 说明 |
| --- | --- |
| `paths` | 位置参数：要处理的文件或目录，默认项目根 |
| `--root PATH` | 项目根目录，默认当前目录 |
| `-c, --config PATH` | standardize.toml 路径 |
| `--jobs N` | 并行数，默认 4；`0` 使用默认值 |
| `--exclude PATTERN` | 追加忽略路径，可重复 |
| `--build-dir PATH` | compile_commands.json 目录 |
| `--diff PATH` | diff 输出路径 |
| `--stage-dir PATH` | 暂存目录 |
| `--clang-format PATH` | clang-format 可执行文件 |
| `--clang-tidy PATH` | clang-tidy 可执行文件（覆盖配置里的候选列表） |
| `--cmake PATH` | cmake 可执行文件 |
| `--no-tidy` | 只做排版 |
| `--no-format` | 只做 clang-tidy |
| `--check` | 存在差异时返回 1 |
| `--apply` | 应用暂存结果 |
| `--keep-stage` | apply 后保留暂存区 |
| `--version` | 打印版本号 |

`--build-dir`、`--diff`、`--stage-dir`、`--clang-format`、`--clang-tidy`、
`--cmake` 覆盖配置文件中的对应值；路径类相对 `--root` 解析。

## 配置

`standardize.toml` 可以完全不写。默认：扫描项目根（`paths = ["."]`）；使用
PATH 中的 clang-format/clang-tidy；读取项目根 `.clang-format`/`.clang-tidy`；
需要时自动准备 compile_commands.json。只允许 `[standardize]` 顶层表，未知键
报错。配置文件使用内置的 TOML 子集解析器：支持表（点分/嵌套表名，点号两侧
允许空白，支持带引号的键）、点分键、双引号与单引号字符串（含转义）、布尔、
整数（十进制/十六进制/八进制/二进制，可用下划线分隔）、浮点（含 inf/nan）、
数组（可跨行）和行内表；不支持日期时间、多行字符串和数组表（`[[x]]`）。
支持范围内的写法按 TOML 1.0 严格校验：重复键、重复表头、用表头扩展行内表、
行内表尾逗号、整数前导零等一律报错，错误信息带行号；行内表必须写在同一行。
配置文件为 UTF-8 编码，允许带 BOM。全部字段可选：

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `paths` | `["."]` | 处理路径，相对项目根 |
| `exclude` | `[]` | 忽略路径：目录名、相对路径或 glob |
| `jobs` | `4` | 并行数 |
| `build_dir` | `build/standardize` | 自动生成 compile DB 的位置 |
| `diff` | `standardize.diff` | diff 输出 |
| `stage_dir` | `.standardize` | 暂存区，必须在项目根内 |
| `clang_format` | `clang-format` | 命令名或路径 |
| `clang_tidy` | `clang-tidy` | 命令名、路径或候选数组 |
| `clang_format_config` | 不设置 | 显式 `.clang-format` 路径，相对项目根且必须存在 |
| `clang_tidy_config` | 不设置 | 显式 `.clang-tidy` 路径，相对项目根且必须存在 |
| `tidy_extra_args` | `[]` | 追加给 clang-tidy 的参数 |
| `cmake` | `cmake` | 自动生成 DB 用 |
| `qmake` | `qmake` | 自动生成 DB 用；Windows 候选链见 Windows 文档 |
| `cmake_args` | `[]` | 追加给 cmake 的参数 |
| `qmake_args` | `[]` | 追加给 qmake 的参数，插在工程文件前面 |
| `compiledb` | `compiledb` | 自动生成 DB 用 |
| `bear` | `bear` | 自动生成 DB 用 |
| `make` | `make` | 自动生成 DB 用 |
| `project_file` | 自动查找 | qmake `.pro` 文件 |
| `auto_compile_commands` | `true` | 是否允许自动生成 DB |
| `tidy` | `true` | 是否运行 clang-tidy |
| `format` | `true` | 是否运行 clang-format |
| `tidy_apply` | `true` | tidy 修正是否进入可应用暂存 |
| `extensions` | `[]` | 有序扩展列表 |

`clang_tidy` 字符串表示单个命令；数组表示按序用 `shutil.which` 探测 PATH，第一
个存在的生效，全部不存在时报错并列出已试候选。配置 `clang_format_config` 时
clang-format 使用 `-style=file:<path>`；配置 `clang_tidy_config` 时 clang-tidy
使用 `--config-file=<path>`。未显式配置时从项目根/源文件就近查找
`.clang-format`/`.clang-tidy`，缺失时对应步骤告警并关闭。

### extends 配置继承

```toml
[standardize]
extends = "tools/standardize-base.toml"
jobs = 8
```

- 相对包含该键的配置文件所在目录解析；可写数组，按顺序合并，后者覆盖前者，
  子覆盖父。
- 浅合并：标量、数组、`extensions` 整体覆盖，不拼接。
- 继承深度上限 8 层；循环引用报错并列出链路。
- 每层文件都要求只有 `[standardize]` 表并校验未知键；路径字段统一相对项目根。

## 流水线

```text
clang-tidy -> clang-format -> 内置扩展 -> 外部命令扩展
```

- clang-format 从 stdin 读取，`--assume-filename` 定位配置；最多 3 轮收敛。
- clang-tidy 用 `--export-fixes` 导出 fixit，只把属于当前文件的 replacement 应用到
  内存；源文件在 apply 前不写入，也不修改被 include 的第三方/Qt 头文件。
- 内置扩展只处理 `.h`/`.hpp`，按 `extensions` 列表顺序执行：
  - `order_header_sections`：重排最外层 class/struct 的成员区，含条件编译的类
    跳过，输出 `classes`/`skipped` 统计；会改变成员顺序，可能影响 ABI。
  - `align_comments`：对齐成员行尾注释、预处理行尾注释与 Doxygen 注释；默认
    `tab_width = 4, use_tabs = false`；必须位于所有内置扩展最后；结果可能不满
    足单独的 `clang-format --dry-run`，以组合结果为准。
- 外部命令扩展项：`{ name, check, apply, timeout_sec = 300 }`；`check`/`apply`
  为非空 argv 数组，不经过 shell，cwd 为项目根。`check` 不得修改文件；`apply` 在
  应用内置结果后执行；`check` 退出码 1 表示有差异（`--check` 下计失败），其他
  非 0 视为执行错误。

## compile_commands.json

查找顺序：`build_dir`、项目根、`build/`、`build/ci/`。找不到且
`auto_compile_commands = true` 时：

- CMake：执行 `cmake -S <root> -B <build_dir>
  -DCMAKE_EXPORT_COMPILE_COMMANDS=ON [cmake_args]`（需要 CMake 3.13+）。
- qmake：先执行 `qmake [qmake_args] <project_file>`，再依次尝试：
  1. `compiledb -n make`；
  2. 内置原生解析：`make -n -B` 输出按 UTF-8 解析生成数据库（Windows 上
     按 Windows 命令行规则拆分引号与反斜杠路径）；
  3. `bear -- make`（会真实构建一次）。
- 都不适用：告警后继续，clang-tidy 使用默认编译参数。

生成或找到数据库后校验：JSON 可读、条目 `file` 存在、`-I`/`-isystem` 目录
存在、路径与命令无 latin-1 乱码特征（C1 控制字符 U+0080..U+009F、连续出现的
U+00A0..U+00BF 续字节、U+00C2/U+00C3 后跟高位字符、U+FFFD；合法的重音字符如
`café` 与中文路径不误判）。缺失文件/目录只告警；发现乱码时提示"编译数据库疑似
编码损坏，请改用原生解析生成"，并回退到内置原生解析（CMake 工程退回重新
configure）。`auto_compile_commands = false` 时不自动重新生成。

已有数据库与 `.pro`/`CMakeLists.txt`/待处理源文件比较 mtime：过期时打印
`WARNING: compile database may be stale` 与建议命令；`auto_compile_commands =
true` 时自动重新生成（不改写外部数据库），`false` 时只告警。

### 交给 clang-tidy 前的清洗

- 剔除 clang 不认的 GCC 参数（`-fno-keep-inline-dllexport`、`-mthreads`、`-Wa,*`）。
- 保守剔除 qmake `precompile_header` 生成的 `-include <TARGET>`：值指向 `.gch`、
  同级存在 `<值>.gch`，或值不存在且基名无扩展名时判定为 PCH；存在的真实头文件保留。
- 需要清洗时在数据库目录生成 `clang-tidy-db/compile_commands.json` 副本。

工作区路径含非 ASCII 字符时优先让工具自动生成数据库：外部 compiledb 按非 UTF-8
解码 make 输出会生成乱码路径；外部预生成数据库时请自行按 UTF-8 解析
`make -n -B` 输出。

## 分阶段暂存与 tidy_apply

`--apply` 使用 `<stage_dir>/stage/<相对路径>` 与 `meta.json`（含内容 hash）。
`tidy_apply = false` 时 tidy 修正只进 diff/报告，不进入可应用暂存；format 与
扩展仍可 apply。只被 tidy 修改的文件进入 `meta.json` 的 `report_only`，
`--apply` 不写回并提示 "report-only changes not applied"。`meta.json` 的
`stages` 记录 tidy/format/extensions 各自的 `changed`、`before_sha256`、
`after_sha256`、`applied`。apply 前校验源文件原始 hash 与暂存内容 hash，任一
冲突整体拒绝；暂存内容被篡改或上次运行有失败文件也拒绝。

## 忽略与禁改区

- `exclude`：目录名匹配任意层级同名目录；相对路径匹配该路径及其下内容；glob 匹配。
- 扫描不跟随符号链接；固定排除 `build_dir`、`stage_dir`、`.git`、`.svn`、`.hg`。
- clang-tidy 侧用 `.clang-tidy` 的 `HeaderFilterRegex`/`SystemHeaders` 限制报告范围。
- 不支持按代码行范围禁改；用 `// clang-format off/on` 或 `NOLINT`。

## clang-tidy 版本与框架兼容

`clang_tidy = ["clang-tidy-17", "clang-tidy"]` 按序探测。tidy 失败的错误集中在
项目外系统/框架头文件（项目外 error 严格多于项目内）时，额外打印定向建议，提示
固定较低版本 clang-tidy；项目内源码错误不触发该提示。

| clang-tidy | 框架 | 结果 |
| --- | --- | --- |
| >= 16（含 21） | Qt 5.6 | 不兼容：QFlags/Q_DECLARE_FLAGS 宏展开失败，应固定 < 16 |
| 21 | Qt 6.12 | 正常 |
| 其他 | — | 未验证 |

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 无需修改；非 `--check` 模式生成 diff 也返回 0 |
| 1 | `--check` 发现差异（含扩展 check 退出码 1） |
| 2 | 工具、配置、文件处理或扩展执行失败 |
| 130 | 用户中断 |

## 限制

- 不提供按阶段选择 apply 的参数；用 `tidy_apply` 与 `--no-tidy`/`--no-format` 组合。
- `order_header_sections` 为文本启发式，公共头文件启用前需人工确认 ABI 影响。
- `align_comments` 的结果可能不满足单独的 `clang-format --dry-run`。
- `--apply` 只使用暂存区，不要求源码路径仍存在。
- 内置扩展处理混合行尾（同一文件 CRLF 与 LF 并存）时会把全文统一为 CRLF；
  纯 LF 或纯 CRLF 文件保持原行尾。
