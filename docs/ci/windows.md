# Windows 支持

## 要求

- 原生 CPython 3.11+，不需要 POSIX shell。
- 项目所需的 CMake 或 qmake、编译器、make。
- CMake 项目：CMake ≥ 3.12（build 阶段默认使用 `cmake --build --parallel`）。
- **NMake Makefiles 生成器 / `[tools] make = "nmake"`**：必须在 Visual Studio
  开发环境里运行（Developer Command Prompt，或先执行 `vcvars64.bat`），
  否则 configure 阶段找不到 `nmake`/`cl`。也可以用 `[env]` 提供完整 MSVC
  环境（`PATH`、`INCLUDE`、`LIB`、`WindowsSdkDir` 等）。
  `--check-config` 会为 NMake 生成器预检 `nmake` 与 `cl`，缺失时提示
  vcvars 而不会放行到运行期。
- NMake 生成器不支持并行构建：`cmake --build --parallel` 会被 CMake 忽略，
  cxx-ci 检测到 NMake 生成器时不追加该参数（串行构建；`jobs` 仍影响
  ctest `--parallel` 与注入的 `JOBS`）。

## 工具查找

| 工具 | 缺省探测顺序 |
| --- | --- |
| qmake | `qmake6` → `qmake` → `qmake-qt5` → `qmake5` |
| make | `mingw32-make` → `make` → `jom` → `nmake` |

显式配置优先且原样使用，不做跨名称替换（避免把 Qt6 的 `qmake6` 静默换成
Qt5 的 `qmake`/`qmake-qt5`）；唯一例外是字面 `make`：Windows 上与缺省值一样
映射为平台实际实现（见 [使用参考](ci.md) 的 `[tools]` 一节）。预检失败时错误
信息列出已试候选，可用 `[tools]` 指定实际命令名或路径。

## 行为差异

- gtest/qtest 测试程序写基名时自动补 `.exe`；custom 框架 argv 中指向
  `build_dir` 内的构建产物同样按基名补 `.exe`。gate/hook/自定义 build 的
  相对 argv 命令写基名（`scripts/build`）时执行层同样按 `.exe` 补全，
  `--check-config` 使用同一口径，不会把执行时能跑的命令判成不可执行。
- argv 中带路径分隔符的**相对**命令按该命令自己的 cwd（gate/hook/自定义
  build 为项目根，test 为 `test.cwd`）解析成绝对路径再执行，预检使用同一
  基准。原因：Windows 的 `CreateProcess` 解析相对可执行路径时以调用方进程
  cwd 为基准，而不是子进程的 cwd；不解析会出现"`--check-config` 通过、执行
  报 `[WinError 2]`"。
- gate/hook 的 `.bat`/`.cmd` 由 `cmd.exe` 执行（Python 的 `shell=False` 也
  无法绕开），参数统一按 cmd 规则显式引号化：`|`、`&`、`(`、`)` 等元字符
  作为普通参数传递，不会被拆成管道/命令分隔符。
- `build.script` 必须是 Windows 可直接执行的文件；Windows 不做可执行位预检，
  脚本无法启动时在运行期失败。解释器脚本用 `mode = "command"` 指定 argv。
- 自定义构建/测试的字符串命令通过 `cmd.exe` 执行；gate 与 hooks 的 argv 命令不经过 shell。
- `[env]` 合并按 Windows 大小写不敏感：配置写 `Path` 会覆盖已有的 `PATH`。
  流水线注入的 `JOBS`、`QT_QPA_PLATFORM`、`CXX_CI_*` 也按同一规则写入：
  用户写成大小写变体时复用已有键名，不会产生大小写重复键。
- Windows 的 `CreateProcess` 只在调用方进程的 PATH 里查找可执行文件，不读
  传给子进程的环境块；因此执行阶段先按合并后的 PATH 把 argv 中的裸命令名
  解析成绝对路径，`[env] PATH` 里的工具与预检使用同一套查找结果。
- 标准输出/错误重定向时切到 UTF-8（errors=replace）。
- 超时的 gate/hook/扩展脚本以独立进程组启动，用 `taskkill /T /F` 清理进程树。
- 子进程输出按 UTF-8 逐行解码，失败时回退系统编码；日志行尾统一为 LF。

## 多配置生成器（Visual Studio/Xcode/Ninja Multi-Config）

多配置生成器在 configure 时不选构建类型，产物落在 `<build_dir>/<config>/`，
build/test 阶段必须显式指定配置。cxx-ci 在 configure 之后读
`build/ci/CMakeCache.txt` 判定生成器，自动补：

