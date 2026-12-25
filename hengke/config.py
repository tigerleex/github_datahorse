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

import json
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
    "portfolio": {
        "instrument", "drawdown_ratio", "position_units", "planned_add_units", "cost_price",
        # 按标的覆盖：{"kc100": {"drawdown_ratio": 0.0, ...}}。
        # 加这一层的原因：WATCHLIST 一旦不止一个标的（恒生科技 + 科创100），
        # 全局只有一个 drawdown_ratio，第二个标的的"浮亏 20%"必然是编出来的。
        "positions",
    },
    "report": {"cache_ttl_hours", "history_bars"},
    "email": {
        "enabled", "smtp_host", "smtp_port", "use_ssl",
        "username", "password", "sender", "recipients",
    },
    "wechat": {"enabled", "channel", "webhook_url", "serverchan_key", "pushplus_token"},
}

# portfolio.positions 里每个标的能覆盖的字段：只允许"跟持仓有关"的四项，
# 不允许改 instrument（那会让 key 与标的自己打架）
_POSITION_OVERRIDE_KEYS = {"drawdown_ratio", "position_units", "planned_add_units", "cost_price"}

DEFAULTS: dict[str, dict[str, Any]] = {
    "portfolio": {
        "instrument": constants.CORE_INSTRUMENT_KEY,
        "drawdown_ratio": -0.20,
        "position_units": 1.0,
        "planned_add_units": 1.0,
        "cost_price": None,
        "positions": {},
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

    两种情况必须分开，否则"配置坏了"会被伪装成"没配置"：

    - **文件不存在** → 退回示例配置（投递默认关闭），并在日志里明确说；
    - **文件存在但读不出来**（JSON 语法错、编码错）→ 直接 ``ConfigError``。

    旧版两者都走 ``read_json() or {}`` 的回退，于是把 settings.json 写坏一个逗号，
    程序会拿示例配置继续跑、投递悄悄关掉，用户以为"今天没发"是没行情。
    """
    config_path = path or constants.CONFIG_PATH
    if not config_path.exists():
        logger.warning("未找到 %s，改用示例配置（投递默认关闭）", config_path)
        raw = read_json(constants.CONFIG_EXAMPLE_PATH, default={}) or {}
        raw = _with_defaults(raw)
        _validate(raw, source=str(constants.CONFIG_EXAMPLE_PATH))
        return raw

    raw = _read_config_file(config_path)
    if not isinstance(raw, dict):
        raise ConfigError(f"{config_path} 的顶层必须是 JSON 对象，实际是 {type(raw).__name__}")
    raw = _with_defaults(raw)
    _validate(raw, source=str(config_path))
    return raw


def _read_config_file(path: Path) -> Any:
    """读取配置文件；语法/编码错误一律转成 ConfigError（带行号提示）。"""
    try:
        with path.open("r", encoding="utf-8") as fp:
            return json.load(fp)
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"{path} 不是合法的 JSON（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}）。"
            "请检查是否多了/少了逗号、引号是否闭合；不会自动回退到示例配置。"
        ) from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} 编码不是 UTF-8：{exc}") from exc


def report_options(settings: dict[str, Any]) -> ReportOptions:
    section = settings.get("report", {})
    return ReportOptions(
        cache_ttl_hours=float(section.get("cache_ttl_hours", constants.CACHE_TTL_HOURS)),
        history_bars=int(section.get("history_bars", constants.HISTORY_BARS)),
    )


def portfolio_options(
    settings: dict[str, Any], instrument_key: str | None = None
) -> PortfolioOptions:
    """``portfolio`` 段的强类型视图；给了 ``instrument_key`` 就叠加该标的的覆盖值。

    合并顺序：DEFAULTS → portfolio 段 → portfolio.positions[key]。
    ``instrument_key`` 为空时退回全局值（旧行为，供只用单标的的调用方与测试使用）。
    """
    section = settings.get("portfolio", {})
    overrides = section.get("positions") or {}
    merged: dict[str, Any] = dict(section)
    if instrument_key:
        merged.update(overrides.get(instrument_key) or {})

    cost = merged.get("cost_price")
    return PortfolioOptions(
        instrument=str(section.get("instrument", constants.CORE_INSTRUMENT_KEY)),
        drawdown_ratio=float(merged.get("drawdown_ratio", -0.20)),
        position_units=float(merged.get("position_units", 1.0)),
        planned_add_units=float(merged.get("planned_add_units", 1.0)),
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
        # 以 _ 开头的键是"写给人看的注释"，与 JSON 不允许注释这一限制的折中：
        # 顶层 `_说明` 一直这么用，段内也放开同一规则，避免示例配置自己把自己判死。
        unknown = {key for key in value if not key.startswith("_")} - known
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

    _validate_position_overrides(settings["portfolio"].get("positions"), source, known_instruments)


def _validate_position_overrides(
    overrides: Any, source: str, known_instruments: set[str]
) -> None:
    """校验 ``portfolio.positions``：key 必须是观察标的，字段必须是持仓四项。

    这里宁可报错也不静默忽略——"改了配置却没生效"是本项目历史上反复出现的坑，
    而按标的覆盖一旦写错 key（例如写成 ``kc100指数``），表现出来正是"配置没生效"。
    """
    if overrides in (None, {}):
        return
    if not isinstance(overrides, dict):
        raise ConfigError(
            f"{source} 的 portfolio.positions 必须是对象（key → 覆盖项），"
            f"实际是 {type(overrides).__name__}"
        )
    for key, item in overrides.items():
        if key not in known_instruments:
            raise ConfigError(
                f"{source} 的 portfolio.positions.{key} 不是 WATCHLIST 中的标的；"
                f"可选：{', '.join(sorted(known_instruments))}"
            )
        if not isinstance(item, dict):
            raise ConfigError(
                f"{source} 的 portfolio.positions.{key} 必须是对象，实际是 {type(item).__name__}"
            )
        unknown = set(item) - _POSITION_OVERRIDE_KEYS
        if unknown:
            raise ConfigError(
                f"{source} 的 portfolio.positions.{key} 有未知字段：{', '.join(sorted(unknown))}；"
                f"可用字段：{', '.join(sorted(_POSITION_OVERRIDE_KEYS))}"
            )
        try:
            ratio = float(item.get("drawdown_ratio", -0.20))
            units = float(item.get("position_units", 1.0))
            planned = float(item.get("planned_add_units", 1.0))
        except (TypeError, ValueError) as exc:
            raise ConfigError(
                f"{source} 的 portfolio.positions.{key} 字段类型不对：{exc}"
            ) from exc
        if not -1.0 <= ratio <= 5.0:
            raise ConfigError(
                f"{source} 的 portfolio.positions.{key}.drawdown_ratio 应在 [-1, 5] 之间"
            )
        if units <= 0 or planned < 0:
            raise ConfigError(
                f"{source} 的 portfolio.positions.{key}：position_units 必须为正，"
                "planned_add_units 不能为负"
            )
        cost = item.get("cost_price")
        if cost not in (None, "", 0):
            try:
                float(cost)
            except (TypeError, ValueError) as exc:
                raise ConfigError(
                    f"{source} 的 portfolio.positions.{key}.cost_price 必须是数字或 null：{exc}"
                ) from exc
