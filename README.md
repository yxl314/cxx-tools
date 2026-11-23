# cxx_tools

C++ / Qt 项目工具集：一个仓库、一个发行包 `cxx-tools`，包含四个工具与一个
统一入口。

| 命令 | 模块 | 用途 |
| --- | --- | --- |
| `cxx-audit` | `cxx_tools.audit` | 兼容性规则、clang-tidy、PMD CPD、ASan/UBSan、Valgrind |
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

## 配置格式

所有工具的配置文件均为 TOML，由内置子集解析器读取：支持表、点分键、行内表、
数组、字符串、布尔、整数（十/十六/八/二进制）与浮点；不支持日期时间、多行
字符串和数组表。支持范围内的写法按 TOML 1.0 严格校验，未知键报配置错误。
配置为 UTF-8 编码，允许带 BOM。

## 测试与门禁

```bash
python3 tests/run.py
```

输出 `TEST-RESULT tests=... failures=... errors=... skipped=... blocked=...`。
仅 BLOCKED（环境缺必需工具）时退出 3，真实 failure/error 退出 1；两者都不算
通过，skip 只表示平台不适用。

```bash
python3 tools/quality.py arch   # import 图、兼容壳与未使用导入
python3 tools/quality.py dup    # CPD + 语义重复（需要 pmd）
```

阈值与 allowlist 见 `tools/quality.py` 的 `DUP_POLICY` / `DUP_ALLOWLIST`。

## 目录

| 路径 | 内容 |
| --- | --- |
| `src/cxx_tools/common/` | TOML、平台、进程、路径/文件、错误、日志、CLI 骨架 |
| `src/cxx_tools/{audit,ci,standardize,pkg}/` | 四个工具包 |
| `tests/` | unit / integration / smoke / probes / quality |
| `tools/` | 重复度统计、语义扫描与质量门禁 |
| `examples/` | 各工具配置样例 |
| `docs/` | 模块文档 |

## 文档

- [cxx-audit](docs/audit/README.md)
- [cxx-ci](docs/ci/README.md)
- [cxx-standardize](docs/standardize/README.md)
- [cxx-pkg](docs/pkg/README.md)

## 许可证

MIT，见 [LICENSE](LICENSE)。
