"""报告控制器（MVC 中的 C）：把"取数 → 计算 → 分析 → 渲染"串成一条流水线。

控制器只做编排，不写具体算法，也不碰排版细节：
哪一步出问题，一眼就能定位在哪个模块。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import constants
from ..models import DailyReport, Instrument, Position, SatelliteView
from ..services import data_provider, diff, indicators, plan, quality, roundtable, wyckoff
from ..utils import now_str, read_json, setup_logging
from ..views import html_view, pdf_view

logger = setup_logging()


# ---------------------------------------------------------------- 配置
def load_settings(path: Path | None = None) -> dict[str, Any]:
    """读配置；没有 settings.json 时用示例文件兜底（邮件/微信保持关闭）。"""
    config_path = path or constants.CONFIG_PATH
    settings = read_json(config_path)
    if settings is None:
        logger.warning("未找到 %s，使用示例配置（投递功能关闭）", config_path)
        settings = read_json(constants.CONFIG_EXAMPLE_PATH, default={})
    return settings or {}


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

    # ① 数据
    bars, meta = data_provider.fetch_daily_bars(instrument, force_refresh=force_refresh)
    logger.info("%s 取到 %s 根日K（来源：%s）", instrument.name, len(bars), meta.get("source"))

    # ② 指标（只算一次）
    ind = indicators.compute_indicators(bars)

    # ③ 结构判定
    wyckoff_view = wyckoff.analyze_wyckoff(bars, ind)

    # ④ 持仓
    portfolio = settings.get("portfolio", {})
    position = Position(
        currency=instrument.currency,
        drawdown_ratio=float(portfolio.get("drawdown_ratio", -0.20)),
        position_units=float(portfolio.get("position_units", 1.0)),
        planned_add_units=float(portfolio.get("planned_add_units", 1.0)),
        cost_price=portfolio.get("cost_price"),
    )

    # ⑤ 圆桌与计划
    opinions = roundtable.build_roundtable(ind, wyckoff_view, position, instrument_name=instrument.name)
    plan_view = plan.build_plan(ind, position, wyckoff_view, instrument_name=instrument.name)
    headline = plan.build_headline(ind, wyckoff_view, position, plan_view)

    # ⑥ 与上一份方案对比
    previous = diff.load_previous_state(instrument_key)
    changes = diff.build_changes(
        previous,
        report_date=bars[-1].date,
        ind=ind,
        wyckoff=wyckoff_view,
        headline=headline,
    )

    # ⑦ 数据质量
    issues = quality.check_quality(bars)

    # ⑧ 观察标的（创业板指等）
    satellite = _build_satellite(instrument, settings)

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
        quality_issues=issues,
        satellite=satellite,
        headline=headline,
        summary_lines=[o.one_liner for o in opinions],
    )

    # ⑨ 保存当日快照，供明天比对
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


# ---------------------------------------------------------------- 辅助
def _build_satellite(core: Instrument, settings: dict[str, Any]) -> SatelliteView | None:
    """观察标的：只做轻量计算，用于"相对强弱"参考。"""
    for item in constants.WATCHLIST:
        if item["role"] != "satellite" or item["key"] == core.key:
            continue
        try:
            satellite_instrument = Instrument(**item)
            bars, _ = data_provider.fetch_daily_bars(satellite_instrument)
            ind = indicators.compute_indicators(bars)
        except Exception as exc:            # noqa: BLE001 - 卫星数据失败不影响主报告
            logger.warning("观察标的 %s 取数失败：%s", item["name"], exc)
            return None

        ma20_dev = ind.ma_deviation.get(20, 0.0)
        comment = (
            "走势强于主标的，可作为分散配置的候选。"
            if ma20_dev > 0
            else "同样处于均线下方，短期不宜用'换仓'来逃避下跌。"
        )
        return SatelliteView(
            name=satellite_instrument.name,
            close=ind.close,
            pct_chg=ind.pct_chg,
            ma20_deviation=ma20_dev,
            drawdown_from_high=ind.drawdown_from_long_high,
            comment=comment,
        )
    return None
