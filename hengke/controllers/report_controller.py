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
from ..services import (
    data_provider,
    diff,
    indicators,
    instruments,
    plan,
    quality,
    roundtable,
    wyckoff,
)
from ..utils import now_str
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
    """保留此函数名以兼容旧调用，实现已移到 ``services.instruments``。

    回测入口原来直接 import 这个控制器函数，形成"回测 → 控制器"的反向依赖；
    现在两边都走 services 层。
    """
    return instruments.build_instrument(key)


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
    # 按标的取持仓参数：观察清单不止一个标的时，全局那套"浮亏 20%"只属于主标的
    portfolio_opts = config.portfolio_options(settings, instrument.key)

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
    abnormal_dates = quality.abnormal_turnover_dates(bars)
    ind = indicators.compute_indicators(bars, excluded_turnover_dates=abnormal_dates)

    # ④ 结构判定（异常成交额日期一路透传，脏量能不允许触发 SC/SOS）
    wyckoff_view = wyckoff.analyze_wyckoff(
        bars, ind, excluded_turnover_dates=abnormal_dates
    )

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
        ind,
        wyckoff_view,
        position,
        instrument_name=instrument.name,
        instrument_market=instrument.market,
    )
    plan_view = plan.build_plan(
        ind,
        position,
        wyckoff_view,
        instrument_name=instrument.name,
        opinions=opinions,
        quality_level=health.level,     # 数据存疑 → 建议置信度降级
        instrument_market=instrument.market,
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

    # ⑧ 实时快照：不是"调用了就算用上了"——快照必须真的进报告，并且参与校验
    #    （收盘价与快照最新价严重背离，说明最后一根日K可能是错的或还没更新）
    quote = data_provider.fetch_quote_snapshot(instrument)
    quote_note = _quote_note(quote, ind.close, report_date=bars[-1].date)
    # 页眉如实写口径：腾讯 day 接口返回**不复权**价格，港股分红除权会在K线上留缺口，
    # 三年持有的年化收益因此会略有低估——这件事必须写在读者看得见的地方。
    data_source = "腾讯日K（不复权）" + (" + 新浪实时快照（校验）" if quote else "")

    # ⑨ 观察标的（创业板指等）：相对强弱必须"与核心标的比"，不是看它自己站在均线上方
    #    取数参数跟着配置走（缓存时长、回溯根数、--refresh），不能自己写死 120 根
    satellite = _build_satellite(
        instrument,
        core_bars=bars,
        report_opts=report_opts,
        force_refresh=force_refresh,
    )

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
        quote=quote or {},
        quote_note=quote_note,
    )

    # ⑩ 当日快照不在"生成对象"时保存：要先确认 HTML/PDF 都真的写出来了，
    #    否则渲染失败、却已经把"今天看过这份方案"记进状态，明天的对比就成了对空比。
    #    保存动作移到 render_outputs() 的最后（见 persist_state）。
    return report, meta


def persist_state(report: DailyReport) -> None:
    """把当日结论写进状态文件，供明天做"方案变化"对比。

    只在产物成功落盘后调用——顺序错了会出现"状态说今天有方案、文件却不存在"。
    """
    diff.save_current_state(
        report.instrument.key,
        report_date=report.report_date,
        ind=report.indicators,
        wyckoff=report.wyckoff,
        headline=report.headline,
    )


def render_outputs(report: DailyReport, *, persist: bool = True) -> dict[str, Path]:
    """渲染 HTML 与 PDF，返回路径。

    写法上做了两件事，避免"半成品"：
    1. 先写临时文件、再 ``replace`` 成正式文件名——中途失败不会留下半个 HTML；
    2. 两个正式文件都成功之后，才更新 ``_latest`` 副本、才保存状态。
    """
    constants.HTML_DIR.mkdir(parents=True, exist_ok=True)
    constants.REPORT_DIR.mkdir(parents=True, exist_ok=True)

    html_text = html_view.render_html(report)
    html_path = constants.HTML_DIR / f"{report.instrument.key}_{report.report_date}.html"
    _atomic_write_text(html_path, html_text)

    pdf_path = constants.REPORT_DIR / f"{report.instrument.key}_{report.report_date}.pdf"
    pdf_tmp = pdf_path.with_suffix(".pdf.tmp")
    pdf_view.render_pdf(report, pdf_tmp)
    pdf_tmp.replace(pdf_path)

    # 顺带维护一个"最新"副本，方便固定路径引用（放在两个正式文件都成功之后）
    latest_html = constants.HTML_DIR / f"{report.instrument.key}_latest.html"
    latest_pdf = constants.REPORT_DIR / f"{report.instrument.key}_latest.pdf"
    _atomic_write_text(latest_html, html_text)
    latest_pdf.write_bytes(pdf_path.read_bytes())

    if persist:
        persist_state(report)

    logger.info("已生成：%s", html_path.name)
    logger.info("已生成：%s", pdf_path.name)
    return {"html": html_path, "pdf": pdf_path, "latest_html": latest_html, "latest_pdf": latest_pdf}


