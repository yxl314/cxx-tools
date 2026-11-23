"""阶段注册表：新增一个阶段只需要在 STAGES 里加一条。

命令行、--steps 校验、预检、dry-run 全部遍历这张表。
"""

from .build import BuildStage
from .clean import CleanStage
from .configure import ConfigureStage
from .test import TestStage


STAGES = (
    CleanStage(),
    ConfigureStage(),
    BuildStage(),
    TestStage(),
)


def stage_names():
    """返回全部阶段名，按执行顺序。

    Returns:
        tuple: 阶段名元组。
    """
    return tuple(stage.name for stage in STAGES)


def select(names):
    """按名字挑出阶段，保持注册表里的顺序。

    Args:
        names (container): 选中的阶段名集合。

    Returns:
        list: :class:`Stage` 列表。
    """
    return [stage for stage in STAGES if stage.name in names]
