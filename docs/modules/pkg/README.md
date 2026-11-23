# cxx_tools.pkg

C++ / Qt 项目的构建与打包工具：读 `cxx_tools.pkg.toml`，用 CMake 或 qmake 构建并
安装到 staging，收集运行时依赖、部署 Qt，最后产出安装包与 `SHA256SUMS`。

## 支持格式

| 平台 | 格式 |
| --- | --- |
| Linux/POSIX | `tar.gz`、`zip`、`.run`、`.deb`、`.rpm` |
| Windows | `tar.gz`、`zip` |

## 环境要求

- Python 3.8+，运行时只使用标准库。Python 3.11 之前没有标准库 `tomllib`，
  配置由内置的 TOML 子集解析器读取。
- 构建：项目所需的 CMake 或 qmake + make、编译器。
- 依赖收集与打包（POSIX）：`readelf`，动态链接产物还需要 `ldd`，重写 RPATH
  需要 `patchelf`；`.deb` 需要 `dpkg-deb`，`.rpm` 需要 `rpmbuild`。
- Qt：动态链接时自动部署运行期文件；Windows 需要 `windeployqt`。

## 安装

```bash
python3 -m pip install .
cxx-pkg --help
```

从源码运行：

```bash
PYTHONPATH=src python3 -m cxx_tools.pkg --help
```

## 最小配置

在项目根目录创建 `cxx_tools.pkg.toml`（TOML，UTF-8，允许带 BOM）：

```toml
[project]
name = "myapp"
version = "1.0.0"

[build]
system = "auto"        # auto | cmake | qmake

[package]
formats = ["tar.gz"]   # POSIX 另支持 zip/run/deb/rpm，Windows 另支持 zip
```

未知配置段/键按配置错误处理。全部配置键与默认值见 [docs/usage.md](docs/usage.md)。

## 常用命令

```bash
cxx-pkg                            # 构建并打包到 dist/
cxx-pkg -c path/to/cxx_tools.pkg.toml    # 指定配置文件
cxx-pkg --format zip               # 覆盖输出格式，可重复
cxx-pkg --no-build                 # 跳过构建，使用 [build].binary
cxx-pkg --jobs 8 --quiet           # 并行度 / 只输出警告和错误
cxx-pkg --check-config             # 只校验配置、路径与工具
cxx-pkg --dry-run                  # 校验后打印打包计划，不构建
cxx-pkg --list                     # 构建 staging 并打印 manifest，不写包
```

`--list` 会执行与正式运行相同的构建、依赖收集与 Qt 部署，只是不写安装包；
只做只读校验请用 `--check-config`。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 构建、依赖解析或打包失败 |
| 2 | 配置或用法错误 |
| 130 | 用户中断 |

## 文档与示例

- 配置键、构建与打包行为：[docs/usage.md](docs/usage.md)
- Windows 行为与限制：[docs/windows.md](docs/windows.md)
- 配置示例（CMake/qmake/Qt/交叉编译/Windows）：[examples/](examples/)

## 许可证

[MIT](LICENSE)（Copyright (c) 2026 yxl）。
