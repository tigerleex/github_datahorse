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


def range_breakdown_no_climax() -> tuple[list[Bar], str]:
    """"深跌反弹 → 高位横盘 → 放量跌穿箱体下沿"，刻意**不出现**抛售高潮。

    为什么需要这段夹具：SOW 的旧条件是"放量破 60 日新低"，完全包含于 SC 的条件里，
    于是"没有 SC、只有 SOW"永远不可能同时成立，那条 Markdown 分支只是看起来修好了。
    这里的箱体下沿（≈91.6）明显高于 60 日前的低点（≈79），所以跌破箱体时
    **不创 60 日新低**，SC 探测器不会响应，而 SOW 必须响应。

    返回 (bars, 破位日)，第二个值给断言核对"事件日期确实是那一天"。
    """
    closes = [80.0 + 1.0 * step for step in range(22)]              # 深跌后反弹：80 → 101
    closes += [round(100.0 - 0.2 * step, 2) for step in range(1, 21)]  # 缓慢回落：99.8 → 96
    closes += [95.5, 94.0] * 9 + [94.5, 95.0]                        # 高位横盘箱体（振幅 < 6%）
    closes += [88.0]                                                 # 放量跌穿箱体下沿
    volumes = [1_000_000_000.0] * (len(closes) - 1) + [3_000_000_000.0]
    bars = make_bars(closes, volumes=volumes)
    return bars, bars[-1].date


def climax_on_last_bar() -> list[Bar]:
    """最后一根 K 线就是抛售高潮（-6% + 3 倍量 + 60 日新低）。

    用于验证"最后一根上的事件没有次日，因此 confirm_date 必须为空"。
    """
    closes = [100.0] * 120 + [94.0]
    volumes = [1_000_000_000.0] * 120 + [3_000_000_000.0]
    return make_bars(closes, volumes=volumes)
