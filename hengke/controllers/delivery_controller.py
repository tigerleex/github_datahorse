"""投递控制器：决定"发给谁、发什么、发几种渠道"。

设计原则：投递失败**不能**影响报告生成。
早上 9 点没人盯着，邮件失败但 PDF 已经生成，你仍然可以手动打开看。
所以这里把每个渠道的结果收集成字符串返回，而不是抛异常。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from .. import constants
from ..delivery import mailer, wechat
from ..models import DailyReport
from ..services.plan import nearest_tranche
from ..utils import fmt_pct, fmt_price, now_str, read_json, write_json

# 只取 logger：日志由 main 统一配置（否则这里的默认配置会吃掉 --verbose）
logger = logging.getLogger("hengke")


def deliver(
    report: DailyReport,
    settings: dict[str, Any],
    *,
    html_path: Path,
    pdf_path: Path,
) -> list[str]:
    """执行全部投递渠道，返回每个渠道的结果描述。

    只有**至少一个渠道真的送达**，才把当天记为"已投递"。
    旧版无条件 ``mark_delivered()``：邮件挂了、或压根没启用，
    当天照样被标成已发，第二天去重逻辑直接跳过——用户以为收到了，其实没有。
    """
    results: list[str] = []

    subject = _build_subject(report)
    html_body = html_path.read_text(encoding="utf-8") if html_path.exists() else ""
    plain_text = _build_plain_text(report)

    email_outcome = mailer.send_report(
        settings.get("email", {}),
        subject=subject,
        html_body=html_body,
        pdf_path=pdf_path,
        plain_text=plain_text,
    )
    logger.info("邮件：%s", email_outcome)
    results.append("邮件：" + str(email_outcome))

    wechat_outcome = wechat.push_summary(
        settings.get("wechat", {}),
        title=subject,
        content=_build_wechat_markdown(report),
    )
    logger.info("微信：%s", wechat_outcome)
    results.append("微信：" + str(wechat_outcome))

    if email_outcome.ok or wechat_outcome.ok:
        mark_delivered(report, channels=_delivered_channels(email_outcome, wechat_outcome))
    else:
        logger.warning(
            "本次没有任何渠道送达（邮件 ok=%s、微信 ok=%s），不记为已投递，下次运行会重试",
            email_outcome.ok,
            wechat_outcome.ok,
        )
        results.append("投递未成功：本次不记为已投递，下次运行会重试。")
    return results


def _delivered_channels(email_outcome: Any, wechat_outcome: Any) -> list[str]:
    """本次真正送达的渠道名，写进状态文件，方便事后核对"到底哪条通了"。"""
    channels = []
    if getattr(email_outcome, "ok", False):
        channels.append("email")
    if getattr(wechat_outcome, "ok", False):
        channels.append("wechat")
    return channels


# ---------------------------------------------------------------- 去重 / 告警
def _delivery_state_path(key: str) -> Path:
    return constants.STATE_DIR / f"{key}_delivery.json"


def should_deliver(report: DailyReport, *, force: bool = False) -> tuple[bool, str]:
    """今天是否还需要投递。

    用途：法定节假日时定时任务照样会触发，抓回来的最后一根K线仍是上一个交易日，
    如果不做去重，会在假期每天推一份一模一样的报告。只比较"报告日期"，
    不比较自然日，所以不需要维护港股交易日历。
    """
    if force:
        return True, "强制投递"
    path = _delivery_state_path(report.instrument.key)
    state = read_json(path, default={}) or {}
    if state.get("last_report_date") == report.report_date:
        return False, f"{report.report_date} 的日报已投递过，跳过（--force 可强制重发）"
    return True, ""


def mark_delivered(report: DailyReport, *, channels: list[str] | None = None) -> None:
    """记录"这一天的报告已经送达"。

    ``channels`` 是本次真正成功的渠道；留空表示调用方只关心日期（测试/手工补记）。
    """
    path = _delivery_state_path(report.instrument.key)
    write_json(
        path,
        {
            "last_report_date": report.report_date,
            "delivered_at": now_str(),
            "channels": channels or [],
            "headline": report.headline,
        },
    )


def deliver_alert(settings: dict[str, Any], *, title: str, message: str) -> list[str]:
    """异常告警：数据不可用、质量阻断、运行失败时用。

    定时任务没人盯着，"静默失败"比"报错"危害大得多：
    连续三天没收到报告却以为程序在跑，是最坏的情况。
    """
    results: list[str] = []
    wechat_result = wechat.push_summary(
        settings.get("wechat", {}), title=title, content=message
    )
    logger.warning("告警微信：%s", wechat_result)
    results.append("告警微信：" + str(wechat_result))
    return results


# ---------------------------------------------------------------- 文案
def _build_subject(report: DailyReport) -> str:
    ind = report.indicators
    pnl = report.position.floating_pnl(ind.close)
    return (
        f"【{report.instrument.name}】{report.report_date} 跟踪日报 "
        f"收{fmt_price(ind.close)}（{fmt_pct(ind.pct_chg)}）浮亏{pnl:+.1f}%"
    )


def _build_plain_text(report: DailyReport) -> str:
    """纯文本备用正文（部分邮件客户端不渲染 HTML）。"""
    ind = report.indicators
    lines = [
        f"{report.instrument.name} 跟踪日报  {report.report_date}",
        "",
        report.headline,
        "",
        f"收盘 {fmt_price(ind.close)}  涨跌 {fmt_pct(ind.pct_chg)}",
        f"结构 {report.wyckoff.phase}（{report.wyckoff.bias}）  "
        f"支撑 {report.wyckoff.support:,.0f} / 阻力 {report.wyckoff.resistance:,.0f}",
        "",
        "今日动作：",
    ]
    lines += [f"  - {action}" for action in report.plan.today_actions]
    lines += ["", "详细内容见附件 PDF。"]
    return "\n".join(lines)


def _build_wechat_markdown(report: DailyReport) -> str:
    """微信推送正文：控制长度，只保留能立刻用上的信息。"""
    ind = report.indicators
    pnl = report.position.floating_pnl(ind.close)
    actions = "\n".join(f"- {action}" for action in report.plan.today_actions[:2])
    # 复用计划层的选档逻辑：这里必须显示"下一个会触发的档"，
    # 旧版用循环覆盖，档位按跌幅从 -8% 排到 -36%，结果永远显示最远、最难触发的那一档。
    nearest = nearest_tranche(ind, report.plan.tranches)
    level_line = (
        f"最近补仓档：{nearest.label} {nearest.trigger_price:,.0f}（{nearest.drop_pct:+.1f}%）"
        if nearest
        else "当前无下方档位"
    )
    return (
        f"**收盘** {fmt_price(ind.close)}（{fmt_pct(ind.pct_chg)}）　浮亏 {pnl:+.1f}%\n"
        f"**结构** {report.wyckoff.phase} · {report.wyckoff.bias}\n"
        f"**关键位** 支撑 {report.wyckoff.support:,.0f} / 阻力 {report.wyckoff.resistance:,.0f}\n"
        f"{level_line}\n\n"
        f"**结论**：{report.headline}\n\n"
        f"**动作**：\n{actions}\n\n"
        f"> 完整报告见邮件 PDF 附件。数据截止 {report.report_date}。"
    )
