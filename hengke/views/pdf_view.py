"""PDF 视图：把日报排版成可以直接作为邮件附件发送的 A4 文档。

技术选择：reportlab 的 platypus（流式排版），
中文靠注册系统字体（微软雅黑）解决，不依赖任何在线资源。
"""

from __future__ import annotations

from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    CondPageBreak,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .. import constants
from ..models import DailyReport
from ..utils import fmt_pct, fmt_price, strip_label_prefix
from . import fonts as font_registry

# 实际字体名在 render_pdf 时由 font_registry.ensure_fonts() 决定（可能是黑体/Noto/Helvetica），
# 这里只是默认值，避免模块级引用时报 NameError。
FONT_NAME, FONT_BOLD = font_registry.FONT_NAME, font_registry.FONT_BOLD

# 配色
# 涨跌色必须与网页/图表同源（constants.COLOR_UP/DOWN），否则同一个数字在 PDF 里
# 是砖红、在网页里是朱红，用户对照阅读时会以为两处数据不一致。
# 其余灰阶是"浅色纸面"专用的排版色，只在 PDF 内部使用，不往 constants 里搬。
ACCENT = colors.HexColor("#2f5bd0")
INK = colors.HexColor("#1f2329")
MUTED = colors.HexColor("#6b7280")
LINE = colors.HexColor("#dfe3ea")
CARD_BG = colors.HexColor("#f4f6fb")
UP = colors.HexColor(constants.COLOR_UP)
DOWN = colors.HexColor(constants.COLOR_DOWN)


def render_pdf(report: DailyReport, output_path: Path) -> Path:
    """生成 PDF 并返回路径。"""
    global FONT_NAME, FONT_BOLD
    # 字体名的唯一来源：注册失败会返回 Helvetica（并已打警告），
    # 这样样式引用的一定是"真正注册过"的名字，而不是写死的 MSYH。
    FONT_NAME, FONT_BOLD = font_registry.ensure_fonts()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"{report.instrument.name} 跟踪日报 {report.report_date}",
        author="hengke-tracker",
    )

    styles = _build_styles()
    story = []
    story += _section_header(report, styles)
    story += _section_kpi(report, styles)
    story += _section_chart(report, styles)
    story += _section_wyckoff(report, styles)
    story += _section_events(report, styles)
    story += _section_chart_notes(report, styles)
    story += _section_roundtable(report, styles)
    story += _section_actions(report, styles)
    story += _section_scenarios(report, styles)
    story += _section_tranches(report, styles)
    story += _section_changes(report, styles)
    story += _section_watch(report, styles)
    story += _section_satellite(report, styles)
    story += _section_footer(report, styles)

    doc.build(story, onFirstPage=_page_footer, onLaterPages=_page_footer)
    return output_path


# ---------------------------------------------------------------- 样式
def _build_styles() -> dict[str, ParagraphStyle]:
    return {
        "title": ParagraphStyle(
            "title", fontName=FONT_BOLD, fontSize=19, leading=24, textColor=INK, spaceAfter=4
        ),
        "meta": ParagraphStyle("meta", fontName=FONT_NAME, fontSize=8.5, leading=12, textColor=MUTED),
        "headline": ParagraphStyle(
            "headline", fontName=FONT_BOLD, fontSize=11.5, leading=18, textColor=INK
        ),
        "h2": ParagraphStyle(
            "h2", fontName=FONT_BOLD, fontSize=12, leading=16, textColor=ACCENT,
            spaceBefore=7, spaceAfter=4,
        ),
        "body": ParagraphStyle(
            "body", fontName=FONT_NAME, fontSize=9.2, leading=13.6, textColor=INK, alignment=TA_LEFT
        ),
        "bullet": ParagraphStyle(
            "bullet", fontName=FONT_NAME, fontSize=9.2, leading=13.6, textColor=INK,
            leftIndent=12, bulletIndent=2, spaceAfter=1.5,
        ),
        "cell": ParagraphStyle("cell", fontName=FONT_NAME, fontSize=8.4, leading=11.6, textColor=INK),
        "cell_bold": ParagraphStyle(
            "cell_bold", fontName=FONT_BOLD, fontSize=8.4, leading=11.6, textColor=INK
        ),
        "small": ParagraphStyle("small", fontName=FONT_NAME, fontSize=7.4, leading=10.2, textColor=MUTED),
    }


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(text, style)


