# cxx_tools

C++ / Qt 项目工具集：一个仓库、一个发行包 `cxx-tools`，包含四个工具与一个
统一入口。

| 命令 | 模块 | 用途 |
| --- | --- | --- |
| `cxx-audit` | `cxx_tools.audit` | 兼容性规则、clang-tidy、PMD CPD、ASan/UBSan/Debug 构建产物；配置 `[test]` 后构建并运行 sanitizer 测试 |
| `cxx-ci` | `cxx_tools.ci` | `gate -> clean -> configure -> build -> test` 流水线 |
| `cxx-standardize` | `cxx_tools.standardize` | clang-format / clang-tidy 批量排版与风格处理；`--rename` 按 `.clang-tidy` 修复命名 |
| `cxx-pkg` | `cxx_tools.pkg` | 构建、依赖收集、Qt 部署、打包 |
| `cxx-tools` | `cxx_tools` | 按子命令分发到上面四个工具 |

公共基础设施在 `cxx_tools.common`；四个工具包之间互不导入。

## 环境要求

- Python 3.11+，运行时只依赖标准库（TOML 解析使用标准库 `tomllib`）。
- 支持 Linux、Windows 与 macOS；各工具的外部命令依赖见对应模块文档
  （macOS 打包见 [`docs/pkg/macos.md`](docs/pkg/macos.md)）。

## 快速开始

每个工具默认读取当前目录下自己命名的配置文件（`-c/--config` 可指定其它
位置）。先做只读校验，再执行真正的工作：

| 工具 | 默认配置 | 最小配置 | 校验 / 运行 |
| --- | --- | --- | --- |
| `cxx-audit` | `audit.toml` | `[project]` 的 `name` 与 `target`（只跑非构建检查时 `target` 可省） | `cxx-audit --check-config` / `cxx-audit all` |
| `cxx-ci` | `ci.toml` | `[test] framework = "ctest"`（CMake + CTest） | `cxx-ci --check-config` / `cxx-ci` |
| `cxx-standardize` | `standardize.toml`（可选） | 可不写配置 | `cxx-standardize --check`（只算差异）/ `cxx-standardize` / `cxx-standardize --rename`（命名规范化） |
| `cxx-pkg` | `cxx_pkg.toml` | `[project] name`/`version` + `[package] formats` | `cxx-pkg --check-config` / `cxx-pkg` |

`cxx-standardize` 没有 `--check-config`：不给配置文件也能直接运行，配置只在
需要覆盖默认值时才写。完整示例见 [`examples/`](examples/)，字段与平台差异
见下文"文档"一节的各工具文档。

## 安装与运行

```bash
python3 -m pip install .
cxx-audit --help
cxx-ci --help
cxx-standardize --help
cxx-pkg --help
cxx-tools audit --help
```

从源码运行：

```bash
PYTHONPATH=src python3 -m cxx_tools.audit --help
```

## 配置约定

四个工具共用同一套配置习惯；各工具的具体键名、默认值与相对路径基准见各自
文档（键值语义互不改变）。

### 文件与解析

- 配置文件均为 TOML，UTF-8 编码，允许带 BOM；解析使用标准库 `tomllib`
  （TOML 1.0）。
- 读取统一走 `cxx_tools.common.config.load_toml`：文件不存在、无法读取、
  非 UTF-8、TOML 语法错误都转成 `ConfigError`，四个工具的文案一致。

### 类型

- 字符串只接受 TOML 字符串；布尔只接受 `true`/`false`；整数只接受 TOML
  整数。`"true"`、`"4"`、`4.0` 这类"看起来像"的写法一律报配置错误。
- 列表只接受 TOML 数组（`["tar.gz", "deb"]`），不接受逗号/分号分隔字符串
  （`"tar.gz,deb"`）；数组元素必须是非空字符串。
- 例外是值本身可以是"单个命令或命令数组"的字段（`clang_tidy`、`command`、
  `extends`）：字符串写法和数组写法都合法，具体含义见各工具文档（例如
  `clang_tidy` 数组是按序探测的候选，`command` 数组是 argv）。
  `commands`（ci 测试命令）的单项可以是 shell 字符串或 argv 数组。

### 未知键与空值

- 未知键、未知表一律报 `ConfigError`，不做静默忽略或宽松合并。
- 键缺失时使用该键的默认值；显式空数组表示真正的空列表，不回退默认值。
- 必填字段（路径、命令等）为空报配置错误；可选字符串允许为空，
  空值是否回退默认值由字段语义决定（见各工具文档；例如 ci 的显示名与
  路径字段把空值视为未设置，回退默认值）。

### 路径解析

四个工具采用同一坐标：除"定位项目根"与"配置文件包含"两类引导字段外，
配置中的相对路径一律相对项目根。

- 相对配置文件目录：各工具的 `[project].root`；standardize 的
  `[standardize].extends`（相对包含该键的配置文件）。
- 相对项目根：其余项目路径，包括源码/入口文件、构建目录、报告、输出、
  定位编译数据库的路径与工具配置。
- 不属于普通配置路径的例外：`[test].executables` 是构建产物定位规则
  （ci 相对项目根；audit 先按本变体构建目录、再按项目根）；pkg 的
  `[package].install_dir` 在 POSIX 必须是绝对路径（Windows 只允许留空或
  `.`）。

这样配置文件放在任何位置都不改变这些项目路径的含义。

### 测试相关配置

- `[test]`：cxx-audit 只用于 `asan-test`/`ubsan-test`（构建并运行
  sanitizer 测试）；cxx-ci 用于流水线的 test 阶段；cxx-standardize 与
  cxx-pkg 不读取它。
- `[test_project]`：cxx-ci 与 cxx-standardize 共用
  `cxx_tools.common.test_project` 的统一解析，同一份配置在两个工具中
  字段、默认值与路径语义一致（`build_args` 只来自该表、不继承主工程，且
  没有 qmake 专用的 `qmake_args`）。cxx-audit 的 `[test_project]` 只描述
  要构建的 sanitizer 测试工程，字段更少（不含 `build_args`/`clean_paths`）。

### 错误与退出码

- 配置错误统一抛 `cxx_tools.common.errors.ConfigError`，信息形如
  `配置位置.键 说明`（例如 `config.project.jobs must be >= 1`）。
- 各工具 CLI 捕获配置错误后按既有前缀写到 stderr（`[cxx-audit] config
  error:`、`[cxx-ci] error:`、`[cxx-standardize] error:`、`[cxx-pkg]
  ERROR:`）并返回 2；用户中断返回 130。检查/阶段/打包失败等其余退出码见
  各工具文档。

## 测试

```bash
python3 tests/run.py
```

输出 `TEST-RESULT tests=... failures=... errors=... skipped=... blocked=...`。
仅 BLOCKED（环境缺必需工具）时退出 3，真实 failure/error 退出 1；两者都不算
通过，skip 只表示平台不适用。

## 目录

| 路径 | 内容 |
| --- | --- |
| `src/cxx_tools/common/` | TOML、配置读取、平台、进程、路径/文件、编译数据库、工具预检、错误、日志、CLI 骨架 |
| `src/cxx_tools/{audit,ci,standardize,pkg}/` | 四个工具包 |
| `tests/` | unit / integration / smoke / probes / support |
| `examples/` | 各工具配置样例 |
| `docs/` | 模块文档 |

## 文档

- [cxx-audit](docs/audit/README.md)
- [cxx-ci](docs/ci/README.md)
- [cxx-standardize](docs/standardize/README.md)
- [cxx-pkg](docs/pkg/README.md)

## 许可证

MIT。
