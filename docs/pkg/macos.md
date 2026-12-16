# macOS 支持

cxx-pkg 在 macOS 上处理 Mach-O 可执行文件与动态库，支持 `tar.gz`、`zip`
和 `dmg` 三种输出。Linux 的 `deb`/`rpm`/`run` 不在 macOS 上伪造。

## 环境要求

- macOS 13+，Python 3.11+。
- 构建：项目所需的 CMake 或 qmake、编译器（Xcode Command Line Tools 即可）。
- 依赖收集：系统自带的 `install_name_tool`。
- `dmg`：系统自带的 `hdiutil`。
- Qt：`macdeployqt`，且主程序必须位于 `<Name>.app` bundle 内。

`--check-config` / `--dry-run` 会检查 `install_name_tool`、`hdiutil`
（请求 dmg 时）以及构建工具；缺失按配置错误退出。

## 最小配置

```toml
[project]
name = "myapp"
version = "1.0.0"

[build]
system = "cmake"        # 或 qmake
target = "myapp"

[package]
formats = ["tar.gz", "dmg"]
install_dir = "/opt/myapp"
```

预编译 Mach-O 可执行文件可以直接打包：

```toml
[project]
name = "myapp"
version = "1.0.0"

[build]
no_build = true
binary = "dist/myapp"
lib_dirs = ["."]

[package]
formats = ["dmg"]
install_dir = "/opt/myapp"
```

`lib_dirs` 用于解析 `@rpath` 依赖；非系统 dylib 会复制到
`install_dir/lib`（`.app` 内则复制到 `Contents/Frameworks`）。

## CMake / qmake 产物

推荐让构建系统直接安装完整 `.app`。

CMake：

```cmake
add_executable(myapp MACOSX_BUNDLE main.cpp)
install(TARGETS myapp BUNDLE DESTINATION .)
```

qmake：

```qmake
CONFIG += app_bundle
target.path = /Applications
INSTALLS += target
```

安装到 staging 后，主程序路径形如
`stage/Applications/MyApp.app/Contents/MacOS/MyApp`；cxx-pkg 会从该路径
识别 bundle 根，并把非系统依赖放到 `Contents/Frameworks`。

## 依赖收集

交叉编译（`[cross].enabled = true`）在 macOS 上不支持；只打包本机 Mach-O。

- 纯 Python 解析 Mach-O 的 `LC_LOAD_DYLIB`、`LC_LOAD_WEAK_DYLIB`、
  `LC_REEXPORT_DYLIB`、`LC_LOAD_UPWARD_DYLIB` 与 `LC_RPATH`；支持 thin 与
  fat/universal。
- 跳过系统库：`/usr/lib/`、`/System/Library/`、`/Library/Frameworks/`。
- 解析 `@rpath/`、`@loader_path/`、`@executable_path/` 与绝对 install name；
  搜索 `[build].lib_dirs`、`[package].lib_dirs`、构建产物目录以及二进制自身
  的 `LC_RPATH`。
- 非系统 `.dylib` 复制到 `lib/`（bundle 内为 `Contents/Frameworks`）；第三方
  `.framework` 整目录复制，保留内部 `Versions/...` 结构。
- 用 `install_name_tool -change`/`-id` 把依赖改成
  `@loader_path` 相对路径；不改写系统库。
- 无法解析的非系统依赖按打包失败（退出码 1）报出，不静默漏库。

静态 Mach-O 没有 dylib 依赖时跳过依赖收集。`[package].max_glibc` 是 Linux
ELF 专用配置，在 macOS 上不生效。

## Qt

链接 Qt 的应用必须产出 `.app`：

- 通过 Mach-O 依赖名识别 Qt5/Qt6；Qt5 framework 的内层为
  `Versions/5`，Qt6/通用构建为 `Versions/A`。
- 调用 `macdeployqt <App>.app -always-overwrite`，把 Qt
  framework、插件和翻译放进 bundle。
- 部分 CMake 产物上 macdeployqt 不补主程序的 `LC_RPATH`；cxx-pkg 随后用
  `install_name_tool -add_rpath @executable_path/../Frameworks` 幂等补齐。
- `macdeployqt` 查找顺序：`[qt].macdeployqt` → `<qt.prefix>/bin/macdeployqt`
  → PATH。
- 非 Qt 依赖仍由 cxx-pkg 的 Mach-O 收集器补齐；已经在 bundle 内的 framework
  不重复复制。
- 不执行 codesign/公证。发布时请在 cxx-pkg 生成的 `.app`/`.dmg` 上另行
  `codesign`、`xcrun notarytool`。

`[qt].extra_plugins`、`[qt].platform_plugins` 与 `qt.conf` 的 Linux 插件
部署逻辑不适用于 macOS；macOS 由 `macdeployqt` 管理插件布局。

## dmg

`dmg` 用 `hdiutil create -srcfolder <staging>` 生成 UDZO 镜像：

```bash
cxx-pkg -c cxx_pkg.toml
# dist/myapp-1.0.0-universal2.dmg
```

不负责：

- 把散装 staging 目录自动改造成 `.app`；
- 创建带背景图/Applications 快捷方式的安装窗口；
- 代码签名、公证、 stapling。

需要这些能力时，在 cxx-pkg 产物之后用 `hdiutil`/`codesign`/`notarytool`
定制。

## 架构

`[package].arch = "auto"` 时按 Mach-O CPU type 探测：

| 二进制 | 架构名 |
| --- | --- |
| x86_64 thin | `x86_64` |
| arm64 thin | `arm64` |
| fat 同时含 x86_64 + arm64 | `universal2` |

显式 `[package].arch` 会先归一为 Mach-O 架构名再用于包名/元数据，保证与
自动探测（以及 `--dry-run` 打印的包名）一致：`aarch64`/`arm64` → `arm64`，
`amd64`/`x86_64` → `x86_64`，`i686` → `i386`，`armv7l`/`armhf`/`arm` →
`arm`；其它值原样使用。

## 测试

```bash
PYTHONPATH=src python3 tests/run.py
```

Linux 专属的 ELF/GLIBC/deb/rpm 探针在 macOS 上标记为平台跳过；Mach-O 解析与
依赖收集有独立单元测试。macOS 上的集成测试需要 `install_name_tool`
（Xcode Command Line Tools）。

## 示例

- CMake `.app` bundle + dmg：[examples/pkg/macos-cmake.toml](../../examples/pkg/macos-cmake.toml)
- 预编译 Mach-O：[examples/pkg/macos-prebuilt.toml](../../examples/pkg/macos-prebuilt.toml)
