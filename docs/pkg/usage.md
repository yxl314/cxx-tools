# cxx-pkg 使用参考

cxx-pkg 读取 `cxx_pkg.toml`，用 CMake 或 qmake 构建并安装到 staging，收集
运行时依赖、部署 Qt，最后写出所选格式的安装包与 `SHA256SUMS`。运行要求
Python 3.11+，只使用标准库（TOML 配置由标准库 `tomllib` 解析）。

## 命令行

| 选项 | 说明 |
| --- | --- |
| `-c, --config FILE` | 配置文件，默认 `cxx_pkg.toml` |
| `--quiet` | 抑制进度日志；警告、错误与结果行仍输出 |
| `--keep-work` | 成功和失败都保留 `.cxx_pkg-work-<run>` 工作目录 |
| `--log-file FILE` | 把完整子进程输出写入指定文件 |
| `--check-config` | 只校验配置、路径与工具，不构建（不运行 cmake configure） |
| `--dry-run` | 校验后打印打包计划，不创建文件 |
| `--list` | 执行完整构建与依赖部署，打印 staging manifest，不写安装包 |
| `--version` | 打印版本号 |

输出格式只由 `[package].formats` 决定，不提供命令行覆盖。需要一次性改用其它
格式时，使用另一份配置文件（`cxx-pkg -c ...`）。

`--check-config`、`--dry-run`、`--list` 互斥。`--list` 与正式运行做同样的
构建、依赖收集与 Qt 部署，只是最后不写包；需要只读校验时用
`--check-config`，需要只看计划时用 `--dry-run`。产物写入
`[package].out_dir`，默认 `dist/`。

退出码：

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 构建、依赖解析或打包失败 |
| 2 | 配置或用法错误 |
| 130 | 用户中断（Ctrl-C） |

## 配置

### 读取规则

