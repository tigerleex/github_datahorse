"""投递控制器：决定"发给谁、发什么、发几种渠道"。

设计原则：投递失败**不能**影响报告生成。
早上 9 点没人盯着，邮件失败但 PDF 已经生成，你仍然可以手动打开看。
所以这里把每个渠道的结果收集成字符串返回，而不是抛异常。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..delivery import mailer, wechat
from ..models import DailyReport
from ..utils import fmt_pct, fmt_price, setup_logging

logger = setup_logging()


def deliver(
    report: DailyReport,
    settings: dict[str, Any],
    *,
    html_path: Path,
    pdf_path: Path,
) -> list[str]:
    """执行全部投递渠道，返回每个渠道的结果描述。"""
    results: list[str] = []

    subject = _build_subject(report)
    html_body = html_path.read_text(encoding="utf-8") if html_path.exists() else ""
    plain_text = _build_plain_text(report)

    email_result = mailer.send_report(
        settings.get("email", {}),
        subject=subject,
        html_body=html_body,
        pdf_path=pdf_path,
        plain_text=plain_text,
    )
    logger.info("邮件：%s", email_result)
    results.append("邮件：" + email_result)

    wechat_result = wechat.push_summary(
        settings.get("wechat", {}),
        title=subject,
        content=_build_wechat_markdown(report),
    )
    logger.info("微信：%s", wechat_result)
    results.append("微信：" + wechat_result)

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
    nearest = None
    for tranche in report.plan.tranches:
        if tranche.label != "突破档" and tranche.trigger_price < ind.close:
            nearest = tranche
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
