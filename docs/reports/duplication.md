# 重复度审查报告（B 阶段）

- 记录日期：2026-11-23
- 审查对象：`cxx_tools`（三仓合并后的单仓，commit `ed34450`）
- 语料：`src` 111 文件 / 23,594 行 / 88,219 tokens；`tests` 196 文件 / 24,215 行 / 143,299 tokens
- 工具：PMD CPD（python 语言）+ `tools/semantic_dup.py`（归一化语义重复）
- 结论用途：C 阶段抽取清单与 D 阶段门禁目标

## 1. 方法

两个口径互补：

| 口径 | 抓什么 | 工具 | 局限 |
| --- | --- | --- | --- |
| 文本克隆 | token 序列完全相同的块 | `pmd cpd -l python` | 改名重写的同构实现会漏检 |
| 语义重复 | 归一化（标识符/字面量折叠）后的同构函数与文件对 | `tools/semantic_dup.py` | 阈值需要人工判读 |

阈值：src 用 `min-tokens=30/50/80` 三档（80 作为主判据，30 用于发现碎片）；
tests 用 `80`（主判据）与 `50`（观察样板规模）。CPD 只报文本克隆；语义扫描
默认 `k=20`、文件对包含率 ≥20%、共享 gram ≥40。

复现命令：

```bash
python3 tools/dup_report.py --dir src  --min-tokens 30 --csv docs/reports/cpd-src-30.csv
python3 tools/dup_report.py --dir src  --min-tokens 80 --csv docs/reports/cpd-src-80.csv
python3 tools/dup_report.py --dir tests --min-tokens 80 --csv docs/reports/cpd-tests-80.csv
python3 tools/semantic_dup.py --dir src --json docs/reports/semantic-src.json
```

## 2. src 基线

| 阈值 | 重复块 | 重复 tokens | 跨模块块（tokens） | 模块内块（tokens） | 占 src tokens |
| --- | --- | --- | --- | --- | --- |
| min=80 | 2 | 2,682 | 2 (2,682) | 0 (0) | 3.04% |
| min=50 | 8 | 3,057 | 5 (2,859) | 3 (198) | 3.47% |
| min=30 | 36 | 4,043 | 13 (3,131) | 23 (912) | 4.58% |

跨模块组合（min=30）：`audit + common + pkg` 2,559 tokens；`ci + standardize`
391 tokens（7 块）；`audit + ci` 114 tokens（3 块）；`audit + standardize` 67 tokens（2 块）。

### 2.1 跨模块重复块与处置

| tokens | 位置 | 处置 |
| --- | --- | --- |
| 2,559 | `audit/toml_parser.py` = `common/toml_parser.py` = `pkg/support/toml_parser.py`（逐字节相同） | **C1** 抽取 `common/toml.py`，删除另两份 |
| 123 | `ci/host.py:165` ↔ `standardize/host.py:94` | **C2** 并入 `common/host.py` |
| 72 | `audit/checks/asan.py:7` ↔ `ubsan.py:6` | **C13** audit 内部 sanitizer 基底 |
| 68 | `pkg/qt/deployer.py:266` ↔ 同文件 `:316` | **C12** 文件内去重 |
| 66 / 61 | `ci/host.py:92` ↔ `standardize/host.py:66`；`ci/host.py:12` ↔ `standardize/host.py:12` | **C2** |
| 58 | `audit/config/model.py:146/183/216` 三处同构 | **C7** 配置字段 helper |
| 50 | `ci/host.py:243` ↔ `standardize/host.py:169` | **C2** |
| 43 + 34 + 32 | `audit/config/parse.py` ↔ `ci/fields.py` | **C7** `common/config_fields.py` |
| 38 | `ci/stages/build.py:87` ↔ `configure.py:63` | **C13** ci 内部命令拼装 |
| 37 + 31 | `audit/host.py:60` ↔ `ci/host.py:100`；`audit/host.py:74` ↔ `standardize/host.py:60` | **C2** |
| 36 | `audit/cli.py:468` ↔ `standardize/cli.py:219` | **C9** CLI 骨架 |
| 34 | `pkg/config/reader.py:252` ↔ 同文件 `:272` | **C7**/模块内 |
| 31 | `ci/hooks.py:132` ↔ `standardize/cli.py:183` | 随 **C3** 命令执行层统一 |
| 30 + 30 | `ci/__init__.py` ↔ `standardize/__init__.py`（`main()` 入口包裹） | **C9** 入口包裹 helper |
| 30 | `audit/checks/asan.py:107` + `ubsan.py:79` + `valgrind.py:9` 三处 | **C13** |
| 其余 ≤32 | `audit/config/parse.py` 内部、`audit/build.py`、`pkg/build/builder.py`、`pkg/preflight.py`、`pkg/deps/pe.py`、`pkg/layout.py` 等模块内碎片 | 模块内处理或保留（见 §5） |

