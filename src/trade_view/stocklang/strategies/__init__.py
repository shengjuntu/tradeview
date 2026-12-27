from .base import Strategy, StrategyRegistry
from .bull_trend import BullTrendStrategy
from .bottom_volume import BottomVolumeStrategy
from .ma_golden_cross import MAGoldenCrossStrategy
from .shrink_pullback import ShrinkPullbackStrategy
from .volume_breakout import VolumeBreakoutStrategy


def default_registry() -> StrategyRegistry:
    registry = StrategyRegistry()
    for cls in [BullTrendStrategy, BottomVolumeStrategy, MAGoldenCrossStrategy, ShrinkPullbackStrategy, VolumeBreakoutStrategy]:
        registry.register(cls())
    return registry
