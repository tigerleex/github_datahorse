"""威科夫（Wyckoff）结构判定 —— 事件序列版。

这一版刻意**不再用均线判定**。威科夫原著的落点是"价格与成交量在交易区间里做了哪些动作"：

    Phase A：PS → SC（抛售高潮）→ AR（自动反弹）→ ST（二次测试）
    Phase B：区间内反复测试，量能递减，供应被慢慢吸收
    Phase C：Spring（跌破下沿又收回）或 Shakeout
    Phase D：SOS（放量收复上沿）→ LPS（缩量回踩不破）
    Phase E：走出区间，趋势展开

所以本模块只做三件事：
    ① 调 services.wyckoff_events 把事件从日线量价里找出来（带阈值、可复核）
    ② 把事件翻译成图上要画的东西（交易区间、事件标记、水平线）与文字解读
    ③ 把"当前走到序列第几步、还缺什么、下一步盯哪个价哪根量"讲清楚

均线仍存在于指标快照里（CIS 的框架要用），但**不参与**这里任何判断，
也不画在威科夫结构图上——除非显式打开 constants.CHART_SHOW_MA。
"""

from __future__ import annotations

from .. import constants
from ..models import Bar, ChartMark, IndicatorSnapshot, WyckoffView
from . import wyckoff_events

# 图上标记用的圈码，按时间顺序分配
_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮"

# 事件代号 → 标记点类型（渲染层据此上色、决定标注放上还是放下）
_EVENT_KIND = {
    # 吸筹侧
    "PS": "ps",        # 初步支撑：下方支撑色
    "SC": "sc",        # 抛售高潮
    "AR": "ar",        # 自动反弹
    "ST": "st",        # 二次测试
    "Spring": "spring",
    "Test": "test",
    "SOS": "sos",
    "LPS": "lps",
    # 派发侧（v4 新增，全部按"压力/卖出"语义配色）
    "PSY": "psy",
    "BC": "bc",
    "UT": "ut",
    "UTAD": "utad",
    "LPSY": "lpsy",
    # 跨结构
    "SOW": "sow",
    "Phase E": "phase_e",
}


def analyze_wyckoff(
    bars: list[Bar],
    ind: IndicatorSnapshot,
    *,
    excluded_turnover_dates: set[str] | None = None,
) -> WyckoffView:
    """输出阶段、事件序列、关键价位、图表解读与操作含义。

    ``excluded_turnover_dates`` 一路透传给事件识别：成交额异常的日期不能触发事件。
    """
    result = wyckoff_events.scan(bars, excluded_turnover_dates=excluded_turnover_dates)

    return WyckoffView(
        phase=result.phase_label,
        phase_detail=result.detail,
        phase_code=result.phase_code,
        evidence=_evidence(result, ind),
        support=result.support,
        resistance=result.resistance,
        bias=result.bias,
        events=result.events,
        missing_events=result.missing,
        next_watch=result.next_watch,
        range_upper=result.tr_high,
        range_lower=result.tr_low,
        range_start=result.tr_start,
        range_end=result.tr_end,
        marks=_build_marks(bars, result, ind),
        chart_notes=_chart_notes(result),
        volume_notes=result.volume_facts,
        action_implication=_action_implication(result, ind),
    )


# ================================================================ 文字：证据
def _evidence(result: wyckoff_events.WyckoffScan, ind: IndicatorSnapshot) -> list[str]:
    """三条能一眼复核的事实：走到哪一步、位置在哪、量能在说什么。"""
    events = result.events
    sequence = " → ".join(
        f"{event.code} {event.price:,.0f}（{event.date[5:]}）" for event in events
    )
    span = result.tr_high - result.tr_low
    position = (ind.close - result.tr_low) / span * 100 if span else 0.0
    return [
        f"事件序列：{sequence or '未识别到清晰事件'}",
        f"交易区间 {result.tr_low:,.2f} ~ {result.tr_high:,.2f}（宽 {span / result.tr_low * 100:.1f}%），"
        f"现价 {ind.close:,.2f} 位于区间 {position:.0f}% 位置",
        f"当日量能 {ind.volume_ratio:.2f} 倍（÷20 日均量），"
        + ("放量" if ind.volume_ratio >= constants.VOLUME_EXPAND else
           "缩量" if ind.volume_ratio <= constants.VOLUME_SHRINK else "量能平稳")
        + f"；阶段判定 {result.phase_code}",
    ]


