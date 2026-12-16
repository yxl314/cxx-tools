# cxx-standardize 使用参考

平台差异见 [Windows 支持](windows.md)。配置文件为 TOML（由标准库
`tomllib` 解析；格式说明见[仓库根 README](../../README.md)）。

## 命令行

```text
cxx-standardize [options] [paths ...]
```

| 参数 | 说明 |
| --- | --- |
| `paths` | 位置参数：要处理的文件或目录，默认项目根 |
| `-c, --config PATH` | `standardize.toml` 路径 |
| `--check` | 存在差异时返回 1；重新生成 diff 与暂存，但不写源文件 |
| `--apply` | 应用暂存结果；与 `--rename` 连用时表示写入改名结果 |
| `--rename` | 按 `.clang-tidy` 修复命名违规（见"改名模式"） |
| `--keep-stage` | apply 后保留暂存区 |
| `--version` | 打印版本 |

普通模式下 `--apply` 只接受 `--config`、`--keep-stage`；`--apply` 与
`--check` 互斥，`--keep-stage` 必须配合 `--apply`。`--rename` 不接受位置路径、
`--check` 与 `--keep-stage`（只读运行本身就以退出码 1 表示"有改名"）；
不带 `--apply` 时是只读的 dry run。应用时源文件若在暂存后被修改，整体
拒绝并列出冲突。除位置参数 `paths`、`--config` 与三个动作开关外，
所有行为参数（并行度、排除、构建目录、diff/暂存路径、工具、tidy/format
开关）都只来自 `standardize.toml`。

## 配置

`standardize.toml` 可以完全不写。配置文件的位置不参与项目路径解析；项目根由
主配置的 `[project].root` 指定（相对配置文件目录），未配置时取当前目录。
唯一的例外是 `[standardize].extends`：父配置按包含该键的配置文件目录解析
（见下文"extends 配置继承"）。默认：扫描项目根（`paths = ["."]`），使用
PATH 中的 clang-format/clang-tidy，读取项目根 `.clang-format`/`.clang-tidy`，
需要时自动准备 `compile_commands.json`。允许 `[project]`（仅 `root`）、
`[standardize]` 与可选的 `[test_project]` 三个顶层表，未知键报错。
`[standardize]` 全部字段可选：

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `paths` | `["."]` | 处理路径，相对项目根 |
| `exclude` | `[]` | 忽略路径：目录名、相对路径或 glob |
| `jobs` | `4` | 并行数，必须是大于等于 1 的整数 |
| `build_dir` | `build/standardize` | 自动生成编译数据库的位置 |
| `diff` | `standardize.diff` | diff 输出；已有目标只允许是空文件或本工具上一次写出的 diff（首行为 `--- a/`/`diff --git`，正常重跑可覆盖），且解析符号链接后必须位于项目根内；源码/配置/普通文档等已有文件一律按配置错误拒绝 |
| `stage_dir` | `.standardize` | 工具独占的暂存区，必须在项目根内；运行开始会清空，不得等于/包含被处理的 `paths`、`build_dir`，也不得包含 `diff` |
| `clang_format` | `clang-format` | 命令名或路径 |
| `clang_tidy` | `clang-tidy` | 命令名、路径或候选数组 |
| `clang_format_config` | 不设置 | 显式 `.clang-format` 路径，相对项目根且必须存在 |
| `clang_tidy_config` | 不设置 | 显式 `.clang-tidy` 路径，相对项目根且必须存在 |
| `tidy_extra_args` | `[]` | 追加给 clang-tidy 的只读参数；写回参数（`--fix*`/`-fix*`/`--export-fixes*`）会被拒绝，修复只经暂存区由 `--apply` 写回 |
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
| `rename_swaps` | `[]` | 改名模式的 kind 声明与前缀迁移，`[kind, 旧前缀, 新前缀]` 数组；旧前缀 == 新前缀表示"仅启用该 kind、不迁移前缀"（含两者都为空，用于纯大小写/后缀规则） |
| `rename_compile` | `[]` | 改名模式的编译判卷命令（argv，不经 shell） |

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
- **include 有硬顺序依赖时用 `// clang-format off/on` 锁住**。clang-format 只按
  `.clang-format` 的 `SortIncludes`/`IncludeBlocks` 排序，不知道某些平台头必须
  先于另一些（典型是 Windows SDK：`windows.h` 要在 `sddl.h`/`shellapi.h` 之前，
  否则 `WINADVAPI` 一类的宏还没定义就展开函数声明）。`IncludeBlocks: Regroup`
  会把它们并进同一个字母序块，把依赖顺序打散。这类文件常常不在本平台的编译
  数据库里，format 与 tidy 都不会报错，四个 Linux 门禁也照不出来——只有交叉
  编译才会炸。工具不猜平台头之间的依赖，保护区间由项目自己声明。
