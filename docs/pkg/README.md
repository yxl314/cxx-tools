# cxx-pkg

C++ / Qt 项目的构建与打包工具：读 `cxx_pkg.toml`，用 CMake 或 qmake 构建并
安装到 staging，收集运行时依赖、部署 Qt，最后产出安装包与 `SHA256SUMS`。

## 支持格式

| 平台 | 格式 |
| --- | --- |
| Linux | `tar.gz`、`zip`、`run`、`deb`、`rpm` |
| Windows | `tar.gz`、`zip` |
| macOS | `tar.gz`、`zip`、`dmg` |

表里的名字就是 `[package].formats` 的取值。

## 环境要求

- Python 3.11+，运行时只使用标准库（TOML 解析使用标准库 `tomllib`）。
- 构建：项目所需的 CMake 或 qmake + make、编译器。
- 依赖收集与打包（Linux）：`readelf`，动态链接产物还需要 `ldd`，重写 RPATH
  需要 `patchelf`；`.deb` 需要 `dpkg-deb`，`.rpm` 需要 `rpmbuild`。
- 依赖收集与打包（macOS）：系统自带的 `install_name_tool`；`dmg` 需要
  `hdiutil`；Qt 应用需要 `macdeployqt`。
- Qt：动态链接时自动部署运行期文件；Windows 需要 `windeployqt`，macOS 需要
  `macdeployqt` 且产物必须是 `.app` bundle。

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

在项目根目录创建 `cxx_pkg.toml`（TOML，UTF-8，允许带 BOM）：

```toml
[project]
name = "myapp"
version = "1.0.0"

[build]
system = "auto"        # auto | cmake | qmake

[package]
formats = ["tar.gz"]   # Linux 另支持 zip/run/deb/rpm；Windows/macOS 另支持 zip，macOS 还支持 dmg
```

未知配置段/键按配置错误处理。全部配置键与默认值见 [usage.md](usage.md)。

## 常用命令

```bash
cxx-pkg                            # 构建并打包到 dist/
cxx-pkg -c path/to/cxx_pkg.toml    # 指定配置文件
cxx-pkg --quiet                    # 抑制进度日志（结果仍输出）
cxx-pkg --check-config             # 只校验配置、路径与工具
cxx-pkg --dry-run                  # 校验后打印打包计划，不构建
cxx-pkg --list                     # 构建 staging 并打印 manifest，不写包
```

输出格式只由 `[package].formats` 决定，没有命令行覆盖。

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

- 配置键、构建与打包行为：[usage.md](usage.md)
- Windows 行为与限制：[windows.md](windows.md)
- macOS 行为与限制：[macos.md](macos.md)
- 配置示例（CMake/qmake/Qt/交叉编译/Windows）：[examples/](../../examples/pkg/)
