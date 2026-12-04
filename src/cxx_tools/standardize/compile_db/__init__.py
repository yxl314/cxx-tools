# -*- coding: utf-8 -*-
"""standardize 的编译数据库准备子包。

按职责拆成三个模块，依赖方向单向、不得成环：

- :mod:`cxx_tools.standardize.compile_db.generate`：生成器编排（cmake /
  qmake / 原生解析 / bear / compiledb 的选择与失败提示）、测试工程数据库
  的生成与构建、主/测试数据库合并。只依赖 ``common.compile_db`` 等底层
  设施，不感知校验与恢复。
- :mod:`cxx_tools.standardize.compile_db.validate`：数据库查找、健全性
  校验、告警、新鲜度判断、clang-tidy 数据库清洗，以及 ``prepare_*`` 顶层
  准备编排。可依赖 ``generate`` 与 ``recover``。
- :mod:`cxx_tools.standardize.compile_db.recover`：编码/JSON 损坏后的
  重新生成兜底。只依赖 ``generate``。

依赖方向：``validate -> recover -> generate``，且 ``validate -> generate``；
``generate`` 不反向依赖另外两个模块。
"""
