# tools

仓库自用的分析/门禁脚本，不随发行包安装（不在 `src/` 下）。

| 脚本 | 用途 | 依赖 |
| --- | --- | --- |
| `dup_report.py` | 调 PMD CPD 统计重复块，按"跨模块/模块内"汇总，可导出相对路径 CSV | pmd + Java |
| `semantic_dup.py` | 归一化指纹扫描：找 CPD 抓不到的"改名重写"同构实现 | 仅标准库 |

典型用法：

```bash
python3 tools/dup_report.py --dir src --min-tokens 30 --csv docs/reports/cpd-src-30.csv
python3 tools/dup_report.py --dir tests --min-tokens 80
python3 tools/semantic_dup.py --dir src --json docs/reports/semantic-src.json
```

退出码：`0` 统计完成；`2` pmd 缺失或参数错误。pmd 缺失不会退化为"无重复"。

当前基线、处置决定与门禁目标见 `docs/reports/duplication.md`。
