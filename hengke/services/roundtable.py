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
) -> list[Opinion]:
    """生成五方发言。"""
    return [
        _wyckoff_speaker(ind, wyckoff, instrument_name),
        _cis_speaker(ind, wyckoff),
        _li_daxiao_speaker(ind, position, instrument_name),
        _morgan_speaker(ind, wyckoff),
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
    """威科夫派：只谈结构与量价，不谈估值。"""
    points = [
        f"当前结构判定为「{wyckoff.phase}」：{wyckoff.phase_detail}。",
        f"下方支撑 {wyckoff.support:,.2f}，上方阻力 {wyckoff.resistance:,.2f}，"
        f"价格处在 60 日箱体的 {ind.position_in_mid_range * 100:.0f}% 位置。",
        f"量比 {ind.volume_ratio:.2f}："
        + ("放量说明有资金参与，突破才可信。" if ind.volume_ratio >= 1.2 else "量能不济，任何反弹都要打折看待。"),
    ]
    one_liner = (
        "结构没走完之前，仓位只能试探，不能重锤。"
        if wyckoff.bias == "偏空"
        else "结构尚可，等回踩支撑不破再加，比追高安全。"
    )
    return Opinion(
        persona="威科夫（量价结构）",
        framework="吸筹—上涨—派发—下跌四阶段 + 量价配合",
        stance="偏空" if wyckoff.bias == "偏空" else ("偏多" if wyckoff.bias == "偏多" else "中性"),
        points=points,
        one_liner=one_liner,
    )


def _cis_speaker(ind: IndicatorSnapshot, wyckoff: WyckoffView) -> Opinion:
    """CIS（小手川隆）：趋势跟随、严格止损、不逆势摊平。"""
    ma20_dev = ind.ma_deviation.get(20, 0.0)
    points = [
        f"现价相对 MA20 偏离 {ma20_dev:+.1f}%，"
        + ("站在均线上方才具备做多前提。" if ma20_dev > 0 else "均线之下就是下跌趋势，做多属于逆势。"),
        f"ATR {ind.atr:.1f} 点（{ind.atr_pct:.1f}%），意味着两天正常波动就能吃掉 {ind.atr_pct * 2:.0f}%，"
        "仓位必须按这个波动率来配。",
        "我的规则很简单：亏损单不加仓，只加已经证明自己对的那一笔。",
    ]
    one_liner = (
        "想补仓可以，但先把'跌破哪里就认错'写下来，否则补仓会变成补刀。"
    )
    return Opinion(
        persona="CIS（趋势交易）",
        framework="顺势 + 快速止损 + 让利润奔跑",
        stance="偏空" if ma20_dev < 0 else "偏多",
        points=points,
        one_liner=one_liner,
    )


def _li_daxiao_speaker(ind: IndicatorSnapshot, position: Position, name: str) -> Opinion:
    """李大霄派：长期、价值、分批、不追高。"""
    pnl = position.floating_pnl(ind.close)
    points = [
        f"当前价处于近 250 日的 {ind.percentile_long * 100:.0f}% 分位，距高点回撤 "
        f"{ind.drawdown_from_long_high:+.1f}%——从三年维度看，这里是相对便宜的区域。",
        f"你目前浮亏 {pnl:+.1f}%，属于'账面难受但逻辑没坏'的状态，最忌讳的是在底部区域割肉。",
        "但便宜不等于马上涨，用分批买入摊薄成本，比一次性抄底更符合人性。",
    ]
    one_liner = "低位分批、长期持有是对的；但要把'分批'当纪律，不是当情绪出口。"
    return Opinion(
        persona="李大霄（价值长持）",
        framework="低估值 + 长期持有 + 分批布局",
        stance="偏多" if ind.percentile_long < 0.5 else "中性",
        points=points,
        one_liner=one_liner,
    )


def _morgan_speaker(ind: IndicatorSnapshot, wyckoff: WyckoffView) -> Opinion:
    """大摩派（模拟）：盈利、估值、流动性三支箭。"""
    points = [
        "估值的分母端看流动性：港股对美元利率与南向资金极度敏感，"
        "这两项不改善，指数缺乏系统性抬估值的基础。",
        f"分子端看权重股盈利：恒生科技以互联网平台为主，盈利修复取决于广告、电商与云的增长，"
        f"当前指数距高点回撤 {ind.drawdown_from_long_high:+.1f}%，说明市场已把不少悲观预期打进价格。",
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
        "我们倾向给'区间震荡'最高概率，因此策略应是低吸高不追，而不是追突破。",
    ]
    one_liner = "把资金分成几份，让概率替你决定加多少，而不是让情绪决定。"
    return Opinion(
        persona="高盛分析师（框架模拟）",
        framework="情景概率 + 风险回报比",
        stance="中性",
        points=points,
        one_liner=one_liner,
    )