# ---------------------------------------------------------------- 各章节
def _section_header(report: DailyReport, s: dict) -> list:
    ind = report.indicators
    change_color = UP if ind.pct_chg >= 0 else DOWN
    return [
        _p(f"{report.instrument.name} · 持仓跟踪日报", s["title"]),
        _p(
            f"数据截止 {report.report_date}（收盘）　|　生成时间 {report.generated_at}　|　"
            f"计价 {report.instrument.currency}　|　数据源：{report.data_source or '腾讯日K'}",
            s["meta"],
        ),
        *(
            [_p(report.quote_note, s["meta"])]
            if getattr(report, "quote_note", "")
            else []
        ),
        Spacer(1, 6),
        Table(
            [[_p(report.headline, s["headline"])]],
            colWidths=[178 * mm],
            style=TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
                    ("BOX", (0, 0), (-1, -1), 0.5, LINE),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                    ("TOPPADDING", (0, 0), (-1, -1), 8),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ]
            ),
        ),
        _p(
            f"当日 <font color='#{change_color.hexval()[2:]}'>{fmt_pct(ind.pct_chg)}</font>，"
            f"收于 {fmt_price(ind.close)} 点。",
            s["meta"],
        ),
    ]


def _section_kpi(report: DailyReport, s: dict) -> list:
    ind = report.indicators
    pnl = report.position.floating_pnl(ind.close)
    cost = report.position.resolve_cost(ind.close)

    rows = [
        ["最新收盘", fmt_price(ind.close),
         "成本线（推算）" if report.position.has_cost_basis else "成本线（未设基准）",
         fmt_price(cost)],
        ["浮动盈亏", f"{pnl:+.1f}%", "MA20 偏离", fmt_pct(ind.ma_deviation.get(20, 0.0))],
        ["ATR(14)", f"{fmt_price(ind.atr)}（{ind.atr_pct:.2f}%）", "RSI(14)", f"{ind.rsi:.1f}"],
        ["量比", f"{ind.volume_ratio:.2f}", "250日分位", f"{ind.percentile_long * 100:.0f}%"],
        ["距250日高点", fmt_pct(ind.drawdown_from_long_high),
         "交易区间（SC–AR）",
         f"{report.wyckoff.range_lower:,.0f} ~ {report.wyckoff.range_upper:,.0f}"],
    ]
    data = [
        [
            _p(f"<b>{row[0]}</b>", s["cell"]),
            _p(row[1], s["cell"]),
            _p(f"<b>{row[2]}</b>", s["cell"]),
            _p(row[3], s["cell"]),
        ]
        for row in rows
    ]
    return [
        _p("一、关键指标", s["h2"]),
        Table(
            data,
            colWidths=[32 * mm, 56 * mm, 32 * mm, 56 * mm],
            style=TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.4, LINE),
                    ("BACKGROUND", (0, 0), (0, -1), CARD_BG),
                    ("BACKGROUND", (2, 0), (2, -1), CARD_BG),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            ),
        ),
    ]


def _section_chart(report: DailyReport, s: dict) -> list:
    """威科夫结构图：K 线 + 量能 + 箱体 + 关键位 + 圈码标记。"""
    from . import wyckoff_chart

    geometry = wyckoff_chart.build_chart_geometry(
        report.bars, report.indicators, report.wyckoff
    )
    if not geometry:
        return []

    width = 178 * mm
    height = width * geometry["height"] / geometry["width"]
    drawing = wyckoff_chart.render_reportlab(geometry, width=width, height=height)

    return [
        _p("二、威科夫结构图（近 90 个交易日）", s["h2"]),
        drawing,
        _p(
            "K 线红涨绿跌；灰色虚线框为交易区间（下沿 = SC 抛售高潮最低价，上沿 = AR 自动反弹最高价）；"
            "绿虚线为最近一次有效测试的低点（当下证伪线），红虚线为区间上沿；灰圈虚线为事后判失效的节点；①②③…为威科夫事件节点。本图不叠加均线。",
            s["small"],
        ),
    ]


