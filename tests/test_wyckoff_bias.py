"""威科夫判定的偏空分支测试（P0-2 / v3 P0-4 的护栏）。

四个容易被"看起来实现了"骗过去的地方：
1. 只有 SOW、没有 SC 时，旧代码提前 return Phase A，偏空分支永远不可达；
2. SOW 的旧条件包含于 SC 的条件里，于是"无 SC 有 SOW"在真实数据上互斥
   （v3 指出：monkeypatch 能测通，真实数据永远测不通）；
3. 先算支撑、后判失效，导致作废的 ST 还挂在支撑位上；
4. ``status`` 带括注（"已成立（量能偏大）"）时，``is_confirmed`` 精确相等判断会把它丢掉。

这里的两个关键用例**不再 monkeypatch 识别函数**，而是用一段精心构造的真实量价，
让"SC 不成立、SOW 成立"真的发生。
"""

from __future__ import annotations

from .conftest import (
    climax_on_last_bar,
    declining_then_breakdown,
    make_bars,
    range_breakdown_no_climax,
)
from hengke.models import Bar, WyckoffEvent
from hengke.services import wyckoff_events


def _event(status: str, confirm_date: str = "2025-02-03") -> WyckoffEvent:
    return WyckoffEvent(
        code="ST",
        name="二次测试",
        date="2025-01-31",
        price=10.0,
        volume_ratio=1.1,
        phase="Phase B",
        status=status,
        meaning="",
        confirm_date=confirm_date,
    )


def test_is_confirmed_accepts_status_variants():
    """量能偏大的 ST 也是"已成立"，不能因为括号内容被静默丢弃。"""
    assert _event("已成立").is_confirmed is True
    assert _event("已成立（量能偏大）").is_confirmed is True
    assert _event("已失效").is_confirmed is False
    assert _event("已成立", confirm_date="").is_confirmed is False


def test_sow_and_sc_are_not_nested():
    """SOW 与 SC 必须是两个独立条件，否则"无 SC 有 SOW"永远不可达。

    这段夹具里箱体下沿远高于 60 日前的低点：跌破箱体但不创 60 日新低。
    """
    bars, breakdown_date = range_breakdown_no_climax()

    volumes = wyckoff_events.relative_volume(bars)
    assert wyckoff_events._find_selling_climax(bars, volumes, 0) is None, (
        "这段夹具不应该出现 SC：破位没有创 60 日新低"
    )
    assert wyckoff_events._find_sow(bars, volumes, None) == len(bars) - 1, (
        "跌破横盘箱体下沿的那一根必须被识别成 SOW"
    )


def test_markdown_branch_reachable_without_sc():
    """没有 SC、但有 SOW 时，必须给出"下跌段/偏空"，而不是 Phase A 中性。"""
    bars, breakdown_date = range_breakdown_no_climax()
    result = wyckoff_events.scan(bars)

    assert result.phase_code == "Markdown"
    assert result.bias == "偏空"
    sow = next(event for event in result.events if event.code == "SOW")
    assert sow.date == breakdown_date
    assert not any(event.code == "SC" for event in result.events)
    # 偏空时"缺的一环"必须是"重新建区"，不能还在催人买
    assert any("重新建区" in item for item in result.missing)


def test_invalidated_events_not_used_as_support():
    """破位后 ST/Test 被标"已失效"，就不得再当支撑位。"""
    bars = declining_then_breakdown()
    result = wyckoff_events.scan(bars)

    invalidated = [event for event in result.events if event.is_invalidated]
    assert invalidated, "这段夹具本就该触发破位失效，没有失效事件说明判定逻辑退化了"
    assert result.bias == "偏空"
    for event in invalidated:
        assert event.price <= result.tr_low + 1e-6 or result.support != event.price


def test_last_bar_event_has_no_confirm_date():
    """最后一根 K 线上的事件没有"次日"，confirm_date 必须为空（文档不能含糊）。"""
    bars = climax_on_last_bar()
    result = wyckoff_events.scan(bars)

    last_events = [event for event in result.events if event.date == bars[-1].date]
    assert last_events, "夹具的最后一根本身就是 SC，必须被识别到（否则这个用例是空跑）"
    for event in last_events:
        assert event.confirm_date == ""
        assert event.is_confirmed is False


def test_excluded_turnover_dates_do_not_create_signals():
    """成交额异常的日期量比按 1.0 处理，不允许伪造"放量"。"""
    bars = make_bars([100.0] * 30 + [90.0] + [90.0] * 10)
    bad_date = bars[-5].date
    bars[-5] = Bar(
        date=bad_date,
        open=bars[-5].open,
        close=bars[-5].close,
        high=bars[-5].high,
        low=bars[-5].low,
        turnover_raw=1.0,               # 明显异常的小成交额
        pct_chg=bars[-5].pct_chg,
    )

    ratios = wyckoff_events.relative_volume(bars, excluded_dates={bad_date})
    assert ratios[-5] == 1.0
