"""圆桌会议：用五套不同的投资框架，对同一份数据给出各自的解读。

**重要声明**：这里的"威科夫 / CIS / 李大霄 / 大摩分析师 / 高盛分析师"
是**框架模拟**——把这些人或机构公开的方法论特征（而不是他们此刻的真实观点）
套到今天的本地数据上推演。目的是让你看到"同一根K线，不同流派会怎么吵"，
而不是冒充他们的研报。真实观点请查原始出处。

五个角色的分工：
    威科夫     —— 看结构：现在处于吸筹/派发/上涨/下跌的哪一段
    CIS        —— 看趋势与纪律：该不该顺势、错了怎么撤
    李大霄     —— 看价值与时间：三年维度下，当前位置贵不贵
    大摩分析师 —— 看盈利与流动性：什么因素能推动估值修复
    高盛分析师 —— 看情景概率：不同路径下的赔率
"""

from __future__ import annotations

from ..models import IndicatorSnapshot, Opinion, Position, WyckoffView


def build_roundtable(
    ind: IndicatorSnapshot,
    wyckoff: WyckoffView,
    position: Position,
    *,
    instrument_name: str = "恒生科技指数",
    instrument_market: str = "hk",
) -> list[Opinion]:
    """生成五方发言。

    ``instrument_market`` 只影响大摩那一段的"外部变量"口径
    （港股看美元利率与南向资金，A 股看两融与 ETF 申赎）——
    换标的时不能把港股的说法原样搬过去。
    """
    return [
        _wyckoff_speaker(ind, wyckoff, instrument_name),
        _cis_speaker(ind, wyckoff, position),
        _li_daxiao_speaker(ind, position, instrument_name),
        _morgan_speaker(ind, wyckoff, instrument_market),
        _goldman_speaker(ind, wyckoff),
    ]


def summarize_disagreement(opinions: list[Opinion]) -> str:
    """把分歧点凝练成一句话，供报告开头使用。"""
    long_side = [o.persona for o in opinions if "多" in o.stance]
    short_side = [o.persona for o in opinions if "空" in o.stance]
    neutral_side = [o.persona for o in opinions if o.stance == "中性"]

    parts = []
    if long_side:
        parts.append(f"{'、'.join(long_side)}偏多")
    if short_side:
        parts.append(f"{'、'.join(short_side)}偏空")
    if neutral_side:
        parts.append(f"{'、'.join(neutral_side)}观望")
    return "；".join(parts) if parts else "五方意见接近"


# ---------------------------------------------------------------- 各方发言
def _wyckoff_speaker(ind: IndicatorSnapshot, wyckoff: WyckoffView, name: str) -> Opinion:
    """威科夫派：只谈事件序列与量价，不谈估值，也不谈均线。

    威科夫的判据是"区间位置 + 量能 + 收盘位置"三件事，
    所以这里每条论述都挂在具体事件（SC/AR/ST/Test/SOS）上，
    而不是"站上某条均线"——那是别的流派的话。
    """
    events = wyckoff.events
    sequence = " → ".join(event.code for event in events) or "无清晰序列"
    points = [
        f"事件序列：{sequence}。当前判定「{wyckoff.phase}」——{wyckoff.phase_detail}",
        f"交易区间 {wyckoff.range_lower:,.2f}（SC 低点）~ {wyckoff.range_upper:,.2f}（AR 高点），"
        f"现价 {ind.close:,.2f} 在区间 {(ind.close - wyckoff.range_lower) / (wyckoff.range_upper - wyckoff.range_lower) * 100:.0f}% 位置；"
        f"最近一次测试低点 {wyckoff.support:,.2f} 是回踩的观察位。",
        "量能看两件事：一是突破必须放量（今日 "
        f"{ind.volume_ratio:.2f} 倍，门槛 {1.2:.1f} 倍）；"
        "二是回踩必须缩量（缩量说明没人再卖，放量说明还有供应）。",
        "序列里还缺："
        + ("；".join(wyckoff.missing_events) if wyckoff.missing_events else "无，序列完整"),
        f"结构结论怎么用：{wyckoff.action_implication}",
    ]
    if events:
        last_event = events[-1]
        points.insert(
            3,
            f"最近一个事件：{last_event.code}（{last_event.name}，{last_event.date}，"
            f"{last_event.price:,.2f}，量能 {last_event.volume_ratio:.2f} 倍，{last_event.status}）。",
        )
    one_liner = (
        "序列没走完，就只有试探仓；SOS 不放量，任何突破都不算数。"
        if wyckoff.phase_code != "Phase D"
        else "SOS 之后等 LPS：回踩不破上沿才是第二笔，追高等于替别人抬轿。"
    )
    return Opinion(
        persona="威科夫（量价结构）",
        framework="事件序列 SC→AR→ST→Spring/Test→SOS→LPS + 努力与结果",
        stance="偏空" if wyckoff.bias == "偏空" else ("偏多" if "偏多" in wyckoff.bias else "中性"),
        points=points,
        one_liner=one_liner,
    )