def _atomic_write_text(path: Path, text: str) -> None:
    """文本原子写：临时文件 + replace，避免中途失败留下截断的 HTML。"""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def write_block_notice(instrument: Instrument, issues: list[str]) -> Path:
    """数据被阻断时留下的凭据：说明"今天为什么没有建议"。

    文件名用**告警生成日**（自然日），正文里再写清生成时刻——
    这两者不是同一件事：节假日跑任务时，"告警日"是今天，
    而"数据截止日"仍是上一个交易日，混在一句里会让人误以为数据是今天的。
    """
    constants.REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = constants.REPORT_DIR / f"{instrument.key}_{now_str()[:10]}_数据异常.txt"
    body = "\n".join(
        [
            "数据体检未通过，本次不生成操作建议。",
            f"告警生成时间：{now_str()}（这是本文件的生成时间，不是行情日期）",
            "",
        ]
        + [f"- {item}" for item in issues]
    )
    path.write_text(body + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------- 辅助
def _quote_note(quote: dict[str, Any], last_close: float, *, report_date: str = "") -> str:
    """把新浪快照与最后一根日K对照，给出"能不能信"的一句话。

    三个判断，缺一不可：
    ① 快照日期必须等于报告日期——否则两份数据根本不在说同一天（节假日、
       接口返回旧快照时最常见），此时"差 0.00%"毫无意义；
    ② 价差阈值收到 0.5%：收盘后再取一次快照，正常只差几分钱；
       旧版放到 3%，等于"两源差 2.9% 也说一致"；
    ③ 不一致时明确写"操作前请人工确认"，不要把判断留给读者。
    """
    if not quote or last_close <= 0:
        return ""
    snap_price = float(quote.get("close") or 0)
    if snap_price <= 0:
        return ""
    stamp = " ".join(
        item for item in (quote.get("quote_date"), quote.get("quote_time")) if item
    )
    deviation = (snap_price / last_close - 1) * 100
    head = f"新浪快照 {snap_price:,.2f}（{stamp}），与日K收盘差 {deviation:+.2f}%"

    snap_date = str(quote.get("quote_date") or "")
    if report_date and snap_date and snap_date != report_date:
        return (
            head + f"：快照日期 {snap_date} 与报告日期 {report_date} 不一致，"
            "本次**未**用它校验日K，请人工确认最新行情。"
        )
    if abs(deviation) > constants.QUOTE_DEVIATION_TOLERANCE_PCT:
        return (
            head + f"：两源背离超过 {constants.QUOTE_DEVIATION_TOLERANCE_PCT:.1f}%，"
            "最后一根日K可能未更新，操作前请人工确认。"
        )
    return head + "：两源一致，日K收盘可信。"


def _lag_days(bars: list[Bar]) -> int:
    from ..utils import days_between

    return days_between(bars[-1].date, now_str()[:10]) if bars else 0


def _build_satellite(
    core: Instrument,
    *,
    core_bars: list[Bar],
    report_opts: config.ReportOptions | None = None,
    force_refresh: bool = False,
) -> SatelliteView | None:
    """观察标的：只做轻量计算，用于"相对强弱"参考。

    相对强弱 = 近 20 个交易日涨幅之差（卫星 − 核心）。
    旧版拿卫星自己的 MA20 偏离当"强于主标的"，两者根本不可比。

    取数必须遵守配置（缓存时长 / --refresh）：旧版写死 ``history_bars=120``、
    不带 TTL，于是"我改了 cache_ttl_hours 却毫无变化"这类静默失效又出现一次。
    """
    window = constants.RANGE_SHORT
    opts = report_opts or config.ReportOptions()
    # 卫星只需要"近 20 日涨幅 + 均线"，取 history_bars 与 120 的较小值即可，没必要多下
    bars_wanted = min(opts.history_bars, 120)
    for item in constants.WATCHLIST:
        if item["role"] != "satellite" or item["key"] == core.key:
            continue
        try:
            satellite_instrument = Instrument(**item)
            bars, _ = data_provider.fetch_daily_bars(
                satellite_instrument,
                force_refresh=force_refresh,
                history_bars=bars_wanted,
                cache_ttl_hours=opts.cache_ttl_hours,
            )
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