- clang-tidy 分两步执行：先对每个文件 `--export-fixes` 只读导出 fixit，再
  把**全部 TU** 的 fix YAML 交给官方 `clang-apply-replacements` 对目标文件的
  临时副本做一次全局合并（冲突由官方工具检测、报错即整体失败）。
  - fixit 可能跨文件：一条命名诊断会同时包含头文件里的声明与各 TU 里的使用
    点。合并阶段按**诊断组**整体应用——同一诊断的替换要么全部落地，要么全部
    丢弃，不会只改当前文件那半边（声明改了、使用点没改会写出不可编译的工程）。
  - 合并阶段以 `--header-filter=.*` 运行 clang-tidy（用户放在
    `tidy_extra_args` 里的 `--header-filter` 仍可覆盖）：TU 里项目头文件的
    诊断不再被默认 header-filter 抑制，跨文件命名修复才有完整的 fixit。
  - 目标文件的判定按项目根与排除规则收敛：项目根内、不在 build/stage/diff
    与 `exclude` 里的普通文件才会被写；诊断组里任一替换落在项目外/系统头
    文件/生成目录/不存在的路径时，整组丢弃并打印 `warning: skipped N tidy
    fix group(s) ...`，项目内那半边也不会被改。项目根内但不在本次 `paths`
    里的目标文件会被一并改写（stdout 会列出 `tidy cross-file: ...`），保证
    声明与使用点一致。
  - 合并结果与普通文件一样进入暂存区、写进 diff；`--apply` 仍是两阶段原子
    写回，写失败会回滚并让 apply 失败。插入的多行文本跟随源文件行尾（CRLF
    文件不会出现裸 LF 行）。
  - 与 clang-tidy 同目录的 `clang-apply-replacements`（含版本后缀）会被优先
    使用，否则到 PATH 里查找，缺失时报错。
  - clang-tidy 以非零退出码结束不一定是失败：项目 `.clang-tidy` 开启
    `WarningsAsErrors` 时普通告警也会让返回码非 0（补丁仍有效）。只有超时、
    无法执行、或输出含解析失败标记（`Error while processing` /
    `clang-diagnostic-error` 等）才判失败；判定与改名模式的导出共用同一份
    实现。
