"""威科夫（Wyckoff）结构判定。

说明在前：威科夫原始方法是人工看量价图判断"谁在吸筹、谁在派发"，
无法用几行代码完全复现。这里的做法是把它**最核心的几条可量化线索**抽出来：

    ① 价格在箱体中的位置（高位/低位/中位）
    ② 箱体宽度（横盘越窄，越可能是蓄势或派发）
    ③ 量能变化（缩量 = 无人问津；放量 = 有大资金动作）
    ④ 是否出现"假破（Spring）"——跌破前低后迅速收回
    ⑤ 均线排列（多头/空头）

判定结果是"当前更像哪个阶段"，属于概率描述，不是事实断言。
每个结论都必须带证据（evidence），便于你复核。
"""

from __future__ import annotations

from .. import constants
from ..models import Bar, ChartMark, IndicatorSnapshot, WyckoffView
from .indicators import simple_moving_average

# 图上标记用的圈码，按时间顺序分配
_CIRCLED = "①②③④⑤⑥⑦⑧⑨"


def analyze_wyckoff(bars: list[Bar], ind: IndicatorSnapshot) -> WyckoffView:
    """输出阶段、证据、关键价位。"""
    close = ind.close
    ma20 = ind.ma.get(20) or close
    ma60 = ind.ma.get(60) or close
    above_ma20 = close > ma20
    above_ma60 = close > ma60
    volume_ratio = ind.volume_ratio

    spring = _detect_spring(bars)
    position = ind.position_in_mid_range
    range_width = ind.range_width_mid
    near_high = ind.drawdown_from_long_high > -8.0

    # ---- ① 假破回升：最强的短线信号，优先判定
    if spring:
        phase, detail = "吸筹（Spring 假破）", "跌破前低后被迅速买回，是典型的洗盘特征，但需要后续放量确认"
        evidence = [
            f"近期曾跌破 60 日低点 {ind.low_mid:.2f}，随后重新站上",
            f"当前收盘 {close:.2f}，位于 60 日箱体 {position * 100:.0f}% 位置",
            f"量比 {volume_ratio:.2f}（{_volume_word(volume_ratio)}）",
        ]
        bias = "偏多"

    # ---- ② 上升趋势
    elif above_ma20 and ma20 > ma60 * 1.005:
        phase, detail = "上升（Markup）", "价格在 20 日线之上且 20 日线上穿 60 日线，属于趋势跟随区间"
        evidence = [
            f"收盘 {close:.2f} 高于 MA20 {ma20:.2f}（{_pct(close, ma20)}）",
            f"MA20 高于 MA60 {ma60:.2f}，中期趋势向上",
            f"距 250 日高点 {ind.drawdown_from_long_high:+.1f}%",
        ]
        bias = "偏多"

    # ---- ③ 下降趋势
    elif not above_ma20 and not above_ma60 and position < 0.35:
        phase, detail = "下跌（Markdown）", "价格在两条均线下方且贴近箱体底部，属于空头掌控的下跌段"
        evidence = [
            f"收盘 {close:.2f} 低于 MA20 {ma20:.2f}（{_pct(close, ma20)}）",
            f"且低于 MA60 {ma60:.2f}，均线空头排列",
            f"处于 60 日箱体 {position * 100:.0f}% 低位，箱体宽度 {range_width:.1f}%",
        ]
        bias = "偏空"

    # ---- ④ 高位派发
    elif near_high and volume_ratio > 1.05 and abs(ind.last_5_returns[-1] if ind.last_5_returns else 0) < 3:
        phase, detail = "派发（Distribution）", "在高位放量但价格推不动，是有资金借利好卖出的常见形态"
        evidence = [
            f"距 250 日高点仅 {ind.drawdown_from_long_high:+.1f}%",
            f"量比 {volume_ratio:.2f}，明显高于常态",
            "近 5 日涨跌互现，价格未能创新高",
        ]
        bias = "偏空"

    # ---- ⑤ 窄幅横盘吸筹
    elif range_width < 15.0 and position < 0.75:
        phase, detail = "吸筹（Accumulation 横盘）", "箱体持续收窄、量能萎缩，通常意味着浮筹被慢慢消化"
        evidence = [
            f"60 日箱体宽度仅 {range_width:.1f}%，属于窄幅震荡",
            f"量比 {volume_ratio:.2f}（{_volume_word(volume_ratio)}）",
            f"收盘处于箱体 {position * 100:.0f}% 位置",
        ]
        bias = "中性偏多"

    # ---- ⑥ 其它情况
    else:
        phase, detail = "过渡（Transition）", "多空力量接近平衡，方向未选择，等待放量突破或跌破"
        evidence = [
            f"收盘 {close:.2f}，MA20 {ma20:.2f}（偏离 {_pct(close, ma20)}）",
            f"60 日箱体 {ind.low_mid:.2f} ~ {ind.high_mid:.2f}，当前处于 {position * 100:.0f}% 位置",
            f"量比 {volume_ratio:.2f}，未出现方向性放量",
        ]
        bias = "中性"

    support, resistance = _key_levels(close, ind, ma20)

    # ---- 图上的结构：箱体、标记点、逐条解读
    structure = _build_chart_structure(bars, ind, ma20, ma60, support, resistance)

    return WyckoffView(
        phase=phase,
        phase_detail=detail,
        evidence=evidence,
        support=support,
        resistance=resistance,
        bias=bias,
        range_upper=structure["range_upper"],
        range_lower=structure["range_lower"],
        range_start=structure["range_start"],
        range_end=structure["range_end"],
        marks=structure["marks"],
        chart_notes=structure["chart_notes"],
        volume_notes=structure["volume_notes"],
        action_implication=_action_implication(phase, bias, support, resistance, ind),
    )


