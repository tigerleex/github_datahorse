"""计划引擎：把"分析结论"翻译成"具体动作"。

这是用户最关心的一层，规则必须说人话：
    · 每个补仓档位给出**触发价**，跌不到就不动手
    · 三种走势各给一套动作，避免"涨了后悔、跌了慌"
    · 今日动作限制在 1—3 条，多了等于没有重点
"""

from __future__ import annotations

from .. import constants
from ..models import IndicatorSnapshot, Opinion, Plan, Position, Scenario, Tranche, WyckoffView


def build_plan(
    ind: IndicatorSnapshot,
    position: Position,
    wyckoff: WyckoffView,
    *,
    instrument_name: str = "恒生科技指数",
    opinions: list[Opinion] | None = None,
    quality_level: str = "OK",
    instrument_market: str = "hk",
) -> Plan:
    """生成补仓档位、情景应对和今日动作。

    ``opinions`` 是圆桌结论。旧版只把它当文字展示，计划完全不看；
    这里至少让它影响两件事：今日动作的措辞、风险提示里的分歧说明。

    ``quality_level`` 是数据体检等级（OK / WARN）：它决定每条建议后面那枚
    "置信度"标签。数据存疑时建议照样给，但必须让读者知道它打了折——
    这是评审反复提的"措辞要有触发/失效/置信度"。

    ``instrument_market`` 决定"外部变量"那几条提示写的是港股还是 A 股口径。
    同一份模板套到科创100 指数上时，说"南向资金与港元汇率"是错的；
    宁可少写一条，也不能给读者一条与标的无关的风险提示。
    """
    confidence = _confidence_label(quality_level)
    tranches = _build_tranches(ind)
    scenarios = _build_scenarios(ind, wyckoff)
    consensus = _consensus_note(opinions)
    return Plan(
        tranches=tranches,
        scenarios=scenarios,
        today_actions=_today_actions(ind, wyckoff, position, tranches, consensus, confidence),
        watch_items=_watch_items(ind, wyckoff, instrument_market),
        risk_notes=_risk_notes(ind, position, instrument_name, instrument_market)
        + [_confidence_note(confidence)]
        + ([consensus] if consensus else []),
    )


def _confidence_label(quality_level: str) -> str:
    """把数据质量映射成"建议置信度"。

    这不是概率，只是**可信度分级**：数据 OK 时结构判定可信；
    数据 WARN（例如最后一根K线陈旧几天）时，价位可以看、动作要打折。
    """
    return {"OK": "中", "WARN": "低"}.get(quality_level, "低")


def _confidence_note(label: str) -> str:
    return (
        f"建议置信度：{label}（数据 OK 时记为「中」：结构性结论可执行，方向仍不确定；"
        "数据存疑时降为「低」，只做价位参考，不按建议下单）。"
    )


def _triple(trigger: str, invalidate: str, confidence: str) -> str:
    """统一的"触发 / 失效 / 置信度"三元组，附在每条动作后面。"""
    return f"〔触发：{trigger}｜失效：{invalidate}｜置信度：{confidence}〕"


def _consensus_note(opinions: list[Opinion] | None) -> str:
    """把五方立场压成一句"分歧在哪"。"""
    if not opinions:
        return ""
    bullish = [item.persona for item in opinions if item.stance == "偏多"]
    bearish = [item.persona for item in opinions if item.stance == "偏空"]
    if not bullish and not bearish:
        return "圆桌五方均无明确方向（中性），说明当下最合理的动作是小步、分批、留有余地。"
    parts = []
    if bullish:
        parts.append(f"偏多：{('、'.join(bullish))}")
    if bearish:
        parts.append(f"偏空：{('、'.join(bearish))}")
    return "圆桌分歧——" + "；".join(parts) + "。分歧越大，越应该按档位执行而不是押方向。"


def build_headline(
    ind: IndicatorSnapshot, wyckoff: WyckoffView, position: Position, plan: Plan
) -> str:
    """报告顶部的一句话结论。"""
    pnl_text = position.pnl_text(ind.close)
    nearest = nearest_tranche(ind, plan.tranches)
    if wyckoff.bias == "偏空":
        core = "结构仍偏弱，今天以观望和挂单为主，不抢反弹"
    elif wyckoff.bias == "偏多":
        core = "结构转好，可按档小步加，但不追高"
    elif wyckoff.bias == "中性偏多":
        core = "区间吸筹、测试低点抬高，等放量收复上沿再追，回踩不破可小步加"
    else:
        core = "多空僵持，维持底仓，等方向明朗再动"

    tail = f"；最近一档在 {nearest.trigger_price:,.0f}（{nearest.drop_pct:+.1f}%）" if nearest else ""
    return f"{core}。当前 {ind.close:,.0f} 点、{pnl_text}{tail}。"


