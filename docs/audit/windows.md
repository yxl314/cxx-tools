# Windows 支持

## 可用检查

| 检查 | Windows |
|---|---|
| compat / clang-tidy / CPD | 可在原生 Python 下运行 |
| ASan / UBSan / Valgrind | 无 Windows 实现，按平台不支持记 SKIPPED |

CPD 需要 `pmd` 与 `java` 都在 PATH 中；qmake 编译数据库需要 bear 或 compiledb，
两者都不可用时回退到内置 `make -n` 解析器。

## 行为差异

| 项目 | 行为 |
|---|---|
| 构建产物 | 按 `.exe` 后缀定位 |
| hook / 进程树 | hook 通过 `cmd.exe` 执行；进程树用 `taskkill /T /F` 收尾 |
| 子进程输出 | 逐行按 UTF-8 解码，失败时回退系统编码 |
| 构建目录 | 多配置生成器需要按实际构建目录配置 `build_dir` |
| 编译数据库 | 使用前校验条目 `file`、`-I`/`-isystem` 目录与 latin-1 乱码；qmake PCH 引用（POSIX 的 `-include <TARGET>`、win32-g++ 的 `-include release/pch.h` + 同级 `release/pch.h.gch`）与 MinGW 私有参数（`-mthreads`、`-Wa,...`）会先剔除；bear/compiledb 不可用或产物校验失败时回退内置 `make -n` 解析器 |
| 路径语义 | Python 3.13+ `ntpath.isabs` 的 rooted path 按绝对路径处理（与 POSIX 语义对齐） |

qmake PCH 冲突可从源头关闭：`[project].configure_args = ["-after", "CONFIG-=precompile_header"]`。

## 限制

- Valgrind 没有原生 Windows 版本；MinGW/MSYS2 工具链上没有可用的 ASan/UBSan 运行期
- 依赖 POSIX shell 的自定义命令需要自行提供可用的 shell
- CPD 的 PMD `.bat`/`.cmd` 启动器依赖 PATH 中的 `java`
