# cxx-ci

C++ / Qt 项目的构建门禁：`gate -> clean -> configure -> build -> test`。

## 环境要求

- Python 3.11+，运行时只依赖标准库。
- 项目所需的 CMake 或 qmake、编译器、make；CTest 项目需要 ctest。
  未在 `[tools]` 显式配置时按候选链探测：qmake 依次试 `qmake`、`qmake6`、
  `qmake-qt5`、`qmake5`（Ubuntu/Debian 只装系统 Qt6 时只有 `qmake6`，无需
  额外包装），make 依次试 `make`、`gmake`。
- CMake 项目：CMake ≥ 3.12（build 阶段默认使用 `cmake --build --parallel`；
  更旧版本请用自定义 `[build]` 命令）。多配置生成器（Visual Studio/Xcode/
  Ninja Multi-Config）用 `[build].config` 选择构建配置（默认 `Debug`），
  build/test 阶段自动带 `--config`/`-C`（已知多配置时 configure 不追加
  `-DCMAKE_BUILD_TYPE`）；NMake 生成器要求在 Visual Studio 开发环境（vcvars）
  中运行且串行构建，见 [Windows 支持](windows.md)。
- CTest 项目：ctest 的 `--parallel <level>` 别名早于 CMake 3.0（3.29 只是
  允许省略 `<level>`），cxx-ci 始终传显式 level，CMake ≥ 3.12 即可。

## 安装

```bash
python3 -m pip install .
```

从源码运行：

```bash
PYTHONPATH=src python3 -m cxx_tools.ci --help
```

## 快速开始

默认读取当前目录的 `ci.toml`。CMake + CTest 项目最小配置：

```toml
[test]
framework = "ctest"
```

```bash
cxx-ci                                  # 运行全部阶段
cxx-ci -c path/to/ci.toml
cxx-ci --check-config                   # 只校验配置、路径与工具
cxx-ci --dry-run                        # 校验并打印计划
```

完整字段见 [使用参考](ci.md)，平台差异见 [Windows 支持](windows.md)。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 全部阶段成功；跳过项在汇总中明确标注 |
| 1 | 阶段执行失败（含 gate/hook 非 0） |
| 2 | 配置或用法错误 |
| 130 | 用户中断 |

## 文档与示例

- [使用参考](ci.md)
- [Windows 支持](windows.md)
- [配置模板与示例工程](../../examples/ci/)