# ---------------------------------------------------------------- 内部工具
def _detect_spring(bars: list[Bar]) -> bool:
    """近 10 个交易日内是否出现"破前低后收回"。"""
    if len(bars) < 70:
        return False
    for offset in range(1, 11):
        index = len(bars) - offset
        bar = bars[index]
        prior_lows = [b.low for b in bars[index - 60 : index]]
        if not prior_lows:
            continue
        prior_low = min(prior_lows)
        if bar.low < prior_low and bar.close > prior_low * 0.995:
            return True
    return False


def _key_levels(close: float, ind: IndicatorSnapshot, ma20: float) -> tuple[float, float]:
    """关键价位：支撑取"下方最近的一道"，阻力取"上方最近的一道"。"""
    support_candidates = [value for value in (ind.low_short, ind.low_mid, ma20) if value and value < close]
    resistance_candidates = [
        value for value in (ind.high_short, ind.high_mid, ma20) if value and value > close
    ]
    support = max(support_candidates) if support_candidates else ind.low_long
    resistance = min(resistance_candidates) if resistance_candidates else ind.high_long
    return support, resistance


def _volume_word(ratio: float) -> str:
    if ratio >= constants.VOLUME_EXPAND:
        return "放量"
    if ratio <= constants.VOLUME_SHRINK:
        return "缩量"
    return "量能平稳"


def _pct(value: float, base: float) -> str:
    if not base:
        return "—"
    return f"{(value - base) / base * 100:+.1f}%"


