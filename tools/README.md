# tools

仓库自用的分析与门禁脚本，不随发行包安装（不在 `src/` 下）。

| 脚本 | 用途 | 依赖 |
| --- | --- | --- |
| `dup_report.py` | 调用 PMD CPD 统计重复块，按跨模块/模块内汇总，可导出 CSV | pmd + Java |
| `semantic_dup.py` | 归一化 AST 指纹扫描同构实现 | 仅标准库 |
| `quality.py` | 门禁：`dup`（CPD + 语义）与 `arch`（import 图、兼容壳、未使用导入） | 同上 |

```bash
python3 tools/dup_report.py --dir src --min-tokens 80
python3 tools/semantic_dup.py --dir src
python3 tools/quality.py arch
python3 tools/quality.py dup
```

退出码：`0` 通过/统计完成；`1` 门禁违规；`2` 用法错误；`3` BLOCKED（`dup`
缺 pmd，不算通过）。阈值与 allowlist 见 `quality.py`。
