"""多标的（恒生科技 + 科创100）接入的护栏。

为什么必须写这组测试
--------------------
把第二个标的塞进 WATCHLIST 是一次"改一处、影响四处"的改动，四个地方都可能静默坏掉：

1. ``_build_satellite`` 取"第一个 role=satellite 的标的"——顺序一变，
   恒生科技报告里的相对强弱对象就从创业板指悄悄换成了科创100，不会报错；
2. ``portfolio`` 段原本只有一套持仓参数——不给 kc100 单独的覆盖值，
   它会继承"浮亏 20%"，于是报告里出现一个编出来的浮亏；
3. 计划与圆桌的文案里写死了"南向资金/港元汇率/恒生科技以互联网平台为主"——
   套到 A 股标的上就是错的；
4. 没有成本基准时，"浮亏 +0.0%"自相矛盾，必须改成"未设成本基准"。
"""

from __future__ import annotations

from hengke import config, constants
from hengke.models import Position
from hengke.services import instruments, plan, roundtable


def _settings(**overrides) -> dict:
    base = {
        "portfolio": {
            "instrument": "hstech",
            "drawdown_ratio": -0.2,
            "position_units": 1.0,
            "planned_add_units": 1.0,
            "cost_price": None,
        },
        "report": {"cache_ttl_hours": 6, "history_bars": 320},
    }
    for section, values in overrides.items():
        base.setdefault(section, {}).update(values)
    return base


def test_kc100_is_in_watchlist_and_parses():
    keys = instruments.available_keys()
    assert "kc100" in keys
    inst = instruments.build_instrument("kc100")
    assert inst.market == "cn"
    assert inst.currency == "CNY"
    assert inst.tencent_code == "sh000698"


def test_satellite_order_keeps_chinext_for_hstech():
    """恒生科技报告对照的仍是"创业板指"：kc100 必须排在 chinext 之后。"""
    satellites = [item["key"] for item in constants.WATCHLIST if item["role"] == "satellite"]
    assert satellites[0] == "chinext"
    first_for_hstech = next(
        item for item in constants.WATCHLIST
        if item["role"] == "satellite" and item["key"] != "hstech"
    )
    assert first_for_hstech["key"] == "chinext"
    # 科创100 自己出报告时，对照标的也应是创业板指（第一个非自己的 satellite）
    first_for_kc100 = next(
        item for item in constants.WATCHLIST
        if item["role"] == "satellite" and item["key"] != "kc100"
    )
    assert first_for_kc100["key"] == "chinext"


def test_per_instrument_portfolio_override():
    """portfolio.positions.kc100 必须盖掉全局的"浮亏 20%"。"""
    settings = _settings(
        portfolio={
            "positions": {"kc100": {"drawdown_ratio": 0.0}},
        }
    )
    global_opts = config.portfolio_options(settings)
    kc_opts = config.portfolio_options(settings, "kc100")
    hstech_opts = config.portfolio_options(settings, "hstech")

    assert global_opts.drawdown_ratio == -0.2          # 旧行为不变
    assert kc_opts.drawdown_ratio == 0.0               # 覆盖生效
    assert hstech_opts.drawdown_ratio == -0.2          # 没配覆盖的标的仍走全局


def test_override_field_typo_is_rejected():
    with_config = _settings(portfolio={"positions": {"kc100": {"drawdown": 0.0}}})
    import pytest

    with pytest.raises(config.ConfigError) as excinfo:
        config._validate(with_config, source="test")
    assert "未知字段" in str(excinfo.value)


def test_override_unknown_instrument_is_rejected():
    import pytest

    with_config = _settings(portfolio={"positions": {"kc100指数": {"drawdown_ratio": 0.0}}})
    with pytest.raises(config.ConfigError) as excinfo:
        config._validate(with_config, source="test")
    assert "不是 WATCHLIST 中的标的" in str(excinfo.value)


def test_position_without_cost_basis_says_so():
    """drawdown_ratio=0 且无成本价时，不能输出"浮亏 +0.0%"。"""
    flat = Position(currency="CNY", drawdown_ratio=0.0, cost_price=None)
    assert flat.has_cost_basis is False
    assert "未设成本基准" in flat.pnl_text(1000.0)

    held = Position(currency="HKD", drawdown_ratio=-0.2, cost_price=None)
    assert held.has_cost_basis is True
    assert held.pnl_text(1000.0).startswith("浮亏")
