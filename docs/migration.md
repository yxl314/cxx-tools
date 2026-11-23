# 三仓合并迁移记录

本仓库由 `cxx_audit`、`cxx_ci`、`cxx_pkg` 三个仓库的快照合并而成。合并只做
"搬运 + 机械改名 + 结构落位"，不改行为；等价性由三仓既有测试全量验收。

## 快照来源

| 源仓库 | 快照 SHA | 源版本 | 用例数 | 测试文件数 |
| --- | --- | --- | --- | --- |
| cxx_audit | `78f0907d8aca64898f5a0f7bcea2a5ae03e471b6` | 0.4.3 | 521 | 39 |
| cxx_ci | `e8523a96158a881a5dbd139e137a37883f0cb793` | 0.2.3 | 534 | 54 |
| cxx_pkg | `eb6f0f1fea8a5704b849840a6b83c36e7958dbb7` | 0.4.3 | 504 | 46 |

合并时三仓工作区均为干净状态；`.git`、`__pycache__`、`*.pyc` 不导入。

## 结构与改名映射

| 源路径 | 新路径 |
| --- | --- |
| `cxx_audit/src/cxx_audit/` | `src/cxx_tools/audit/` |
| `cxx_ci/src/cxx_ci/ci_tool/` | `src/cxx_tools/ci/` |
| `cxx_ci/src/cxx_ci/standardize_tool/` | `src/cxx_tools/standardize/` |
| `cxx_ci/src/cxx_ci/common/` | `src/cxx_tools/common/` |
| `cxx_pkg/src/cxx_pkg/` | `src/cxx_tools/pkg/` |
| `<仓库>/tests/<级别>/...` | `tests/<级别>/<模块>/...` |
| `<仓库>/tests/support/bootstrap.py`、`requirements.py` | `tests/support/`（三仓逐字节相同，保留一份） |
| `<仓库>/tests/support/<其余>.py` | `tests/support/<模块>/` |

规则：

- 包名：`cxx_audit` -> `cxx_tools.audit`，`cxx_ci.ci_tool` -> `cxx_tools.ci`，
  `cxx_ci.standardize_tool` -> `cxx_tools.standardize`，`cxx_ci.common` ->
  `cxx_tools.common`，`cxx_pkg` -> `cxx_tools.pkg`。
- 测试文件里的 `PROJECT_ROOT = ... parents[N]` 按新目录深度改写，测试仍可单独运行。
- 命令行参数、配置文件、配置键、退出码、输出前缀一律不变。
- 版本号收敛到 `cxx_tools.__version__`（唯一来源），当前 1.0.0。

## 验收方式

1. `python3 tests/run.py` 全量通过，用例数等于三仓基线之和；
2. 逐模块用例数按映射表与基线一一对应（脚本比对，见阶段记录）；
3. 三仓测试中仅有的 11 个 Windows-only skip 保持不变。

## A 阶段验收记录（2026-11-23）

- 运行环境：honor（aarch64 Linux，Python 3.12.3）。
- 全量测试：`python3 tests/run.py` -> `TEST-RESULT tests=1559 failures=0
  errors=0 skipped=11`（约 65 s）。
- 逐模块等价：三仓基线 139 个测试模块经映射后，与合并仓实测的 139 个模块
  逐项用例数一致（0 偏差）；总数 1,559 = 521 + 534 + 504。
- skip 11 项全部是 cxx_pkg 的 Windows-only 用例（POSIX 平台不适用），与基线相同。
- 入口自检：`cxx_tools`、`cxx_tools.audit`、`cxx_tools.ci`、`cxx_tools.standardize`、
  `cxx_tools.pkg` 的 `--version` 均输出 1.0.0；`python3 check.py --help` 正常。
- 遗留项：`check.py` 的 `--cxx-ci` / `CXX_CI_HOME` / `args.cxx_ci` 命名沿用旧仓，
  为兼容既有门禁脚本而保留，在 D 阶段统一门禁时处理。

## 阶段状态

- [x] A 导入与结构落位（基线全绿）
- [x] B PMD CPD 重复审查与基线报告（见 `docs/reports/duplication.md`）
- [ ] C 抽取公共模块
- [ ] D 统一、门禁与质量优化
- [ ] E 收尾（CPD 前后对比、旧仓归档说明）

三个旧仓保持只读，不再改动。
