# cxx_tools

C++ / Qt 项目工具集：一个仓库、一个发行包 `cxx-tools`，包含四个工具与一个
统一入口。

| 命令 | 模块 | 用途 |
| --- | --- | --- |
| `cxx-audit` | `cxx_tools.audit` | 兼容性规则、clang-tidy、PMD CPD，以及 ASan/UBSan/Debug 构建产物（只构建） |
| `cxx-ci` | `cxx_tools.ci` | `clean -> configure -> build -> test` 流水线 |
| `cxx-standardize` | `cxx_tools.standardize` | clang-format / clang-tidy 批量排版与风格处理 |
| `cxx-pkg` | `cxx_tools.pkg` | 构建、依赖收集、Qt 部署、打包 |
| `cxx-tools` | `cxx_tools` | 按子命令分发到上面四个工具 |

公共基础设施在 `cxx_tools.common`；四个工具包之间互不导入。

## 环境要求

- Python 3.8+，运行时只依赖标准库。
- 各工具的外部命令依赖见对应模块文档。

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

- 配置文件均为 TOML，UTF-8 编码，允许带 BOM；由内置子集解析器读取：支持表、
  点分键、行内表、数组、字符串、布尔、整数（十/十六/八/二进制）与浮点，
  不支持日期时间、多行字符串和数组表。支持范围内的写法按 TOML 1.0 严格校验。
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
- `[build].install` 是三态开关，接受 TOML 布尔或字符串 `"auto"`；
  `[qt].enabled` 只接受 `false`/`"auto"`；`true` 非法（不再按 `auto` 处理）。
  其余字符串（如 `"off"`）报错。

### 未知键与空值

- 未知键、未知表一律报 `ConfigError`，不做静默忽略或宽松合并。
- 键缺失时使用该键的默认值；显式空数组表示真正的空列表，不回退默认值。
- 必填字段（路径、命令等）为空报配置错误；可选字符串允许为空，
  空值是否回退默认值由字段语义决定（见各工具文档；例如 ci 的显示名与
  路径字段把空值视为未设置，回退默认值）。

### 路径解析

四个工具采用同一坐标：除用于定位项目根的引导字段外，配置中的相对路径
一律相对项目根。

- 引导字段（相对配置文件目录）：audit 的 `[project].root`、pkg 的
  `[project].root`、ci 的 `[project].root`、standardize 的
  `[project].root`。
- 其余路径，包括源码、入口文件、构建目录、报告、输出与工具配置，全部
  相对项目根。

这样配置文件放在任何位置都不改变这些路径的含义。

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