# ================================================================ 图上结构
def _build_marks(
    bars: list[Bar], result: wyckoff_events.WyckoffScan, ind: IndicatorSnapshot
) -> list[ChartMark]:
    """把事件序列变成图上的圈码标记；最后补一个"现价"。"""
    marks: list[ChartMark] = []
    for event in result.events:
        kind = _EVENT_KIND.get(event.code, "st")
        if event.code == "SOS" and event.status == "待确认":
            kind = "sos_pending"
        short = (
            f"{event.code} {event.price:,.0f}"
            if event.code != "SOS" or event.status == "已成立"
            else f"待确认 {event.price:,.0f}"
        )
        if event.code == "SOS" and event.status == "待确认":
            short = f"SOS 待确认 {event.price:,.0f}"
        marks.append(
            ChartMark(
                date=event.date,
                price=event.price,
                label=short,
                number=_CIRCLED[len(marks)] if len(marks) < len(_CIRCLED) else "",
                kind=kind,
                note=f"{event.name}：{event.meaning}",
                invalidated=event.is_invalidated,
            )
        )

    # 如果最后一根已经标了"SOS 待确认"，就不再重复标"现价"，避免两个圈码压在同一个位置
    last_marked_today = bool(marks) and marks[-1].date == bars[-1].date
    if bars and not last_marked_today:
        last = bars[-1]
        marks.append(
            ChartMark(
                date=last.date,
                price=last.close,
                label=f"现价 {ind.close:,.0f}",
                number=_CIRCLED[len(marks)] if len(marks) < len(_CIRCLED) else "",
                kind="now",
                note=(
                    f"收 {last.close:,.2f}（{last.pct_chg:+.2f}%），量能 {ind.volume_ratio:.2f} 倍。"
                    f"距区间上沿 {result.tr_high:,.2f} 还有 "
                    f"{(result.tr_high / last.close - 1) * 100:.2f}%，这一根决定 SOS 成不成立。"
                ),
            )
        )
    return marks


def _chart_notes(result: wyckoff_events.WyckoffScan) -> list[str]:
    """图上每一根线、每一个框的解释。全部落在事件价上，不涉及均线。"""
    span = result.tr_high - result.tr_low
    width_pct = span / result.tr_low * 100 if result.tr_low else 0.0
    return [
        f"矩形框 = 交易区间（Trading Range）：下沿 {result.tr_low:,.2f} 来自 SC（抛售高潮）最低价，"
        f"上沿 {result.tr_high:,.2f} 来自 AR（自动反弹）最高价，宽度 {width_pct:.1f}%。"
        "威科夫把这段横盘叫“原因”（Cause）——大资金在这里吸筹，吸得越久，后面的“结果”（Effect）越大。"
        "价格在框内运行 = 原因还在积累；有效突破上沿 = 结果开始展开。",
        f"绿色虚线 = 区间下沿 {result.tr_low:,.2f}：这是 SC 打出来的最低点，也是“吸筹假设”的生死线。"
        f"收盘跌破且次日收不回，说明这里不是吸筹而是下跌中继，整个结构作废。"
        f"红色虚线 = 区间上沿 {result.tr_high:,.2f}：这是 AR 打出来的反弹高点，"
        "必须放量收复才算 SOS（缩量上去一律按假突破处理）。"
        f"另一条绿色虚线 {result.support:,.2f} 是最近一次有效测试（Test/ST/LPS）的低点："
        "它是回踩确认位，也是这套结构当下的证伪线——跌回去且站不住，就说明卖压回来了。"
        "被灰圈加虚线标出的点（例如放量回踩的 ST）是事后判失效的节点，不再当支撑用。",
        "图上的圈码不是随意标的高低点，而是威科夫事件序列的节点：SC（恐慌抛售被接走）→ "
        "AR（买盘划出上沿）→ ST（回来试探还有多少卖压）→ Test（缩量，没人再卖）→ SOS（放量拿下上沿）。"
        "每个圈码对应的日期、价格、量能都在下面的“事件表”里，可以逐条核对。",
        "本图不叠加均线。威科夫方法的工具箱里没有均线——判断依据是区间位置、量能与收盘位置；"
        "需要看均线时那是 CIS 的趋势框架，两者不要混为一谈。",
    ]