- 两个头文件内部步骤默认关闭，需显式设置 `header_steps = true`：
  - 只有 `header_steps = true` 且 `format = true` 时才执行；静态配置里
    `header_steps = true` 与 `format = false` 并存会按配置错误拒绝。运行时
    因缺少 `.clang-format` 禁用 format 时，内部步骤仍整体跳过并给出警告。
    只处理 `.h`/`.hpp`。
  - 它们是流水线的最后两步：`order_header_sections` 重排最外层
    class/struct 的成员区（含条件编译的类跳过），重排后再跑一次
    clang-format 归一化（该归一化属于重排的必要环节），最后
    `align_comments` 对齐注释；`align_comments` 之后不运行 formatter。
  - `order_header_sections` 输出 `classes`/`skipped` 统计，会改变成员顺序，
    可能影响 ABI；公共库等对 ABI 敏感的头文件启用前应人工确认。
  - 重排按声明单元整块移动，附在成员声明末尾的跨行块注释（行尾 `/* ...`）
    与独立块注释都随所属单元移动；访问标签只在**代码区**识别，注释/行注释/
    原始字符串里恰好一行的 `public:`/`private:` 不会被当成访问标签。
  - 写回前还有一道自检：块注释**内容**多重集合、代码区 token 多重集合必须
    与原文一致，且花括号/圆括号/方括号局部配平；任一不满足时整个类保持原样
    并计入 `skipped`，宁可不重排也不写出不可编译的头文件（只看注释开启/
    关闭次数发现不了"代码被搬进注释"这类配对错位）。
  - `align_comments` 对齐成员行尾注释与 Doxygen 注释；预处理指令的行尾注释
    只归一化为一个空格，不参与列对齐。固定 `tab_width = 4, use_tabs = false`，
    不读取配置。它只对齐注释文字，不改变注释结构与代码：原始字符串等字面量
    内部以 `///` 开头的行不是注释（整行保持原样），块注释里的标签续行仍用
    `*` 前缀重建，不会被改写成 `///`。
  - 成员行尾注释只有一方负责：按 clang-format 实际生效配置（未显式配置
    `clang_format_config` 时执行 `clang-format --dump-config`，由 clang-format
    自己的查找规则读项目根**及上溯目录**的 `.clang-format`，monorepo 里配置在
    项目根之上同样生效）判断 `AlignTrailingComments`，开启时交给 formatter，
    否则由 `align_comments` 负责；`ColumnLimit` 取自实际生效配置，用于尽量
    保证对齐结果不会被下一次 formatter 折行。注意显式配置
    `clang_format_config` 时只读该文件本身：文件里没写 `ColumnLimit` 就按
    "不限制列宽"处理，不会去解析 `BasedOnStyle` 的默认列宽——这种配置下
    对齐结果仍可能被单独运行的 clang-format 折行（见"限制"节）。
    clang-format 不可执行/执行失败/输出无法解析时降级读项目根 `.clang-format`
    （不向上查找），仍无配置则退回默认值 `(不限制列宽, 不接管行尾注释对齐)`。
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
暂存内容被篡改或上次运行有失败文件也拒绝。写回采用两阶段提交：先为全部文件
准备好同目录临时文件（此阶段失败不触碰任何源文件），全部就绪后统一
`os.replace`；提交阶段极少数失败会按已替换文件逆序用应用前的原始字节回滚，
不会留下"一部分文件已改、一部分没改"的半应用状态。Windows 上目标源文件带
只读属性时，写回前会先清只读位再替换（POSIX 只看目录权限，不需要）。

本次运行没有发现任何源文件时也会写一份空 `meta.json`（并清空 diff），因此
随后执行 `--apply` 按"无改动"退出 0，而不是报 `no staged result`。

运行互斥：`run`（含 `--check`）、`--apply` 与 `--rename`（含其 `--apply`）都会
在项目根加非阻塞独占锁 `.cxx-standardize.lock`（文件内写持锁进程 PID，进程退出
自动释放）。同一项目的第二个实例拿不到锁时按配置/运行环境错误退出 2，并提示
等待另一个实例结束；
否则两个实例会互相清空/覆盖暂存区与 diff，留下 `meta.json` 与暂存内容对不上
的混合暂存区。锁文件不放在 `stage_dir` 内：运行开始与 `--apply` 收尾都会清空
暂存区，锁文件会被一并删除而导致互斥失效。

`stage_dir` 是工具自己的产物目录：运行开始清空前会先确认目录里**每一项**
都是工具产物（`meta.json`、`stage/` 子目录、`rename-backup/`、
`rename-compile.log`、`rename-repairs.log`），或目录为空。若指向含源码/构建产物/任何用户文件的已有目录，工具报配置错误退出 2
而不是递归删除；判定与 `os.listdir` 的顺序无关（不能先看到标记就接受）。

## 改名模式（`--rename`）

