# Windows 支持

## 能力

| 项目 | Windows |
| --- | --- |
| compat / clang-tidy / CPD | 支持 |
| ASan / UBSan 构建与测试运行 | 未实现，asan/ubsan/asan-test/ubsan-test 记 SKIPPED |
| Debug 构建 | 支持（qmake 工程会自动适配 mkspec，见下）；Windows 无原生 Valgrind |

CPD 需要 `pmd` 在 PATH；PMD 的 `.bat`/`.cmd` 启动器还要求 `java` 在 PATH。
qmake 编译数据库需要 bear 或 compiledb，都不可用时回退内置 `make -n` 解析器。

## 行为差异

| 项目 | 行为 |
| --- | --- |
| 构建产物 | 按 `.exe` 后缀定位 |
| 构建目录 | 多配置生成器需按实际布局配置 `build_dir` |
| 编译数据库 | 校验条目、`-I`/`-isystem` 目录与乱码；剔除 qmake PCH 引用与 MinGW 私有参数；自动生成路径下先剔除"项目根外且不存在"的 `-I`（如 Qt mkspec 在 `VULKAN_SDK` 未设置时展开出的 `C:\include`）再校验并告警；bear/compiledb 不可用或校验失败时回退内置解析器 |
| qmake 编译器 | Windows 的 win32-g++ mkspec 会注入 `-fno-keep-inline-dllexport` 等 GCC 专属参数，clang 系列编译器会报 `unknown argument`；`[debug]` 等构建段配置 clang 时自动改用 g++ 并在构建结果 `details` 中说明（g++ 也不可用时报可操作的构建错误）。非 GCC mkspec（如 `win32-clang-msvc`）保持配置的编译器 |
| 路径语义 | `/`、`\` 开头的 rooted path 视为绝对路径（CPython 3.13 起 `ntpath.isabs` 不再如此判定） |
| clang-tidy 配置 | 检查组生成的配置写成系统临时目录的 JSON 文件，用 `--config-file=<path>` 传入（不用内联 `--config=<JSON>`：`.cmd`/`.bat` 启动器下 JSON 里的引号/反斜杠会被 `cmd.exe` 拆坏），运行结束删除；含空格的 `Program Files` 路径正常 |

显式 `asan`/`ubsan`/`asan-test`/`ubsan-test` 子命令在 Windows 上记录 SKIPPED
并返回 0（SKIPPED 不算失败）；`all`/多检查组合没有任何检查真正执行时返回 2；
单项检查被跳过仍返回 0。Debug 构建没有平台限制。配置 `[test]` 不影响这一平台
限制：测试构建依赖 sanitizer 构建路径。

qmake PCH 冲突可从源头关闭：`[project].configure_args = ["-after",
"CONFIG-=precompile_header"]`。

## 限制

- ASan/UBSan 的 Windows 构建路径未实现，asan-test/ubsan-test 因此也无法运行；
- 不自动运行主程序；测试运行在 Linux/macOS（POSIX）上可用 asan-test/ubsan-test（Windows 不构建），不收集其它
  运行期日志；
- Ctrl-C 取消正在跑的 clang-tidy 仅 POSIX 实现；Windows 上 clang-tidy 走公共
  `run_command`（批处理启动器的引号/进程树清理不能复制到 audit），该路径不可
  取消：中断仍退出 130，但可能等待正在跑的 clang-tidy 结束；
- PMD 的 `.bat`/`.cmd` 启动器依赖 PATH 中的 `java`；PMD 6.x 与 7.x 均受支持
  （命令按探测到的主版本构造）。
- Windows qmake + clang 的构建变体默认自动改用 g++，如果机器上只有 clang
  会得到明确的构建错误而不是 `unknown argument` 的原始输出。