# ================================================================ 图上结构
def _build_chart_structure(
    bars: list[Bar],
    ind: IndicatorSnapshot,
    ma20: float,
    ma60: float,
    support: float,
    resistance: float,
) -> dict:
    """把"要画在图上、要解释给用户听"的东西一次性算好。

    图表不是装饰：每一根线、每一个圈码，都要能对应到一段可复核的价格事实。
    所以这里同时产出 ①几何数据（箱体/标记点）②文字解读（chart_notes/图例）。
    """
    window = min(constants.RANGE_MID, len(bars))
    recent = bars[-window:]
    range_upper = max(bar.high for bar in recent)
    range_lower = min(bar.low for bar in recent)

    closes = [bar.close for bar in bars]
    ma20_series = simple_moving_average(closes, 20)

    low_index = min(range(len(bars) - window, len(bars)), key=lambda i: bars[i].low)
    high_index = max(range(len(bars) - window, len(bars)), key=lambda i: bars[i].high)

    # ---- 候选标记点：(索引, kind, 短标签, 图例说明)
    candidates: list[tuple[int, str, str, str]] = [
        (
            low_index,
            "low",
            f"区间低点 {bars[low_index].low:,.0f}",
            f"{bars[low_index].low:,.2f} 是 {window} 日最低点。"
            "这条水平线是'这一段箱体还算不算数'的分水岭：跌破且不收回，说明吸筹假设失败。",
        ),
        (
            high_index,
            "high",
            f"区间高点 {bars[high_index].high:,.0f}",
            f"{bars[high_index].high:,.2f} 是 {window} 日最高。"
            "站上它才算真正突破箱体，站不上就只是箱体里的一次反弹。",
        ),
    ]

    spring_index = _find_spring_bar(bars)
    if spring_index is not None:
        spring_bar = bars[spring_index]
        candidates.append(
            (
                spring_index,
                "spring",
                f"假破(Spring) {spring_bar.low:,.0f}",
                f"盘中最低 {spring_bar.low:,.2f} 跌破了此前 60 日低点，"
                f"但收盘拉回 {spring_bar.close:,.2f}——这就是威科夫说的 Spring："
                "制造恐慌把人洗出去，自己接货。判断真假的关键是随后 1—3 天有没有量能跟上。",
            )
        )

    breakout_index = _find_ma20_breakout(bars, ma20_series, start=low_index + 1)
    if breakout_index is not None:
        bar = bars[breakout_index]
        candidates.append(
            (
                breakout_index,
                "breakout",
                f"站上MA20 {bar.close:,.0f}",
                f"收盘 {bar.close:,.2f}，是箱体低点之后第一次收在 MA20 上方，"
                "属于 Markup（上涨段）的起点候选。注意：单日站上不等于有效，"
                "要看到回踩不破 + 量能配合，才能把它当支撑用。",
            )
        )

    candidates.append(
        (
            len(bars) - 1,
            "now",
            f"现价 {ind.close:,.0f}",
            f"收 {ind.close:,.2f}（{ind.pct_chg:+.2f}%），"
            f"量比 {ind.volume_ratio:.2f}。当前这根 K 线决定'结构确认还是继续等'。",
        )
    )

    # 按时间排序后编号① ② ③…，让"图上的圈码"和"下面的图例"严格对齐
    candidates.sort(key=lambda item: item[0])
    marks: list[ChartMark] = []
    for order, (index, kind, short, note) in enumerate(candidates):
        if order >= len(_CIRCLED):
            break
        marks.append(
            ChartMark(
                date=bars[index].date,
                price=bars[index].low if kind in ("low", "spring") else (
                    bars[index].high if kind == "high" else bars[index].close
                ),
                label=f"{_CIRCLED[order]} {short}",
                kind=kind,
                note=note,
            )
        )

    chart_notes = [
        f"矩形框 = 近 {window} 个交易日箱体：上沿 {range_upper:,.2f}、下沿 {range_lower:,.2f}，"
        f"宽度 {(range_upper - range_lower) / range_lower * 100:.1f}%。价格在框内运行说明多空都没赢，"
        "框沿被有效突破/跌破才是方向选择。",
        f"蓝线 MA20 = {ma20:,.2f}（短线多空分界），橙线 MA60 = {ma60:,.2f}（中期趋势）。"
        + (
            "MA20 已在 MA60 上方，属多头排列，回踩 MA20 是标准的低吸位。"
            if ma20 > ma60
            else "MA20 仍在 MA60 下方，属空头排列：任何反弹先按'反抽'对待，不是'反转'。"
        ),
        f"绿色虚线 = 支撑 {support:,.2f}（下方最近一道），红色虚线 = 阻力 {resistance:,.2f}（上方最近一道）。"
        "这两条线取'最近的关口'，不是绝对底和顶；收盘站上阻力且放量 = 向上选择方向，"
        "跌破支撑且第二天收不回 = 向下打开空间。",
    ]

    return {
        "range_upper": range_upper,
        "range_lower": range_lower,
        "range_start": recent[0].date,
        "range_end": recent[-1].date,
        "marks": marks,
        "chart_notes": chart_notes,
        "volume_notes": _volume_notes(bars, ind, window),
    }


