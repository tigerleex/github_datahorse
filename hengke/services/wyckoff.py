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
from ..models import Bar, IndicatorSnapshot, WyckoffView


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

    return WyckoffView(
        phase=phase,
        phase_detail=detail,
        evidence=evidence,
        support=support,
        resistance=resistance,
        bias=bias,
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
