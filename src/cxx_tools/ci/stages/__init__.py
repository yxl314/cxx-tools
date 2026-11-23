"""流水线阶段。

只暴露注册表与基类；具体阶段按顺序在 :mod:`ci_tool.stages.registry` 里登记。
"""

from .base import Stage
from .registry import STAGES, select, stage_names

__all__ = ["STAGES", "Stage", "select", "stage_names"]