def _section_wyckoff(report: DailyReport, s: dict) -> list:
    wyckoff = report.wyckoff
    items = [
        _p("三、威科夫结构判定", s["h2"]),
        _p(f"<b>{wyckoff.phase}</b>　—　{wyckoff.phase_detail}", s["body"]),
        Spacer(1, 3),
    ]
    items += [_p(f"· {evidence}", s["bullet"]) for evidence in wyckoff.evidence]
    items.append(
        _p(
            f"区间下沿 <b>{wyckoff.range_lower:,.2f}</b>　|　区间上沿 <b>{wyckoff.range_upper:,.2f}</b>　|　"
            f"回踩支撑 <b>{wyckoff.support:,.2f}</b>　|　当前倾向 <b>{wyckoff.bias}</b>",
            s["body"],
        )
    )
    return items


def _section_events(report: DailyReport, s: dict) -> list:
    """事件表：威科夫判定链条上每个节点的日期、价格、量能、状态，逐条可复核。"""
    wyckoff = report.wyckoff
    data = [[
        _p("<b>事件</b>", s["cell"]),
        _p("<b>日期</b>", s["cell"]),
        _p("<b>价格</b>", s["cell"]),
        _p("<b>量能</b>", s["cell"]),
        _p("<b>状态</b>", s["cell"]),
        _p("<b>含义 / 要确认什么</b>", s["cell"]),
    ]]
    for event in wyckoff.events:
        # 已失效事件置灰并划掉价格：破位后的 ST/Test 不能再被当成支撑
        tint = "#9aa0a6" if event.is_invalidated else "#111827"
        price_text = (
            f"<strike>{event.price:,.2f}</strike>" if event.is_invalidated else f"{event.price:,.2f}"
        )
        cell = (
            f"<b>{event.code}</b> {event.name}<br/>{event.meaning}"
            + (f"<br/><font color='#6b7280'>要确认：{event.observation}</font>" if event.observation else "")
        )
        data.append([
            _p(f"<font color='{tint}'><b>{event.code}</b><br/><font size=7>{event.name}</font></font>", s["cell"]),
            _p(f"<font color='{tint}'>{event.date}</font>", s["cell"]),
            _p(f"<font color='{tint}'>{price_text}</font>", s["cell"]),
            _p(f"<font color='{tint}'>{event.volume_ratio:.2f}×</font>", s["cell"]),
            _p(f"<font color='{tint}'>{event.status}</font>", s["cell"]),
            _p(cell, s["cell"]),
        ])

    missing = "；".join(wyckoff.missing_events) if wyckoff.missing_events else "序列完整"
    watch = "".join(f"<br/>· {item}" for item in wyckoff.next_watch)
    return [
        _p("四、威科夫事件表（序列逐条可复核）", s["h2"]),
        Table(
            data,
            colWidths=[20 * mm, 24 * mm, 19 * mm, 14 * mm, 20 * mm, 81 * mm],
            style=TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.4, LINE),
                    ("BACKGROUND", (0, 0), (-1, 0), CARD_BG),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            ),
        ),
        Spacer(1, 5),
        _p(f"<b>序列里还缺：</b>{missing}", s["body"]),
        _p(f"<b>下一步只盯这几件事：</b>{watch}", s["body"]),
    ]


def _section_chart_notes(report: DailyReport, s: dict) -> list:
    """图表解读：图上的每一根线、每一个圈码都对应一段可复核的价格事实。"""
    wyckoff = report.wyckoff
    items = [
        _p("五、图表解读：图上的每一根线在说什么", s["h2"]),
        _p("<b>（一）结构与划线</b>", s["body"]),
    ]
    items += [_p(f"· {note}", s["bullet"]) for note in wyckoff.chart_notes]

    items.append(_p("<b>（二）量能（努力与结果）</b>", s["body"]))
    items += [_p(f"· {note}", s["bullet"]) for note in wyckoff.volume_notes]

    items.append(_p("<b>（三）标记点图例</b>", s["body"]))
    for mark in wyckoff.marks:
        items.append(_p(f"<b>{mark.number} {mark.label}</b>　{mark.date}　{mark.note}", s["bullet"]))

    items.append(
        Spacer(1, 4)
    )
    items.append(
        Table(
            [[_p(f"<b>对操作的含义：</b>{strip_label_prefix(wyckoff.action_implication)}", s["body"])]],
            colWidths=[178 * mm],
            style=TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
                    ("BOX", (0, 0), (-1, -1), 0.5, LINE),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            ),
        )
    )
    return items


