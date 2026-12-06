# Windows 支持

## 要求

- 原生 CPython 3.11+，不需要 POSIX shell。
- 项目所需的 CMake 或 qmake、编译器、make。
- CMake 项目：CMake ≥ 3.12（build 阶段固定使用 `cmake --build --parallel`）。

## 工具查找

| 工具 | 缺省探测顺序 |
| --- | --- |
| qmake | `qmake6` → `qmake` → `qmake-qt5` → `qmake5` |
| make | `mingw32-make` → `make` → `jom` → `nmake` |

显式配置优先且原样使用，不做跨名称替换（避免把 Qt6 的 `qmake6` 静默换成
Qt5 的 `qmake`/`qmake-qt5`）。预检失败时错误信息列出已试候选，可用
`[tools]` 指定实际命令名或路径。

## 行为差异

- gtest/qtest 测试程序写基名时自动补 `.exe`；custom 框架 argv 中指向
  `build_dir` 内的构建产物同样按基名补 `.exe`。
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

## 限制

- 自定义 POSIX shell 脚本需自行提供 shell，或改用 `mode = "command"`。
  仓库示例 `examples/ci/projects/cmake-project-file` 用 POSIX 脚本
  `scripts/build.sh` 做自定义构建，**在 Windows 上不能直接运行**（没有
  `sh`）；Windows 上请参考该示例的 `mode = "command"` 写法规避。
- 多配置生成器（Visual Studio 等）的产物目录需按实际布局配置 `build_dir`。
- qmake 在 win32-g++ 下默认 `debug_and_release`：产物落在 `release/`
  （`build/ci/release/`、`build/tests/release/`），`executables` 写成 Linux
  布局的基名会匹配不到。两种做法：给 `.pro` 加 `CONFIG -= debug_and_release`
  （仓库内 3 个 qmake 示例都这么做，Linux 无影响），或把 `executables` 写成
  `build/ci/release/<名字>`。