按项目 `.clang-tidy`（配置了 `clang_tidy_config` 时按该文件，与普通流水线
同一份规则）的 `readability-identifier-naming` 修复命名：每个 TU
只读导出 fix-it，全树合并后按 kind 分轮写入，每轮先过编译门禁，全部完成后
再做重检与幂等判卷；任一步失败回滚。`--rename` 是独立模式，不使用普通模式的
`stage/`、`meta.json` 暂存结果，与普通 `--apply` 的暂存语义无关；但 `--apply`
时改名备份与编译/修复日志仍写进同一个 `stage_dir`（`rename-backup/`、
`rename-compile.log`、`rename-repairs.log`）。

| 开关 | 行为 |
| --- | --- |
| `--rename` | 只读：报告替换与未覆盖文件，写 `rename.diff`，有改动返回 1 |
| `--rename --apply` | 写源文件 → 编译 → 重检 → 幂等检查，失败回滚 |

`rename.diff` 与普通模式共用同一份写盘护栏：已存在的同名用户文件不会被
无条件截断。判卷重检与导出使用同一份 clang-tidy 规则（配置了
`clang_tidy_config` 时判卷同样显式传 `--config-file`）。

流程：

0. 前置：编译数据库可用、`clang-tidy --dump-config` 可用、项目配置里确实有
   命名规则；标记前缀 `__cxx_rn_` 不能已经出现在源码里。
1. 作用域：编译数据库里落在 `paths` 内、且未被 `exclude` 排除的 TU；头文件
   由 `--header-filter`（按 `paths` 生成的正则）纳入；没有被任何 TU 包含的
   源文件只报告、不改名。
2. 派生配置：对每个 TU 目录取 `clang-tidy --dump-config` 的生效配置，把
   `rename_swaps` 声明的 kind 的 `Prefix` 换成标记
   `__cxx_rn_<Kind>_`，其余选项（大小写、后缀、忽略规则）原样保留。
   **应用时按 `rename_swaps` 的书写顺序分 kind 逐轮执行**：每一轮只导出、
   合并、应用当前 kind，然后编译判卷；这样同名成员与参数（`key` →
   `t_key` / `a_key`）不会在同一轮的终名映射里互相干扰。旧前缀 == 新前缀的
   声明（含 `["Function", "", ""]`）同样进入标记轮次，但终名前缀不变，只让该
   kind 的其它规则（大小写、后缀等）落地。
3. 导出：`clang-tidy --config-file=... --header-filter=... --export-fixes=...
   -p <build> <TU>`，并行度复用 `jobs`；任一 TU 解析失败即整体失败（该 TU
   的引用点没有补丁，继续做就是半截改名）。
4. 合并：解析单行 fix YAML，按 `(文件, 偏移, 长度)` 去重，同点不同文本即拒跑；
   偏移是**字节**偏移。一个符号的诊断组里只要有一个替换落在作用域外
   （如 `#include "../external/x.h"` 这类组件头），整组丢弃并计数；生成
   目录里的替换按条丢弃；旧名以下划线开头的符号也整组跳过（clang-tidy 17
   加前缀时会把前导下划线当旧前缀剥掉，`_groupInfo_vector` 与
   `v_groupInfo_vector` 会撞名）。编译数据库里的相对 `-I` 与 `file` 会先按
   条目 `directory` 绝对化；fix 里的相对路径（qmake 工程的
   `../data/Foo.cpp`）按**产生该 fix 的 TU 的编译目录**解析——按数据库目录
   解析会把工程内头文件误判成越界，整组替换被丢。
5. 终名：`标记 + 旧前缀 + 剩余` → `新前缀 + 剩余`；名字本身没有旧前缀时
   只去标记；名字已经带新前缀时保持不变（保证幂等）；终名等于原名的替换丢弃。
6. 残留扫描：clang-tidy 的 fix-it 写不进宏展开，也不会补类外定义，所以还要
   处理 `#define` 体（含反斜杠续行，跳过宏参数）、`#ifdef` / `defined()` /
   `#if` 里的宏名，以及限定名 `Class::name`。头文件里定义的宏在部分 TU 里
   只报定义、不给使用点 fix-it（同一头文件在不同 TU 表现不一致），因此宏名
   还会按 token 扫一遍全文件代码区（跳过字符串与注释），把使用点补齐。代码区里 clang-tidy 漏掉的隐式
   成员调用（如 `is_active()`）由编译器报错的行列号定点补齐。**新名以改名
   计划为准**：该旧名在当前轮只有一种终名时直接用它（编译器建议只用于
   定位，GCC 可能建议一个拼写相近但未被计划选中的名字）；成员缺失类报错
   按成员终名修；同一轮里旧名有多种终名时，只接受"建议名属于终名集合"或
   成员上下文能判定的情况，判不了就记入未修复清单，不猜。