def _find_spring_bar(bars: list[Bar]) -> int | None:
    """近 20 个交易日内"破前低又收回"的那根 K 线（取最后一根）。"""
    if len(bars) < 70:
        return None
    found: int | None = None
    for offset in range(1, 21):
        index = len(bars) - offset
        prior_lows = [bar.low for bar in bars[index - 60 : index]]
        if not prior_lows:
            continue
        prior_low = min(prior_lows)
        if bars[index].low < prior_low and bars[index].close > prior_low * 0.995:
            found = index
    return found


def _find_ma20_breakout(bars: list[Bar], ma20_series: list[float | None], start: int) -> int | None:
    """从某个位置往后，第一次"收盘从 MA20 下方翻到上方"的那根。"""
    for index in range(max(start, 1), len(bars)):
        current = ma20_series[index]
        previous = ma20_series[index - 1]
        if current is None or previous is None:
            continue
        if bars[index].close > current and bars[index - 1].close <= previous:
            return index
    return None


def _volume_notes(bars: list[Bar], ind: IndicatorSnapshot, window: int) -> list[str]:
    """量能侧的三条事实：量比、涨跌日量能对比、区间最大量日。"""
    recent = bars[-window:]
    ups = [bar.turnover_raw for bar in recent if bar.pct_chg > 0]
    downs = [bar.turnover_raw for bar in recent if bar.pct_chg < 0]
    notes = [
        f"量比 {ind.volume_ratio:.2f}（近 5 日均量 ÷ 近 20 日均量）：小于 0.8 是缩量、大于 1.3 是放量，"
        f"当前属于「{_volume_word(ind.volume_ratio)}」。"
        "威科夫只认一种突破：放量突破；缩量突破大概率是假动作。",
    ]

    if ups and downs:
        up_avg = sum(ups) / len(ups)
        down_avg = sum(downs) / len(downs)
        ratio = up_avg / down_avg if down_avg else 0
        tone = (
            "涨的时候量更大，说明买方更积极，是吸筹的特征之一。"
            if ratio > 1.1
            else "跌的时候量更大，说明卖方占上风，吸筹还没完成。"
            if ratio < 0.9
            else "涨跌量能相当，多空势均力敌，方向仍未选。"
        )
        notes.append(
            f"近 {window} 日：上涨日均量是下跌日的 {ratio:.2f} 倍（{len(ups)} 个上涨日 / {len(downs)} 个下跌日）。{tone}"
        )

    biggest = max(recent, key=lambda bar: bar.turnover_raw)
    notes.append(
        f"区间最大量出现在 {biggest.date}（当日 {biggest.pct_chg:+.2f}%）。"
        + (
            "放量上涨且收在高位，通常是有资金在收筹码。"
            if biggest.pct_chg > 0
            else "放量下跌，说明当天有集中抛售，那个价位上方会成为后续的压力区。"
        )
    )
    return notes


def _action_implication(
    phase: str,
    bias: str,
    support: float,
    resistance: float,
    ind: IndicatorSnapshot,
) -> str:
    """把结构翻译成一句"所以该怎么动手"的话。"""
    if bias == "偏空":
        return (
            f"结构含义：目前是「{phase}」，不是抄底区而是下跌段。要等三个条件同时出现才谈得上动手："
            f"① 收盘不再创新低 ② 放量站上 MA20（{ind.ma.get(20, 0):,.0f}）③ 回踩不破 {support:,.0f}。"
            "三条不齐，加仓就是逆势摊平，越加越重。"
        )
    if bias in ("偏多", "中性偏多"):
        return (
            f"结构含义：目前是「{phase}」，属于可以小步加的区域。"
            f"标准的加仓路径是：回踩 {support:,.0f} 附近不破、且量能不萎缩时加第一笔；"
            f"放量站上 {resistance:,.0f} 后回踩确认再加第二笔。追高买在 {resistance:,.0f} 上方，"
            "等于把止损位放到很远的地方，不划算。"
        )
    return (
        f"结构含义：目前是「{phase}」，多空僵持。上方 {resistance:,.0f} 放量站上才算突破，"
        f"下方 {support:,.0f} 不破就还是箱体。突破前加仓属于'预判'，突破后回踩再加属于'确认'——"
        "以你三年以上的持有周期，选后者更省心。"
    )
