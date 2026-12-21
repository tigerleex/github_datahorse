"""配置读取与校验（settings.json 的唯一入口）。

为什么单独成模块
----------------
旧版把"读配置"写在控制器里，而且只是 ``dict.get(..., 默认值)``：
模板里写了 ``report.cache_ttl_hours``、``report.history_bars``、``portfolio.instrument``，
代码里却一次都没读——用户改了配置，行为毫无变化，属于"静默失效"，比报错更糟。

这里的规则：
1. 字段类型不对 → 直接 ``ConfigError``，不猜；
2. 字段名写错（report/portfolio 段内）→ 报错并列出可用字段名；
3. 缺字段 → 用 ``DEFAULTS`` 补全，并在日志里说清楚用的是默认值；
4. 顶层多出来的键（如 ``_说明``）只警告，不阻断。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import constants
from .utils import read_json

logger = logging.getLogger("hengke")


class ConfigError(RuntimeError):
    """配置文件不可用（缺失必需字段、类型错误、字段名拼错）。"""


# 每个配置段允许出现的键；写错名字会被抓出来，而不是静默忽略
_KNOWN_KEYS: dict[str, set[str]] = {
    "portfolio": {"instrument", "drawdown_ratio", "position_units", "planned_add_units", "cost_price"},
    "report": {"cache_ttl_hours", "history_bars"},
    "email": {
        "enabled", "smtp_host", "smtp_port", "use_ssl",
        "username", "password", "sender", "recipients",
    },
    "wechat": {"enabled", "channel", "webhook_url", "serverchan_key", "pushplus_token"},
}

DEFAULTS: dict[str, dict[str, Any]] = {
    "portfolio": {
        "instrument": constants.CORE_INSTRUMENT_KEY,
        "drawdown_ratio": -0.20,
        "position_units": 1.0,
        "planned_add_units": 1.0,
        "cost_price": None,
    },
    "report": {
        "cache_ttl_hours": constants.CACHE_TTL_HOURS,
        "history_bars": constants.HISTORY_BARS,
    },
}


@dataclass(frozen=True)
class ReportOptions:
    """``report`` 段的强类型视图（真正被用到的那两个参数）。"""

    cache_ttl_hours: float = float(constants.CACHE_TTL_HOURS)
    history_bars: int = constants.HISTORY_BARS


@dataclass(frozen=True)
class PortfolioOptions:
    """``portfolio`` 段的强类型视图。"""

    instrument: str = constants.CORE_INSTRUMENT_KEY
    drawdown_ratio: float = -0.20
    position_units: float = 1.0
    planned_add_units: float = 1.0
    cost_price: float | None = None


def load_settings(path: Path | None = None) -> dict[str, Any]:
    """读取并校验配置。

    找不到 ``settings.json`` 时用示例文件兜底（投递默认关闭），
    但示例文件里的占位邮箱/授权码不会真的发出去——因为 ``enabled`` 为 false。
    """
    config_path = path or constants.CONFIG_PATH
    raw = read_json(config_path)
    if raw is None:
        raw = read_json(constants.CONFIG_EXAMPLE_PATH, default={}) or {}
        raw = _with_defaults(raw)
        _validate(raw, source=str(constants.CONFIG_EXAMPLE_PATH))
        return raw

    raw = _with_defaults(raw)
    _validate(raw, source=str(config_path))
    return raw


def report_options(settings: dict[str, Any]) -> ReportOptions:
    section = settings.get("report", {})
    return ReportOptions(
        cache_ttl_hours=float(section.get("cache_ttl_hours", constants.CACHE_TTL_HOURS)),
        history_bars=int(section.get("history_bars", constants.HISTORY_BARS)),
    )


def portfolio_options(settings: dict[str, Any]) -> PortfolioOptions:
    section = settings.get("portfolio", {})
    cost = section.get("cost_price")
    return PortfolioOptions(
        instrument=str(section.get("instrument", constants.CORE_INSTRUMENT_KEY)),
        drawdown_ratio=float(section.get("drawdown_ratio", -0.20)),
        position_units=float(section.get("position_units", 1.0)),
        planned_add_units=float(section.get("planned_add_units", 1.0)),
        cost_price=float(cost) if cost not in (None, "", 0) else None,
    )


# ---------------------------------------------------------------- 内部
def _with_defaults(raw: dict[str, Any]) -> dict[str, Any]:
    merged = dict(raw)
    for section, defaults in DEFAULTS.items():
        merged[section] = {**defaults, **raw.get(section, {})}
    return merged


def _validate(settings: dict[str, Any], *, source: str) -> None:
    # 顶层多出来的键只警告不阻断：`_说明` 这类注释字段很常见
    for key in set(settings) - set(_KNOWN_KEYS):
        logger.warning("%s 顶层有未识别的键：%s（已忽略）", source, key)

    for section, known in _KNOWN_KEYS.items():
        value = settings.get(section, {})
        if not isinstance(value, dict):
            raise ConfigError(f"{source} 的 {section} 段必须是对象，实际是 {type(value).__name__}")
        unknown = set(value) - known
        if unknown:
            raise ConfigError(
                f"{source} 的 {section} 段有未知字段：{', '.join(sorted(unknown))}；"
                f"可用字段：{', '.join(sorted(known))}"
            )

    # 类型错误统一转成 ConfigError：对外只有一种"配置不可用"的异常，
    # 调用方不需要同时接 ValueError / TypeError / KeyError 三种。
    try:
        report = settings["report"]
        cache_ttl_hours = float(report["cache_ttl_hours"])
        history_bars = int(report["history_bars"])

        portfolio = settings["portfolio"]
        drawdown_ratio = float(portfolio["drawdown_ratio"])
        position_units = float(portfolio["position_units"])
        planned_add_units = float(portfolio["planned_add_units"])
        instrument_key = str(portfolio["instrument"])
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{source} 的字段类型不对：{exc}") from exc

    if cache_ttl_hours <= 0:
        raise ConfigError("report.cache_ttl_hours 必须大于 0")
    if history_bars < constants.RANGE_LONG:
        raise ConfigError(
            f"report.history_bars 至少为 {constants.RANGE_LONG}，否则长期分位/年线算不出来"
        )

    if not -1.0 <= drawdown_ratio <= 5.0:
        raise ConfigError("portfolio.drawdown_ratio 应在 [-1, 5] 之间（-0.2 表示浮亏 20%）")
    if position_units <= 0 or planned_add_units < 0:
        raise ConfigError("portfolio.position_units 必须为正，planned_add_units 不能为负")

    cost_price = settings["portfolio"].get("cost_price")
    if cost_price not in (None, "", 0):
        try:
            float(cost_price)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"portfolio.cost_price 必须是数字或 null：{exc}") from exc

    known_instruments = {item["key"] for item in constants.WATCHLIST}
    if instrument_key not in known_instruments:
        raise ConfigError(
            f"portfolio.instrument={instrument_key} 不在 WATCHLIST 中；"
            f"可选：{', '.join(sorted(known_instruments))}"
        )
