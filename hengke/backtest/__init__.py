"""回测子包：回答"这套补仓规则历史上到底赚不赚钱"。

为什么必须做：日报本身只能证明"逻辑自洽"，不能证明"规则有效"。
没有回测，任何"等 SOS 再加仓""跌破支撑就减"的说法都无法被证伪。
"""

from .engine import BacktestResult, RunConfig, run_backtest
from .metrics import PerformanceMetrics, compute_metrics

__all__ = [
    "BacktestResult",
    "RunConfig",
    "run_backtest",
    "PerformanceMetrics",
    "compute_metrics",
]