# ---------------------------------------------------------------- 档位
def _build_tranches(ind: IndicatorSnapshot) -> list[Tranche]:
    """向下四档 + 向上一个突破确认档。

    权重口径（v4-5）：`weight` 是**占总权益**的比例，
    已经乘过 `ADD_POOL_SHARE`。之前四档合计 100%、突破档再加 20%，
    暴露能到 120%——那是拿不存在的钱加仓。
    """
    tranches: list[Tranche] = []
    for label, drop, weight in zip(
        constants.TRANCHE_LABELS, constants.TRANCHE_DROP_RATIOS, constants.TRANCHE_WEIGHTS
    ):
        trigger = ind.close * (1 + drop)
        tranches.append(
            Tranche(
                label=label,
                trigger_price=round(trigger, 2),
                drop_pct=drop * 100,
                weight=weight * constants.ADD_POOL_SHARE,
                condition=(
                    f"收盘价触及 {trigger:,.0f} 且当日未出现跌幅超过 {ind.atr_pct * 2:.0f}% 的恐慌长阴"
                    "（防止接飞刀，第二天再看）"
                ),
            )
        )

    ma20 = ind.ma.get(20)
    if ma20:
        tranches.append(
            Tranche(
                label="突破档",
                trigger_price=round(ma20, 2),
                drop_pct=(ma20 - ind.close) / ind.close * 100,
                weight=constants.BREAKOUT_WEIGHT,
                condition=(
                    f"收盘站上 MA20 {ma20:,.0f} 且量比 ≥ {constants.BREAKOUT_VOLUME_RATIO}"
                    "（放量确认后才追，否则视为假突破）"
                ),
            )
        )
    return tranches


def nearest_tranche(ind: IndicatorSnapshot, tranches: list[Tranche]) -> Tranche | None:
    """离现价最近的、位于下方的档位（即"下一个会触发的档"）。

    必须是"最高的那个下方档"，不是循环里最后覆盖到的那个：
    档位按跌幅从 -8% 排到 -36%，循环覆盖会一路选到最远、最难触发的一档，
    微信摘要因此长期显示错误的价位。
    """
    below = [t for t in tranches if t.trigger_price < ind.close and t.label != "突破档"]
    return max(below, key=lambda t: t.trigger_price) if below else None


# 兼容旧名（外部若仍有引用不至于崩）
_nearest_tranche = nearest_tranche


# ---------------------------------------------------------------- 情景
def _build_scenarios(ind: IndicatorSnapshot, wyckoff: WyckoffView) -> list[Scenario]:
    support, resistance = wyckoff.support, wyckoff.resistance
    atr = ind.atr or ind.close * 0.02

    down = Scenario(
        name="下跌路径",
        condition=f"有效跌破支撑 {support:,.0f}（收盘价低于支撑 1% 以上，且量比 > 1）",
        action="按档执行，不提前、不加倍",
        detail=(
            f"跌破后等价格进入第一档 {ind.close * (1 + constants.TRANCHE_DROP_RATIOS[0]):,.0f} 再动手，投入"
            f"总权益的 {constants.TRANCHE_WEIGHTS[0] * constants.ADD_POOL_SHARE * 100:.1f}%"
            f"（= 补仓池的 {constants.TRANCHE_WEIGHTS[0] * 100:.0f}%）；"
            f"若单日跌幅超过 {ind.atr_pct * 2:.0f}%，当天不买，等次日缩量止跌再买。"
        ),
    )
    side = Scenario(
        name="横盘路径",
        condition=(
            f"在 {ind.low_mid:,.0f}—{ind.high_mid:,.0f} 之间反复，"
            f"量比维持在 {constants.VOLUME_SHRINK:.1f}—{constants.VOLUME_EXPAND:.1f}"
        ),
        action="用时间换成本，按月小额定投",
        detail=(
            "把本该一次投的补仓资金拆成 12 份，每月固定一天买 1 份；"
            "横盘越久，摊薄效果越接近底部买入，且不会因一次判断错误而重仓套牢。"
        ),
    )
    up = Scenario(
        name="上涨路径",
        condition=f"收盘站上 MA20 并放量突破 {resistance:,.0f}",
        action="执行突破档，涨到阻力上沿不加",
        detail=(
            f"突破确认后投入总权益的 {constants.BREAKOUT_WEIGHT * 100:.0f}%（突破档）；"
            f"若一个月内涨幅超过 {atr * 4 / ind.close * 100:.0f}%，停止任何加仓，"
            "把注意力从'买'转向'是否需要在成本线附近减压'。"
        ),
    )
    return [down, side, up]


