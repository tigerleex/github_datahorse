"""报告控制器（MVC 中的 C）：把"取数 → 体检 → 计算 → 分析 → 渲染"串成一条流水线。

控制器只做编排，不写具体算法，也不碰排版细节：
哪一步出问题，一眼就能定位在哪个模块。

编排顺序里有两处是刻意设计的：
1. **数据体检在计算之前**（旧版放在最后，只写几句提醒）——
   脏数据一旦进了指标和计划，后面再怎么提示都晚了；
2. **体检为 BLOCK 时直接抛异常**，不生成"看起来像建议"的东西。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import constants, config
from ..models import Bar, DailyReport, Instrument, Position, SatelliteView
from ..services import data_provider, diff, indicators, plan, quality, roundtable, wyckoff
from ..utils import now_str, setup_logging
from ..views import html_view, pdf_view

# 只取 logger，不在 import 期配置日志——否则 main 的 --verbose 会被这里的默认配置抢先锁死
import logging

logger = logging.getLogger("hengke")


class QualityBlockedError(RuntimeError):
    """数据质量不达标（陈旧/不自洽），本次不生成操作建议。"""

    def __init__(self, instrument: Instrument, issues: list[str]) -> None:
        self.instrument = instrument
        self.issues = issues
        super().__init__("；".join(issues))


# ---------------------------------------------------------------- 配置
def load_settings(path: Path | None = None) -> dict[str, Any]:
    """读配置（含校验）。保留此函数名，兼容旧调用。"""
    return config.load_settings(path)


def build_instrument(key: str) -> Instrument:
    for item in constants.WATCHLIST:
        if item["key"] == key:
            return Instrument(**item)
    raise KeyError(f"WATCHLIST 中没有标的：{key}")


# ---------------------------------------------------------------- 主流程
def build_report(
    instrument_key: str,
    settings: dict[str, Any],
    *,
    force_refresh: bool = False,
) -> tuple[DailyReport, dict[str, Any]]:
    """生成一份完整的日报对象（不落盘、不发信）。"""
    instrument = build_instrument(instrument_key)
    report_opts = config.report_options(settings)
    portfolio_opts = config.portfolio_options(settings)

    # ① 数据（缓存时长与回溯根数来自配置，而不是写死在常量里）
    bars, meta = data_provider.fetch_daily_bars(
        instrument,
        force_refresh=force_refresh,
        history_bars=report_opts.history_bars,
        cache_ttl_hours=report_opts.cache_ttl_hours,
    )
    logger.info("%s 取到 %s 根日K（来源：%s）", instrument.name, len(bars), meta.get("source"))

    # ② 数据体检：前置闸门。BLOCK 就不往下算了
    health = quality.assess_quality(bars)
    if health.blocks:
        logger.error("%s 数据未通过体检：%s", instrument.name, "；".join(health.issues))
        raise QualityBlockedError(instrument, health.issues)

    # ③ 指标（只算一次，后续所有层都复用这一份快照）
    ind = indicators.compute_indicators(bars, excluded_turnover_dates=quality.abnormal_turnover_dates(bars))

    # ④ 结构判定
    wyckoff_view = wyckoff.analyze_wyckoff(bars, ind)

    # ⑤ 持仓
    position = Position(
        currency=instrument.currency,
        drawdown_ratio=portfolio_opts.drawdown_ratio,
        position_units=portfolio_opts.position_units,
        planned_add_units=portfolio_opts.planned_add_units,
        cost_price=portfolio_opts.cost_price,
    )

    # ⑥ 圆桌与计划（计划接收圆桌结论，避免"五方观点只是文字展示"）
    opinions = roundtable.build_roundtable(
        ind, wyckoff_view, position, instrument_name=instrument.name
    )
    plan_view = plan.build_plan(
        ind, position, wyckoff_view, instrument_name=instrument.name, opinions=opinions
    )
    headline = plan.build_headline(ind, wyckoff_view, position, plan_view)

    # ⑦ 与上一份方案对比
    previous = diff.load_previous_state(instrument_key)
    changes = diff.build_changes(
        previous,
        report_date=bars[-1].date,
        ind=ind,
        wyckoff=wyckoff_view,
        headline=headline,
    )

    # ⑧ 实时快照（失败返回 {}，只影响页眉的数据源标注）
    quote = data_provider.fetch_quote_snapshot(instrument)
    data_source = "腾讯日K" + (" + 新浪实时快照" if quote else "")

    # ⑨ 观察标的（创业板指等）：相对强弱必须"与核心标的比"，不是看它自己站在均线上方
    satellite = _build_satellite(instrument, core_bars=bars)

    report = DailyReport(
        report_date=bars[-1].date,
        generated_at=now_str(),
        instrument=instrument,
        bars=bars,
        indicators=ind,
        wyckoff=wyckoff_view,
        position=position,
        opinions=opinions,
        plan=plan_view,
        changes=changes,
        quality_issues=health.issues,
        satellite=satellite,
        headline=headline,
        summary_lines=[opinion.one_liner for opinion in opinions],
        quality_level=health.level,
        data_source=data_source,
        data_lag_days=int(meta.get("stale_days") or _lag_days(bars)),
    )

    # ⑩ 保存当日快照，供明天比对
    diff.save_current_state(
        instrument_key,
        report_date=report.report_date,
        ind=ind,
        wyckoff=wyckoff_view,
        headline=headline,
    )
    return report, meta


def render_outputs(report: DailyReport) -> dict[str, Path]:
    """渲染 HTML 与 PDF，返回路径。"""
    constants.HTML_DIR.mkdir(parents=True, exist_ok=True)
    constants.REPORT_DIR.mkdir(parents=True, exist_ok=True)

    html_text = html_view.render_html(report)
    html_path = constants.HTML_DIR / f"{report.instrument.key}_{report.report_date}.html"
    html_path.write_text(html_text, encoding="utf-8")

    pdf_path = constants.REPORT_DIR / f"{report.instrument.key}_{report.report_date}.pdf"
    pdf_view.render_pdf(report, pdf_path)

    # 顺带维护一个"最新"副本，方便固定路径引用
    latest_html = constants.HTML_DIR / f"{report.instrument.key}_latest.html"
    latest_pdf = constants.REPORT_DIR / f"{report.instrument.key}_latest.pdf"
    latest_html.write_text(html_text, encoding="utf-8")
    latest_pdf.write_bytes(pdf_path.read_bytes())

    logger.info("已生成：%s", html_path.name)
    logger.info("已生成：%s", pdf_path.name)
    return {"html": html_path, "pdf": pdf_path, "latest_html": latest_html, "latest_pdf": latest_pdf}


def write_block_notice(instrument: Instrument, issues: list[str]) -> Path:
    """数据被阻断时留下的凭据：说明"今天为什么没有建议"。"""
    constants.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = constants.REPORT_DIR / f"{instrument.key}_{now_str()[:10]}_数据异常.txt"
    body = "\n".join(
        ["数据体检未通过，本次不生成操作建议。", ""] + [f"- {item}" for item in issues]
    )
    path.write_text(body + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------- 辅助
def _lag_days(bars: list[Bar]) -> int:
    from ..utils import days_between

    return days_between(bars[-1].date, now_str()[:10]) if bars else 0


def _build_satellite(core: Instrument, *, core_bars: list[Bar]) -> SatelliteView | None:
    """观察标的：只做轻量计算，用于"相对强弱"参考。

    相对强弱 = 近 20 个交易日涨幅之差（卫星 − 核心）。
    旧版拿卫星自己的 MA20 偏离当"强于主标的"，两者根本不可比。
    """
    window = 20
    for item in constants.WATCHLIST:
        if item["role"] != "satellite" or item["key"] == core.key:
            continue
        try:
            satellite_instrument = Instrument(**item)
            bars, _ = data_provider.fetch_daily_bars(satellite_instrument, history_bars=120)
            ind = indicators.compute_indicators(bars)
        except Exception as exc:            # noqa: BLE001 - 卫星数据失败不影响主报告
            logger.warning("观察标的 %s 取数失败：%s", item["name"], exc)
            return None

        satellite_return = _window_return(bars, window)
        core_return = _window_return(core_bars, window)
        spread = satellite_return - core_return
        if spread > 1.0:
            comment = f"近 {window} 日跑赢主标的 {spread:+.1f}pct，可作为分散配置的候选。"
        elif spread < -1.0:
            comment = f"近 {window} 日跑输主标的 {spread:+.1f}pct，换仓过来并不能避险。"
        else:
            comment = f"近 {window} 日与主标的同步（差 {spread:+.1f}pct），无相对优势。"

        return SatelliteView(
            name=satellite_instrument.name,
            close=ind.close,
            pct_chg=ind.pct_chg,
            ma20_deviation=ind.ma_deviation.get(20, 0.0),
            drawdown_from_high=ind.drawdown_from_long_high,
            comment=comment,
        )
    return None


def _window_return(bars: list[Bar], window: int) -> float:
    """近 window 个交易日的累计涨幅（%）。"""
    if len(bars) <= window:
        return 0.0
    base = bars[-window - 1].close
    return (bars[-1].close / base - 1) * 100 if base else 0.0