7. 判卷：先编译（改过头文件后 `build/` 里的 moc/autogen 是旧的，直接重检会把
   生成文件过期误报成源码错误）。编译命令是 make 系（`make`/`gmake`/
   `mingw32-make`，含 `.exe`/`.cmd`/`.bat` 后缀的完整路径）时，修补轮
   自动加 `-k`；`nmake`/`jom`（jom 是 nmake 兼容克隆）自动加 `/K`——都是
   一次收齐报错，最多 50 轮（某轮一条修复都应用不了时立即失败，不再空转）；
   完整输出落到 `<stage>/rename-compile.log`，每轮接受/跳过/拒绝的修复明细
   落到 `<stage>/rename-repairs.log`。行列号按 **GCC 显示列**（Tab 展开、
   CJK 双宽）换算成字节偏移，同一行有多个同名标识符时按显示列精确选择；
   换算不出唯一位置时宁可跳过并记录，不按"最近列"盲改；限定访问
   （`obj.Print->x`）与括号包住的基底（`foo(Print)->x`）不属于计划能判定
   的同一符号，直接跳过并写入修复日志。
   然后按**文件身份**过滤后重检 0 违规（`--header-filter` 匹配的是原始拼写，
   `../../public/x.h` 可能字符串前缀命中；大小写变体拼写按同一文件处理），
   最后二次导出 0 替换。失败时按内存中的原始内容只回滚本次实际写过的文件
   （写前检测到外部修改的文件不写，也不会被回滚覆盖），并尽力重建一次，
   让生成文件与恢复后的源码一致。

`rename_swaps` 的 kind 就是 CheckOption 的前缀名（`Member`、`LocalVariable`、
`Parameter`、`StaticVariable`、`GlobalConstant`、`MacroDefinition` 等），新
前缀为空串表示去掉旧前缀。去/换前缀无法从 `.clang-tidy` 反推：没有前缀约束
时 clang-tidy 根本不报，必须显式声明。

旧前缀与新前缀**允许相同**（含两者都为空串），语义是"仅启用该 kind、不迁移
前缀"：例如 `.clang-tidy` 只有 `FunctionCase: CamelCase` 时，
`rename_swaps = [["Function", "", ""]]` 让 `Function` 走标记轮次、按大小写
规则改名而前缀不变；`["Member", "t_", "t_"]` 同理。该声明不是必需的——apply
会给"导出结果里出现、但未声明"的 kind 追加轮次（原始配置直落终名）；显式
声明只是固定它在其它未声明 kind 之前的轮次顺序。

`rename_compile` 是编译判卷命令（argv 数组，不经过 shell），`--rename --apply`
未配置时拒绝执行。

## 忽略与禁改区

- `exclude`：普通名称匹配任意层级同名目录或文件；含 `/` 的相对路径匹配该
  路径及其下内容；带前导/尾随 `/` 的模式也按路径处理（`build/` 只匹配根下
  `build`，不退化成任意层级的同名目录）；glob（`*`、`?`、`[…]`）匹配相对
  路径并覆盖其下内容；绝对路径匹配自身及子树。
- 扫描不跟随符号链接；固定排除 `build_dir`、`stage_dir`、配置了
  `[test_project]` 时的测试工程 `build_dir`，以及任意层级的 `.git`、
  `.svn`、`.hg` 元数据目录。测试工程构建目录（默认 `<主 build_dir>-tests`）
  不在主 `build_dir` 之下，其中的 moc/rcc 等生成源文件不会被当源码处理。
- clang-tidy 侧用 `.clang-tidy` 的 `HeaderFilterRegex`/`SystemHeaders` 限制报告范围。
- 不支持按代码行范围禁改；用 `// clang-format off/on` 或 `NOLINT`。