# ---------------------------------------------------------------- 今日动作
def _today_actions(
    ind: IndicatorSnapshot,
    wyckoff: WyckoffView,
    position: Position,
    tranches: list[Tranche],
    consensus: str = "",
    confidence: str = "中",
) -> list[str]:
    """今日动作：每条都附"触发 / 失效 / 置信度"。

    为什么必须带这三样：正文里的"今天按档小步加"读起来像指令，
    而它其实是一个条件式判断。把触发条件、证伪条件、可信度写在同一条里，
    读者才不用凭感觉决定要不要照做。
    """
    actions: list[str] = []
    nearest = nearest_tranche(ind, tranches)
    up_line = f"收盘站上 {wyckoff.resistance:,.0f} 且量比 ≥ {constants.BREAKOUT_VOLUME_RATIO}"
    down_line = f"收盘有效跌破 {wyckoff.range_lower:,.0f} 且次日收不回"

    if wyckoff.bias == "偏空":
        actions.append(
            f"今天不主动买，只挂单：区间下沿 {wyckoff.range_lower:,.0f} 已被跌破，"
            "先等收盘重新站回区间内，再谈补仓。"
            + _triple(
                trigger=f"收盘重新站回 {wyckoff.range_lower:,.0f} 之上",
                invalidate=down_line + "（已发生，继续等）",
                confidence=confidence,
            )
        )
    elif wyckoff.bias == "偏多":
        actions.append(
            "可以按最小单位试探性加一点，剩余资金等回踩确认后再用。"
            + _triple(
                trigger=up_line,
                invalidate=f"收盘跌回 {wyckoff.support:,.0f} 之下",
                confidence=confidence,
            )
        )
    else:
        trigger_line = (
            f"向上 {up_line}；向下触及{nearest.label} {nearest.trigger_price:,.0f}"
            if nearest
            else up_line
        )
        actions.append(
            f"今天按兵不动，盯住 {wyckoff.support:,.0f}（支撑）与 {wyckoff.resistance:,.0f}"
            "（区间上沿）这两个价位，谁先被有效突破就按对应情景执行。"
            + _triple(
                trigger=trigger_line,
                invalidate=f"收盘跌破 {wyckoff.support:,.0f}（结构失效线）",
                confidence=confidence,
            )
        )

    if nearest:
        distance = (nearest.trigger_price - ind.close) / ind.close * 100
        if distance > -3:
            actions.append(
                f"价格距{nearest.label}（{nearest.trigger_price:,.0f}）只有 {abs(distance):.1f}%，"
                "提前把这笔钱单独留出来，别被别的用途挪用。"
                + _triple(
                    trigger=f"收盘 ≤ {nearest.trigger_price:,.0f} 且当日跌幅未达恐慌线 "
                    f"-{ind.atr_pct * 2:.1f}%",
                    invalidate=f"单日跌幅超过 {ind.atr_pct * 2:.0f}%（恐慌长阴，当天不买）",
                    confidence=confidence,
                )
            )

    actions.append(
        "无论涨跌，今天都不做'一次性满仓'的决定——你还有三年时间，不需要在一天里解决所有问题。"
        + _triple(trigger="任意", invalidate="不适用（纪律条款）", confidence=confidence)
    )
    if consensus:
        # 圆桌有分歧时，把"别押方向"这句话直接放进当天的动作里，而不是只留在观点区
        actions.append("参考圆桌分歧：" + consensus.split("——")[-1].strip("。") + "。")
    return actions


