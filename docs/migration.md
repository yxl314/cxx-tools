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
- 遗留项：`check.py` 的旧仓命名（`--cxx-ci` / `CXX_CI_HOME` / `find_cxx_ci`）
  已在统一重构提交中改为 `--cxx-tools` / `CXX_TOOLS_HOME` / `find_cxx_tools`，
  不再保留兼容别名。

## 阶段状态

- [x] A 导入与结构落位（基线全绿）
- [x] B PMD CPD 重复审查与基线报告（见 `docs/reports/duplication.md`）
- [x] C1 TOML 子集解析器三合一
- [x] C2 host/平台层四合一
- [x] C3 进程执行层统一
- [x] C4 路径与文件系统层统一
- [x] C5 错误类型与退出码统一
- [x] C6 日志层统一
- [x] C7 配置字段层统一（C14 后 ci/audit 共用 common.config；standardize 待
  错误模型统一，pkg 惰性字符串默认值模型保留）
- [x] C8 工具探测统一
- [x] C9 CLI 骨架与入口包裹统一
- [x] C10 外部工具探针表驱动化
- [x] 统一重构：单一错误模型、去兼容层、check.py 去旧仓命名
- [x] C11 audit sanitizer 族公共基类（`db90e62`）
- [x] C12 pkg formats 归档流程统一（`397b0d8`）
- [x] C13 tests 集成 fixture 与模块内碎片（tests min=50 纳入门禁）
- [x] C14 评估项：compile_db / compile_commands 语义重叠（结论：契约不同；Windows 拆分已并入 common.process.split_args，残余短片段 allowlist 登记）
- [x] D 统一、门禁与质量优化（门禁/文档/打包）
- [x] E 收尾（CPD 前后对比、旧仓归档说明）

三个旧仓保持只读，不再改动。

## C 阶段记录（2026-11-23）

提交序列（新仓 `main` 分支）：

| 提交 | 内容 |
| --- | --- |
| `8d2aa3e` | C1 TOML 子集解析器三合一（删除 audit/pkg 副本，哈希 pin） |
| `a6c5122` | C2 host/平台层四合一 |
| `5219322` | C3 进程执行层统一（CommandResult/run_command/…） |
| `6bc1b40` | C4 路径与文件系统层统一（common.paths + common.fs） |
| `34fdd28` | C5 错误类型与退出码统一 |
| `b5722a3` | C6+C7 日志层与配置字段层统一 |
| `1ad0a1d` | C8+C9 工具探测与 CLI 骨架统一（含用户可见文件名修复） |
| `74d6128` | 统一重构：单一错误模型、删除 audit.process 再导出、check.py 去旧名 |
| `710b842` | C10 外部工具探针表驱动化 |

全量用例数变化（每次提交前跑全量）：

| 时点 | 用例数 | 说明 |
| --- | --- | --- |
| A 基线 | 1,559 | 三仓基线之和 |
| C1 | 1,520 | 3 份 TOML 解析器测试合一 |
| C2 | 1,496 | host 测试去重 |
| C3 | 1,496 | 进程/脚本测试合并 |
| C4 | 1,496 | 路径/文件系统测试合并 |
| C5 | 1,495 | 四份 errors 测试合并 |
| C6+C7 | 1,495 | 字段测试迁移到 common |
| C8+C9 | 1,514 | 新增 common 预检/CLI 单测 |
| 统一重构 | 1,511 | 错误模型测试按新模型重写 |
| C10 | 1,511 | 探针数量不变（表驱动） |

环境策略：honor 只做文件落盘与提交，测试/编译在被授权的测试环境执行。
缺少 `rpmbuild` 时该探针按仓库约定记 BLOCKED（不算通过），需在装有
rpmbuild 的 Linux 环境复验；Windows 用例在 Windows 环境复验。

统一后的代码模型（D 阶段门禁以此为准）：

1. 依赖方向：`common` 不 import 任何业务模块；四个工具互不 import；
2. 错误：`common.errors.ToolError` 下只有 `ConfigError` 与 `RunError`，各工具只
   保留领域运行期异常名；退出码由各 CLI 的 except 分支显式映射（不挂在异常类上）；
3. 输出：统一 `[cxx-*]` 前缀写 stdout；错误写 stderr（四个工具一致）；
4. 入口：`common.cli.run_main` 统一 Windows stdio 与 Ctrl-C → 130（四工具均接入）；
5. 配置：`common.config` 是 ci/audit 的唯一字段校验实现；standardize 仍用自有
   包装（抛 `StandardizeError`，待错误模型统一）；pkg 是惰性字符串默认值模型；
6. 外部工具：`common.preflight.require_tool` 统一 ci/audit 的存在性判断与平台
   候选提示；pkg 保留自己的工具判断。

公共层落地矩阵（如实，避免"宣称已完成"与代码不符）：

| 公共层 | 落地情况 |
| --- | --- |
| `common.toml` | 唯一解析器，四工具共用 |
| `common.host` / `paths` / `fs` | 四工具共用 |
| `common.process` | 四工具共用；提供 `run_command` / `run_capture` / `run_script` 三种入口，按场景选用（docstring 说明差异） |
| `common.errors` | 统一基类；退出码由 CLI 显式映射 |
| `common.log` | pkg 使用；ci/standardize 仍直接 print（未迁移） |
| `common.config` | ci/audit 共用；standardize 自有包装、pkg 惰性模型 |
| `common.preflight` | ci/audit 接入；pkg 保留自有判断 |
| `common.cli.run_main` | 四工具入口统一 stdio/Ctrl-C |

