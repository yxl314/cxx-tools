# Windows 支持

## 可用检查

| 检查 | Windows |
| --- | --- |
| compat / clang-tidy / CPD | 支持 |
| ASan / UBSan / Valgrind | 无实现，记 SKIPPED |

CPD 需要 `pmd` 在 PATH；PMD 的 `.bat`/`.cmd` 启动器还要求 `java` 在 PATH。
qmake 编译数据库需要 bear 或 compiledb，都不可用时回退内置 `make -n` 解析器。

## 行为差异

| 项目 | 行为 |
| --- | --- |
| 构建产物 | 按 `.exe` 后缀定位 |
| hook / 进程树 | hook 通过 `cmd.exe` 执行；进程树用 `taskkill /T /F` 收尾 |
| 子进程输出 | 逐行按 UTF-8 解码，失败时回退系统编码 |
| 构建目录 | 多配置生成器需按实际布局配置 `build_dir` |
| 编译数据库 | 校验条目、`-I`/`-isystem` 目录与乱码；剔除 qmake PCH 引用与 MinGW 私有参数；bear/compiledb 不可用或校验失败时回退内置解析器 |
| 路径语义 | `/`、`\` 开头的 rooted path 视为绝对路径（CPython 3.13 起 `ntpath.isabs` 不再如此判定） |

显式 `build --kind asan|ubsan` 在 Windows 上不能静默跳过：按配置错误退出 2，
错误信息说明本平台无法构建该版本；检查子命令（`asan`/`ubsan`）仍记 SKIPPED。

qmake PCH 冲突可从源头关闭：`[project].configure_args = ["-after",
"CONFIG-=precompile_header"]`。

## 限制

- Valgrind 无原生 Windows 版本；MinGW/MSYS2 上 ASan/UBSan 不可运行。
- 依赖 POSIX shell 的自定义命令需自行提供 shell。
- PMD 的 `.bat`/`.cmd` 启动器依赖 PATH 中的 `java`。
