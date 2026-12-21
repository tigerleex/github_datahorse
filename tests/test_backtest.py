"""回测状态机的测试（P0-1 / P0-6 的护栏）。

上一轮修了"连续两日才离场"，但补仓后没有重置破位计数，
于是产物里仍然出现"今天补仓、明天就清仓"。这里用可控的假结构
（mock 掉事件扫描）把这条规则钉死。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from .conftest import make_bars
from hengke import constants
from hengke.backtest import engine
from hengke.services import indicators


def _fake_scan(tr_low: float, bias: str = "中性", phase_code: str = "Phase C"):
    """固定结构的扫描结果：指定区间下沿、偏向与阶段。

    默认给"Phase C + 中性"：这样补仓闸门（Markdown 才停买）不会误伤这些用例，
    需要测闸门时显式传 ``phase_code="Markdown"``。
    """

    def scan(bars, **kwargs):           # noqa: ARG001 - 只需要形状，不需要真实数据
        return SimpleNamespace(
            events=[],
            bias=bias,
            phase_code=phase_code,
            tr_low=tr_low,
            tr_high=110.0,
            tr_start="2025-01-02",
            support=tr_low,
            resistance=110.0,
        )

    return scan


@pytest.fixture()
def breakdown_bars():
    """130 根平盘 + 一段阴跌：

    - 92.0 那天收在下沿 92.5 之下（第 1 天破位），同时触发 -8% 补仓档；
    - 91.5 是补仓后的下一个交易日。
    旧逻辑里 91.5 会因"连续两日"立刻清仓，新逻辑必须等到 91.0 才离场。
    """
    closes = [100.0] * 131 + [96.0, 93.0, 92.0, 91.5, 91.0, 90.8, 90.6, 90.4]
    return make_bars(closes)


def test_no_exit_on_day_right_after_a_buy(monkeypatch, breakdown_bars):
    monkeypatch.setattr(engine.wyckoff_events, "scan", _fake_scan(92.5))
    config = engine.RunConfig(warmup_bars=130)
    result = engine.run_backtest(breakdown_bars, config)

    actions = [(trade.date, trade.action) for trade in result.trades]
    buy_dates = [date for date, action in actions if action == "补仓"]
    exit_dates = [date for date, action in actions if action == "结构离场"]

    assert buy_dates, "测试数据应当触发一次补仓，否则这个用例没有验证到目标规则"
    assert exit_dates, "破位后应当最终离场，否则规则没有生效"

    # 补仓当天的下一个交易日不得离场（同一段破位不能"昨天买、今天清"）
    ordered_dates = [bar.date for bar in breakdown_bars]
    for buy_date in buy_dates:
        next_index = ordered_dates.index(buy_date) + 1
        if next_index < len(ordered_dates):
            assert ordered_dates[next_index] not in exit_dates


def test_structure_low_is_frozen_within_one_structure(monkeypatch, breakdown_bars):
    """区间下沿在结构存续期内不变：否则"连续两日"是在跟一条移动的线比。

    断言方式是看离场理由里印出的下沿：它必须是最初那条 92.50，
    而不是每日重算出来的某个新值。
    """
    monkeypatch.setattr(engine.wyckoff_events, "scan", _fake_scan(92.5))
    result = engine.run_backtest(breakdown_bars, engine.RunConfig(warmup_bars=130))

    exits = [trade for trade in result.trades if trade.action == "结构离场"]
    assert exits
    assert "92.50" in exits[0].reason


def test_effective_price_matches_share_math():
    """成本价必须与"先扣费再折份数"的份数口径一致。"""
    assert engine._effective_price(100.0, 0.001) == pytest.approx(100 / 0.999)
    # 与旧公式 price*(1+fee) 的差异（约万分之一个点）必须可被识别
    assert engine._effective_price(100.0, 0.001) != pytest.approx(100.1)


def test_strategy_and_benchmark_share_start_and_days(monkeypatch, breakdown_bars):
    monkeypatch.setattr(engine.wyckoff_events, "scan", _fake_scan(92.5))
    result = engine.run_backtest(breakdown_bars, engine.RunConfig(warmup_bars=130))

    assert result.equity_curve[0][0] == breakdown_bars[130].date
    assert len(result.equity_curve) == len(breakdown_bars) - 130
    for metrics in result.benchmarks.values():
        assert metrics.days == result.metrics.days


def test_sell_trades_are_reconcilable(monkeypatch, breakdown_bars):
    """卖出流水必须记负数份数与到账金额，否则无法和券商流水对账。"""
    monkeypatch.setattr(engine.wyckoff_events, "scan", _fake_scan(92.5))
    result = engine.run_backtest(breakdown_bars, engine.RunConfig(warmup_bars=130))

    sells = [trade for trade in result.trades if trade.action in ("结构离场", "止损")]
    assert sells
    for trade in sells:
        assert trade.units < 0
        assert trade.amount > 0


def test_json_export_contains_warmup_and_pnls(monkeypatch, breakdown_bars):
    from hengke.backtest.__main__ import _to_json

    monkeypatch.setattr(engine.wyckoff_events, "scan", _fake_scan(92.5))
    result = engine.run_backtest(breakdown_bars, engine.RunConfig(warmup_bars=130))
    payload = _to_json(result)

    assert payload["config"]["warmup_bars"] == 130
    assert "trade_pnls" in payload
    assert payload["config"]["fee_rate"] == pytest.approx(0.001)


def test_rule_comparison_table_matches_implementation():
    """规则对照表必须与代码逐项一致，而不是"大概一致"。

    v3 抓到的问题：表里写 ATR14、代码默认跑 ATR20；表里写"量比一致"、
    回测却是"当日/20日"。所以这里不只查规则名在不在，还把表里的数字
    和真实的默认参数对上。
    """
    rules = {row[0]: row for row in engine.RULE_COMPARISON}
    assert {"档位触发", "恐慌长阴", "突破加仓", "结构离场", "补仓闸门"} <= set(rules)

    panic_row = rules["恐慌长阴"]
    for cell in panic_row[1:]:
        assert f"ATR{constants.ATR_WINDOW}" in cell, f"恐慌长阴必须写清 ATR{constants.ATR_WINDOW}：{cell}"

    breakout_row = rules["突破加仓"]
    for cell in breakout_row[1:]:
        assert f"{constants.VOLUME_FAST}日" in cell and f"{constants.VOLUME_SLOW}日" in cell, (
            f"突破加仓必须写清量比口径 {constants.VOLUME_FAST}/{constants.VOLUME_SLOW}：{cell}"
        )


def test_atr_pct_matches_daily_indicator():
    """回测的"恐慌线"必须与日报的 ATR14 完全同源，否则日报说不买、回测却在买。"""
    bars = make_bars([100.0 + (index % 7) - 3 for index in range(80)])
    expected = indicators.average_true_range(bars, constants.ATR_WINDOW) / bars[-1].close * 100
    assert engine._atr_pct(bars) == pytest.approx(expected)
    # 默认周期必须就是日报那个周期，而不是别的窗口长度
    assert engine._atr_pct.__defaults__[0] == constants.ATR_WINDOW


def test_volume_ratio_matches_daily_indicator():
    """量比口径必须与日报一致：5 日均额 ÷ 20 日均额。"""
    volumes = [1_000_000_000.0] * 40 + [2_000_000_000.0] * 5
    bars = make_bars([100.0] * 45, volumes=volumes)
    assert engine._volume_ratio(bars) == pytest.approx(indicators.volume_ratio(bars))


def test_confirmed_events_exclude_same_day_signal():
    """当日收盘才成立的事件不能进决策：confirm_date 是次一交易日。"""
    event_today = SimpleNamespace(
        code="SOW", date="2026-12-21", confirm_date="2026-12-22", is_confirmed=True
    )
    event_yesterday = SimpleNamespace(
        code="ST", date="2026-12-20", confirm_date="2026-12-21", is_confirmed=True
    )
    scan = SimpleNamespace(events=[event_today, event_yesterday])

    picked = engine.confirmed_events(scan, "2026-12-21")
    assert [item.code for item in picked] == ["ST"]


def test_markdown_regime_suspends_dip_buying(monkeypatch, breakdown_bars):
    """下跌段（SOW 之后、尚无 SC）暂停补仓：对应日报"不构成买点"。

    闸门读的是**上一交易日**的结论，所以这里用固定 fake 让它恒为 Markdown。
    """
    monkeypatch.setattr(engine.wyckoff_events, "scan", _fake_scan(80.0, phase_code="Markdown"))
    result = engine.run_backtest(breakdown_bars, engine.RunConfig(warmup_bars=130))

    assert not [trade for trade in result.trades if trade.action in ("补仓", "突破加仓")]


def test_no_lookahead_promise_is_kept():
    """模块文档里承诺的"只用已能看见的信号"必须能指到代码：不能出现 _ = confirmed。"""
    source = Path(engine.__file__).read_text(encoding="utf-8")
    assert "_ = confirmed" not in source
    assert "confirmed_events(" in source
