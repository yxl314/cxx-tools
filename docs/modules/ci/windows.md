# Windows 支持

## 要求

- 原生 CPython 3.8+，不需要 POSIX shell。
- 项目所需的 CMake 或 qmake、编译器、make。
- 按需安装 clang-format、clang-tidy。

`check.sh` 是 POSIX 薄壳；Windows 直接运行 `python check.py ...`。

## 工具查找

| 工具 | 缺省探测顺序 |
| --- | --- |
| qmake | `qmake6` → `qmake` → `qmake-qt5` → `qmake5` |
| make | `mingw32-make` → `make` → `jom` → `nmake` |

- 显式配置优先；Windows 上 `qmake5`、`qmake6` 在目标不存在时映射到
  `qmake-qt5`、`qmake`。
- 预检失败时错误信息列出已试候选，可用 `[tools]` 显式指定路径。

## 行为差异

- gtest/qtest 测试可执行文件写基名时自动补 `.exe`。
- `build.script` 必须是 Windows 可直接执行的文件；解释器脚本用
  `mode = "command"` 指定 argv。
- 自定义构建/测试的字符串命令通过 `cmd.exe` 执行；hooks 与 argv 命令不经过 shell。
- `[env]` 合并按 Windows 大小写不敏感：配置写 `Path` 会覆盖已有的 `PATH`，
  不会产生两个仅大小写不同的环境变量。
- 标准输出/错误重定向时切到 UTF-8（errors=replace），中文提示不会因本机
  代码页编码不了而抛 UnicodeEncodeError。
- 超时的 hooks/扩展脚本以独立进程组启动，用 `taskkill /T /F` 清理进程树。
- 子进程输出先按 UTF-8 逐行解码，失败时回退系统编码；日志行尾统一为 LF。
- cxx-standardize 的编译数据库清洗、原生解析回退与 POSIX 使用同一套逻辑。
- Windows 上 clang-tidy 默认按 MSVC 目标解析；数据库编译器为 GNU 系或无法
  识别时追加 `--extra-arg=--target=x86_64-w64-windows-gnu`，`cl` 数据库或
  `tidy_extra_args` 已含 `--target` 时不追加。
- `check.py` 可在 Windows 原生 Python 下运行。
- 配置文件按 `utf-8-sig` 读取，兼容 Windows 编辑器写入的 UTF-8 BOM。

## 限制

- 自定义 POSIX shell 脚本需要自行提供 shell，或改用 `mode = "command"`。
- 多配置生成器（Visual Studio 等）的产物目录需要按实际布局配置 `build_dir`。
