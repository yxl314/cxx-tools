# cxx-standardize

基于 clang-format / clang-tidy 对 C/C++ 文件批量排版与风格处理，生成 unified
diff，确认后应用结果。

## 环境要求

- Python 3.8+，运行时只依赖标准库。
- clang-format、clang-tidy；自动生成编译数据库时需要 cmake 或 qmake。

## 安装

```bash
python3 -m pip install .
```

从源码运行：

```bash
PYTHONPATH=src python3 -m cxx_tools.standardize --help
```

## 快速开始

```bash
cxx-standardize                  # 扫描项目根，生成 diff 与暂存结果
cxx-standardize src include      # 只处理指定路径
cxx-standardize --check          # 有差异返回 1；重算 diff/暂存，不写源码
cxx-standardize --apply          # 应用暂存结果
```

默认读取项目根的 `.clang-format` / `.clang-tidy`；`standardize.toml` 可选。
头文件的类成员区重排与注释对齐默认关闭：需要时在 `standardize.toml` 中显式
设置 `header_steps = true`（同时要求 `format = true`；写成
`header_steps = true` + `format = false` 会按配置错误拒绝）。重排会改变成员顺序，
可能影响 ABI，公共库等敏感头文件启用前请人工确认。完整字段与流程见
[使用参考](standardize.md)，平台差异见 [Windows 支持](windows.md)。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| 0 | 无需修改；非 `--check` 模式生成 diff 也返回 0 |
| 1 | `--check` 发现差异（含扩展 check 退出码 1） |
| 2 | 工具、配置、文件处理或扩展执行失败 |
| 130 | 用户中断 |

## 文档与示例

- [使用参考](standardize.md)
- [Windows 支持](windows.md)
- [配置示例](../../examples/standardize/)
