"""数据质量闸门与指标边界条件的测试。

这两块是"错了但看不出来"的重灾区：
脏数据会悄悄进指标，横盘 RSI 会被算成 100。
"""

from __future__ import annotations

import pytest

from hengke.models import Bar
from hengke.services import indicators, quality

from .conftest import flat_bars, make_bars


def test_quality_blocks_on_empty_bars():
    report = quality.assess_quality([])
    assert report.level == "BLOCK"
    assert report.blocks


def test_quality_blocks_on_inconsistent_ohlc():
    bars = make_bars([100.0, 101.0, 102.0])
    bars[-1].high = bars[-1].low - 5          # 最高价低于最低价：不合格K线
    report = quality.assess_quality(bars)
    assert report.level == "BLOCK"
    assert "不自洽" in report.issues[0]


def test_quality_blocks_on_stale_data():
    bars = make_bars([100.0 + index for index in range(5)])
    report = quality.assess_quality(bars, today="2026-12-31")
    assert report.level == "BLOCK"
    assert "不生成操作建议" in report.issues[0]


def test_quality_warns_on_short_history():
    bars = make_bars([100.0] * 30)
    report = quality.assess_quality(bars, today=bars[-1].date)
    assert report.level == "WARN"
    assert any("长期指标" in issue for issue in report.issues)


def test_quality_ok_on_clean_long_series():
    bars = make_bars([100.0 + (index % 3) for index in range(260)])
    report = quality.assess_quality(bars, today=bars[-1].date)
    assert report.level == "OK"


def test_rsi_flat_series_is_neutral():
    """横盘不该被算成 100（旧版 bug：avg_loss 为 0 直接返回 100）。"""
    closes = [100.0] * 30
    assert indicators.relative_strength_index(closes, 14) == pytest.approx(50.0)


def test_rsi_monotonic_up_is_100():
    closes = [100.0 + index for index in range(30)]
    assert indicators.relative_strength_index(closes, 14) == pytest.approx(100.0)


def test_volume_ratio_ignores_abnormal_turnover_day():
    """成交额异常的一天若进了分母，量比会被抬/压出一个假信号。"""
    volumes = [1_000_000_000.0] * 25
    bars = make_bars([100.0 + index * 0.1 for index in range(25)], volumes=volumes)
    bars[-1].turnover_raw = 1_000.0          # 千分之一的异常成交

    normal = indicators.volume_ratio(bars, excluded_dates=set())
    cleaned = indicators.volume_ratio(bars, excluded_dates={bars[-1].date})
    assert normal < cleaned                  # 不剔除会被异常值压低


def test_position_cost_handles_full_loss_ratio():
    """drawdown_ratio = -1 时不能抛除零异常。"""
    from hengke.models import Position

    position = Position(currency="HKD", drawdown_ratio=-1.0)
    assert position.resolve_cost(1000.0) == 1000.0


def test_quality_blocks_on_zero_price():
    """价格为正的前提由质量层兜住（Bar 本身只是数据容器，不做业务校验）。"""
    bars = make_bars([100.0, 101.0, 102.0])
    bars[-1].close = 0.0
    bars[-1].open = 0.0
    report = quality.assess_quality(bars)
    assert report.level == "BLOCK"
    assert "非正价格" in report.issues[0]


def test_flat_bars_fixture_is_self_consistent():
    bars = flat_bars(5)
    assert all(bar.high >= bar.low for bar in bars)


def test_ohlc_checked_beyond_the_last_60_bars():
    """第 61~250 根的坏数据也必须 BLOCK：指标要用到它们。"""
    bars = make_bars([100.0 + (index % 3) for index in range(260)])
    bad_index = len(bars) - 120                    # 落在"最近 60 根之外"
    bars[bad_index].close = bars[bad_index].high + 10

    report = quality.assess_quality(bars, today=bars[-1].date)
    assert report.level == "BLOCK"
    assert "不自洽" in report.issues[0]


def test_check_quality_exposes_level():
    """兼容函数也要暴露 BLOCK，否则旧调用方完全感知不到"今天不该出建议"。"""
    bars = make_bars([100.0, 101.0, 102.0])
    bars[-1].low = -1.0
    result = quality.check_quality(bars)
    assert result.level == "BLOCK"
    # 旧写法 `for issue in check_quality(...)` 仍然可用
    assert list(result)
