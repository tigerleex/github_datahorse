"""测试公共夹具：造K线，不联网。

原则：测试用的数据必须是"能一眼看懂形状"的，否则断言失败时无法判断是代码错还是数据怪。
"""

from __future__ import annotations

from datetime import date, timedelta

from hengke.models import Bar


def make_bars(
    closes: list[float],
    *,
    volumes: list[float] | None = None,
    start: str = "2025-01-02",
) -> list[Bar]:
    """由收盘价序列生成连续交易日的K线（跳过周末）。

    开高低按收盘价 ±1% 生成，保证 OHLC 自洽；涨跌幅按前一根收盘计算。
    """
    bars: list[Bar] = []
    current = date.fromisoformat(start)
    previous_close = closes[0]
    for index, close in enumerate(closes):
        while current.weekday() >= 5:          # 跳过周六周日
            current += timedelta(days=1)
        volume = volumes[index] if volumes else 1_000_000_000.0
        bars.append(
            Bar(
                date=current.isoformat(),
                open=round(previous_close * 0.999, 2),
                close=round(close, 2),
                high=round(max(close, previous_close) * 1.01, 2),
                low=round(min(close, previous_close) * 0.99, 2),
                turnover_raw=volume,
                pct_chg=round((close / previous_close - 1) * 100, 2),
            )
        )
        previous_close = close
        current += timedelta(days=1)
    return bars


def declining_then_breakdown() -> list[Bar]:
    """一段"高位横盘 → 抛售高潮 → 弱反弹 → 缓慢跌破区间下沿"的走势。

    跌破阶段刻意用每天 -1% 的方式阴跌：单日跌幅不到 -2%，不会被重新识别成
    新的 SC，这样"有 SC 但价格已跌破其低点"的情形才能被真正测到。
    """
    closes = [100.0] * 70
    closes += [round(100 - 1.0 * step, 2) for step in range(1, 41)]   # 缓跌到 60
    closes += [58.0, 56.0]                                            # 放量长阴 → SC
    closes += [59.0, 59.5]                                            # 自动反弹 → AR
    closes += [round(59.5 - 0.6 * step, 2) for step in range(1, 13)]   # 阴跌破位
    return make_bars(closes)


def flat_bars(count: int = 10, price: float = 100.0) -> list[Bar]:
    return make_bars([price] * count)