## 3. 语义重复（CPD 漏检）

### 3.1 跨模块同构可调用体（非 toml_parser）

| 函数 | 出现位置 | 处置 |
| --- | --- | --- |
| `is_windows` | audit / ci / pkg / standardize 各 1 | **C2** |
| `exe_suffix` / `path_sep` | audit、ci、standardize | **C2** |
| `default_make` | audit / ci / standardize | **C2** |
| `default_qmake` | ci / standardize | **C2** |
| `configure_stdio` / `preferred_encoding` / `_decode_line` / `decode_output` | ci / standardize | **C2**（解码回退策略需对齐） |
| `main()` 入口包裹（Ctrl-C → 130） | `ci/__init__.py` / `standardize/__init__.py` | **C9** |
| `resolve` / `_resolve_database_path` | `common/paths.py` / `standardize/compile_commands.py` | 保留（契约不同，收益 <30 行） |

此外 toml_parser 三份共有 10 个同构内部函数（由精确拷贝导致），随 **C1** 消失。

### 3.2 文件对相似度（非 toml_parser）

| 相似度 | 文件对 | 处置 |
| --- | --- | --- |
| 79.8% | `ci/host.py` ↔ `standardize/host.py`（同仓两份实现） | **C2** |
| 27.1% | `audit/config/parse.py` ↔ `ci/fields.py` | **C7** |
| 20.8% | `pkg/cli.py` ↔ `standardize/cli.py` | **C9** |
| 60.3% | `pkg/formats/run.py` ↔ `tar.py`（模块内） | **C12** |
| 40.0% / 39.3% / 35.1% | `audit/checks/asan.py` / `ubsan.py` / `valgrind.py` 两两 | **C13** |

## 4. tests 基线

| 阈值 | 重复块 | 重复 tokens | 跨模块块（tokens） | 模块内块（tokens） | 占 tests tokens |
| --- | --- | --- | --- | --- | --- |
| min=80 | 25 | 2,427 | 4 (384) | 21 (2,043) | 1.69% |
| min=50 | 261 | 15,846 | 78 (4,487) | 183 (11,359) | 11.06% |

主要重复形态与处置：

| 形态 | 证据 | 处置 |
| --- | --- | --- |
| 外部工具探针文件同构 | 27 个 probe 文件、每个 28~40 行；模块内相似度 100%（audit 6 / ci 9 / pkg 12 个，`test_windows_native.py` 除外） | **C10** 表驱动探针工厂，仍保留一行一个用例（skip 统计不退化） |
| `setUp`/`tearDown` 临时目录样板 | 同构 `tearDown` 27 次、`setUp` 12 次（ci / standardize / common） | **C10** 共享 TestCase 基类 |
| pkg 测试辅助重复 | `_restrict_path_to_fake_bin` 8 次（8 个文件） | **C10** 收进 `tests/support/pkg` |
| ci/standardize 配置拒绝用例同构 | `tests/unit/ci/test_config.py` 与 `tests/unit/standardize/test_config.py` 10 个同名用例 | **C10** 共享 fixture 构造器 |
| 解析器哈希护栏 3 份 | `test_parser_file_matches_pinned_sha256` 3 份（276+221+189 行） | **C1** 合一 |
| 错误类测试近重复 | `tests/unit/ci/test_errors.py` ↔ `tests/unit/standardize/test_errors.py` 89.8% | 随 **C5** 统一异常基类后合一 |
| host 测试近重复 | `tests/unit/ci/test_host.py` ↔ `tests/unit/standardize/test_host.py` 63.5% | 随 **C2** 合一 |