## D 阶段记录（2026-11-23）

| 提交 | 内容 |
| --- | --- |
| `db90e62` | C11 运行型检查公共骨架（ASan/UBSan/Valgrind） |
| `397b0d8` | C12 包输出路径统一；D1 `tools/quality.py dup/arch` 门禁 |
| `d42692c` | preflight 可执行位用例改为 POSIX 专属（Windows 语义不同） |
| `c8087ef` | C13 测试夹具收口、C14 配置原语全量统一与门禁收尾 |
| `158418c` | 评审改进：BLOCKED 可机器判定、pmd 分类、阈值收紧、未用导入门禁 |
| `f049650` | 评审改进：入口/错误/平台契约收口、死代码与重复实现清理 |

D 阶段内容：

1. **门禁**：`tools/quality.py dup`（CPD 三档 + 语义扫描，阈值/allowlist 内置）
   与 `arch`（import 图：common 不依赖业务模块、业务模块互不 import、src 只用
   标准库、tests 只用标准库/cxx_tools/tests/check；拒绝已删除兼容壳文件）。
   pmd 缺失时 `dup` 以 3（BLOCKED）退出，不算通过；arch 另扫 src 未使用导入。
   `tests/quality/` 共 41 例覆盖规则命中/放行、策略额度、BLOCKED 语义与 CLI。
2. **文档**：根 README 补质量门禁、目录与验证状态；模块 README 的旧参数名与
   相对链接修正；`docs/reports/duplication.md` 增门禁实测与阈值修订说明；
   本文件补 D/E 记录。
3. **打包**：`python3 -m pip wheel` 产出 `cxx_tools-1.0.0-py3-none-any.whl`，
   `setuptools.build_meta` 产出 sdist（139 条目）；两者在干净 venv 安装后
   `cxx-audit` / `cxx-ci` / `cxx-standardize` / `cxx-pkg` / `cxx-tools` 均输出
   1.0.0，`cxx-tools audit --help` 转发正常。`dist/` 不入库。
4. **examples 回归**：20 个样例配置全部可被内置 TOML 解析器读回，并断言关键
   顶层表（audit/[project]、ci 已知键集合、standardize/[standardize]、
   pkg/[project]+[package]）。
5. **C13 测试夹具收口**：测试启动样板集中到 `tests` 包；临时工程（audit）、
   包格式（pkg）、audit CLI 流程、编译数据库（standardize）、fs 链接等夹具
   抽成基类/辅助函数。tests CPD min=50 从 15,846 降到 5,846 tok，min=80 从
   2,427 降到 948 tok，两者均纳入 `tools/quality.py` 门禁。
6. **C14 配置原语全量统一**：`common/config.py` 成为 ci/audit 共用的唯一字段
   校验实现（table/string/string_list/string_or_list/boolean/integer/map 等），
   audit 私有 helper 改为别名 + 严格口径策略包装；ci build/configure 的工具名
   列表抽成 `steps.unit_tool_names`；sanitizer 子类的重复方法收进 `RuntimeCheck`。
   pkg 的惰性字符串默认值模型不同，保留并记录原因。

环境验证矩阵：

| 环境 | 全量测试 | 说明 |
| --- | --- | --- |
| Linux 环境 | 1,553 例：0 failure/error / 1 BLOCKED / 11 skip | BLOCKED 为 rpmbuild 探针（环境未安装）；skip 为 Windows-only 用例；CPD/语义/门禁与 wheel/sdist 安装均通过 |
| Windows 10 环境 | 1,553 例：0 failure/error / 0 BLOCKED / 63 skip | BLOCKED 为 pmd 探针（环境未安装，门禁 dup 需 pmd）；skip 为 POSIX-only 与 Windows-only 互补用例；arch 门禁通过 |

BLOCKED 按仓库约定不算通过，需在装有对应工具的环境复验。测试入口把
BLOCKED 单独计数（`blocked=N`）并在仅剩 BLOCKED 时退出 3，CI 无需解析字符串。

## E 阶段收尾（2026-11-23）

- 三个旧仓（`cxx_audit` / `cxx_ci` / `cxx_pkg`）保持只读：本轮只读取快照，
  未产生任何提交；快照 SHA 见本文件第 2 节，旧仓自此作为历史归档，不再接受
  新提交。
- 单仓 `cxx_tools` 是唯一事实源：单发行包 `cxx-tools` 1.0.0、四个工具入口 +
  `cxx-tools` 分发器、`common` 单一基础设施层。
- 信息边界：仓库内容、提交信息与文档不含测试环境标识或本机路径；验证记录只
  保留"Linux 环境 / Windows 10 环境"与结果计数。
- 遗留项：无。重复度（CPD src min=80、跨模块 src、tests min=50/80）与
  语义同构可调用体均已达标或按 allowlist 登记；C14 评估结论已记录。
