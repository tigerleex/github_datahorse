"""配置、计划、威科夫、回测的关键回归测试。

这四块的共同点是：出错时报告看起来"很正常"，只有数字是错的。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hengke import config
from hengke.backtest.engine import RunConfig, run_backtest
from hengke.models import IndicatorSnapshot, Position, Tranche, WyckoffView
from hengke.services import plan, wyckoff_events

from .conftest import declining_then_breakdown, make_bars


# ---------------------------------------------------------------- 配置
def _write(tmp_path: Path, payload: dict) -> Path:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_config_rejects_unknown_field(tmp_path):
    path = _write(
        tmp_path,
        {"report": {"cache_ttl_hours": 12, "history_bar": 320}},   # 拼错：history_bar
    )
    with pytest.raises(config.ConfigError, match="未知字段"):
        config.load_settings(path)


def test_config_rejects_too_few_bars(tmp_path):
    path = _write(tmp_path, {"report": {"history_bars": 30}})
    with pytest.raises(config.ConfigError, match="history_bars"):
        config.load_settings(path)


def test_config_rejects_unknown_instrument(tmp_path):
    path = _write(tmp_path, {"portfolio": {"instrument": "nasdaq"}})
    with pytest.raises(config.ConfigError, match="instrument"):
        config.load_settings(path)


def test_config_applies_report_options(tmp_path):
    path = _write(tmp_path, {"report": {"cache_ttl_hours": 3, "history_bars": 500}})
    settings = config.load_settings(path)
    options = config.report_options(settings)
    assert options.cache_ttl_hours == pytest.approx(3)
    assert options.history_bars == 500


# ---------------------------------------------------------------- 计划
def _snapshot(close: float = 100.0) -> IndicatorSnapshot:
    return IndicatorSnapshot(close=close, prev_close=close, pct_chg=0.0, atr=2.0, atr_pct=2.0)


def test_nearest_tranche_picks_closest_not_farthest():
    ind = _snapshot(100.0)
    tranches = [
        Tranche(label="第一档", trigger_price=92.0, drop_pct=-8, weight=0.25, condition=""),
        Tranche(label="第二档", trigger_price=84.0, drop_pct=-16, weight=0.30, condition=""),
        Tranche(label="第三档", trigger_price=74.0, drop_pct=-26, weight=0.30, condition=""),
        Tranche(label="第四档", trigger_price=64.0, drop_pct=-36, weight=0.15, condition=""),
    ]
    nearest = plan.nearest_tranche(ind, tranches)
    assert nearest is not None and nearest.label == "第一档"


def test_bearish_plan_does_not_encourage_buying():
    """偏空时今日动作的第一条必须是"不主动买"。"""
    ind = _snapshot(100.0)
    position = Position(currency="HKD", drawdown_ratio=-0.2)
    wyckoff = WyckoffView(phase="破位", phase_detail="", bias="偏空", support=90, resistance=110)
    view = plan.build_plan(ind, position, wyckoff)
    assert "不主动买" in view.today_actions[0]


def test_headline_has_bearish_branch():
    ind = _snapshot(100.0)
    position = Position(currency="HKD", drawdown_ratio=-0.2)
    wyckoff = WyckoffView(phase="破位", phase_detail="", bias="偏空", support=90, resistance=110)
    view = plan.build_plan(ind, position, wyckoff)
    assert "观望" in plan.build_headline(ind, wyckoff, position, view)


# ---------------------------------------------------------------- 威科夫
def test_breakdown_is_classified_bearish():
    """收盘跌破区间下沿且无 Spring 收回，必须给出偏空，而不是继续"中性偏多"。"""
    scan = wyckoff_events.scan(declining_then_breakdown())
    assert scan.bias == "偏空"
    assert scan.phase_code in ("Phase B-Fail", "Markdown")
    assert scan.missing and "重新建区" in scan.missing[0]


def test_events_carry_confirm_date():
    """每个已成立事件都必须有确认日，且确认日 = 次一交易日。"""
    bars = make_bars([100 - index * 0.5 for index in range(140)])
    scan = wyckoff_events.scan(bars)
    dates = [bar.date for bar in bars]
    for event in scan.events:
        if event.status == "已成立":
            index = dates.index(event.date)
            expected = dates[index + 1] if index + 1 < len(dates) else ""
            assert event.confirm_date == expected


# ---------------------------------------------------------------- 回测
def test_backtest_has_no_lookahead_at_start():
    """第一笔交易只能发生在预热期结束之后，不能用未来数据提前建仓。"""
    bars = make_bars([100.0 + (index % 7) for index in range(220)])
    result = run_backtest(bars, RunConfig(warmup_bars=130))
    assert result.trades, "应当至少有一笔建仓"
    assert result.trades[0].date == bars[130].date


def test_backtest_reduces_drawdown_in_a_crash():
    """在单边下跌里，"跌破区间就减仓"应当比满仓买入持有的回撤小。"""
    closes = [100.0] * 130 + [100 - 0.5 * step for step in range(1, 80)]
    bars = make_bars(closes)
    result = run_backtest(bars, RunConfig(warmup_bars=130))
    # 基准名会随口径调整（例如补上"含一次买入成本"），这里按前缀取，避免测试写死文案
    buy_hold = next(
        metrics for name, metrics in result.benchmarks.items() if name.startswith("买入持有")
    )
    assert result.metrics.max_drawdown >= buy_hold.max_drawdown
