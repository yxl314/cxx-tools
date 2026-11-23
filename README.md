# cxx_tools

C++ / Qt 项目工具集：审计、构建测试流水线、批量排版、构建打包，合为一个仓库、
一个发行包（`cxx-tools`）、四个工具入口加一个统一分发入口（共五个命令）。

| 入口命令 | 模块 | 说明 |
| --- | --- | --- |
| `cxx-audit` | `cxx_tools.audit` | 兼容性规则、clang-tidy、PMD CPD、ASan/UBSan、Valgrind |
| `cxx-ci` | `cxx_tools.ci` | `clean -> configure -> build -> test` 流水线 |
| `cxx-standardize` | `cxx_tools.standardize` | 基于 clang-format / clang-tidy 的批量排版与风格处理 |
| `cxx-pkg` | `cxx_tools.pkg` | 构建、依赖收集、Qt 部署、打包（tar.gz/zip/.run/.deb/.rpm） |
| `cxx-tools` | `cxx_tools` | 统一入口，按子命令转发到上面四个工具 |

公共基础设施（TOML 子集解析、平台探测、进程执行、路径与文件、错误码、日志）
集中在 `cxx_tools.common`；四个工具包之间互不导入。

## 环境要求

- Python 3.8+，运行时只依赖标准库。
- 具体工具依赖见各模块文档：`docs/modules/<模块>/`。

## 安装与运行

```bash
pip install .
cxx-audit --help
cxx-ci --help
cxx-standardize --help
cxx-pkg --help
```

从源码运行：

```bash
PYTHONPATH=src python3 -m cxx_tools audit --help
PYTHONPATH=src python3 -m cxx_tools.audit --help
```

## 测试

```bash
python3 tests/run.py
```

输出 `TEST-RESULT tests=... failures=... errors=... skipped=... blocked=...`；
仅剩 BLOCKED（环境缺必需工具）时退出 3，真实 failure/error 退出 1，
二者都不算通过。

## 质量门禁

```bash
python3 tools/quality.py arch   # import 图、已删除兼容壳与未使用导入自检
python3 tools/quality.py dup    # PMD CPD + 语义重复（需要 pmd）
```

`dup` 缺 pmd 时以 3（BLOCKED）退出，不把"没检查"当成通过；阈值与 allowlist
见 `tools/quality.py` 的 `DUP_POLICY`，审查记录见
[docs/reports/duplication.md](docs/reports/duplication.md)。

## 目录

| 路径 | 内容 |
| --- | --- |
| `src/cxx_tools/common/` | 公共基础设施（TOML、平台、进程、路径/文件、错误、日志、CLI 骨架） |
| `src/cxx_tools/{audit,ci,standardize,pkg}/` | 四个工具包，彼此不 import |
| `tests/` | unit / integration / smoke / probes / quality 五级测试 |
| `tools/` | 重复度统计、语义重复扫描与质量门禁 |
| `examples/` | 四个工具的配置样例 |
| `docs/` | 迁移记录、模块文档、重复度审查报告 |

## 状态

由 `cxx_audit` / `cxx_ci` / `cxx_pkg` 三仓快照合并而来，见
[docs/migration.md](docs/migration.md)。当前版本 1.0.0：四个工具共享
`common` 一层基础设施，单发行包 `cxx-tools`，五个入口命令。

验证记录（细节见迁移记录）：

- Linux 环境：全量 1,553 例，0 failure/error；1 个 BLOCKED（rpmbuild 探针，
  环境未安装，按约定不算通过），11 个平台 skip。
- Windows 10 环境：全量 1,553 例，0 failure/error；0 个 BLOCKED（pmd 可用，
  dup 门禁通过），63 个平台 skip。
- 发行包：wheel 与 sdist 都能在干净 venv 安装，五个入口命令与
  `cxx-tools` 分发器均输出 1.0.0。

## 许可证

MIT，见 [LICENSE](LICENSE)。