def _section_roundtable(report: DailyReport, s: dict) -> list:
    data = [[
        _p("<b>角色</b>", s["cell"]),
        _p("<b>立场</b>", s["cell"]),
        _p("<b>核心观点</b>", s["cell"]),
    ]]
    for opinion in report.opinions:
        body = "；".join(opinion.points) + f"<br/><i>“{opinion.one_liner}”</i>"
        if opinion.rules:
            rules = "<br/>".join(f"· {rule}" for rule in opinion.rules)
            body += (
                "<br/><font color='#b7791f'><b>条件清单（可逐条对照明天验证）</b></font>"
                f"<br/><font size=7.8>{rules}</font>"
            )
        data.append([
            _p(f"<b>{opinion.persona}</b><br/><font size=7 color='#6b7280'>{opinion.framework}</font>", s["cell"]),
            _p(opinion.stance, s["cell"]),
            _p(body, s["cell"]),
        ])
    return [
        # 表格如果从页尾开始，会出现"标题和表头孤零零留在页底、五行正文全在下一页"。
        # 留出至少 90mm 再开这一节，读起来才是一整块。
        CondPageBreak(90 * mm),
        _p("六、圆桌会议（框架模拟，非真实机构观点）", s["h2"]),
        Table(
            data,
            colWidths=[34 * mm, 14 * mm, 128 * mm],
            repeatRows=1,
            style=TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.4, LINE),
                    ("BACKGROUND", (0, 0), (-1, 0), CARD_BG),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            ),
        ),
    ]


def _section_actions(report: DailyReport, s: dict) -> list:
    items = [_p("七、今天怎么做", s["h2"])]
    items += [_p(f"{index}. {action}", s["body"]) for index, action in enumerate(report.plan.today_actions, 1)]
    return items


def _section_scenarios(report: DailyReport, s: dict) -> list:
    data = [[
        _p("<b>情景</b>", s["cell"]),
        _p("<b>触发条件</b>", s["cell"]),
        _p("<b>动作</b>", s["cell"]),
        _p("<b>具体做法</b>", s["cell"]),
    ]]
    for scenario in report.plan.scenarios:
        data.append([
            _p(f"<b>{scenario.name}</b>", s["cell"]),
            _p(scenario.condition, s["cell"]),
            _p(f"<b>{scenario.action}</b>", s["cell"]),
            _p(scenario.detail, s["cell"]),
        ])
    return [
        _p("八、三种走势的应对", s["h2"]),
        Table(
            data,
            colWidths=[18 * mm, 46 * mm, 34 * mm, 78 * mm],
            style=TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.4, LINE),
                    ("BACKGROUND", (0, 0), (-1, 0), CARD_BG),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            ),
        ),
    ]


def _section_tranches(report: DailyReport, s: dict) -> list:
    data = [[
        _p("<b>档位</b>", s["cell"]),
        _p("<b>触发价</b>", s["cell"]),
        _p("<b>距现价</b>", s["cell"]),
        _p("<b>资金占比</b>", s["cell"]),
        _p("<b>执行条件</b>", s["cell"]),
    ]]
    for tranche in report.plan.tranches:
        data.append([
            _p(tranche.label, s["cell"]),
            _p(f"{tranche.trigger_price:,.2f}", s["cell"]),
            _p(f"{tranche.drop_pct:+.1f}%", s["cell"]),
            _p(f"{tranche.weight * 100:.0f}%", s["cell"]),
            _p(tranche.condition, s["cell"]),
        ])
    return [
        _p("九、补仓档位表", s["h2"]),
        Table(
            data,
            colWidths=[18 * mm, 24 * mm, 20 * mm, 22 * mm, 92 * mm],
            style=TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.4, LINE),
                    ("BACKGROUND", (0, 0), (-1, 0), CARD_BG),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            ),
        ),
    ]