def _cis_speaker(
    ind: IndicatorSnapshot, wyckoff: WyckoffView, position: Position
) -> Opinion:
    """CIS（小手川隆）：顺势、只做规则内的、错就砍、对了才加。

    这里把 CIS 的公开操盘框架落成"带数字的条件清单"：
    顺势前提、入场触发、止损位、头寸规模、加仓规则、失效信号。
    每一条都能被第二天的行情证伪——不能证伪的规则不是规则。
    """
    ma20 = ind.ma.get(20, ind.close)
    ma60 = ind.ma.get(60, ind.close)
    ma20_dev = ind.ma_deviation.get(20, 0.0)
    atr = ind.atr or ind.close * 0.02
    pnl = position.floating_pnl(ind.close)

    trend_ok = ind.close > ma20 and ma20 > ma60
    stop_level = max(wyckoff.support, ind.close - atr * 2)
    risk_points = ind.close - stop_level
    first_add_value = position.planned_add_units * 0.25

    points = [
        f"趋势前提：现价 {ind.close:,.2f}，" + (
            f"在 MA20 {ma20:,.2f} 之上、且 MA20 高于 MA60，满足'只在多头排列里做多'的第一条。"
            if trend_ok
            else f"相对 MA20 偏离 {ma20_dev:+.1f}%，" + (
                "已站上 MA20 但 MA20 仍在 MA60 下方，只能算'跌势中的反抽'，不是多头趋势。"
                if ind.close > ma20
                else "仍在 MA20 之下，按我的规则这里不做多——逆势抄底是我亏钱最快的方式。"
            )
        ),
        f"入场触发：不是'到价就买'，而是等三个信号同向——① 收盘站上 MA20 {ma20:,.0f}；"
        f"② 当日量比 ≥ 1.2（现在 {ind.volume_ratio:.2f}）；③ 第二天不跌回均线下方。"
        "三条缺一条，我就继续等，市场不会因为我着急而改变方向。",
        f"止损：把止损放在 {stop_level:,.0f}（支撑 {wyckoff.support:,.0f} 与"
        f"现价减 2ATR 的 {ind.close - atr * 2:,.0f} 取高者），单笔风险 {risk_points:,.0f} 点、"
        f"约 {risk_points / ind.close * 100:.1f}%。跌破就走，不找理由。",
        f"头寸：ATR {atr:,.1f} 点（{ind.atr_pct:.1f}%）说明两天正常波动就能吃掉"
        f" {ind.atr_pct * 2:.1f}%，仓位必须按波动率配。第一笔试仓只投计划补仓量的 "
        f"{first_add_value * 100:.0f}%（约 {first_add_value:.2f} 份），亏了不加，对了才加。",
        f"为什么现在仍值得关注：{position.pnl_text(ind.close)}，" + (
            f"成本在 {position.resolve_cost(ind.close):,.0f}，"
            "这意味着上方任何反弹都会遇到解套盘抛压。"
            if position.has_cost_basis
            else "本标的还没设成本基准（按现价起算），所以下面只谈'新钱怎么建新仓'。"
        )
        + "所以我的做法是'用新钱在低位建新仓'，"
        "而不是'用新钱去救旧仓'——两者在账面上一样，在纪律上完全不同。",
    ]

    rules = [
        f"条件①（趋势）：收盘 > MA20（{ma20:,.0f}）且 MA20 > MA60（{ma60:,.0f}）→ 当前"
        + ("满足" if trend_ok else "不满足"),
        f"条件②（量能）：入场日量比 ≥ 1.2 → 当前 {ind.volume_ratio:.2f}，"
        + ("满足" if ind.volume_ratio >= 1.2 else "不满足"),
        f"条件③（确认）：站上 MA20 后 1—3 日回踩不破 {stop_level:,.0f} → 待盘中验证",
        f"止损位：{stop_level:,.0f}（跌破即离场，不设'再看一天'）",
        "加仓条件：浮盈 ≥ 1 倍初始风险（1R ≈ "
        f"{risk_points:,.0f} 点）后才加，且加仓量 ≤ 首笔的 50%",
        "禁止项：亏损单不加仓；不在 MA20 下方做多；不因'便宜'而提前满仓",
    ]

    one_liner = (
        "想补仓可以，但先把'跌破哪里就认错'写下来，否则补仓会变成补刀。"
    )
    return Opinion(
        persona="CIS（趋势交易）",
        framework="顺势 + 快速止损 + 让利润奔跑",
        stance="偏多" if trend_ok else ("中性" if ind.close > ma20 else "偏空"),
        points=points,
        one_liner=one_liner,
        rules=rules,
    )


