# cxx-ci / cxx-standardize

C++ / Qt 项目的构建测试与代码风格工具（同一个 `cxx_tools` 仓库里的两个工具）。

- `cxx-ci`：`clean -> configure -> build -> test` 流水线
- `cxx-standardize`：基于 clang-format / clang-tidy 的批量排版与风格处理

## 安装与依赖

要求 Python 3.8+，运行时只使用标准库。安装：`pip install .`。从源码运行：

```bash
PYTHONPATH=src python3 -m cxx_tools.ci --help
PYTHONPATH=src python3 -m cxx_tools.standardize --help
```

- `cxx-ci` 需要项目所需的 CMake 或 qmake、编译器、make；CTest 项目需要 ctest。
- `cxx-standardize` 需要 clang-format、clang-tidy。
- 工具从 PATH 查找，可在配置中写命令名或绝对路径。

## 最小配置

`cxx-ci` 默认读取当前目录的 `ci.toml`；CMake + CTest 项目最小配置：

```toml
[test]
framework = "ctest"
```

`cxx-standardize` 的 `standardize.toml` 可以不存在：默认扫描项目根，读取项目根
的 `.clang-format` / `.clang-tidy`。需要排除目录时：

```toml
[standardize]
paths = ["src", "include"]
exclude = ["third_party", "generated/**"]
```

完整字段见 [CI 文档](ci.md) 与 [standardize 文档](../standardize/standardize.md)。

## 常用命令

```bash
# cxx-ci
cxx-ci
cxx-ci -c path/to/ci.toml
cxx-ci --steps clean,configure,build
cxx-ci --check-config
cxx-ci --dry-run

# cxx-standardize
cxx-standardize --check    # 只检查，有差异返回 1
cxx-standardize            # 生成 diff 与暂存结果
cxx-standardize --apply    # 应用暂存结果
```

### 门禁入口 check.py

仓库根 `check.py`（`check.sh` 是 POSIX 薄壳）依次运行两个工具并合并退出码：

```bash
python3 check.py all
python3 check.py style --root /path/to/project --jobs 8
python3 check.py all --ci-config tools/ci.toml --style-config tools/standardize.toml
python3 check.py style --root /path/to/project -- --jobs 8
```

`--ci-config` / `--style-config` 分别传给 `cxx-ci` / `cxx-standardize`，相对路径
按 `--root` 解析；`--` 之后的参数追加到所选阶段命令。`--jobs 0` 表示本机逻辑
核数；定位 cxx_tools 的顺序为 `--cxx-tools`、`CXX_TOOLS_HOME`、脚本所在目录、
项目根的 `../cxx_tools`。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 通过 |
| 1 | `--check` 发现差异，或构建/测试/阶段执行失败 |
| 2 | 配置、用法或执行错误（工具缺失、文件处理失败等） |
| 130 | 用户中断 |

## 文档与示例

- [CI 文档](ci.md)
- [standardize 文档](../standardize/standardize.md)
- [Windows 支持](windows.md)
- 配置模板与可运行工程：[../../../examples/](../../../examples/)

## 许可证

MIT，见 [LICENSE](../../../LICENSE)。
