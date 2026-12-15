# Windows 支持

## 平台边界

- Windows 只支持 `zip` 与 `tar.gz`；请求 `run`、`deb`、`rpm` 按配置错误退出（2）。
- 产物架构由 PE 机器类型得到（如 `win64`）；配置 `[package].arch` 时按格式
  归一化常见别名，未知值原样使用。
- 依赖解析用纯 Python 解析 PE 导入表，不需要 `readelf`、`ldd`、`patchelf`。
- 不支持交叉编译：`[cross].enabled = true` 按配置错误退出（2）；`enabled = false` 时其余 cross 键不生效。
- 没有 RPATH 与 `qt.conf` 生成步骤，DLL 由系统加载器按可执行文件目录搜索。

## 环境要求

- MSYS2/MinGW 工具链：项目所需的 CMake 或 qmake + make、编译器。
- Qt 项目：`windeployqt` 与对应的 Qt 安装前缀。
- `[qt].prefix` 用于定位 Qt、windeployqt（`prefix/bin`）和 DLL 搜索目录。

## 自包含布局与安装

Windows 包是自包含目录：`[package].install_dir` 留空（或 `.`），staging 根
目录就是包根目录。

- CMake 构建：`[build] install` 默认 `auto`，默认安装前缀为 `/`，由 DESTDIR 把
  安装结果收进 staging（可执行文件可能落在 `bin/` 等子目录），不写系统目录；
  `install = false` 跳过安装，`install = true` 要求安装成功。
- qmake 构建：`install` 同样生效；`auto` 探测 Makefile 的 `install`/`install_*` 目标是否
  含实际 recipe，空目标不算安装规则。Windows 上 qmake 把真正的安装 recipe
  放在 `Makefile.Release`/`Makefile.Debug` 的 `install_target`/`install_data`
  下，探测会同时扫描子 Makefile，`INSTALLS` 的载荷不会丢失。`true` 要求
  `make install` 成功，`false` 跳过安装并收构建产物。
- qmake 安装的 `INSTALL_ROOT` 以正斜杠路径传给 `make`（环境变量 + 命令行
  变量）：`C:\...\stage` 这类反斜杠路径会被 MSYS 的 `sh` 当转义符吃掉，
  导致 `cp`/`mkdir` 目标不存在而安装静默失败。`make install` 返回 0 但
  staging 没有新增文件时按"安装未生效"处理（`true` 报可操作错误、`auto`
  告警并回退），不会打出缺载荷的"成功"包。
- `cmake_args` 不允许覆盖 `-DCMAKE_INSTALL_PREFIX=`（预检按配置错误拒绝）；
  需要改 CMake 安装前缀时用 `[build].install_prefix`。
- `[package].files` / `[package].dirs` 的目标相对包根目录；源与目标按第一个冒号切分（源的盘符冒号不算分隔符），盘符/UNC 等绝对目标按配置错误退出（2）。

## 依赖收集

- 解析主程序与其他 PE 的导入表，把非系统 DLL 复制到可执行文件旁。
- MSYS2/MinGW 第三方 DLL 通过 `[build].lib_dirs`、`[package].lib_dirs`、
  `[qt].prefix` 等搜索目录解析；无法解析时打包失败并指出 DLL 与引用者。
- MSVC 运行库不随包收集，MSVC 构建产物默认要求目标机已安装运行库。

## Qt 部署

查找 `windeployqt` 的顺序：

```text
[qt].windeployqt > [qt].prefix/bin/windeployqt(.exe|6.exe)
> qmake -query QT_INSTALL_BINS > PATH
```

执行：

```text
windeployqt --release --dir <staging> [--no-translations] [--qmldir <dir>] <exe>
```

- 配置 `[qt].translations` 时不传 `--no-translations`。
- GUI 程序（PE 导入表含 `Qt5Gui`/`Qt6Gui`）部署后要求
  `platforms/qwindows.dll` 存在，否则失败；只链接 QtCore 等非 GUI 模块的
  控制台程序不要求平台插件。
- 补充部署 `platforms/qoffscreen.dll`、`qminimal.dll`；`[qt].platform_plugins`
  中以 `.dll` 结尾的名字也会补充。headless/CI 运行可设
  `QT_QPA_PLATFORM=offscreen`。
- `[qt].qmldir` 仅 Windows 生效，作为 `--qmldir` 传给 windeployqt（让
  QtQuick/Controls 的 QML 模块随包部署）；非空时必须是已存在的目录，预检
  阶段校验。POSIX 上该键被忽略。
- `[qt].extra_plugins` 在 Windows 不生效，插件布局由 windeployqt 决定；
  `[qt].plugins` 可指定补充平台插件时使用的 Qt 插件根目录。
- windeployqt 之后仍会执行 PE 导入闭包，补齐它没有覆盖的 MSYS2 第三方 DLL。

## 限制

- 只支持 `zip`、`tar.gz` 两种输出格式。
- staging 里的 Windows directory junction（`mklink /J`）在 `zip` 与 `tar.gz`
  （含 rpm 的 Source 归档与 `.run` 的安装 payload）里都只写目录条目、不递归
  进去（避免把目标目录内容重复打包、越出 staging 根或成环）；普通目录与
  符号链接的打包行为与 POSIX 一致。
- 不支持 `[cross].enabled = true`。
- MSVC 运行库不随包收集。
- 自定义安装前缀与 `install = auto` 的行为取决于项目是否真的提供 install
  规则。
- qmake 不支持 `[build].install_prefix`：配置会在预检阶段按配置错误拒绝；
  安装路径由 `.pro` 的 `target.path` / `INSTALLS` 决定。

配置示例见 [examples/win-qt6.toml](../../examples/pkg/win-qt6.toml)。
