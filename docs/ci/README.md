# cxx-ci

C++ / Qt 项目的构建门禁：`clean -> configure -> build -> test`。

## 环境要求

- Python 3.8+，运行时只依赖标准库。
- 项目所需的 CMake 或 qmake、编译器、make；CTest 项目需要 ctest。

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
cxx-ci --steps clean,configure,build
cxx-ci --check-config                   # 只校验配置、路径与工具
cxx-ci --dry-run                        # 校验并打印计划
```

完整字段见 [使用参考](ci.md)，平台差异见 [Windows 支持](windows.md)。

## 门禁入口 check.py

仓库根 `check.py`（`check.sh` 是 POSIX 薄壳）依次运行 `cxx-ci` 与
`cxx-standardize` 并合并退出码：

```bash
python3 check.py all
python3 check.py style --root /path/to/project --jobs 8
python3 check.py all --ci-config tools/ci.toml --style-config tools/standardize.toml
python3 check.py style --root /path/to/project -- --jobs 8
```

`--ci-config` / `--style-config` 分别传给两个工具，相对路径按 `--root` 解析；
`--` 之后的参数追加到所选阶段命令。`--jobs 0` 表示本机逻辑核数；定位
cxx_tools 的顺序为 `--cxx-tools`、`CXX_TOOLS_HOME`、脚本所在目录、项目根的
`../cxx_tools`。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 所有阶段成功 |
| 1 | 阶段执行失败（含 hook 非 0） |
| 2 | 配置、用法或执行错误 |
| 130 | 用户中断 |

## 文档与示例

- [使用参考](ci.md)
- [Windows 支持](windows.md)
- [配置模板与示例工程](../../examples/ci/)

## 许可证

MIT，见 [LICENSE](../../LICENSE)。