# ---------------------------------------------------------------- 关注与风险
def _watch_items(ind: IndicatorSnapshot, wyckoff: WyckoffView, market: str = "hk") -> list[str]:
    """持续关注清单。顺序即优先级：威科夫价位在前，均线只作为"另一套框架"的参考。"""
    items = [
        f"区间上沿 {wyckoff.resistance:,.0f}：放量收上去才是 SOS，缩量上去一律当假突破。",
        f"支撑 {wyckoff.support:,.0f}：这是 ST/Test 的低点，跌破它等于吸筹假设被否掉。",
        "反弹时的量能是否放大：缩量反弹只是修复，放量上攻才是需求进场。",
    ]
    ma20 = ind.ma.get(20)
    if ma20:
        items.append(
            f"MA20（{ma20:,.0f}）：属于 CIS / 趋势跟踪的参照，不是威科夫指标，"
            "只用来判断短期成本重心，不参与结构定性。"
        )
    if market == "hk":
        items.extend(
            [
                "南向资金与美元流动性：港股定价的两大外部变量，影响估值修复的速度。",
                "权重股（互联网平台、硬件、新能源车）的业绩与指引：决定指数盈利端的弹性。",
            ]
        )
    else:
        items.extend(
            [
                "两融余额与 ETF 申赎：A 股成长的增量资金主要来自这两处，缩量下行时先看它们有没有转为净流出。",
                "权重股（半导体、医疗器械、新材料）的业绩与指引：科创 100 的盈利弹性集中在这里。",
            ]
        )
    return items


def planned_exposure() -> float:
    """按档位表全部打满时的总权益暴露（补仓池 + 突破档）。

    单独抽出来是为了让"暴露上限"只有一处定义：
    日报的风险提示、回测的仓位上限、单元测试断言都引用它，
    否则三处各自维护一个百分比，改一处就会互相打架。
    """
    return constants.ADD_POOL_SHARE + constants.BREAKOUT_WEIGHT


def exposure_warnings(position_drawdown_pct: float | None = None) -> list[str]:
    """暴露与预算的硬性校验：越界只提示，不静默。

    为什么不做成"自动缩量"：档位价一旦被程序改写，用户手里的挂单价就对不上，
    这种"贴心的自动修正"比风险本身更难排查。这里只把冲突说出来。
    """
    exposure = planned_exposure()
    warnings: list[str] = []
    if exposure > constants.RISK_MAX_EXPOSURE - constants.RISK_CASH_BUFFER_MIN + 1e-9:
        warnings.append(
            f"档位表打满需要 {exposure * 100:.0f}% 权益，超过"
            f"（100% − 现金缓冲 {constants.RISK_CASH_BUFFER_MIN * 100:.0f}%）的上限，"
            "请调低 ADD_POOL_SHARE 或 BREAKOUT_WEIGHT"
        )
    if constants.BREAKOUT_WEIGHT + constants.ADD_POOL_SHARE > constants.RISK_MAX_EXPOSURE:
        warnings.append("补仓池 + 突破档已超过 100% 权益：突破档不得再按初始资金叠加")
    return warnings


def _risk_notes(
    ind: IndicatorSnapshot, position: Position, name: str, market: str = "hk"
) -> list[str]:
    """风险提示：先讲硬预算（暴露、现金、单笔亏损），再讲标的层面的风险。"""
    exposure = planned_exposure()
    cash_left = 1.0 - exposure
    notes = [
        f"总暴露上限 {exposure * 100:.0f}%：四档补仓合计 {constants.ADD_POOL_SHARE * 100:.0f}% + "
        f"突破档 {constants.BREAKOUT_WEIGHT * 100:.0f}%，留 {cash_left * 100:.0f}% 现金做再平衡。"
        "突破档只能用剩余现金或已实现盈利，不得按初始资金叠加。",
        f"单笔亏损预算 {constants.RISK_PER_TRADE_MIN_PCT * 100:.1f}%–"
        f"{constants.RISK_PER_TRADE_MAX_PCT * 100:.1f}%：一笔加仓的价值 × 到结构失效线的距离，"
        "不应超过组合权益的 1%；止损距离越远，这一笔就要越小。",
        f"单一标的（{name}）占总资产建议不超过 {constants.RISK_MAX_SINGLE_WEIGHT * 100:.0f}%，"
        "补仓前先算清楚这个上限（超过只作提示；你的三年持有计划本身就更集中，请自行权衡）。",
        "不使用融资、不借钱补仓：浮亏 20% 时加杠杆，是把回撤放大成爆仓。",
    ]
    if market == "hk":
        notes.extend(
            [
                "港股以港元计价，人民币投资者需考虑汇率波动对最终收益的侵蚀。",
                "三年持有期意味着中途可能再经历一次 30% 以上的回撤，仓位必须让自己睡得着。",
            ]
        )
    else:
        notes.extend(
            [
                "A 股以人民币计价、无汇率敞口，但科创板单日波动更大（指数单日 ±3% 属常态），"
                "同样的仓位对账户的回撤感受会比港股更剧烈。",
                "三年持有期意味着中途可能再经历一次 30% 以上的回撤，仓位必须让自己睡得着。",
            ]
        )
    return notes
