"""绩效指标：回测结果必须能被同一套口径复算。

所有函数只接收"每日权益序列"，不依赖回测引擎的内部状态，
这样换一个策略实现也能用同一把尺子比较。
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from math import sqrt
from statistics import mean, pstdev


@dataclass
class PerformanceMetrics:
    """一份策略/基准的表现。收益率均为小数（0.12 = +12%）。"""

    total_return: float = 0.0        # 区间累计收益
    cagr: float = 0.0                # 年化收益（按自然日折算）
    max_drawdown: float = 0.0        # 最大回撤（负数）
    sharpe: float = 0.0              # 日频年化夏普（无风险利率按 0）
    calmar: float = 0.0              # 年化收益 / |最大回撤|
    volatility: float = 0.0          # 年化波动率
    win_rate: float = 0.0            # 盈利平仓次数 / 总平仓次数
    exposure: float = 0.0            # 平均仓位（0..1）
    days: int = 0

    def to_dict(self) -> dict[str, float]:
        return asdict(self)


def compute_metrics(
    equity: list[float],
    *,
    calendar_days: int,
    positions: list[float] | None = None,
    trade_pnls: list[float] | None = None,
) -> PerformanceMetrics:
    """由每日权益曲线计算指标。

    ``calendar_days`` 用自然日而不是交易日：年化收益要能和"三年持有"这种说法对齐。
    """
    if len(equity) < 2 or calendar_days <= 0:
        return PerformanceMetrics()

    start, end = equity[0], equity[-1]
    total_return = end / start - 1 if start else 0.0
    years = calendar_days / 365.25
    cagr = (end / start) ** (1 / years) - 1 if start > 0 and years > 0 else 0.0

    daily_returns = [
        equity[index] / equity[index - 1] - 1
        for index in range(1, len(equity))
        if equity[index - 1] > 0
    ]
    volatility = pstdev(daily_returns) * sqrt(252) if len(daily_returns) > 1 else 0.0
    sharpe = (mean(daily_returns) * 252) / volatility if volatility > 0 else 0.0

    peak, max_dd = equity[0], 0.0
    for value in equity:
        peak = max(peak, value)
        if peak > 0:
            max_dd = min(max_dd, value / peak - 1)
    calmar = cagr / abs(max_dd) if max_dd < 0 else 0.0

    wins = [pnl for pnl in (trade_pnls or []) if pnl > 0]
    win_rate = len(wins) / len(trade_pnls) if trade_pnls else 0.0
    exposure = mean(positions) if positions else 0.0

    return PerformanceMetrics(
        total_return=total_return,
        cagr=cagr,
        max_drawdown=max_dd,
        sharpe=sharpe,
        calmar=calmar,
        volatility=volatility,
        win_rate=win_rate,
        exposure=exposure,
        days=len(equity),
    )