## clang-tidy 版本与框架兼容

`clang_tidy = ["clang-tidy-17", "clang-tidy"]` 按序探测。tidy 失败的错误集中在
项目外系统/框架头文件（项目外 error 严格多于项目内）时，额外打印定向建议，
提示固定较低版本 clang-tidy；项目内源码错误不触发该提示。

clang-tidy ≥ 16 对 Qt 5.6 的 `QFlags`/`Q_DECLARE_FLAGS` 宏展开报错，应固定
< 16 或实测可用版本；Qt 6.12 用 clang-tidy 21 正常。

## 测试工程（`[test_project]`）

测试工程使用独立编译数据库。标准化的文件同时来自主工程和测试工程时配置它；
standardize 会分别生成/校验两个数据库，合并到主工程 `build_dir` 下的
`compile-db/` 后交给 clang-tidy。支持 qmake 与 CMake；字段、默认值、路径
解析与校验与 cxx-ci 共用公共实现（`cxx_tools.common.test_project`），因此
同一份 `[test_project]` 配置在两个工具中含义一致。

standardize 不构建、不运行测试本身：该表只用于准备测试文件的编译数据库，
`build = true` 时额外构建测试工程以生成 moc/rcc 等 clang-tidy 解析所需文件。

所有路径相对 `[project].root`，且 `source_dir`、`build_dir`、`project_file`、
`clean_paths` 必须位于项目根内并在配置加载阶段校验；`configure_args` 在
qmake/CMake 下含义相同，qmake 参数也写在这里（没有 `qmake_args`）。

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

qmake 测试工程：

```toml
[test_project]
build_system = "qmake"
source_dir = "tests"
build_dir = "build/standardize-tests"
project_file = "tests/tests.pro"
configure_args = ["-after", "CONFIG-=precompile_header"]
build = true
```

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `build_system` | `auto` | `auto`/`qmake`/`cmake`；`auto` 先按 `project_file` 文件名判断，未配置时按 `source_dir` 里的 `CMakeLists.txt` 或唯一 `.pro` 检测；两种入口同时存在或都没有时报错 |
| `source_dir` | `tests` | 测试源码目录，相对项目根且必须在根内；`project_file` 省略时从这里查找入口 |
| `build_dir` | `<主 build_dir>-tests` | 测试工程构建目录与编译数据库位置，相对项目根且必须在根内；不能等于项目根、测试源码目录、主构建目录或 `[standardize].paths` 里的源码目录（与 cxx-ci 禁止占用主源码目录的规则对齐） |
| `project_file` | 自动检测 | 构建入口，相对项目根且必须在根内；CMake 必须是 `CMakeLists.txt`，qmake 必须是 `.pro` |
| `configure_args` | `[]` | configure 阶段参数：CMake 追加在 `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON` 之后；qmake 排在工程文件之前 |
| `build_args` | `[]` | build 阶段参数：CMake 原样追加给 `cmake --build`（可直接写 `["--config", "Debug"]`；透传给底层构建工具时自己加 `--`）；qmake 原样传给 `make`。不继承 `[standardize]` 的主工程参数 |
| `clean_paths` | `[]` | 与 cxx-ci 共用校验（项目根内、不能是项目根、不能指向 `.git`）；standardize 没有 clean 阶段，只校验而不会删除 |
| `build` | `true` | standardize 私有开关：生成编译数据库后构建测试工程，生成 moc/rcc 等 clang-tidy 解析所需文件 |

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

测试工程不复用主工程的构建参数：CMake 测试工程需要自己在 `configure_args`
里传 `-DCMAKE_BUILD_TYPE=Debug`（或项目实际使用的配置）等参数；qmake 测试
工程由 `tests.pro` 里的 `CONFIG += debug`/`QT += testlib` 等决定。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 无需修改；非 `--check` 模式生成 diff 也返回 0 |
| 1 | `--check` 发现差异（含扩展 check 退出码 1） |
| 2 | 工具、配置、文件处理或扩展执行失败；同一项目已有实例在运行（项目锁被占用）|
| 130 | 用户中断 |