- 配置文件为 TOML，UTF-8 编码，允许 BOM；语法与四工具共用的严格校验规则见
  [仓库根 README 的"配置约定"](../../README.md#配置约定)。
- 未知配置段/键、语法错误、非 UTF-8 都按配置错误退出（2）。
- 已知键在加载期按 TOML 原生类型严格校验：
  - 布尔键（`no_build`、`checksums`、`cross.enabled`）只接受 `true`/`false`；
  - 列表键（`formats`、`lib_dirs`、`files`、`dirs`、`depends`、
    `extra_plugins`、`platform_plugins`）只接受 TOML 数组，不接受逗号分隔
    字符串；
  - `[build].install` 接受 TOML 布尔或字符串 `"auto"`；`[qt].enabled` 只
    接受 `false` 或 `"auto"`，`true` 非法。
- `cmake_args`、`make_args` 是"命令参数文本"（单个字符串，按宿主平台引号
  规则拆分），不是列表键。
- 显式空数组表示真正的空列表；显式空字符串按原值保留，少数键在读取处
  为空值回退默认值（如 `version`、`maintainer`），见下方键表。`formats = []`
  没有可生成的格式，按配置错误拒绝；`platform_plugins = []` 在 POSIX 上
  表示不部署平台插件（部署阶段会报错），在 Windows 上表示不追加自定义
  平台插件，默认的 headless 插件仍会补齐。
- 相对路径统一按 `[project].root` 解析；只有 `root` 自身相对配置文件目录。
  例外：`[package].install_dir` 在 POSIX 上必须是绝对、已规范化且不含 `..`
  的路径，在 Windows 上只允许留空或 `.`；`[build].project_file` 也相对项目根。

### 键与默认值

全部键与默认值：

| 段 | 键 | 默认值 | 说明 |
| --- | --- | --- | --- |
| project | `name` | `""` | 必填；用于包名、归档目录与默认安装目录；不能含路径分隔符或 `.`/`..` |
| project | `version` | `"1.0.0"` | 包版本；不能含路径分隔符（deb/rpm 另有格式校验） |
| project | `root` | `"."` | 项目根；相对配置文件目录，其余路径相对它解析 |
| build | `system` | `"auto"` | `auto`/`cmake`/`qmake` |
| build | `source` | `"."` | 源码目录 |
| build | `build_dir` | `"build"` | 构建目录 |
| build | `target` | `""` | 可执行文件名；空时用项目名 |
| build | `project_file` | `""` | qmake 多 `.pro` 时的入口，相对项目根 |
| build | `binary` | `""` | `no_build = true` 时的预编译可执行文件 |
| build | `qmake` | `""` | qmake 命令；空值时按 prefix/PATH 平台候选查找（Windows：qmake6/qmake/qmake-qt5/qmake5） |
| build | `make` | `""` | make 命令；空值时按平台候选查找（Windows：mingw32-make/make/jom/nmake）；显式写 `make` 时 Windows 上同样映射为平台实际实现 |
| build | `cmake` | `"cmake"` | cmake 命令 |
| build | `cmake_args` | `""` | 追加给 cmake configure 的参数文本，按平台引号规则拆分 |
| build | `jobs` | `4` | 构建并行度；必须是大于等于 1 的整数 |
| build | `make_args` | `""` | 追加给 make 的额外参数文本；并行度由 `build.jobs` 单独控制 |
| build | `lib_dirs` | `[]` | 依赖搜索目录，TOML 数组 |
| build | `no_build` | `false` | `true` 跳过构建 |
| build | `install` | `"auto"` | `"auto"`/`true`/`false`，安装阶段策略 |
| build | `install_prefix` | `""` | 仅 CMake：显式安装前缀，绝对、已规范化、不含 `..`（末尾斜杠按规范化接受，不报错）；qmake 配置会拒绝 |
| package | `formats` | `["tar.gz"]` | 输出格式，TOML 数组 |
| package | `install_dir` | `""` | 目标机安装目录；Linux/macOS 默认 `/opt/<name>`，Windows 留空或 `.` |
| package | `out_dir` | `"dist"` | 产物目录 |
| package | `arch` | `"auto"` | `auto` 按产物探测；显式值同时用于包名和包元数据，常见别名会按格式归一化 |
| package | `depends` | `[]` | 仅写入 deb 的 `Depends`，数组元素用 `, ` 连接 |
| package | `maintainer` | `"unknown"` | deb `Maintainer`；空值按 `unknown` |
| package | `description` | `""` | 包描述；空时用项目名；rpm `Summary` 取其首行 |
| package | `license` | `"Proprietary"` | 仅写入 rpm 的 `License` |
| package | `files` | `[]` | 额外文件数组，每项 `源:目标`，目标相对包根；Windows 上盘符/UNC 等绝对目标按配置错误拒绝 |
| package | `dirs` | `[]` | 额外目录数组，每项 `源:目标`，目标相对包根；源树里的绝对符号链接按配置错误拒绝（相对链接保留）；Windows 上盘符/UNC 等绝对目标按配置错误拒绝 |
| package | `lib_dirs` | `[]` | 额外依赖搜索目录，TOML 数组 |
| package | `checksums` | `true` | 是否为产物写 `SHA256SUMS` |
| package | `max_glibc` | `""` | 允许的最高 GLIBC，形如 `2.28`；超出即失败，设置后无法审计也失败 |
| qt | `enabled` | `"auto"` | `false` 关闭 Qt 部署；`auto` 表示链接 Qt 时部署；`true` 非法 |
| qt | `prefix` | `""` | Qt 安装前缀 |
| qt | `qmldir` | `""` | 仅 Windows：传给 windeployqt `--qmldir` 的 QML 源码目录 |
| qt | `plugins` | `""` | 插件根目录，覆盖 prefix 推导 |
| qt | `translations` | `""` | 翻译目录；Windows 配置后保留翻译部署 |
| qt | `extra_plugins` | `[]` | POSIX 追加插件类别数组；Windows 不生效 |
| qt | `platform_plugins` | `["libqxcb.so", "libqoffscreen.so", "libqminimal.so"]` | POSIX 平台插件名数组；Windows 补充部署其中的 `.dll` |
| qt | `windeployqt` | `""` | Windows：windeployqt 路径或命令名 |
| qt | `macdeployqt` | `""` | macOS：macdeployqt 路径或命令名；空值时查 `prefix/bin` 与 PATH |
| cross | `enabled` | `false` | 启用交叉编译；Windows 上为 `true` 是配置错误 |
| cross | `toolchain` | `""` | CMake toolchain 文件 |
| cross | `sysroot` | `""` | 目标 sysroot |
| cross | `readelf` | `"readelf"` | 目标 readelf |
| cross | `lib_dirs` | `[]` | 目标库搜索目录，TOML 数组 |
| cross | `qmake_spec` | `""` | qmake 交叉编译 `-spec` 值 |
| cross | `arch` | `""` | 交叉模式下的显式架构 |

### 构建系统与安装

`system = "auto"` 时按源码目录判定：有 `CMakeLists.txt` 用 cmake，有 `.pro`
用 qmake，两者同时存在或都没有则报配置错误。qmake 项目存在多个 `.pro`
时必须用 `project_file` 指定入口。

`[build] install` 同时控制 CMake 与 qmake 的安装阶段：

| 取值 | 行为 |
| --- | --- |
| `"auto"`（默认） | 探测构建系统是否提供 install 目标；有则安装（CMake < 3.15 无法覆盖前缀时跳过安装），没有则直接收构建产物；安装失败或 staging 缺少主程序时告警并回退构建产物 |
| `true` | 安装是硬要求：安装失败或 staging 缺少主程序时打包失败，不回退 |
| `false` | 跳过安装，直接把构建产物收进 staging |

`[build] install_prefix` 只适用于 CMake；qmake 构建只使用 `INSTALL_ROOT`
收进 staging，配置 `install_prefix` 会按配置错误拒绝。CMake 安装前缀优先级：
`[build] install_prefix` > 平台默认（Windows 默认 `/`，
POSIX 为 `[package].install_dir`）。Windows 默认用 `/` 并由 DESTDIR 收进
staging；`cmake_args` 覆盖 `-DCMAKE_INSTALL_PREFIX=` 会被预检拒绝，需要改
前缀时用 `install_prefix`。CMake ≥ 3.15 在 `cmake --install --prefix` 阶段
应用前缀，configure 阶段不传安装前缀；更老的 CMake 才在 configure 阶段
固定前缀，`auto` 无法覆盖前缀时跳过安装并回退。

qmake 的安装规则由生成的 Makefile 探测：`install` 或 `install_*` 目标必须
包含实际 recipe；只有空的 `install:` 目标不算安装规则。Windows（win32-g++）
上 qmake 会把安装 recipe 放进 `Makefile.Release`/`Makefile.Debug` 的
`install_target`/`install_data` 目标，探测会同时扫描这些子 Makefile（顶层
`Makefile` 只有 `install: release-install` 依赖），因此 `INSTALLS` 的载荷不会
被误判成"没有安装规则"而丢失。

`make install` 的安装根通过 `INSTALL_ROOT` 传进 staging；Windows 上该路径以
正斜杠形式同时写入环境变量和 make 命令行变量（MSYS 的 `sh` 会吃掉反斜杠
路径里的转义符，导致 `cp` 目标目录不存在而安装静默失败）。qmake 的安装
recipe 用 `-$(INSTALL_FILE)` 前缀忽略单条命令失败，`make` 仍会返回 0；因此
`make install` 返回 0 但 staging 文件数没有增加时按"安装未生效"处理：`true`
报出可操作错误（提示检查 `INSTALL_ROOT` 与 `INSTALLS` 路径），`auto` 告警并
回退构建产物，而不是把结论误报成用户安装规则错误。

`true` 始终执行 `make install`，失败即打包失败；`auto` 在无有效 install 规则
或安装结果缺少主程序时回退构建产物。

## 构建

CMake：

```bash
cmake -S <source> -B <build_dir> -DCMAKE_BUILD_TYPE=Release [<cmake_args>]
cmake --build <build_dir> --parallel <jobs> [-- <make_args>]
DESTDIR=<staging> cmake --install <build_dir> --prefix <prefix>
```

- 配置 `[qt].prefix` 时自动追加 `-DCMAKE_PREFIX_PATH`（`cmake_args` 已含
  形如 `-DCMAKE_PREFIX_PATH=...` 或 `-D CMAKE_PREFIX_PATH=...` 时不重复）。
- 交叉编译追加 `-DCMAKE_TOOLCHAIN_FILE` / `-DCMAKE_SYSROOT`。
- 多配置生成器（Visual Studio、Ninja Multi-Config）追加 `--config Release`。
- `install = true` 且 CMake < 3.15 时，回退到 configure 阶段设置前缀并用
  `cmake --build --target install`。CMake < 3.13 回退到无 `-S/-B` 的写法；
  CMake < 3.12 不支持 `--parallel`，此时不自动追加 `-jN`。

qmake：

```bash
qmake [-spec <qmake_spec>] -o <build_dir>/Makefile <project_file 或唯一 .pro>
make -C <build_dir> [<make_args>]                    # make 系工具由 build.jobs 追加 -j
make -C <build_dir> INSTALL_ROOT=<staging> install   # install=auto/true
# Windows 上 INSTALL_ROOT 以正斜杠传递，并额外作为 make 变量：
make -C <build_dir> install INSTALL_ROOT=C:/path/to/stage
```

`install = false` 不执行安装；`auto` 回退构建产物时 Windows 自动补 `.exe`。
`[build].no_build = true` 时直接使用 `[build].binary`。
绝对 `target.path`（例如 `/usr/bin`）装到 `install_dir` 之外的文件同样会被
定位并打进所有格式（含 rpm 的 `%files`）。

## 链接方式与依赖收集

cxx-pkg 不参与链接，只处理构建后的可执行文件：

| 产物 | 行为 |
| --- | --- |
| 动态链接 ELF | `readelf` 读 `NEEDED`，`ldd` 映射实际路径，复制非系统库到 `lib/`，`patchelf` 写 RPATH |
| 静态链接 ELF | 无动态依赖，跳过依赖收集、GLIBC 审计与 RPATH；静态主程序却打包了动态库时失败 |
| 静态 PIE（`gcc -static-pie`） | 带 `PT_DYNAMIC`（自重定位）但没有 `PT_INTERP`，不加载动态库：跳过依赖收集与 `patchelf` 改写（改写会让产物运行段错误）；带了动态库同样按"无法加载"失败 |
| Windows PE | 纯 Python 解析导入表（含 delay-load），补齐非系统 DLL；没有 RPATH |
| Mach-O | 纯 Python 解析 load command，复制非系统 dylib 到 `lib/`（`.app` 内为 `Contents/Frameworks`），用 `install_name_tool` 改写为 `@loader_path`；支持 thin/fat |
| Qt | 动态 Qt 自动部署运行时；Linux 复制插件/翻译，Windows 用 windeployqt，macOS 用 macdeployqt；静态 Qt 不自动部署 |

- 只有静态库、没有可执行文件的项目不能作为打包目标；静态库可通过 install
  规则、`[package].files` 或 `[package].dirs` 一并打包。
- 依赖搜索目录：`[build].lib_dirs`、`[package].lib_dirs`、`[cross].lib_dirs`、
  `[qt].prefix` 下的 `lib`/`lib64` 以及构建目录。
- cross 模式配置 `[cross].sysroot` 时，sysroot 内的目标库目录自动参与解析：
  扁平的 `lib`/`lib64`/`usr/lib`/`usr/lib64`、Debian/Ubuntu multiarch 的
  `usr/lib/<triple>`（`<triple>` 形如 `x86_64-linux-gnu`），以及顶层 triple
  布局的 `<sysroot>/<triple>/lib`、`<sysroot>/<triple>/usr/lib`。只有非标准
  布局才需要手工补 `[cross].lib_dirs`。
- `[package].files` / `[package].dirs` 带入的额外 ELF/Mach-O 也会参与依赖闭包
  和 RPATH/install name 重写；不能只保证主程序能加载依赖。
- 系统库不打包；项目自身和第三方库复制到 staging；非系统依赖无法解析时
  打包失败。Windows 不收集 MSVC 运行库；macOS 跳过 `/usr/lib`、
  `/System/Library` 与 `/Library/Frameworks`，其余 `.framework` 按框架目录
  整体复制。
- GLIBC（仅 Linux）：动态 ELF 用 `readelf --version-info` 统计最高需求；配置
  `max_glibc` 后打包时超出上限即失败。设置了 `max_glibc` 但缺 `readelf`
  或 `readelf` 执行失败时，无法证明约束成立，打包也会失败；`--list` 只警告、
  不拦截。
- 配置 `max_glibc` 时即使有显式架构也不能省掉 `readelf`（GLIBC 审计需要它）；
  其余按实际产物判定的工具需求见"工具探测"。

## Qt 部署

Linux：

- 通过 `NEEDED` 判断 Qt5/Qt6，复制插件类别 `platforms`、`imageformats`、
  `iconengines`、`styles`；`platforms` 默认只复制 `platform_plugins`
  列出的平台插件；链接 QtSql 时追加 `sqldrivers`；`extra_plugins` 追加其他
  类别。
- 复制翻译文件并生成 `qt.conf`；插件依赖同样通过 `readelf NEEDED` 递归收集。
- 必需平台插件缺失依赖时整体失败，可选插件失败只告警并跳过；插件根目录
  无法确定或一个平台插件都没部署成功时按配置错误退出。

macOS：应用链接 Qt 时调用 `macdeployqt -always-overwrite`。产物必须是 `.app` bundle：CMake 用 `MACOSX_BUNDLE` 并安装
整个 bundle，qmake 用 `CONFIG += app_bundle`。`macdeployqt` 缺失、主程序不在
bundle 内时按配置错误退出。`[qt].macdeployqt` 可显式指定工具；签名/公证不在
cxx-pkg 内完成。

`qt.conf`（Linux 写在可执行文件所在目录；Qt 的 INI 格式，不是 TOML）：

```ini
[Paths]
Prefix=.
Plugins=plugins
Libraries=lib
Translations=translations
```

`Prefix` 相对 `qt.conf` 所在目录计算：默认布局下是 `.`，可执行文件位于
`bin/` 时为 `..`。

RPATH（Linux）：

```text
<app>                         $ORIGIN/lib
lib/*.so                      $ORIGIN
plugins/<category>/*.so       $ORIGIN/../../lib
```

Windows：windeployqt 部署运行时、插件与翻译，DLL 由系统加载器按可执行文件
目录搜索，没有 RPATH 与 `qt.conf` 生成步骤。查找顺序、`--no-translations`/
`--qmldir`、GUI 程序的平台插件要求、`[qt].extra_plugins` 不生效等平台细节
见 [Windows 支持](windows.md)。

macOS 的 Qt framework 由 `macdeployqt` 放入
`<App>.app/Contents/Frameworks`，非 Qt 依赖再由 Mach-O 收集器补齐。

## 安装目录布局

Linux 默认 `install_dir = /opt/<name>`：

```text
/opt/<name>/
  <name>          # 主程序（可位于 bin/ 等子目录，按 target 名定位）
  qt.conf
  lib/            # 收集到的动态库
  plugins/        # Qt 插件
  translations/   # Qt 翻译
```

可执行文件可以被安装到 `install_dir` 之外（例如 qmake 绝对 `target.path`），
这类路径同样会被定位和打包。Windows 包是自包含目录：`[package].install_dir`
留空（或 `.`），staging 根目录就是包根目录，Qt DLL、插件与补齐的第三方 DLL
都放在可执行文件旁边，`[package].files/dirs` 的目标相对包根目录。

### 符号链接

staging 里的符号链接在写包前统一归一，保证四种格式内容一致且不泄漏构建机
路径：

- 相对链接原样保留；
- 绝对链接指向目标机安装树内（`[package].install_dir` 下）时改写为等价相对
  链接（安装规则生成的合法目标机绝对链接仍然可用）；
- 绝对链接指向 staging 内的构建机路径时改写成相对链接；
- 其余绝对链接（安装树之外的构建机路径、悬空目标）按打包错误拒绝——保留会
  把构建机路径写进包、目标机上悬空，deb 还会把它解引用成宿主文件内容。

`[package].files` / `[package].dirs` 的源树走同一套判定：复制前检查源树里的
符号链接，绝对链接按配置错误拒绝（`--check-config` 与打包同一结论，避免
`/etc/hostname` 这类宿主文件内容被解引用进包），相对链接原样保留。

## 输出格式

| 格式 | 文件名 | 平台 | 外部工具 | 要点 |
| --- | --- | --- | --- | --- |
| tar.gz | `<name>-<version>-<arch>.tar.gz` | 全部 | 无 | staging 原样打包（保留构建用户属主，按归档惯例） |
| zip | `<name>-<version>-<arch>.zip` | 全部 | 无 | 条目排序、固定时间戳 1980-01-01；文件流式写入（内存不随文件大小增长）；目录（含空目录）显式写目录条目；Windows 按扩展名固定权限，POSIX 保留源文件权限；符号链接写标准链接条目 |
| run | `<name>-<version>-<arch>.run` | Linux | 无 | shell + gzip 自解压，默认安装到 `/opt/<name>`（写 `/opt` 需相应权限），支持 `DESTDIR`；安装 payload 记录 `root:root`（0:0），以 root 安装后文件属主为 root |
| deb | `<name>_<version>_<arch>.deb` | Linux | `dpkg-deb`（`fakeroot` 可选；缺失时用 `--root-owner-group`） | `Depends` 来自 `[package].depends`；staging 顶层的 `DEBIAN/` 不并入控制区（控制区只由工具生成，命中时告警跳过） |
| rpm | `<name>-<version>-1.<arch>.rpm` | Linux | `rpmbuild` | `%files` 覆盖 staging 全部内容（含空格的路径加引号转义）；`Summary` 取 description 首个非空行并截断 80 字符；`License` 取 `[package].license`；关闭 debuginfo 子包；`_topdir` 与 `_tmppath` 都指向本次运行的工作目录，只读的 `/var/tmp` 不影响打包（rpmdb 不可读同样不影响 `-bb`） |
| dmg | `<name>-<version>-<arch>.dmg` | macOS | `hdiutil` | 以整个 staging 为源生成 UDZO 镜像；卷名用 `[project].name`；不做签名/公证 |

请求的格式不在当前平台支持范围内按配置错误退出（Windows 只支持 `tar.gz`、
`zip`；macOS 只支持 `tar.gz`、`zip`、`dmg`）。架构名由产物探测：Linux 按
ELF 机器类型得到 `x86_64`、`aarch64` 等，Windows 按 PE 机器类型得到 `win64`
等，macOS 按 Mach-O CPU type 得到 `x86_64`/`arm64`，同时含两者的 fat 二进制
记为 `universal2`；配置 `[package].arch` 时按格式
归一化常见别名（`x86_64→amd64` deb、`armhf→armv7hl` rpm）；macOS 上统一用
Mach-O 架构名（`aarch64`/`arm64` 都归一为 `arm64`，`amd64`/`x86_64` 归一为
`x86_64`），与自动探测的包名一致；未知值原样使用。`[package].checksums = true` 时为生成的安装包写出 `SHA256SUMS`
（权限与其它包产物一致，按 umask 默认值）。`checksums = false` 时不写校验和，
并删除上一次运行留下、且确认由本工具生成的陈旧 `SHA256SUMS`（格式为
`<64 位小写 hex><两个空格><裸文件名>` 且文件名以本次 `[project].name` 的包名
前缀开头；用户自定义的同名文件原样保留），避免旧清单继续指向旧包。
一次运行请求多个格式时，任一格式失败会删除本次运行已写出的包文件（运行
开始前就存在的同名旧产物不动），失败运行不会在 `out_dir` 留下没有
`SHA256SUMS` 的半成品：校验和写入失败时，本次运行写出的包会被回滚删除并
给出可操作错误（检查磁盘空间/写权限，或改用 `checksums = false`）。每个
writer 先写同目录临时文件、成功后原子替换最终
产物；旧产物在写包开始时移到备份名，失败时原样移回、成功后删除，因此失败
运行不会截断或覆盖上一次成功的产物。

## 工具探测

| 工具 | 用途 | 何时必需 |
| --- | --- | --- |
| `cmake` 或 `qmake` + `make` | 构建 | 构建模式（`build.no_build = true` 不需要） |
| `readelf` | 架构识别、动态依赖、GLIBC 审计 | Linux 上需要探测架构或有动态 ELF；交叉模式用 `[cross].readelf` |
| `ldd` | soname → 实际路径 | Linux 动态产物（交叉模式不需要） |
| `patchelf` | 重写 RPATH | Linux 产物含动态库（静态产物不需要） |
| `install_name_tool` | Mach-O install name 重写 | macOS 且需要收集/改写依赖 |
| `hdiutil` | 生成 dmg | 请求 `dmg` |
| `windeployqt` | Windows Qt 部署 | Windows 且应用链接 Qt |
| `macdeployqt` | macOS Qt 部署 | macOS 且应用链接 Qt，产物为 `.app` |
| `dpkg-deb` / `fakeroot` | 打 deb | 请求 `deb`；`fakeroot` 缺失时用 `dpkg-deb --root-owner-group`，要求 dpkg-deb 1.19+ |
| `rpmbuild` | 打 rpm | 请求 `rpm` |

`--check-config` / `--dry-run` 会检查工具：构建工具与格式工具缺失直接报配置
错误；构建模式下未配置 `[package].arch` 时 `readelf` 缺失直接报错，
`ldd`/`patchelf` 缺失只告警，预编译静态入口不要求 `ldd`/`patchelf`。

平台差异见 [Windows 支持](windows.md) 与 [macOS 支持](macos.md)，配置示例见
[examples/](../../examples/pkg/)。