估算：tests 去重后减少约 1,500~2,000 行；其余 11,000 tokens 集中在各模块各自的
场景用例，属正常测试冗余，不再压缩。

## 5. C 阶段抽取清单（按风险排序）

| 编号 | 内容 | 证据 | 目标 | 风险 | 验收 |
| --- | --- | --- | --- | --- | --- |
| C1 | TOML 解析器三合一 + 解析器测试合一 | 2,559 tokens；文件相似度 100%；10 个同构函数 | `common/toml.py`；删除 `audit/toml_parser.py`、`pkg/support/toml_parser.py` | 无 | 全量测试；单份 sha256 护栏 |
| C2 | 平台/host 层 | 123 tokens 块；`is_windows`/`exe_suffix`/`default_make` 等同构；C 端 4 份实现 | `common/host.py` | 中：解码回退、默认工具名有差异 | 差异逐项用例锁定 |
| C3 | 进程执行层 | audit `process.py` / ci `common/script.py` / pkg `support/command.py` 三套语义重复（CPD 弱） | `common/process.py` | 高：超时、进程树、退出码语义分歧 | 先出行为对照表再合并 |
| C4 | 路径/文件层 | 4 处 `is_within`/`is_abs`/`ensure_dir`/realpath 变体 | `common/paths.py` + `common/fs.py` | 中 | 全量测试 + 安全用例 |
| C5 | 错误与退出码 | 4 套异常基类、`EXIT_*` 散落；`test_errors` 89.8% 同构 | `common/errors.py` + `common/exit_codes.py` | 低 | 全量测试；错误文案断言不变 |
| C6 | 日志/输出层 | pkg `support/command.py` 的 log 层 vs 各 CLI 自写 print 汇总 | `common/log.py` | 低 | 输出断言用例不变 |
| C7 | 配置字段校验 | 27.1% 相似；3 块 109 tokens（parse ↔ fields）；`config/model.py` 三处同构 | `common/config_fields.py` | 中 | 配置错误路径用例不变 |
| C8 | 工具探测/预检 | preflight ×3（CPD 3.4%，语义同构：候选名按序探测、工具表） | `common/preflight.py` | 中 | `--check-config` 输出不变 |
| C9 | CLI 骨架 | `ci/standardize __init__ main()` ×2；36/31 tokens 块；`pkg cli` ↔ `standardize cli` 20.8% | `common/cli.py` | 中 | 4 个入口冒烟用例不变 |
| C10 | 测试支撑 | probe 100% 同构、`setUp/tearDown` 27 次、pkg helper ×8 | `tests/support/` | 中 | 用例数与 skip 数不变 |
| C11 | audit 内部 sanitizer 基底 | asan/ubsan/valgrind 35~40% | `audit/checks/_sanitizer.py` | 中 | audit 用例不变 |
| C12 | pkg 内部去重 | `formats/run.py` ↔ `tar.py` 60.3%；`qt/deployer.py` 68 tokens | pkg 内部 | 低 | pkg 用例不变 |
| C13 | ci 内部去重 | `stages/build.py` ↔ `configure.py` 19.6%；38 tokens 块 | ci 内部 | 中低 | ci 用例不变 |
| C14 | `audit/compile_db.py` vs `standardize/compile_commands.py` | 文本重合仅 1%；但 `split_command` / `parse_make_dry_run` / DB 校验语义重叠 | 先出契约对照表再定 | **高，暂不合并** | spike 后给"合并/不合并"结论与理由 |

明确不抽取：三套构建调用链（`audit/build.py`、`pkg/build/builder.py`、
`ci/stages/build.py`，文本重合 0%，契约不同）；各工具配置 schema、业务检查、
打包格式实现保持模块私有。

