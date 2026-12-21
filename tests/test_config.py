"""配置校验的测试（P1-1 的护栏）。

配置最怕两件事：字段拼错却静默用默认值、类型错了抛原生 ValueError
（调用方按 ConfigError 捕获，结果没接住整条流水线崩掉）。
"""

from __future__ import annotations

import pytest

from hengke import config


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


def test_default_instrument_used_as_cli_default():
    """portfolio.instrument 必须真的能改变"默认跟踪谁"。"""
    opts = config.portfolio_options(_settings(portfolio={"instrument": "chinext"}))
    assert opts.instrument == "chinext"


def test_type_error_is_wrapped_as_config_error():
    with pytest.raises(config.ConfigError):
        config._validate(_settings(report={"cache_ttl_hours": "六小时"}), source="test")


def test_unknown_field_is_rejected():
    with pytest.raises(config.ConfigError) as excinfo:
        config._validate(_settings(report={"history_bar": 320}), source="test")
    assert "未知字段" in str(excinfo.value)


def test_top_level_note_key_only_warns():
    """顶层 `_说明` 这类注释字段不应阻断运行。"""
    settings = _settings()
    settings["_说明"] = "这是给人看的备注"
    config._validate(settings, source="test")      # 不抛异常即通过


def test_bounds_are_enforced():
    with pytest.raises(config.ConfigError):
        config._validate(_settings(portfolio={"drawdown_ratio": -3}), source="test")
    with pytest.raises(config.ConfigError):
        config._validate(_settings(report={"history_bars": 30}), source="test")


def test_corrupt_config_raises_instead_of_silent_fallback(tmp_path):
    """settings.json 写坏了必须报错，不能悄悄换成示例配置（投递默认关闭）。

    旧版 read_json() 把 JSONDecodeError 吞成 None，于是"配置坏了"和"没配置"
    长得一模一样：程序照跑、投递悄悄关掉，用户以为今天没行情。
    """
    bad = tmp_path / "settings.json"
    bad.write_text('{"email": {"enabled": true,}}', encoding="utf-8")   # 多一个逗号

    with pytest.raises(config.ConfigError) as excinfo:
        config.load_settings(bad)
    assert "不是合法的 JSON" in str(excinfo.value)


def test_missing_config_falls_back_to_example(tmp_path):
    """文件真的不存在时才退回示例配置（并明确写进日志）。"""
    missing = tmp_path / "nowhere" / "settings.json"
    settings = config.load_settings(missing)
    assert isinstance(settings, dict)
    assert "report" in settings and "portfolio" in settings
    # 示例配置里投递是关的，绝不能拿它去发占位邮箱
    assert settings["email"]["enabled"] is False
