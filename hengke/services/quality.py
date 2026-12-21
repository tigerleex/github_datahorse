"""数据质量校验（前置闸门）。

为什么单独做一层：行情接口偶尔会给出明显异常的记录
（例如某天成交额突然只有平时的千分之一），
如果直接拿去算量比、算均线，结论会被带偏。

这里的定位不是"附录里写几句提醒"，而是**决策前的闸门**：

- ``OK``    ：照常计算、照常给建议；
- ``WARN``  ：照常计算，但报告顶部标注"数据存疑"，建议降权看待；
- ``BLOCK`` ：不生成任何操作建议，只输出数据异常说明。

BLOCK 的三种情形都是"结论会系统性错"的情形：
没有K线、K线本身不自洽（OHLC 越界）、数据陈旧到已不能描述当下。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import median
from typing import Iterable

from .. import constants
from ..models import Bar
from ..utils import days_between, today_str


@dataclass
class QualityReport:
    """质量评估结果。``level`` 只有 OK / WARN / BLOCK 三种。"""

    level: str = "OK"
    issues: list[str] = field(default_factory=list)

    @property
    def blocks(self) -> bool:
        """是否应当阻断"操作建议"输出。"""
        return self.level == "BLOCK"

    @property
    def warns(self) -> bool:
        return self.level == "WARN"

    def __iter__(self):
        """允许 `for issue in check_quality(bars)` 这种旧写法继续工作。"""
        return iter(self.issues)

    def __len__(self) -> int:
        return len(self.issues)


def assess_quality(
    bars: list[Bar],
    *,
    min_bars: int = constants.QUALITY_MIN_BARS,
    today: str | None = None,
) -> QualityReport:
    """体检一份日K序列，返回等级 + 问题清单。

    顺序上先判"能不能用"（BLOCK），再判"用起来要不要打折"（WARN）。
    """
    issues: list[str] = []

    if not bars:
        return QualityReport(level="BLOCK", issues=["没有取到任何K线数据，报告不可用。"])

    # ---- ① 结构性错误：K 线自身不自洽，任何指标都无意义
    structural = list(_check_ohlc_integrity(bars))
    if structural:
        return QualityReport(level="BLOCK", issues=structural)

    # ---- ② 陈旧：数据描述的不是"当下"
    last_date = bars[-1].date
    stale_days = days_between(last_date, today or today_str())
    if stale_days > constants.QUALITY_BLOCK_STALE_DAYS:
        return QualityReport(
            level="BLOCK",
            issues=[
                f"最新数据停留在 {last_date}，距今 {stale_days} 天，"
                f"超过 {constants.QUALITY_BLOCK_STALE_DAYS} 天的容忍上限，"
                "本次不生成操作建议（避免用过期价格指挥今天的下单）。"
            ],
        )

    # ---- ③ 可降权的问题
    if stale_days > constants.QUALITY_WARN_STALE_DAYS:
        issues.append(
            f"最新数据停留在 {last_date}，距今 {stale_days} 天，可能未更新（长假或接口延迟）。"
        )
    if len(bars) < min_bars:
        issues.append(
            f"仅有 {len(bars)} 根日K，少于计算 250 日分位所需的 {min_bars} 根，长期指标参考性下降。"
        )
    issues.extend(_check_turnover_outliers(bars))
    issues.extend(_check_price_jumps(bars))
    issues.extend(_check_long_gaps(bars))

    return QualityReport(level="WARN" if issues else "OK", issues=issues)


def check_quality(bars: list[Bar], *, min_bars: int = constants.QUALITY_MIN_BARS) -> QualityReport:
    """兼容旧调用。

    旧版返回 ``list[str]``，把 ``level`` 丢掉了——外部旧调用方拿到一屏问题清单，
    却不知道其中某条其实是 BLOCK。这里返回完整 :class:`QualityReport`，
    它本身可迭代（迭代出 issues），所以 `for x in check_quality(...)` 的老写法仍然成立。
    """
    return assess_quality(bars, min_bars=min_bars)


def abnormal_turnover_dates(bars: list[Bar], lookback: int = 20) -> set[str]:
    """返回成交数据异常（低于常态 5%）的日期集合。

    这些日期必须**真正**从量比窗口里剔除，而不是只在报告里写一句
    "该日不计入量比参考"——否则异常量能照样进了分母。
    """
    recent = bars[-60:]
    values = [bar.turnover_raw for bar in recent if bar.turnover_raw > 0]
    if len(values) < 20:
        return set()
    baseline = median(values)
    if baseline <= 0:
        return set()
    return {
        bar.date
        for bar in bars[-lookback:]
        if 0 < bar.turnover_raw < baseline * 0.05
    }


# ================================================================ 各项检查
def _check_ohlc_integrity(bars: list[Bar]) -> Iterable[str]:
    """OHLC 自洽性：最高 ≥ 最低、收盘/开盘落在 [最低, 最高] 内、价格为正。

    检查**全部** bars，而不是最近 60 根：指标最多要用 250 根（年线/250日分位），
    只查最近 60 根等于"第 61~250 根里的脏数据直接进指标"。
    """
    for bar in bars:
        if bar.low <= 0 or bar.high <= 0 or bar.close <= 0:
            return [f"{bar.date} 出现非正价格（开 {bar.open} 收 {bar.close}），数据不可用。"]
        if bar.high < bar.low:
            return [f"{bar.date} 最高价 {bar.high} 低于最低价 {bar.low}，K线不自洽。"]
        tolerance = max(bar.high, 1.0) * 1e-6      # 浮点误差容差
        if bar.close > bar.high + tolerance or bar.close < bar.low - tolerance:
            return [f"{bar.date} 收盘 {bar.close} 落在 [{bar.low}, {bar.high}] 之外，K线不自洽。"]
        if bar.open > bar.high + tolerance or bar.open < bar.low - tolerance:
            return [f"{bar.date} 开盘 {bar.open} 落在 [{bar.low}, {bar.high}] 之外，K线不自洽。"]
    return []


def _check_turnover_outliers(bars: list[Bar]) -> Iterable[str]:
    """成交额/成交量明显偏离常态（低于中位数 5%）的记录。"""
    bad_dates = sorted(abnormal_turnover_dates(bars))
    if not bad_dates:
        return []
    return [f"{'、'.join(bad_dates[-3:])} 的成交数据异常（低于常态 5%），该日已从量比窗口剔除。"]


def _check_price_jumps(bars: list[Bar]) -> Iterable[str]:
    """单日涨跌幅超过阈值（指数极少出现，出现多为数据错误）。

    只查最近 60 根：真实市场也有 -17% 的崩盘日（如 2025-04-07），
    把三年前的这种日子每天重报一遍，只会训练用户忽略告警。
    """
    threshold = constants.QUALITY_MAX_DAILY_JUMP_PCT
    jumps = [bar for bar in bars[-60:] if abs(bar.pct_chg) > threshold]
    if jumps:
        sample = jumps[-1]
        return [f"{sample.date} 涨跌幅 {sample.pct_chg:+.1f}%，幅度异常，请人工核对。"]
    return []


def _check_long_gaps(bars: list[Bar]) -> Iterable[str]:
    """相邻交易日间隔过长。

    阈值取 15 个自然日：春节/国庆通常停市 9—13 天属正常，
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
