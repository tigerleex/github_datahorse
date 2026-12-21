"""回测状态机的测试（P0-1 / P0-6 的护栏）。

上一轮修了"连续两日才离场"，但补仓后没有重置破位计数，
于是产物里仍然出现"今天补仓、明天就清仓"。这里用可控的假结构
（mock 掉事件扫描）把这条规则钉死。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from .conftest import make_bars
from hengke.backtest import engine


def _fake_scan(tr_low: float, bias: str = "偏空"):
    """固定结构的扫描结果：区间下沿 92.5、无事件、指定偏向。"""

    def scan(bars):                     # noqa: ARG001 - 只需要形状，不需要真实数据
        return SimpleNamespace(
            events=[],
            bias=bias,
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


def test_rule_comparison_table_present():
    """回测报告必须能逐条对照日报口径，而不是"大概一致"。"""
    rules = {row[0] for row in engine.RULE_COMPARISON}
    assert {"档位触发", "恐慌长阴", "突破加仓", "结构离场"} <= rules