## 6. D 阶段门禁目标

| 指标 | 当前 | 目标 |
| --- | --- | --- |
| 跨模块 src 重复（CPD min=30） | 3,131 tokens | 0（allowlist 显式登记例外） |
| src 重复合计（CPD min=80） | 2,682 tokens | ≤ 500 tokens（C14 待评估块除外） |
| tests 重复（CPD min=50） | 15,846 tokens | ≤ 6,000 tokens |
| 跨模块同构可调用体（语义扫描） | 10 组（非 toml） | 0（allowlist 显式登记例外） |

实现方式：`check.py dup` 子命令 + `tests/quality/` 用例；pmd 缺失时输出
`GATE-BLOCKED`（不算通过）。allowlist 必须写明例外原因与复查条件。

## 7. 与合并前对比

合并前三仓跨仓语料（min=50）：266 块 / 18,846 tokens，其中 src 参与 3,109
tokens、纯测试 15,737 tokens。合并后单仓口径（min=50）：src 8 块 / 3,057
tokens、tests 261 块 / 15,846 tokens，总量与合并前一致。

差别在可见性：合并后 CPD 才把"同仓内两份 host.py"（123 tokens）、
`ci + standardize` 的 391 tokens 记为跨模块重复——这在跨仓语料里因为包名
不同、文件分散而被漏检。这正是"先合并、再审查"的必要性。

## 8. 结论

1. 跨模块 src 的纯文本重复只有 1 处大体量精确拷贝（toml_parser，2,559 tokens），
   其余是 30~123 tokens 的碎片；
2. 重复主体是"改名重写"的语义重复，集中在四层基础设施：host/平台、
   进程执行、路径与文件、配置字段（另含 CLI 骨架与日志输出）；
3. tests 的重复是最大单项（min=50 时 15,846 tokens），主要是 probe 探针与
   setUp/tearDown 样板，可用表驱动与基类一次性消除；
4. 抽取顺序按 C1（零风险）→ C2~C9（基础设施）→ C10~C13（模块内）推进；
   C14 属"语义重叠但契约不同"，必须专项评估后再决定是否合并。

## 9. C 阶段后复测（C1~C10 + 统一重构）

- 复测时点：2026-11-23，提交 `710b842`。
- 命令口径与 B 阶段完全相同（`tools/dup_report.py` / `tools/semantic_dup.py`）；
- 证据文件：`docs/reports/cpd-*-c.csv`、`docs/reports/semantic-*-c.json`。

| 指标 | B 基线 | C 后 | 变化 |
| --- | --- | --- | --- |
| src CPD min=80 | 2 块 / 2,682 tok | 0 块 / 0 tok | -100% |
| src CPD min=50 | 8 块 / 3,057 tok | 3 块 / 205 tok | -93% |
| src CPD min=30 | 36 块 / 4,043 tok | 26 块 / 1,055 tok | -74% |
| 跨模块 src（CPD min=30） | 13 块 / 3,131 tok | 3 块 / 108 tok | -97% |
| tests CPD min=80 | 25 块 / 2,427 tok | 21 块 / 2,043 tok | -16% |
| tests CPD min=50 | 261 块 / 15,846 tok | 257 块 / 15,422 tok | -3% |
| src 语义跨模块同构可调用体 | 10 组 | 2 组 | -80% |

C 阶段消除的重复主体：TOML 解析器 3 份合一（2,559 tok）、host/平台层四合一、
进程执行层三合一、路径与文件系统层（audit/pkg 副本并入 common）、异常与退出码
模型、日志层、配置字段层、工具探测、CLI 骨架与入口包裹；同时修复 A 阶段遗留的
用户可见文件名误改（默认配置 `cxx_pkg.toml`、工作目录 `.cxx_pkg-work`）。

仍剩余的重复（进入 C11~C13，按价值排序）：

1. audit sanitizer 族：`asan.py` / `ubsan.py` / `valgrind.py` 的"构建→运行→
   报告"流程（CPD min=80 唯一剩余块 80 tok，语义 35~40%）；抽公共基类时需保持
   报告字段、SKIP 语义与命令行为不变；