# ================================================================ 操作含义
def _action_implication(result: wyckoff_events.WyckoffScan, ind: IndicatorSnapshot) -> str:
    """把事件序列翻译成一句"所以该怎么动手"的话。"""
    tr_low, tr_high = result.tr_low, result.tr_high
    close = ind.close

    if result.phase_code in ("Distribution", "Markdown"):
        # v4 新增：派发侧同样是威科夫的结构，不能落到"没有清晰序列"那一段里，
        # 否则"BC/UTAD/SOW 已成立"的报告会给出"无结构、可试探"的操作含义。
        return (
            f"结构含义：这是派发侧的结构，不是吸筹。区间 {tr_low:,.0f}~{tr_high:,.0f} "
            f"由 BC（买入高潮）与 AR（自动回落）划出，现价 {close:,.0f}。"
            f"只有收盘重新站回 {tr_high:,.0f} 之上并放量，派发假设才作废；"
            f"在此之前，跌破 {tr_low:,.0f} 就是 SOW 成立、进入 Markdown，"
            "这一段只做减法（不加仓、按既有档位等更低价），不做加法。"
        )
    if result.phase_code == "Phase E":
        return (
            f"结构含义：吸筹的“原因”已经兑现，价格持续运行在 {tr_high:,.2f} 之上，进入趋势段（Phase E）。"
            "这一段的操作重点不是找买点，而是“守住已有的”：回踩不破原上沿就是持有依据，"
            "跌破并不再站上则按趋势段结束处理。补仓在这里的性价比低于区间内，"
            "更适合等一次像样的回踩（或按档位表在更低价位执行）。"
        )
    if result.phase_code == "Phase D":
        return (
            f"结构含义：SOS 已把价格送出区间上沿 {tr_high:,.2f}，威科夫进入 Phase D。"
            f"按威科夫序列，接下来该看的是“LPS”：第一次缩量回踩 {tr_high:,.0f} 附近不破，"
            "那才是有结构依据的第二个位置（不是必然上涨的保证）；"
            "没回踩就直接追，止损要放到区间里，风险收益比不划算。"
        )
    if result.phase_code in ("Phase B", "Phase B/C", "Phase C"):
        return (
            f"结构含义：区间 {tr_low:,.0f}~{tr_high:,.0f} 内的吸筹已走到 {result.phase_code}，"
            f"现价 {close:,.0f} 距离上沿 {(tr_high / close - 1) * 100:.1f}%。"
            "这里正确的动作是“等信号、不猜方向”：放量收复上沿 → 突破档；"
            f"缩量回踩 {result.support:,.0f}（最近有效测试低点）不破 → 小步加第一笔；"
            f"收盘跌破 {tr_low:,.0f} 且次日收不回 → 结构作废，退回档位表等更低价。"
        )
    if result.phase_code == "Phase A":
        return (
            f"结构含义：只走到 Phase A（SC {tr_low:,.0f} + AR {tr_high:,.0f}），"
            "供应是否还活着还没测过。这个阶段加仓属于抢跑，最多用最小的一笔试探，"
            "并且把止损放在 SC 低点下方。"
        )
    return (
        f"结构含义：没有清晰的威科夫序列，按“无结构”处理。"
        f"向上要看到放量站上 {tr_high:,.0f}，向下要防跌破 {tr_low:,.0f}，"
        "在此之前不动手比动手更省钱。"
    )
