"""控制台视图：终端里打印简短摘要。

定时任务无人值守，日志和终端输出就是唯一的"现场记录"，
所以这里只打印**结论与路径**，不打印全部明细。
"""

from __future__ import annotations

from ..models import DailyReport
from ..utils import fmt_pct, fmt_price


def print_summary(report: DailyReport) -> None:
    ind = report.indicators
    pnl = report.position.floating_pnl(ind.close)

    print("=" * 68)
    print(f"{report.instrument.name} · 数据截止 {report.report_date}")
    print("=" * 68)
    print(f"收盘 {fmt_price(ind.close)}  {fmt_pct(ind.pct_chg)}   {report.position.pnl_text(ind.close)}")
    print(f"结构：{report.wyckoff.phase}（{report.wyckoff.bias}）")
    print(f"支撑 {report.wyckoff.support:,.0f} / 阻力 {report.wyckoff.resistance:,.0f}")
    print(f"量比 {ind.volume_ratio:.2f} | RSI {ind.rsi:.1f} | 250日分位 {ind.percentile_long * 100:.0f}%")
    print("-" * 68)
    print("结论：" + report.headline)
    print("-" * 68)
    print("今日动作：")
    for action in report.plan.today_actions:
        print(f"  · {action}")
    print("-" * 68)
    print("圆桌速览：")
    for opinion in report.opinions:
        print(f"  {opinion.persona}【{opinion.stance}】{opinion.one_liner}")
    if report.quality_issues:
        print("-" * 68)
        print("数据校验：")
        for issue in report.quality_issues:
            print(f"  ! {issue}")
    print("=" * 68)
