"""指标计算层：把原始K线变成一组"可解读的数字"。

原则：**只算一次**。所有指标在这里一次算完装进 IndicatorSnapshot，
渲染层和分析层直接读，不在别处重复遍历K线。
"""

from __future__ import annotations

from .. import constants
from ..models import Bar, IndicatorSnapshot


def compute_indicators(
    bars: list[Bar], *, excluded_turnover_dates: set[str] | None = None
) -> IndicatorSnapshot:
    """计算完整的指标快照。bars 需按日期升序。

    ``excluded_turnover_dates``：成交数据异常、不能进入量比计算的日期
    （由质量层给出）。不传时退回"只在本窗口内自检"。
    """
    if len(bars) < 2:
        raise ValueError("K线数量不足，无法计算指标")

    closes = [b.close for b in bars]
    last = bars[-1]
    prev = bars[-2]

    ma_series = {window: simple_moving_average(closes, window) for window in constants.MA_WINDOWS}
    ma_values = {window: series[-1] for window, series in ma_series.items() if series[-1] is not None}
    ma_deviation = {
        window: (last.close - value) / value * 100 for window, value in ma_values.items() if value
    }

    atr_value = average_true_range(bars, constants.ATR_WINDOW)
    short_slice = bars[-constants.RANGE_SHORT :]
    mid_slice = bars[-constants.RANGE_MID :]
    long_slice = bars[-constants.RANGE_LONG :]

    high_short = max(b.high for b in short_slice)
    low_short = min(b.low for b in short_slice)
    high_mid = max(b.high for b in mid_slice)
    low_mid = min(b.low for b in mid_slice)
    high_long = max(b.high for b in long_slice)
    low_long = min(b.low for b in long_slice)

    mid_span = high_mid - low_mid
    position_in_mid = (last.close - low_mid) / mid_span if mid_span > 0 else 0.5

    consec_up, consec_down = count_consecutive(bars)

    return IndicatorSnapshot(
        close=last.close,
        prev_close=prev.close,
        pct_chg=last.pct_chg,
        ma=ma_values,
        ma_deviation=ma_deviation,
        atr=atr_value,
        atr_pct=atr_value / last.close * 100 if last.close else 0.0,
        rsi=relative_strength_index(closes, constants.RSI_WINDOW),
        volume_ratio=volume_ratio(bars, excluded_dates=excluded_turnover_dates),
        high_short=high_short,
        low_short=low_short,
        high_mid=high_mid,
        low_mid=low_mid,
        high_long=high_long,
        low_long=low_long,
        position_in_mid_range=max(0.0, min(1.0, position_in_mid)),
        drawdown_from_long_high=(last.close - high_long) / high_long * 100 if high_long else 0.0,
        percentile_long=percentile_rank(closes[-constants.RANGE_LONG :], last.close),
        consecutive_up=consec_up,
        consecutive_down=consec_down,
        range_width_mid=(high_mid - low_mid) / low_mid * 100 if low_mid else 0.0,
        last_5_returns=[b.pct_chg for b in bars[-5:]],
    )


# ---------------------------------------------------------------- 基础算法
def simple_moving_average(values: list[float], window: int) -> list[float | None]:
    """简单移动平均。前 window-1 个位置为 None（数据不够）。"""
    result: list[float | None] = []
    running = 0.0
    for index, value in enumerate(values):
        running += value
        if index >= window:
            running -= values[index - window]
        result.append(running / window if index >= window - 1 else None)
    return result


def average_true_range(bars: list[Bar], window: int) -> float:
    """ATR（真实波幅均值），用于估算正常波动幅度和止损距离。"""
    if len(bars) < window + 1:
        return 0.0
    true_ranges: list[float] = []
    for index in range(1, len(bars)):
        current, previous = bars[index], bars[index - 1]
        true_ranges.append(
            max(
                current.high - current.low,
                abs(current.high - previous.close),
                abs(current.low - previous.close),
            )
        )
    return sum(true_ranges[-window:]) / window


def relative_strength_index(closes: list[float], window: int) -> float:
    """RSI，采用 Wilder 平滑。>70 偏热，<30 偏冷。"""
    if len(closes) < window + 1:
        return 50.0
    gains, losses = 0.0, 0.0
    for index in range(1, window + 1):
        delta = closes[index] - closes[index - 1]
        gains += max(delta, 0.0)
        losses += max(-delta, 0.0)
    avg_gain, avg_loss = gains / window, losses / window

    for index in range(window + 1, len(closes)):
        delta = closes[index] - closes[index - 1]
        avg_gain = (avg_gain * (window - 1) + max(delta, 0.0)) / window
        avg_loss = (avg_loss * (window - 1) + max(-delta, 0.0)) / window

    if avg_loss == 0 and avg_gain == 0:
        # 横盘（所有涨跌幅为 0）：RS 是 0/0，没有方向。
        # 旧版这里返回 100，会把"没波动"误报成"极度超买"，进而影响情景判断。
        return 50.0
    if avg_loss == 0:
        return 100.0                     # 单边上涨， Wilder 定义下的极限值
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def volume_ratio(bars: list[Bar], *, excluded_dates: set[str] | None = None) -> float:
    """量比 = 近5日均量 / 近20日均量。

    用比值而不是绝对量，是为了规避不同市场成交量单位不一致的问题。
    成交数据异常的日子会被剔除（质量层给出的 ``abnormal_turnover_dates``），
    否则"某天成交额只剩千分之一"会直接把量比压出一个假的缩量信号。
    """
    if len(bars) < constants.VOLUME_SLOW:
        return 1.0
    fast_window = bars[-constants.VOLUME_FAST :]
    slow_window = bars[-constants.VOLUME_SLOW :]
    fast = _mean_turnover(fast_window, excluded_dates)
    slow = _mean_turnover(slow_window, excluded_dates)
    return fast / slow if slow else 1.0


def _mean_turnover(bars: list[Bar], excluded_dates: set[str] | None) -> float:
    """窗口内有效成交量的均值；剔除质量层标记为异常的日期。

    这里用函数内导入 ``quality``，是为了让"指标层不依赖质量层"的调用方
    （例如只看指标的测试、卫星标的）不必先构造质量层；
    模块级导入并不存在循环依赖，旧注释说"为避免循环导入"是错的。
    """
    if excluded_dates is None:
        from .quality import abnormal_turnover_dates

        excluded_dates = abnormal_turnover_dates(bars, lookback=len(bars))
    values = [
        bar.turnover_raw
        for bar in bars
        if bar.date not in excluded_dates and bar.turnover_raw > 0
    ]
    if not values:
        return 0.0
    return sum(values) / len(values)


def percentile_rank(values: list[float], target: float) -> float:
    """target 在 values 中的分位（0=最低，1=最高）。"""
    if not values:
        return 0.5
    below = sum(1 for value in values if value <= target)
    return below / len(values)


def count_consecutive(bars: list[Bar]) -> tuple[int, int]:
    """连续上涨/下跌的交易日数。"""
    up = down = 0
    for bar in reversed(bars):
        if bar.pct_chg > 0:
            if down:
                break
            up += 1
        elif bar.pct_chg < 0:
            if up:
                break
            down += 1
        else:
            break
    return up, down