## 改名模式的限制

- 需要 clang-tidy 支持 `--dump-config`（17 及以上）；能力探测失败即拒绝执行。
- 同一个 kind 同时"换前缀"和"改大小写"时，clang-tidy 会把旧前缀并入大小写
  转换后的名字（`m_input_path` + `t_` + camelBack → `t_mInputPath`），标记
  无法干净剥离；建议分两轮，或把大小写规则留给下一轮。
- 编译数据库之外的文件、没有被任何 TU 包含的头文件不进导出计划，只进
  "未覆盖"报告；但 apply 的编译门禁按编译器报错定点修复时目标不限于覆盖
  文件，所以这些文件仍可能被补改——dry-run 会对仍含旧名 token 的未覆盖文件
  打印 `may require N repair edit(s) after apply` 提示。
- 计划本身也可能有缺口：clang-tidy 的 fix-it 不覆盖所有引用形状（限定名
  声明 `detail::Old *p;`、宏体里的用法都可能没有 fix-it），文件在编译数据库
  内也可能漏改。dry-run 因此对**每个作用域文件**取"计划落地后"的文本再扫一遍
  旧名 token（注释与字面量不计），报不上的打印 `not in plan: <file> (N)`：
  能编译到的由编译门禁补改，编译不到的必须人工处理。没有这行提示时 dry-run
  等于承诺"计划就是全部改动"，而 singleproc 的实测结论是它不是。
- 按名反射（Qt `Q_PROPERTY`、`.ui`、字符串查名）不在编译判卷范围内，需要
  `IgnoredRegexp` 或人工确认。
- 公共头文件里的类名/枚举/成员改名会改变 ABI。

## 限制

- 不提供按阶段选择 apply 的参数；用 `tidy_apply` 与配置中的 `tidy`/`format`
  组合。
- `order_header_sections` 为文本启发式：公共库等对 ABI 敏感的头文件在开启
  `header_steps = true` 前需要评估（默认关闭，见"流水线"）。无法可靠切分的
  类（写回前自检不通过）会被跳过并计入 `skipped`，不会写出损坏的头文件。
- `align_comments` 的结果可能不满足单独的 `clang-format --dry-run`：
  对齐按取到的 `ColumnLimit` 约束，但显式 `clang_format_config` 未写
  `ColumnLimit` 时按不限宽处理，可能比 `BasedOnStyle` 的默认列宽更长。
- `--apply` 使用已有暂存区，不要求源码路径仍存在；纯外部命令扩展且没有暂存区时仍会执行 apply 命令。
- tidy 的跨文件合并会改写 `paths` 之外但项目根内的目标文件（stdout 会列出
  `tidy cross-file: ...`）；需要严格控制改写范围时，把相关文件纳入 `paths`
  或加进 `exclude`（被排除的目标会让整条诊断组丢弃并告警）。命名规则的全
  链路改名仍推荐用 `--rename`（显式 header-filter、按 kind 分轮 + 编译判卷）。
- 大小写不敏感文件系统（macOS APFS/HFS+、Windows NTFS）上，源文件发现、
  tidy 跨文件合并目标、改名作用域都按**文件身份 `(st_dev, st_ino)`** 去重，
  同一文件的不同大小写拼写（以及硬链接）只处理一次。`st_ino == 0`
  （少数网络共享/瘦文件系统）时退回 `normcase(realpath)` 路径键：这类文件
  系统上若同一文件用了不同大小写拼写，仍可能被重复处理，保持路径拼写一致
  即可规避。
- 行尾归一由 **format 步骤（clang-format）** 完成，与 `header_steps` 无关：
  混合行尾（同一文件 CRLF 与 LF 并存）文件按**首行**行尾归一——首行 LF
  则全文 LF、首行 CRLF 则全文 CRLF；纯 CR（老 Mac）文件按 CRLF 处理。
  纯 LF 或纯 CRLF 文件保持原行尾。tidy 插入的多行文本跟随源文件行尾；不
  开启 format 时 tidy 不额外改行尾。
