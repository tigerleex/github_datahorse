"""计划引擎：把"分析结论"翻译成"具体动作"。

这是用户最关心的一层，规则必须说人话：
    · 每个补仓档位给出**触发价**，跌不到就不动手
    · 三种走势各给一套动作，避免"涨了后悔、跌了慌"
    · 今日动作限制在 1—3 条，多了等于没有重点
"""

from __future__ import annotations

from .. import constants
from ..models import IndicatorSnapshot, Plan, Position, Scenario, Tranche, WyckoffView


def build_plan(
    ind: IndicatorSnapshot,
    position: Position,
    wyckoff: WyckoffView,
    *,
    instrument_name: str = "恒生科技指数",
) -> Plan:
    """生成补仓档位、情景应对和今日动作。"""
    tranches = _build_tranches(ind)
    scenarios = _build_scenarios(ind, wyckoff)
    return Plan(
        tranches=tranches,
        scenarios=scenarios,
        today_actions=_today_actions(ind, wyckoff, position, tranches),
        watch_items=_watch_items(ind, wyckoff),
        risk_notes=_risk_notes(ind, position, instrument_name),
    )


def build_headline(
    ind: IndicatorSnapshot, wyckoff: WyckoffView, position: Position, plan: Plan
) -> str:
    """报告顶部的一句话结论。"""
    pnl = position.floating_pnl(ind.close)
    nearest = _nearest_tranche(ind, plan.tranches)
    if wyckoff.bias == "偏空":
        core = "结构仍偏弱，今天以观望和挂单为主，不抢反弹"
    elif wyckoff.bias == "偏多":
        core = "结构转好，可按档小步加，但不追高"
    elif wyckoff.bias == "中性偏多":
        core = "区间吸筹、测试低点抬高，等放量收复上沿再追，回踩不破可小步加"
    else:
        core = "多空僵持，维持底仓，等方向明朗再动"

    tail = f"；最近一档在 {nearest.trigger_price:,.0f}（{nearest.drop_pct:+.1f}%）" if nearest else ""
    return f"{core}。当前 {ind.close:,.0f} 点、浮亏 {pnl:+.1f}%{tail}。"


# ---------------------------------------------------------------- 档位
def _build_tranches(ind: IndicatorSnapshot) -> list[Tranche]:
    """向下四档 + 向上一个突破确认档。"""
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
                weight=weight,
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


def _nearest_tranche(ind: IndicatorSnapshot, tranches: list[Tranche]) -> Tranche | None:
    """离现价最近的、位于下方的档位。"""
    below = [t for t in tranches if t.trigger_price < ind.close and t.label != "突破档"]
    return max(below, key=lambda t: t.trigger_price) if below else None


# ---------------------------------------------------------------- 情景
def _build_scenarios(ind: IndicatorSnapshot, wyckoff: WyckoffView) -> list[Scenario]:
    support, resistance = wyckoff.support, wyckoff.resistance
    atr = ind.atr or ind.close * 0.02

    down = Scenario(
        name="下跌路径",
        condition=f"有效跌破支撑 {support:,.0f}（收盘价低于支撑 1% 以上，且量比 > 1）",
        action="按档执行，不提前、不加倍",
        detail=(
            f"跌破后等价格进入第一档 {ind.close * 0.92:,.0f} 再动手，投入补仓资金的 "
            f"{constants.TRANCHE_WEIGHTS[0] * 100:.0f}%；若单日跌幅超过 {ind.atr_pct * 2:.0f}%，"
            "当天不买，等次日缩量止跌再买。"
        ),
    )
    side = Scenario(
        name="横盘路径",
        condition=f"在 {ind.low_mid:,.0f}—{ind.high_mid:,.0f} 之间反复，量比维持在 0.8—1.2",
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
            f"突破确认后投入 {constants.BREAKOUT_WEIGHT * 100:.0f}% 的突破档资金；"
            f"若一个月内涨幅超过 {atr * 4 / ind.close * 100:.0f}%，停止任何加仓，"
            "把注意力从'买'转向'是否需要在成本线附近减压'。"
        ),
    )
    return [down, side, up]


# ---------------------------------------------------------------- 今日动作
def _today_actions(
    ind: IndicatorSnapshot, wyckoff: WyckoffView, position: Position, tranches: list[Tranche]
) -> list[str]:
    actions: list[str] = []
    nearest = _nearest_tranche(ind, tranches)

    if wyckoff.bias == "偏空":
        actions.append("今天不主动买，只挂单：把第一档的触发价提前写好，跌到才动。")
    elif wyckoff.bias == "偏多":
        actions.append("可以按最小单位试探性加一点，剩余资金等回踩确认后再用。")
    else:
        actions.append("今天按兵不动，盯住支撑与 MA20 这两个价位，谁先破就按对应情景执行。")

    if nearest:
        distance = (nearest.trigger_price - ind.close) / ind.close * 100
        if distance > -3:
            actions.append(
                f"价格距{nearest.label}（{nearest.trigger_price:,.0f}）只有 {abs(distance):.1f}%，"
                "提前把这笔钱单独留出来，别被别的用途挪用。"
            )

    actions.append(
        f"无论涨跌，今天都不做'一次性满仓'的决定——你还有三年时间，不需要在一天里解决所有问题。"
    )
    return actions


# ---------------------------------------------------------------- 关注与风险
def _watch_items(ind: IndicatorSnapshot, wyckoff: WyckoffView) -> list[str]:
    return [
        f"MA20（{ind.ma.get(20, 0):,.0f}）的得失：站上是短期转强，跌破是继续磨底。",
        f"前低 {wyckoff.support:,.0f} 是否被有效跌破：这是判断'补仓'还是'止损'的分水岭。",
        "成交量能否在反弹时放大：缩量反弹通常只是技术性修复。",
        "南向资金与美元流动性：港股定价的两大外部变量，影响估值修复的速度。",
        "权重股（互联网平台、硬件、新能源车）的业绩与指引：决定指数盈利端的弹性。",
    ]


def _risk_notes(ind: IndicatorSnapshot, position: Position, name: str) -> list[str]:
    return [
        f"单一标的（{name}）占总资产建议不超过 30%，补仓前先算清楚这个上限。",
        "不使用融资、不借钱补仓：浮亏 20% 时加杠杆，是把回撤放大成爆仓。",
        "港股以港元计价，人民币投资者需考虑汇率波动对最终收益的侵蚀。",
        "三年持有期意味着中途可能再经历一次 30% 以上的回撤，仓位必须让自己睡得着。",
    ]
