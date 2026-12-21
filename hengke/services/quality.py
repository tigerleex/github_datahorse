"""数据质量校验。

为什么单独做一层：行情接口偶尔会给出明显异常的记录
（例如某天成交额突然只有平时的千分之一），
如果直接拿去算量比、算均线，结论会被带偏。
这里在计算之前先体检，把可疑点写进报告附录，做到"数据可质疑"。
"""

from __future__ import annotations

from statistics import median
from typing import Iterable

from .. import constants
from ..models import Bar
from ..utils import days_between, today_str


def check_quality(bars: list[Bar], *, min_bars: int = constants.RANGE_LONG) -> list[str]:
    """返回问题清单；空列表表示没发现异常。"""
    issues: list[str] = []

    if not bars:
        return ["没有取到任何K线数据，报告不可用。"]

    if len(bars) < min_bars:
        issues.append(
            f"仅有 {len(bars)} 根日K，少于计算 250 日分位所需的 {min_bars} 根，长期指标参考性下降。"
        )

    last_date = bars[-1].date
    stale_days = days_between(last_date, today_str())
    if stale_days > 7:
        issues.append(f"最新数据停留在 {last_date}，距今 {stale_days} 天，可能未更新。")

    issues.extend(_check_turnover_outliers(bars))
    issues.extend(_check_price_jumps(bars))
    issues.extend(_check_long_gaps(bars))
    return issues


def _check_turnover_outliers(bars: list[Bar]) -> Iterable[str]:
    """成交额/成交量明显偏离常态（低于中位数 5%）的记录。"""
    recent = bars[-60:]
    values = [b.turnover_raw for b in recent if b.turnover_raw > 0]
    if len(values) < 20:
        return []
    baseline = median(values)
    if baseline <= 0:
        return []
    for bar in bars[-20:]:
        if 0 < bar.turnover_raw < baseline * 0.05:
            return [
                f"{bar.date} 的成交数据异常（约为常态的 {bar.turnover_raw / baseline * 100:.1f}%），"
                "该日不计入量比参考。"
            ]
    return []


def _check_price_jumps(bars: list[Bar]) -> Iterable[str]:
    """单日涨跌幅超过 12% 的记录（指数极少出现，出现多为数据错误）。"""
    jumps = [b for b in bars[-60:] if abs(b.pct_chg) > 12]
    if jumps:
        sample = jumps[-1]
        return [f"{sample.date} 涨跌幅 {sample.pct_chg:+.1f}%，幅度异常，请人工核对。" ]
    return []


def _check_long_gaps(bars: list[Bar]) -> Iterable[str]:
    """相邻交易日间隔过长。

    阈值取 15 个自然日：中间标大假（春节/国庆）通常停市 9—13 天属正常，
    超过 15 天才更像是数据缺陷。
    """
    gaps = []
    for index in range(1, len(bars)):
        gap = days_between(bars[index - 1].date, bars[index].date)
        if gap > 15:
            gaps.append(f"{bars[index - 1].date} → {bars[index].date} 间隔 {gap} 天")
    if gaps:
        return ["存在较长的数据缺口（超过 15 天，非长假可解释）：" + "；".join(gaps[-2:])]
    return []