- build：`cmake --build . --config <config> --parallel N`
- test（ctest）：`ctest --output-on-failure --parallel N -C <config> [args]`

`<config>` 来自 `[build].config`，默认 `Debug`。需要 Release 时：

```toml
[build]
config = "Release"

[test]
framework = "ctest"
```

等价的手写方式（不推荐，ctest 仍需要 `-C` 才能与构建配置对齐）：
`build_args = ["-p:Configuration=Release"]`（MSBuild 原生参数）+
`[test].args = ["-C", "Release"]`。`build_args` 里写 `--config Release` 会被
cxx-ci 提到 `--` 之前交给 cmake（不会再透传给 MSBuild 触发 `MSB1001`）。

gtest/qtest 的 `executables` 不会自动进 `<config>/`，多配置生成器下要写成
实际产物路径，例如 `executables = ["build/ci/Debug/tst_app"]`（Debug）或
`build/ci/Release/tst_app`（Release）。

`[build].config` 在多配置生成器下只影响 build 的 `--config` 与 ctest 的
`-C`：configure 命令**不**追加 `-DCMAKE_BUILD_TYPE`（否则 CMake 会警告
"Manually-specified variables were not used by the project"，并可能误导按
`CMAKE_BUILD_TYPE` 分支的工程）。生成器在 configure 之前未知（未写
`-G`/`CMAKE_GENERATOR` 且构建目录还没有缓存）时按单配置处理，仍会追加
`-DCMAKE_BUILD_TYPE`——首次 configure 无法预判 Visual Studio 默认生成器。

`--dry-run` 在 configure 之前执行：配置里没有显式 `-G`/`CMAKE_GENERATOR`
时无法得知默认生成器，因此可能不打印 `--config`/`-C`；真实执行在 configure
之后按 `CMakeCache.txt` 判定，命令始终带配置参数。

## 限制

- 自定义 POSIX shell 脚本需自行提供 shell，或改用 `mode = "command"`。
  仓库示例 `examples/ci/projects/cmake-project-file` 用 POSIX 脚本
  `scripts/build.sh` 做自定义构建，**在 Windows 上不能直接运行**（没有
  `sh`）；Windows 上请把 `[build]` 改成 `mode = "command"`，在 `command` 里用
  argv 直接调用 cmake（不经过 shell）规避。
- **项目根不要放在 UNC 路径**（`\\server\share\proj`、`\\localhost\C$\...`）：
  CMake 的 `try_compile` 经 `cmd.exe` 启动，而 cmd 不支持 UNC 工作目录
  （`UNC paths are not supported`），configure 必失败。`[project].root` 为
  `\\server\share` 形态的 UNC 时 cxx-ci 在加载期直接报配置错误；请用
  `net use X: \\server\share` 映射盘符，或把项目放在本地路径。
  扩展长度路径前缀 `\\?\C:\...` 与设备路径 `\\.\...` **不是** UNC，不会被
  这个检查拒绝（它们是合法写法）。

- NMake Makefiles 生成器要求在 Visual Studio 开发环境（vcvars）中运行，
  且不支持并行构建，见上文“要求”。
- qmake 在 win32-g++ 下默认 `debug_and_release`：产物落在 `release/`
  （`build/ci/release/`、`build/tests/release/`），`executables` 写成 Linux
  布局的基名会匹配不到。两种做法：给 `.pro` 加 `CONFIG -= debug_and_release`
  （仓库内 3 个 qmake 示例都这么做，Linux 无影响），或把 `executables` 写成
  `build/ci/release/<名字>`。
- 同一项目不支持并行运行多个实例（共享 `build_dir`/日志目录）：实例会
  争用 `<output.dir>/.cxx-ci.lock`，第二个实例退出 2。需要并行时复制项目或
  使用不同的 `build_dir`/`[output].dir`。
- 日志写入拒绝跟随符号链接/junction：仓库里提交的 `ci-logs/*.log` 链接或
  `ci-logs/` 目录链接不会被跟随，写入被拒绝并打印 `[warn] refusing to
  write log ...`（`[output].dir` 解析后越出项目根则是加载期配置错误）。
- clean 删除链接/junction 只删目录项本身：junction 用 `rmdir` 删除重解析点，
  不会递归进目标目录；`[output].dir` 只有穿过链接才位于清理目标内时不保留
  日志目录（避免跟随链接删除目标内容）。