def _li_daxiao_speaker(ind: IndicatorSnapshot, position: Position, name: str) -> Opinion:
    """李大霄派：长期、价值、分批、不追高。"""
    points = [
        f"当前价处于近 250 日的 {ind.percentile_long * 100:.0f}% 分位，距高点回撤 "
        f"{ind.drawdown_from_long_high:+.1f}%——只能说「价格在近三年低位」，"
        "不能据此断定「便宜」：估值要看 PE/PB/股息率，本程序没有接入这些数据。",
        f"你目前{position.pnl_text(ind.close)}，"
        + (
            "属于'账面难受但逻辑没坏'的状态，最忌讳的是在底部区域割肉。"
            if position.has_cost_basis
            else "本标的未设成本基准，那就从今天起算：分批建仓的每一笔都记下自己的成本。"
        ),
        "但低位不等于马上涨，用分批买入摊薄成本，比一次性抄底更符合人性。",
    ]
    one_liner = "低位分批、长期持有是对的；但要把'分批'当纪律，不是当情绪出口。"
    return Opinion(
        persona="李大霄（价值长持）",
        framework="低估值 + 长期持有 + 分批布局",
        stance="偏多" if ind.percentile_long < 0.5 else "中性",
        points=points,
        one_liner=one_liner,
    )


def _morgan_speaker(ind: IndicatorSnapshot, wyckoff: WyckoffView, market: str = "hk") -> Opinion:
    """大摩派（模拟）：盈利、估值、流动性三支箭。"""
    if market == "hk":
        liquidity = (
            "估值的分母端看流动性：港股对美元利率与南向资金极度敏感，"
            "这两项不改善，指数缺乏系统性抬估值的基础（本程序未接入利率/南向资金数据，仅作方向提示）。"
        )
        earnings = (
            f"分子端看权重股盈利：恒生科技以互联网平台为主，盈利修复取决于广告、电商与云的增长，"
        )
    else:
        liquidity = (
            "估值的分母端看流动性：A 股成长股对无风险利率与两融余额、ETF 申赎更敏感，"
            "增量资金不回来，指数只能靠存量博弈（本程序未接入利率/两融数据，仅作方向提示）。"
        )
        earnings = (
            f"分子端看权重股盈利：科创 100 以半导体、医疗器械、新材料为主，盈利弹性取决于"
            "国产替代订单与设备资本开支，"
        )
    points = [
        liquidity,
        earnings
        + f"当前指数距高点回撤 {ind.drawdown_from_long_high:+.1f}%，说明市场已把不少悲观预期打进价格——"
        "但「盈利修复」本身属于待验证的判断，不是本程序算出来的结论。",
        f"技术面上结构为「{wyckoff.phase}」，与基本面'预期已低、催化未到'的判断一致。",
    ]
    one_liner = "赔率在改善，胜率还没确认；适合左侧小步建仓，不适合右侧重仓追。"
    return Opinion(
        persona="大摩分析师（框架模拟）",
        framework="盈利预期 × 估值 × 流动性",
        stance="中性",
        points=points,
        one_liner=one_liner,
    )


def _goldman_speaker(ind: IndicatorSnapshot, wyckoff: WyckoffView) -> Opinion:
    """高盛派（模拟）：情景概率与赔率。"""
    low = ind.low_mid
    high = ind.high_mid
    points = [
        f"用 60 日箱体 {low:,.0f}—{high:,.0f} 划情景：向下破位则打开新一段下跌空间，"
        f"向上有效突破则需要放量确认。",
        f"按 ATR {ind.atr:.0f} 点估算，未来一个月的正常波动区间约 "
        f"{ind.close - ind.atr * 4:,.0f}—{ind.close + ind.atr * 4:,.0f}。",
        "关于情景权重：本程序没有概率模型（无基准率、无似然估计），"
        "所以不给百分比；只能说'没有新信息时，横盘是默认假设'，"
        "因此策略是低吸高不追，而不是追突破。三条路径的触发条件见下方情景表。",
    ]
    one_liner = "把资金分成几份，让概率替你决定加多少，而不是让情绪决定。"
    return Opinion(
        persona="高盛分析师（框架模拟）",
        framework="情景概率 + 风险回报比",
        stance="中性",
        points=points,
        one_liner=one_liner,
    )