2. `pkg/formats/run.py` ↔ `tar.py` 语义 60%：同构的归档产出 + 校验和流程；
3. 30 token 级碎片（`ci/hooks.py` ↔ `standardize/cli.py`、sanitizer 族交叉块）
   与 tests min=50 的集成 fixture 样板，D 阶段用共享 fixture 收口。

D 阶段门禁目标按复测结果修订：src min=80 已 ≤500 tok；tests min=50 距 6,000 tok
仍远，主要靠 tests 集成 fixture 共享（tests min=80 已降到 2,043 tok，说明大块
样板基本消除，剩余以 50~80 tok 的夹具碎片为主）。

## 10. D 阶段门禁落地与验收

- 门禁工具：`tools/quality.py dup|arch`（策略、allowlist 与原因写在同一文件的
  `DUP_POLICY` / `DUP_ALLOWLIST` / `SEMANTIC_ALLOWLIST`，可诊断、可收紧）。
- 指标定义：CPD 三档（src min=80、跨模块 src min=30、tests min=50/80）+ 语义
  扫描的跨模块同构可调用体组；arch 另扫 import 图、已删除兼容壳与 src 未使用导入。
- 实测（评审改进收尾）：

| 门禁项 | 实测 | 阈值 | 结果 |
| --- | --- | --- | --- |
| src CPD min=80 | 0 tok | ≤ 80 tok | PASS（评审改进：删死代码 + 统一 Windows 拆分后归零） |
| 跨模块 src min=30（allowlist 之外） | 0 tok | 0 | PASS（登记 `audit + common` 上限 45/实测 36、`ci + standardize` 上限 32/实测 31） |
| tests CPD min=50 | 5,750 tok | ≤ 6,200 tok | PASS |
| tests CPD min=80 | 948 tok | ≤ 1,200 tok | PASS |
| 跨模块同构可调用体 | 2 组（均在 allowlist） | 0（allowlist 外） | PASS（resolve 相邻实现、standardize 配置包装；入口薄壳低于节点数下限，保留登记） |
| arch | 0 违规 | 0 | PASS |

- C13 收口：tests 重复从 min=50 的 15,846 tok / 261 块降到 5,846 tok / 97 块
  （-63%），达到 B 阶段 ≤6,000 tok 目标并纳入门禁。主要手段：测试启动样板集中
  到 `tests` 包（不再每个文件推导仓库根/装 sys.path）；临时工程、包格式、
  audit CLI 流程、编译数据库等夹具抽成基类/辅助函数。tests min=80 同步从
  2,427 降到 948 tok（-61%）。
- C14 收口：配置字段原语全量收敛到 `common/config.py`——audit 的字段 helper
  改为 common 原语的别名（空串/列表严格口径用薄策略包装表达），ci 的 env_map
  更名为通用 string_map；ci build/configure 的工具名列表抽成
  `steps.unit_tool_names`；sanitizer 子类里重复的 `report_path`/`section` 方法
  收进 `RuntimeCheck` 基类。pkg 的配置是"惰性字符串默认值"模型，与逐字段校验
  不同，保留在 `pkg/config/reader.py` 并在模块文档说明。
- 评审改进（旁观者审查后的收口）：门禁可信度（BLOCKED 机器可判定、pmd 按异常
  类型分类、阈值按实测基线重设、arch 增未使用导入检查）；入口/错误契约（四工具
  统一 run_main、错误写 stderr、删除无人使用的 exit_code 名义契约）；平台层去重
  （Windows argv 拆分与 compile_db 解析并入 `common.process.split_args`，删死代码）；
  src CPD min=80 从 81 tok 归零，src min=50 跨模块重复归零。语义扫描改用
  归一化 AST 节点数（不再用 ast.dump 字符长度）、过滤抽象占位钩子并把相对
  路径统一成 /，门禁结果不再随 Python 版本或 Windows 反斜杠漂移。
- 证据文件：`docs/reports/cpd-*-c.csv`、`docs/reports/semantic-*-c.json`
  （复测时点同步刷新）。