def _section_changes(report: DailyReport, s: dict) -> list:
    data = [[
        _p("<b>项目</b>", s["cell"]),
        _p("<b>上一份</b>", s["cell"]),
        _p("<b>本次</b>", s["cell"]),
        _p("<b>偏移说明</b>", s["cell"]),
    ]]
    for change in report.changes:
        data.append([
            _p(change.item, s["cell"]),
            _p(change.yesterday, s["cell"]),
            _p(change.today, s["cell"]),
            _p(change.note, s["cell"]),
        ])
    return [
        _p("十、与上一份方案的对比（偏移解释）", s["h2"]),
        Table(
            data,
            colWidths=[22 * mm, 40 * mm, 40 * mm, 74 * mm],
            style=TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.4, LINE),
                    ("BACKGROUND", (0, 0), (-1, 0), CARD_BG),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            ),
        ),
    ]


def _section_watch(report: DailyReport, s: dict) -> list:
    items = [_p("十一、需要持续关注", s["h2"])]
    items += [_p(f"· {item}", s["bullet"]) for item in report.plan.watch_items]
    items.append(Spacer(1, 4))
    items.append(_p("十二、风险控制", s["h2"]))
    items += [_p(f"· {item}", s["bullet"]) for item in report.plan.risk_notes]
    return items


def _section_satellite(report: DailyReport, s: dict) -> list:
    """观察标的对比：衡量"是不是只有自己在跌"。"""
    satellite = report.satellite
    if not satellite:
        return []

    ind = report.indicators
    gap = ind.pct_chg - satellite.pct_chg
    data = [[
        _p("<b>标的</b>", s["cell"]),
        _p("<b>收盘</b>", s["cell"]),
        _p("<b>当日涨跌</b>", s["cell"]),
        _p("<b>MA20 偏离</b>", s["cell"]),
        _p("<b>距区间高点</b>", s["cell"]),
    ], [
        _p(report.instrument.name, s["cell"]),
        _p(f"{ind.close:,.2f}", s["cell"]),
        _p(fmt_pct(ind.pct_chg), s["cell"]),
        _p(fmt_pct(ind.ma_deviation.get(20, 0.0)), s["cell"]),
        _p(fmt_pct(ind.drawdown_from_long_high), s["cell"]),
    ], [
        _p(satellite.name, s["cell"]),
        _p(f"{satellite.close:,.2f}", s["cell"]),
        _p(fmt_pct(satellite.pct_chg), s["cell"]),
        _p(fmt_pct(satellite.ma20_deviation), s["cell"]),
        _p(fmt_pct(satellite.drawdown_from_high), s["cell"]),
    ]]
    return [
        _p("十三、观察标的对比", s["h2"]),
        Table(
            data,
            colWidths=[46 * mm, 30 * mm, 30 * mm, 34 * mm, 36 * mm],
            style=TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.4, LINE),
                    ("BACKGROUND", (0, 0), (-1, 0), CARD_BG),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            ),
        ),
        _p(f"当日相对强弱：{report.instrument.name} 领先 {gap:+.2f} 个百分点。{satellite.comment}", s["body"]),
    ]


def _section_footer(report: DailyReport, s: dict) -> list:
    """收尾：只在有异常时列出数据校验结论。

    免责声明不放在正文流里（否则会单独顶出一页空白），
    改为每页页脚固定一行；完整版本见网页版与邮件正文。
    """
    items: list = []
    if report.quality_issues:
        items.append(_p("十四、数据校验", s["h2"]))
        items += [_p(f"· {issue}", s["bullet"]) for issue in report.quality_issues]
    return items


def _page_footer(canvas, doc) -> None:
    """页脚：左侧免责提示，右侧品牌与页码。"""
    canvas.saveState()
    canvas.setFont(FONT_NAME, 6.8)
    canvas.setFillColor(MUTED)
    canvas.drawString(16 * mm, 7.5 * mm, "仅供个人复盘，不构成投资建议｜圆桌为框架模拟｜行情来自公开接口")
    canvas.drawRightString(A4[0] - 16 * mm, 7.5 * mm, f"hengke-tracker · 第 {doc.page} 页")
    canvas.restoreState()
