"""风险预算（v4-5）的约束测试。

为什么必须写死这些断言：暴露比例是"加法"，最容易在改档位时悄悄叠加。
v3 就是四档 100% + 突破档 20% = 120%，而报告里每一档看起来都很正常。
"""

from __future__ import annotations

import pytest

from hengke import constants
from hengke.services import plan


def test_budget_components_sum_to_full_equity():
    """底仓 + 补仓池 + 突破档 必须正好 100%，不多不少。"""
    total = (
        constants.BASE_POSITION_SHARE
        + constants.ADD_POOL_SHARE
        + constants.BREAKOUT_WEIGHT
    )
    assert total == pytest.approx(1.0)


def test_cash_buffer_is_respected():
    """补仓池 + 突破档打满时，剩下的现金不能低于缓冲下限。"""
    assert 1.0 - plan.planned_exposure() >= constants.RISK_CASH_BUFFER_MIN - 1e-9


def test_no_exposure_warnings_with_default_budget():
    """默认参数下不应出现暴露越界提示。"""
    assert plan.exposure_warnings() == []


def test_tranche_weights_are_scaled_to_equity():
    """档位上的 weight 必须是"占总权益"，而不是"占补仓池"。"""
    from hengke.models import IndicatorSnapshot
    from tests.conftest import make_bars
    from hengke.services import indicators

    bars = make_bars([100.0] * 80)
    ind = indicators.compute_indicators(bars)
    tranches = plan._build_tranches(ind)
    add_rows = [t for t in tranches if t.label != "突破档"]
    assert sum(t.weight for t in add_rows) == pytest.approx(constants.ADD_POOL_SHARE)


def test_backtest_defaults_match_daily_report():
    """回测的默认权重必须与日报同口径，否则回测收益属于另一个账户。"""
    from hengke.backtest import engine

    config = engine.RunConfig()
    assert config.tranche_weights == pytest.approx(
        tuple(weight * constants.ADD_POOL_SHARE for weight in constants.TRANCHE_WEIGHTS)
    )
    assert config.breakout_weight == constants.BREAKOUT_WEIGHT
    assert config.base_position_ratio == constants.BASE_POSITION_SHARE


def test_risk_notes_mention_all_budget_limits():
    """风险提示必须把三项硬预算写出来，不能只说"注意风险"。"""
    from hengke.models import IndicatorSnapshot, Position
    from hengke.services import indicators
    from tests.conftest import make_bars

    bars = make_bars([100.0] * 80)
    ind = indicators.compute_indicators(bars)
    position = Position(currency="HKD", drawdown_ratio=-0.2, position_units=1.0, planned_add_units=1.0)
    notes = plan._risk_notes(ind, position, "恒生科技")
    text = "\n".join(notes)
    assert "总暴露上限" in text
    assert "单笔亏损预算" in text
    assert "现金" in text


def test_rule_comparison_documents_risk_budget():
    """风险预算与威科夫 v4 判据必须出现在日报/回测对照表里。"""
    from hengke.backtest import engine

    rules = {row[0]: row for row in engine.RULE_COMPARISON}
    assert "总暴露与现金" in rules
    assert "威科夫判据版本" in rules
    assert f"{constants.ADD_POOL_SHARE * 100:.0f}%" in rules["总暴露与现金"][1]
