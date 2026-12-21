"""威科夫事件识别：把"威科夫方法"翻译成可计算的量价条件。

为什么单独一个模块
------------------
威科夫原著的判定对象不是均线，而是**事件序列**：

    吸筹：PS(初步支撑) → SC(抛售高潮) → AR(自动反弹) → ST(二次测试)
          → Spring/Shakeout(弹簧/震仓) → Test(缩量测试) → SOS(强势信号) → LPS(最后支撑)

    派发：PSY(初步供应) → BC(买入高潮) → AR → ST → UT/UTAD(上冲回落)
          → SOW(弱势信号) → LPSY(最后供应点)

每个事件都由三件事定义：**位置**（在区间的高/低/中）、**量能**（相对 20 日均量）、
**收盘位置**（收在当日 K 线的上沿还是下沿，代表谁赢了当天的争夺）。
所以这里全部用日线 OHLCV 计算，不引入任何均线。

程序只做"客观可复核"的部分：能被量价条件明确识别的才叫事件；
识别不到的写进 missing_events，交给报告的"下一步看什么"，而不是硬编一个结论。

v4 的两处结构性改动
------------------
1. **补全词汇表**：吸筹侧的 PS、派发侧的 PSY/BC/UT/UTAD/LPSY 与 Phase E。
   没有 BC/UT 就无法解释"SOW 之前发生了什么"，SOW 会显得像凭空出现的下跌。
2. **收紧判据**（每条都对应一条 v4 审核意见，见 constants 里的注释）：
   SC 要"高潮量或收在最低 25%"、AR 要 3—7 根且收复 50%、ST 必须比 SC 缩量、
   Spring 必须缩量、Test 改看收盘位置而非阴阳、SOS 要收在当日上沿。

方向怎么定：**只比较最近的结构锚点**（最后一个 SC 与最后一个 BC 谁更晚）。
更晚的是当前结构，更早的那一个作为"前情"记进事件表，不参与区间计算。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .. import constants
from ..models import Bar, WyckoffEvent


@dataclass
class WyckoffScan:
    """一次扫描的全部产出。视图层只读它，不再自己判断。"""

    events: list[WyckoffEvent] = field(default_factory=list)
    tr_high: float = 0.0             # 交易区间上沿（通常 = AR 高点）
    tr_low: float = 0.0              # 交易区间下沿（通常 = SC 低点）
    tr_start: str = ""
    tr_end: str = ""
    phase_code: str = ""             # Phase A / B / C / D / E
    phase_label: str = ""            # 给读者看的阶段名
    detail: str = ""                 # 一句话讲清"现在走到序列的哪一步"
    bias: str = "中性"
    support: float = 0.0
    resistance: float = 0.0
    missing: list[str] = field(default_factory=list)
    next_watch: list[str] = field(default_factory=list)
    volume_facts: list[str] = field(default_factory=list)


# ================================================================ 对外主函数
def scan(bars: list[Bar], *, excluded_turnover_dates: set[str] | None = None) -> WyckoffScan:
    """对外入口：先判断"当前结构是吸筹还是派发"，再交给对应扫描器。

    ``excluded_turnover_dates``：成交额被判定为异常的日期。这些日子的量能不可信，
    不能拿来触发 SC / Test / SOS（一条脏成交额足以伪造一次"放量高潮"）。

    怎么判断吸筹还是派发
    --------------------
    只比较最近的结构锚点：最后一个 SC（抛售高潮）与最后一个 BC（买入高潮）谁更晚。
    更晚的那个定义当前结构，更早的作为"前情"记进事件表、不参与区间计算。
    不用"最近是涨还是跌"来判断：涨跌是结果，SC/BC 才是结构的分界点，
    按涨跌分会把"下跌途中的反抽"误当成吸筹开始。
    """
    if len(bars) < 40:
        return WyckoffScan(
            phase_code="数据不足",
            phase_label="数据不足",
            detail="日线数量不足，无法做威科夫结构判定。",
        )

    volumes = relative_volume(bars, excluded_dates=excluded_turnover_dates)
    window_start = max(0, len(bars) - constants.WYCKOFF_WINDOW)
    sc_index = _find_selling_climax(bars, volumes, window_start)
    bc_index = _find_buying_climax(bars, volumes, window_start)

    # BC 必须"回得去"才算派发：买入高潮之后要有一段像样的回落（AR），
    # 否则那只是一次普通的新高——上涨途中天天有新高，把每根都当买入高潮，
    # 结果就是整段上升趋势被判成"派发"。判据与 AR 镜像：回落要占
    # "进入高潮前那一段涨幅"的一定比例。
    bc_confirmed = False
    if bc_index is not None:
        reaction_index = _find_reaction_low(bars, bc_index)
        if reaction_index is not None:
            prior = bars[max(0, bc_index - constants.WYCKOFF_AR_REF_BARS) : bc_index]
            prior_low = min((bar.low for bar in prior), default=bars[bc_index].low)
            advance = max(bars[bc_index].high - prior_low, 0.0)
            drop = bars[bc_index].high - bars[reaction_index].low
            bc_confirmed = advance > 0 and drop >= advance * constants.WYCKOFF_BC_RETRACE

    if bc_confirmed and (sc_index is None or bc_index > sc_index):
        return _scan_distribution(bars, volumes, bc_index, window_start)
    return _scan_accumulation(bars, volumes, sc_index, window_start, bc_index)


def _scan_accumulation(
    bars: list[Bar],
    volumes: list[float],
    sc_index: int | None,
    window_start: int,
    bc_index: int | None = None,
) -> WyckoffScan:
    """吸筹侧扫描：PS → SC → AR → ST → Spring/Test → SOS → LPS（→ Phase E）。"""
    scan_result = WyckoffScan()

    # ---------------- ① 抛售高潮 SC：创新低 + 大跌 + 高潮量
    if sc_index is None:
        # 没有 SC 不等于"没有结构可讲"：如果已经出现放量破位的 SOW，
        # 现在处在派发结束后的 Markdown 段，这本身就是**偏空**结论。
        # 旧版在这里直接 return Phase A，导致"只有 SOW、没有 SC"的偏空路径永远不可达。
        sow_index = _find_sow(bars, volumes, None)
        if sow_index is not None:
            scan_result.events.append(_build_sow_event(bars, volumes, sow_index))
            scan_result.tr_low = min(bar.low for bar in bars[-constants.RANGE_MID:])
            scan_result.tr_high = max(bar.high for bar in bars[-constants.RANGE_MID:])
            scan_result.tr_start = bars[-constants.RANGE_MID].date
            scan_result.tr_end = bars[-1].date
            _attach_confirm_dates(scan_result.events, bars)
            _classify_phase(scan_result, bars, volumes, None, None, None, None, None)
            scan_result.support, scan_result.resistance = _support_resistance(
                bars, _tradable_events(scan_result.events), scan_result.tr_low, scan_result.tr_high
            )
            scan_result.volume_facts = _volume_facts(bars, volumes, constants.RANGE_MID)
            _finalize_guidance(
                scan_result,
                volumes,
                sos_index=None,
                lps_index=None,
                spring_index=None,
                st_index=None,
                phase_e_index=None,
            )
            return scan_result

        scan_result.phase_code = "Phase A"
        scan_result.phase_label = "下跌（尚未出现抛售高潮）"
        scan_result.detail = "窗口内没有出现'大跌 + 放量 + 创新低'的抛售高潮，趋势仍在下跌段。"
        scan_result.missing = ["SC（抛售高潮）：放量大跌并创出阶段新低"]
        scan_result.next_watch = ["等一根放量长下影或放量大阴线，且次日不再创新低"]
        scan_result.tr_low = min(bar.low for bar in bars[-constants.RANGE_MID:])
        scan_result.tr_high = max(bar.high for bar in bars[-constants.RANGE_MID:])
        scan_result.support, scan_result.resistance = scan_result.tr_low, scan_result.tr_high
        scan_result.volume_facts = _volume_facts(bars, volumes, constants.RANGE_MID)
        return scan_result

    sc_bar = bars[sc_index]

    # ---------------- ⓪ PS（初步支撑）：SC 之前的第一次放量接货
    # 它不代表底部，只代表"卖方第一次遇到像样的买盘"。
    # 没有 PS 直接 SC 也成立（恐慌可以突然发生），所以它是加分项，不是前置条件。
    ps_index = _find_preliminary_support(bars, volumes, sc_index, window_start)
    if ps_index is not None:
        ps_bar = bars[ps_index]
        scan_result.events.append(
            WyckoffEvent(
                code="PS",
                name="初步支撑",
                date=ps_bar.date,
                price=ps_bar.low,
                volume_ratio=round(volumes[ps_index], 2),
                phase="Phase A",
                status="已成立",
                meaning=(
                    f"下跌途中第一次出现放量接货：当日跌 {ps_bar.pct_chg:.2f}%、"
                    f"量能 {volumes[ps_index]:.2f} 倍，最低 {ps_bar.low:,.2f}。"
                    "它还不是底——只是卖方第一次遇到能吃掉筹码的买盘。"
                ),
                observation="PS 之后往往还有一次更狠的下跌（SC）；若 PS 直接被跌破且无量，说明那只是中继。",
            )
        )

    scan_result.events.append(
        WyckoffEvent(
            code="SC",
            name="抛售高潮",
            date=sc_bar.date,
            price=sc_bar.low,
            volume_ratio=round(volumes[sc_index], 2),
            phase="Phase A",
            status="已成立",
            meaning=(
                f"当日跌 {sc_bar.pct_chg:.2f}%，创出阶段新低 {sc_bar.low:,.2f}，"
                f"量能是 20 日均量的 {volumes[sc_index]:.2f} 倍、"
                f"收盘落在当日 K 线 {close_position(sc_bar) * 100:.0f}% 位置。"
                "恐慌盘在这里被一次性倒出，是做市商/大资金愿意接货的位置。"
            ),
            observation="SC 只说明'卖方一次性释放'，不代表立刻上涨；要看后面能不能走出 AR 和 ST。",
        )
    )

    # ---------------- ② 自动反弹 AR：SC 之后 3—7 根内、收复前期跌幅一半的那个高点
    ar_index = _find_automatic_rally(bars, sc_index)
    tr_low = sc_bar.low
    tr_high = bars[ar_index].high if ar_index is not None else max(
        bar.high for bar in bars[sc_index:]
    )
    if ar_index is None:
        scan_result.missing.append(
            "AR（自动反弹）：SC 之后 "
            f"{constants.WYCKOFF_AR_MIN_BARS}—{constants.WYCKOFF_AR_MAX_BARS} 根内没有出现"
            f"收复前期跌幅 {constants.WYCKOFF_AR_RETRACE * 100:.0f}% 的反弹，区间上沿暂时只能取 SC 之后的最高价"
        )
    if ar_index is not None:
        ar_bar = bars[ar_index]
        scan_result.events.append(
            WyckoffEvent(
                code="AR",
                name="自动反弹",
                date=ar_bar.date,
                price=ar_bar.high,
                volume_ratio=round(volumes[ar_index], 2),
                phase="Phase A",
                status="已成立",
                meaning=(
                    f"SC 之后 {ar_index - sc_index} 根内买盘把价格推回 {ar_bar.high:,.2f}"
                    f"（较 SC 低点 +{(ar_bar.high / tr_low - 1) * 100:.1f}%，"
                    f"收复前期跌幅的 {(ar_bar.high - tr_low) / max(1e-9, _prior_high_before_sc(bars, sc_index) - tr_low) * 100:.0f}%）。"
                    "AR 的意义是「划出交易区间的上沿」：此后价格在这个框里来回，就是吸筹/派发的战场。"
                ),
                observation="AR 高点被放量收复 = SOS；反复冲不过 = 区间上沿有效。",
            )
        )

    # ---------------- ③ 二次测试 ST：回到 SC 附近，看供应是否还在
    # v4：ST 必须比 SC 缩量。放量回踩说明供应还在，那根 K 线照样标出来，
    # 但状态写"已失效（放量回踩）"，不再充当支撑——旧版这里只改文案、不改结论，
    # 于是"测试不算干净"的 ST 仍然被当成止损位，等于用一句免责声明替代了判断。
    st_index = _find_secondary_test(bars, volumes, sc_index, ar_index, tr_low)
    st_valid = False
    if st_index is not None:
        st_bar = bars[st_index]
        st_volume = volumes[st_index]
        st_valid = st_volume < volumes[sc_index] * constants.WYCKOFF_ST_VOLUME
        scan_result.events.append(
            WyckoffEvent(
                code="ST",
                name="二次测试",
                date=st_bar.date,
                price=st_bar.low,
                volume_ratio=round(st_volume, 2),
                phase="Phase B",
                status="已成立" if st_valid else "已失效（放量回踩）",
                meaning=(
                    f"价格回踩到 {st_bar.low:,.2f}（SC 低点上方 {(st_bar.low / tr_low - 1) * 100:.1f}%），"
                    f"量能 {st_volume:.2f} 倍"
                    + (f"，小于 SC 当日的 {volumes[sc_index]:.2f} 倍——供应在减少，是健康测试。"
                       if st_valid
                       else f"，反而大于 SC 当日的 {volumes[sc_index]:.2f} 倍——"
                            "说明这个价位还有人在卖，按 v4 判据不计为有效二次测试，也不作支撑。")
                ),
                observation=(
                    "ST 之后缩量、低点抬高，才算吸筹的确认。"
                    if st_valid
                    else "这根回踩只说明供应未枯竭；要等下一次缩量回踩，或直接看 Spring/Test。"
                ),
            )
        )

    # ---------------- ④ Spring / 震仓：跌破区间下沿又当天收回
    spring_index = _find_spring(bars, volumes, sc_index, st_index, tr_low)
    if spring_index is not None:
        spring_bar = bars[spring_index]
        scan_result.events.append(
            WyckoffEvent(
                code="Spring",
                name="弹簧（假破）",
                date=spring_bar.date,
                price=spring_bar.low,
                volume_ratio=round(volumes[spring_index], 2),
                phase="Phase C",
                status="已成立",
                meaning=(
                    f"盘中最低 {spring_bar.low:,.2f} 跌破前低，收盘又拉回 {spring_bar.close:,.2f}。"
                    "这是威科夫最经典的洗盘动作：把止损盘扫掉，再低价接回来。"
                ),
                observation="Spring 需要 1—3 天内的缩量 Test 确认，否则可能是真破位。",
            )
        )

    # ---------------- ⑤ 缩量测试 Test / No Supply
    test_index = _find_test(bars, volumes, tr_low, max(sc_index, st_index or sc_index, spring_index or 0))
    if test_index is not None:
        test_bar = bars[test_index]
        scan_result.events.append(
            WyckoffEvent(
                code="Test",
                name="缩量测试",
                date=test_bar.date,
                price=test_bar.low,
                volume_ratio=round(volumes[test_index], 2),
                phase="Phase C",
                status="已成立",
                meaning=(
                    f"回踩到 {test_bar.low:,.2f}，量能只有 {volumes[test_index]:.2f} 倍——"
                    "想卖的人基本卖完了（No Supply）。这是吸筹区间里最值钱的信号之一。"
                ),
                observation="Test 之后应当出现放量上攻（SOS），否则说明买方还没准备好。",
            )
        )

    # ---------------- ⑥ 强势信号 SOS：放量收复 AR 高点
    sos_index, sos_pending = _find_sos(bars, volumes, ar_index, tr_high, start=sc_index)
    if sos_index is not None:
        sos_bar = bars[sos_index]
        scan_result.events.append(
            WyckoffEvent(
                code="SOS",
                name="强势信号",
                date=sos_bar.date,
                price=sos_bar.close,
                volume_ratio=round(volumes[sos_index], 2),
                phase="Phase D",
                status="已成立",
                meaning=(
                    f"收盘 {sos_bar.close:,.2f} 放量站上区间上沿 {tr_high:,.2f}（量能 {volumes[sos_index]:.2f} 倍），"
                    "说明买方已经能吃下上沿所有的卖单，吸筹进入 Phase D。"
                ),
                observation="SOS 之后第一次缩量回踩不破上沿，就是 LPS（最后支撑点），那是第二笔加仓位。",
            )
        )
    elif sos_pending:
        last = bars[-1]
        scan_result.events.append(
            WyckoffEvent(
                code="SOS",
                name="强势信号（待确认）",
                date=last.date,
                price=last.close,
                volume_ratio=round(volumes[-1], 2),
                phase="Phase D",
                status="待确认",
                meaning=(
                    f"收盘 {last.close:,.2f} 已到区间上沿 {tr_high:,.2f} 下方 "
                    f"{(1 - last.close / tr_high) * 100:.1f}%，但还没站上去、量能也只有 "
                    f"{volumes[-1]:.2f} 倍，属于'临门一脚'。"
                ),
                observation=f"需要一根收盘 > {tr_high:,.2f} 且量比 ≥ {constants.WYCKOFF_SOS_VOLUME:.1f} 的 K 线。",
            )
        )

    # ---------------- ⑦ LPS：SOS 后缩量回踩不破上沿
    lps_index = _find_lps(bars, volumes, sos_index, tr_high)
    if lps_index is not None:
        lps_bar = bars[lps_index]
        scan_result.events.append(
            WyckoffEvent(
                code="LPS",
                name="最后支撑点",
                date=lps_bar.date,
                price=lps_bar.low,
                volume_ratio=round(volumes[lps_index], 2),
                phase="Phase D",
                status="已成立",
                meaning=(
                    f"回踩 {lps_bar.low:,.2f} 不破上沿 {tr_high:,.2f}，量能缩到 {volumes[lps_index]:.2f} 倍。"
                    "原来在上沿卖的人已经卖完，这里成为新的支撑。"
                ),
                observation="LPS 之后若继续放量新高，进入 Phase E（趋势段）。",
            )
        )

    # ---------------- ⑧ 上一段的弱势信号 SOW（解释"为什么会跌到这里"）
    sow_index = _find_sow(bars, volumes, sc_index)
    if sow_index is not None:
        scan_result.events.append(_build_sow_event(bars, volumes, sow_index))

    # ---------------- ⑨ 前情 BC：SOW 之前那一轮上涨的买入高潮
    # 只作背景，不参与本段区间计算。没有它，"上一段为什么是派发"就只能靠叙述。
    if bc_index is not None and bc_index < sc_index:
        bc_bar = bars[bc_index]
        scan_result.events.append(
            WyckoffEvent(
                code="BC",
                name="买入高潮（前情）",
                date=bc_bar.date,
                price=bc_bar.high,
                volume_ratio=round(volumes[bc_index], 2),
                phase="上一段派发",
                status="已成立",
                meaning=(
                    f"上一轮上涨的末端：当日涨 {bc_bar.pct_chg:.2f}%，最高 {bc_bar.high:,.2f}，"
                    f"量能 {volumes[bc_index]:.2f} 倍。"
                    "这一段的高点后来成为派发区间的上沿，也是本轮下跌的起点。"
                ),
                observation="BC 之后若出现 UT/UTAD 和 SOW，才构成完整的派发链条；本段只记为前情。",
            )
        )

    # ---------------- ⑩ Phase E：LPS 之后连续创新高，趋势段展开
    phase_e_index = _find_phase_e_start(bars, lps_index, tr_high)
    if phase_e_index is not None:
        phase_e_bar = bars[phase_e_index]
        scan_result.events.append(
            WyckoffEvent(
                code="Phase E",
                name="趋势段",
                date=phase_e_bar.date,
                price=phase_e_bar.close,
                volume_ratio=round(volumes[phase_e_index], 2),
                phase="Phase E",
                status="已成立",
                meaning=(
                    f"LPS 之后第 {phase_e_index - (lps_index or phase_e_index)} 根起，价格连续 "
                    f"{constants.WYCKOFF_PHASE_E_NEW_HIGHS} 次收在 {tr_high:,.2f} 上方，"
                    "吸筹的'原因'已经转化为'结果'，进入趋势段。"
                ),
                observation="Phase E 里回踩不破前高就是持有依据；跌破 LPS 低点则趋势段结束。",
            )
        )

    # ---------------- 排序、补全区间与阶段
    # 顺序很关键：**先**判定结构是否失效（会把 ST/Test/LPS 标成"已失效"），
    # **再**挑支撑位。旧版先算支撑，导致已经作废的 ST 低点还被当成止损参照。
    scan_result.events.sort(key=lambda event: event.date)
    _attach_confirm_dates(scan_result.events, bars)
    scan_result.tr_low = tr_low
    scan_result.tr_high = tr_high
    scan_result.tr_start = sc_bar.date
    scan_result.tr_end = bars[-1].date
    _classify_phase(
        scan_result,
        bars,
        volumes,
        sos_index,
        lps_index,
        st_index if st_valid else None,
        test_index,
        spring_index,
        phase_e_index,
        sos_pending,
        sc_index,
    )
    scan_result.support, scan_result.resistance = _support_resistance(
        bars, _tradable_events(scan_result.events), tr_low, tr_high
    )
    scan_result.volume_facts = _volume_facts(bars, volumes, constants.RANGE_MID)
    _finalize_guidance(
        scan_result,
        volumes,
        sos_index=sos_index,
        lps_index=lps_index,
        spring_index=spring_index,
        st_index=st_index if st_valid else None,
        phase_e_index=phase_e_index,
    )
    return scan_result


def _build_sow_event(bars: list[Bar], volumes: list[float], sow_index: int) -> WyckoffEvent:
    """构造 SOW 事件（两条路径共用：有 SC 的"前情回顾"、无 SC 的 Markdown 判定）。"""
    sow_bar = bars[sow_index]
    prior = bars[max(0, sow_index - constants.RANGE_SHORT) : sow_index]
    prior_low = min((item.low for item in prior), default=sow_bar.low)
    return WyckoffEvent(
        code="SOW",
        name="弱势信号",
        date=sow_bar.date,
        price=sow_bar.close,
        volume_ratio=round(volumes[sow_index], 2),
        phase="下跌段",
        status="已成立",
        meaning=(
            f"当日跌 {sow_bar.pct_chg:.2f}%、量能是 20 日均量的 {volumes[sow_index]:.2f} 倍，"
            f"收盘 {sow_bar.close:,.2f} 跌穿了前一段横盘箱体的下沿 {prior_low:,.2f}，"
            f"且收在当日 K 线 {close_position(sow_bar) * 100:.0f}% 的低位。"
            "这是上一段区间（派发）结束、进入 Markdown 的标志：支撑变成了压力。"
        ),
        observation="SOW 之后直到 SC 出现之前，都只能算下跌段，不构成买点。",
    )


def _tradable_events(events: list[WyckoffEvent]) -> list[WyckoffEvent]:
    """还站得住的事件：已失效的不再参与支撑/阻力计算。"""
    return [event for event in events if not event.is_invalidated]


# ================================================================ 量能工具
def _attach_confirm_dates(events: list[WyckoffEvent], bars: list[Bar]) -> None:
    """给每个事件补"确认日"= 事件当日的次一交易日。

    威科夫事件都是收盘后才能判断的（SC 要看当天跌幅+量能，SOS 要看收盘是否站上上沿），
    所以信号最早只能"第二天"使用。最后一根 K 线上的事件没有次日，confirm_date 留空，
    由调用方视为"尚未可交易"。
    """
    date_to_index = {bar.date: index for index, bar in enumerate(bars)}
    for event in events:
        index = date_to_index.get(event.date)
        if index is None or index + 1 >= len(bars):
            event.confirm_date = ""
            continue
        event.confirm_date = bars[index + 1].date


def relative_volume(
    bars: list[Bar],
    window: int = constants.VOLUME_SLOW,
    *,
    excluded_dates: set[str] | None = None,
) -> list[float]:
    """每根 K 线的量 ÷ 此前 window 日均量（含当日），1.0 = 与常态持平。

    这是威科夫"努力（成交量）与结果（价格位移）"比较的基准尺，
    比绝对成交额可靠：不同标的、不同时期的量级都能放在同一把尺子上比。

    ``excluded_dates`` 里的日子（成交额异常）既不计入均量，自身也返回 1.0
    （= "这一天量能无信息"），避免一条脏数据伪造出 SC/SOS。
    """
    excluded = excluded_dates or set()
    values: list[float] = []
    for index, bar in enumerate(bars):
        start = max(0, index - window + 1)
        usable = [
            item.turnover_raw
            for item in bars[start : index + 1]
            if item.date not in excluded
        ]
        average = sum(usable) / len(usable) if usable else 0.0
        if bar.date in excluded or not average:
            values.append(1.0)
            continue
        values.append(bar.turnover_raw / average)
    return values


def close_position(bar: Bar) -> float:
    """收盘在当日 K 线中的位置：0 = 收在最低，1 = 收在最高。

    威科夫判断"谁赢了当天"靠这个，而不是靠收盘价本身。
    """
    span = bar.high - bar.low
    if span <= 0:
        return 0.5
    return (bar.close - bar.low) / span


# ================================================================ 事件识别
def _find_selling_climax(bars: list[Bar], volumes: list[float], start: int) -> int | None:
    """SC：跌幅够大 + 创 60 日新低 + **高潮量或收在当日最低 25%**。

    v4 收紧的原因：旧条件只要"不缩量（≥1.0）"就算抛售高潮，
    于是一根普通的缩量新低阴线（量 1.05、收盘在中位）也能标成 SC。
    高潮的本质是"恐慌一次性释放"，它要么有巨量，要么收在最低——
    两样都没有的下跌，只是下跌。
    """
    found: int | None = None
    for index in range(max(start, constants.RANGE_MID), len(bars)):
        bar = bars[index]
        prior_lows = [item.low for item in bars[index - constants.RANGE_MID : index]]
        if not prior_lows:
            continue
        makes_new_low = bar.low <= min(prior_lows)
        climax_volume = volumes[index] >= constants.WYCKOFF_SC_VOLUME_STRICT
        climax_close = close_position(bar) <= constants.WYCKOFF_SC_CLOSE_POSITION
        if (
            makes_new_low
            and bar.pct_chg <= constants.WYCKOFF_SC_DROP_PCT
            and volumes[index] >= constants.WYCKOFF_SC_VOLUME
            and (climax_volume or climax_close)
        ):
            found = index
    return found


def _prior_high_before_sc(bars: list[Bar], sc_index: int) -> float:
    """AR 的参照高点：**进入高潮前最后一段下跌**的高点（SC 前 5 根的最高价）。

    为什么不用 20 日高点：20 日窗口往往覆盖整段几百点的下跌，
    要求 AR 收复它的 50%，在真正的暴跌里永远不可能达成——
    结果就是 AR 永久缺失、区间上沿退化成"SC 之后最高价"，
    等于把 v4 想收紧的地方变成了一个死角。取"最后一段下跌"才符合
    "反弹要收复进入高潮前那一段的一半"的原意。
    """
    window = constants.WYCKOFF_AR_REF_BARS
    prior = bars[max(0, sc_index - window) : sc_index]
    return max((bar.high for bar in prior), default=bars[sc_index].high)


def _find_automatic_rally(bars: list[Bar], sc_index: int) -> int | None:
    """AR：SC 之后第 3—7 根内、至少收复前期跌幅 50% 的那个高点。

    为什么限制"3—7 根"：第 1—2 根还在恐慌余波里，那不是"自动反弹"而是噪声；
    超过 7 根就不是反弹而是新一段行情了。
    为什么要"收复 50%"：只弹 10% 就回落，划出来的上沿没有意义——
    那个框会窄到任何波动都算突破。
    """
    low = sc_index + constants.WYCKOFF_AR_MIN_BARS
    high = min(len(bars) - 1, sc_index + constants.WYCKOFF_AR_MAX_BARS)
    if low > high:
        return None
    sc_low = bars[sc_index].low
    prior_high = _prior_high_before_sc(bars, sc_index)
    need = sc_low + max(0.0, prior_high - sc_low) * constants.WYCKOFF_AR_RETRACE
    candidates = [index for index in range(low, high + 1) if bars[index].high >= need]
    if not candidates:
        return None
    # 取**最早**达标的那个：AR 是"自动反弹"的第一次达标高点。
    # 若取窗口内最高价，反弹延续到上沿之上时会把新的突破当 AR，
    # 上沿随之被抬高，后面的 SOS 就永远不成立。
    return candidates[0]


def _find_secondary_test(
    bars: list[Bar], volumes: list[float], sc_index: int, ar_index: int | None, tr_low: float
) -> int | None:
    """ST：AR 之后回到 SC 低点附近（5% 以内）的那次回踩，取最低的一根。"""
    start = (ar_index or sc_index) + 1
    candidates = [
        index
        for index in range(start, len(bars))
        if bars[index].low <= tr_low * (1 + constants.WYCKOFF_ST_TOLERANCE)
        and bars[index].close > tr_low
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda index: bars[index].low)


def _find_spring(
    bars: list[Bar], volumes: list[float], sc_index: int, st_index: int | None, tr_low: float
) -> int | None:
    """Spring：**缩量**跌破前低后当天收回。

    v4：加量能上限。放量跌破前低再收回，更可能是"真破位 + 反抽"，
    把它当 Spring 会让人在下跌中继里加仓——这是最贵的一种误判。
    """
    start = max(sc_index, st_index or sc_index) + 1
    found: int | None = None
    for index in range(start, len(bars)):
        bar = bars[index]
        prior_lows = [item.low for item in bars[index - 20 : index]]
        if not prior_lows:
            continue
        prior_low = min(min(prior_lows), tr_low)
        if (
            bar.low < prior_low
            and bar.close >= prior_low * (1 + constants.WYCKOFF_SPRING_BUFFER)
            and volumes[index] <= constants.WYCKOFF_SPRING_VOLUME
        ):
            found = index
    return found


def _find_test(
    bars: list[Bar], volumes: list[float], tr_low: float, start: int
) -> int | None:
    """Test / No Supply：缩量回踩，且收盘收在当日 K 线上方 40%。

    v4 把"收阳线（close > open）"换成"收盘位置 ≥ 0.40"：
    原著看的是**买盘接不接得住**，不是当天开在哪。缩量阴线但尾盘拉回，
    恰恰是最典型的"没人卖了"；原来那条硬条件会把这种测试漏掉。
    """
    for index in range(max(start, 1), len(bars)):
        bar = bars[index]
        dips_below_prior = bar.low < bars[index - 1].low
        if (
            dips_below_prior
            and volumes[index] <= constants.WYCKOFF_TEST_VOLUME
            and bar.low > tr_low * (1 + constants.WYCKOFF_TEST_MIN_GAP)
            and close_position(bar) >= constants.WYCKOFF_TEST_CLOSE_POSITION
        ):
            return index
    return None


def _find_sos(
    bars: list[Bar],
    volumes: list[float],
    ar_index: int | None,
    tr_high: float,
    start: int = 0,
) -> tuple[int | None, bool]:
    """SOS：放量收复 AR 高点，且**收盘站在当日 K 线上方 60%**。

    v4 补收盘位置：只看"收盘 > 上沿 × 1.002"会放过一种最坑的形态——
    早盘冲上去、尾盘砸回来，收盘刚好压在上沿上沿。那说明卖单还在，
    不是"买方吃下了上沿"，而是"上沿又测试了一次"。

    ``start`` 是硬约束的起点（SC 的索引）。旧版从 `(ar_index or 0) + 1` 起扫，
    AR 一旦缺失就从第 1 根开始，于是 2023 年的老 K 线收盘价高于今天的区间上沿，
    直接判出一次"2023 年的 SOS"——这是量价口径混用两个年份的典型事故。
    """
    for index in range(max(start, (ar_index or start) + 1), len(bars)):
        bar = bars[index]
        if (
            bar.close > tr_high * (1 + constants.WYCKOFF_SOS_BUFFER)
            and volumes[index] >= constants.WYCKOFF_SOS_VOLUME
            and close_position(bar) >= constants.WYCKOFF_SOS_CLOSE_POSITION
        ):
            return index, False
    last = bars[-1]
    pending = last.close >= tr_high * (1 - constants.WYCKOFF_SOS_PENDING_GAP)
    return None, pending


def _find_lps(
    bars: list[Bar], volumes: list[float], sos_index: int | None, tr_high: float
) -> int | None:
    """LPS：SOS 之后第一次缩量回踩，低点不破区间上沿。"""
    if sos_index is None:
        return None
    for index in range(sos_index + 1, len(bars)):
        bar = bars[index]
        if (
            bar.low >= tr_high * constants.WYCKOFF_LPS_TOLERANCE
            and volumes[index] <= constants.WYCKOFF_LPS_VOLUME
        ):
            return index
    return None


def _find_sow(bars: list[Bar], volumes: list[float], sc_index: int | None) -> int | None:
    """SOW（弱势信号）：**横盘区间**被放量向下击穿。

    为什么不能沿用"放量破 60 日新低"
    -------------------------------
    旧版 SOW 的条件（破 60 日新低 + 跌 ≥2% + 量 ≥1.2）**完全包含于** SC 的条件
    （破 60 日新低 + 跌 ≥2% + 量 ≥1.0）。于是只要有 SOW 就一定有 SC，
    ``sc_index is None`` 与"找到 SOW"永远互斥——那条"没有 SC 的下跌段"分支
    在真实数据上根本走不到，只是看起来修好了。

    现在按原著区分"打破了哪一个框"：
    - SC 是**高潮**：创出 60 日新低的长阴，属于下跌末端的恐慌一次性释放；
    - SOW 是**破支撑**：先有一段横盘箱体（近 20 日振幅 ≤ 12%），
      然后收盘（不是最低价，那是 Spring 的假破）跌穿箱体下沿，且收在当日 K 线下三分之一。

    这两件事互不蕴含：横盘箱体的下沿通常高于 60 日低点，所以 SOW 往往**不创** 60 日新低，
    SC 探测器不会响应；反过来，恐慌长阴直接砸穿 60 日新低时，它前面也未必有横盘箱体。
    """
    start = max(constants.RANGE_MID, len(bars) - constants.WYCKOFF_WINDOW)
    end = sc_index if sc_index is not None else len(bars)
    best_index: int | None = None
    best_score = 0.0
    for index in range(start, end):
        bar = bars[index]
        prior = bars[max(0, index - constants.RANGE_SHORT) : index]
        if len(prior) < constants.RANGE_SHORT - 1:
            continue
        # ① 先要有一个"箱体"：近 20 日振幅不能太宽，否则"下沿"没有意义
        prior_high = max(item.high for item in prior)
        prior_low = min(item.low for item in prior)
        if prior_low <= 0:
            continue
        if (prior_high - prior_low) / prior_low > constants.WYCKOFF_SOW_RANGE_WIDTH:
            continue
        # ② 收盘击穿箱体下沿（用收盘而不是最低价：盘中假破是 Spring/Shakeout 的活）
        if bar.close >= prior_low:
            continue
        # ③ 跌幅够大、量能放大、收在低位：三个条件共同说明"供应压倒需求"
        if bar.pct_chg > constants.WYCKOFF_SOW_MIN_DROP_PCT:
            continue
        if volumes[index] < constants.WYCKOFF_SOS_VOLUME:
            continue
        if close_position(bar) > constants.WYCKOFF_SOW_CLOSE_POSITION:
            continue
        score = abs(bar.pct_chg) * volumes[index]
        if score > best_score:
            best_index, best_score = index, score
    return best_index


# ================================================================ v4 新增探测器
def _find_preliminary_support(
    bars: list[Bar], volumes: list[float], sc_index: int, window_start: int
) -> int | None:
    """PS（初步支撑）：SC 之前、放量下跌且创当时新低、但低点高于 SC 的那一根。

    之所以要"高于 SC"：如果它比 SC 还低，那它就是 SC 本身或另一段恐慌，
    不是"初步"支撑。
    """
    start = max(window_start, sc_index - constants.WYCKOFF_PS_LOOKBACK, constants.RANGE_SHORT)
    sc_low = bars[sc_index].low
    found: int | None = None
    for index in range(start, sc_index):
        bar = bars[index]
        prior_lows = [item.low for item in bars[index - constants.RANGE_SHORT : index]]
        if not prior_lows:
            continue
        if (
            bar.low <= min(prior_lows)
            and bar.low > sc_low
            and bar.pct_chg <= constants.WYCKOFF_PS_DROP_PCT
            and volumes[index] >= constants.WYCKOFF_PS_VOLUME
        ):
            found = index
    return found


def _find_buying_climax(bars: list[Bar], volumes: list[float], start: int) -> int | None:
    """BC（买入高潮）：创 60 日新高 + 涨幅够大 + 巨量。

    这是派发段的起点。与 SC 完全镜像：一个是"恐慌抛给做市商"，
    一个是"兴奋买给做市商"。
    """
    found: int | None = None
    for index in range(max(start, constants.RANGE_MID), len(bars)):
        bar = bars[index]
        prior_highs = [item.high for item in bars[index - constants.RANGE_MID : index]]
        if not prior_highs:
            continue
        if (
            bar.high >= max(prior_highs)
            and bar.pct_chg >= constants.WYCKOFF_BC_RISE_PCT
            and volumes[index] >= constants.WYCKOFF_BC_VOLUME
        ):
            found = index
    return found


def _find_preliminary_supply(
    bars: list[Bar], volumes: list[float], bc_index: int, window_start: int
) -> int | None:
    """PSY（初步供应）：BC 之前第一次"放量冲高、幅度不小"的上涨，高点低于 BC。"""
    start = max(window_start, bc_index - constants.WYCKOFF_PS_LOOKBACK, constants.RANGE_SHORT)
    bc_high = bars[bc_index].high
    found: int | None = None
    for index in range(start, bc_index):
        bar = bars[index]
        prior_highs = [item.high for item in bars[index - constants.RANGE_SHORT : index]]
        if not prior_highs:
            continue
        if (
            bar.high >= max(prior_highs)
            and bar.high < bc_high
            and bar.pct_chg >= constants.WYCKOFF_PSY_RISE_PCT
            and volumes[index] >= constants.WYCKOFF_PSY_VOLUME
        ):
            found = index
    return found


def _find_phase_e_start(
    bars: list[Bar], lps_index: int | None, tr_high: float
) -> int | None:
    """Phase E：LPS 之后连续 N 次收在区间上沿之上（趋势段成立）。"""
    if lps_index is None:
        return None
    streak = 0
    for index in range(lps_index + 1, len(bars)):
        if bars[index].close > tr_high:
            streak += 1
            if streak >= constants.WYCKOFF_PHASE_E_NEW_HIGHS:
                return index
        else:
            streak = 0
    return None


def _find_reaction_low(bars: list[Bar], bc_index: int) -> int | None:
    """派发段的 AR：BC 之后 3—7 根内，**第一次回落**走出来的低点。

    为什么不能直接取窗口内最低点：窗口末段往往已经是 SOW 的破位阴线，
    取最低点会把"破位那天的低点"当成派发区间下沿——区间被自己的破位撑着，
    后面所有 SOW/支撑判断全部错位。所以这里先找回落起点（低于前一根低点），
    再顺着一路走低取到这一波回落的最低点，回落一结束就停下。
    """
    low = bc_index + constants.WYCKOFF_AR_MIN_BARS
    high = min(len(bars) - 1, bc_index + constants.WYCKOFF_AR_MAX_BARS)
    if low > high:
        return None
    start = next((index for index in range(low, high + 1) if bars[index].low < bars[index - 1].low), None)
    if start is None:
        return None
    lowest = start
    for index in range(start + 1, high + 1):
        if bars[index].low < bars[lowest].low:
            lowest = index
        else:
            break                     # 回落结束，后面的下跌不属于这次"自动回落"
    return lowest


def _find_distribution_test(
    bars: list[Bar], volumes: list[float], ar_index: int, tr_high: float
) -> int | None:
    """派发段的 ST：AR 之后反弹回到 BC 高点附近（5% 以内）但没能站上去。"""
    for index in range(ar_index + 1, len(bars)):
        bar = bars[index]
        if bar.high >= tr_high * (1 - constants.WYCKOFF_ST_TOLERANCE) and bar.close < tr_high:
            return index
    return None


def _find_upthrust(
    bars: list[Bar],
    volumes: list[float],
    start: int,
    tr_high: float,
    level: float | None = None,
) -> int | None:
    """UT / UTAD：冲过上沿又收回区间内，且放量、收在当日下沿 40% 以内。

    ``level`` 给定时用它代替 tr_high（旧区间的上沿），用于识别"上一段派发的 UT"。
    """
    ceiling = level if level is not None else tr_high
    for index in range(start + 1, len(bars)):
        bar = bars[index]
        if (
            bar.high > ceiling * (1 + constants.WYCKOFF_SOS_BUFFER)
            and bar.close < ceiling
            and volumes[index] >= constants.WYCKOFF_UT_VOLUME
            and close_position(bar) <= constants.WYCKOFF_UT_CLOSE_POSITION
        ):
            return index
    return None


def _find_sow_after(
    bars: list[Bar], volumes: list[float], start: int, level: float
) -> int | None:
    """派发段的 SOW：有效跌破派发区间下沿（收盘破位 + 放量 + 收在下沿）。

    与吸筹侧的 `_find_sow`（箱体击穿，用于"前情"）区别在于：
    这里的下沿是 BC—AR 划出来的**这段派发区间**的下沿，因果链是
    BC → AR → ST → UT/UTAD → SOW，而不是凭空的"横盘被击穿"。
    """
    for index in range(start + 1, len(bars)):
        bar = bars[index]
        if (
            bar.close < level * (1 - constants.WYCKOFF_BREAK_BUFFER)
            and bar.pct_chg <= constants.WYCKOFF_SOW_MIN_DROP_PCT
            and volumes[index] >= constants.WYCKOFF_SOS_VOLUME
            and close_position(bar) <= constants.WYCKOFF_SOW_CLOSE_POSITION
        ):
            return index
    return None


def _find_lpsy(
    bars: list[Bar], volumes: list[float], start: int, tr_low: float, tr_high: float
) -> int | None:
    """LPSY（最后供应点）：SOW 之后缩量反弹到区间上半部，但收盘被压回中位以下。

    这是派发链条的最后一环：连反弹都卖不动了，接下来就是 Markdown。
    """
    span_low = tr_low + (tr_high - tr_low) * 0.55
    mid = tr_low + (tr_high - tr_low) * 0.50
    for index in range(start + 1, len(bars)):
        bar = bars[index]
        if (
            bar.high >= span_low
            and bar.close <= mid
            and volumes[index] <= constants.WYCKOFF_LPSY_VOLUME
        ):
            return index
    return None


# ================================================================ 派发侧扫描
def _scan_distribution(
    bars: list[Bar], volumes: list[float], bc_index: int, window_start: int
) -> WyckoffScan:
    """派发侧扫描：PSY → BC → AR → ST → UT/UTAD → SOW → LPSY。

    只有当 BC 是"最近的结构锚点"时才走这里（见 `scan()` 的分派规则）。
    输出同样是事件表 + 区间 + 阶段，视图层不需要知道这两种结构的差别。
    """
    result = WyckoffScan()
    bc_bar = bars[bc_index]
    psy_index = _find_preliminary_supply(bars, volumes, bc_index, window_start)
    if psy_index is not None:
        psy_bar = bars[psy_index]
        result.events.append(
            WyckoffEvent(
                code="PSY",
                name="初步供应",
                date=psy_bar.date,
                price=psy_bar.high,
                volume_ratio=round(volumes[psy_index], 2),
                phase="Phase A",
                status="已成立",
                meaning=(
                    f"上涨途中第一次遇到像样的卖盘：当日涨 {psy_bar.pct_chg:.2f}%、"
                    f"量能 {volumes[psy_index]:.2f} 倍，最高 {psy_bar.high:,.2f}。"
                    "它还不是顶，但说明上方开始有人出货。"
                ),
                observation="PSY 之后若出现更大成交量的新高（BC），派发才正式开始。",
            )
        )

    result.events.append(
        WyckoffEvent(
            code="BC",
            name="买入高潮",
            date=bc_bar.date,
            price=bc_bar.high,
            volume_ratio=round(volumes[bc_index], 2),
            phase="Phase A",
            status="已成立",
            meaning=(
                f"当日涨 {bc_bar.pct_chg:.2f}%、创新高 {bc_bar.high:,.2f}、"
                f"量能 {volumes[bc_index]:.2f} 倍，收盘落在当日 K 线 "
                f"{close_position(bc_bar) * 100:.0f}% 位置。"
                "巨量新高是「买方力竭」的信号：该买的都买完了，剩下的筹码要找人接。"
            ),
            observation="BC 之后要看 AR 划出下沿、ST 确认卖压，再等 UT/UTAD 和 SOW。",
        )
    )

    ar_index = _find_reaction_low(bars, bc_index)
    tr_high = bc_bar.high
    tr_low = bars[ar_index].low if ar_index is not None else min(
        bar.low for bar in bars[bc_index:]
    )
    if ar_index is not None:
        ar_bar = bars[ar_index]
        result.events.append(
            WyckoffEvent(
                code="AR",
                name="自动回落",
                date=ar_bar.date,
                price=ar_bar.low,
                volume_ratio=round(volumes[ar_index], 2),
                phase="Phase A",
                status="已成立",
                meaning=(
                    f"BC 之后 {ar_index - bc_index} 根内价格回落 {ar_bar.low:,.2f}"
                    f"（较 BC 高点 {(ar_bar.low / tr_high - 1) * 100:.1f}%）。"
                    "这次回落划出派发区间的下沿：此后价格在这个框里来回，就是出货的战场。"
                ),
                observation="AR 低点被放量跌破 = SOW；反复守住 = 区间下沿有效。",
            )
        )

    st_index = _find_distribution_test(bars, volumes, ar_index or bc_index, tr_high)
    if st_index is not None:
        st_bar = bars[st_index]
        result.events.append(
            WyckoffEvent(
                code="ST",
                name="二次测试（派发）",
                date=st_bar.date,
                price=st_bar.high,
                volume_ratio=round(volumes[st_index], 2),
                phase="Phase B",
                status="已成立",
                meaning=(
                    f"价格反弹回 {st_bar.high:,.2f}（BC 高点下方 "
                    f"{(1 - st_bar.high / tr_high) * 100:.1f}%），但没能站上 {tr_high:,.2f}。"
                    "这次测试确认了上沿的卖压还在。"
                ),
                observation="ST 之后再冲上沿，如果冲不过去，就是 UT/UTAD。",
            )
        )

    ut_index = _find_upthrust(bars, volumes, st_index or ar_index or bc_index, tr_high)
    utad_index: int | None = None
    if ut_index is not None:
        # ST 之后的上冲回落才是 UTAD（派发区间已成立）；之前只是 UT
        utad_index = ut_index if st_index is not None else None
        ut_bar = bars[ut_index]
        result.events.append(
            WyckoffEvent(
                code="UTAD" if utad_index is not None else "UT",
                name="上冲回落（派发末期）" if utad_index is not None else "上冲回落",
                date=ut_bar.date,
                price=ut_bar.high,
                volume_ratio=round(volumes[ut_index], 2),
                phase="Phase C",
                status="已成立",
                meaning=(
                    f"盘中冲到 {ut_bar.high:,.2f}（上沿 {tr_high:,.2f} 之上 "
                    f"{(ut_bar.high / tr_high - 1) * 100:.1f}%），收盘却掉回 {ut_bar.close:,.2f}，"
                    f"收在当日 K 线 {close_position(ut_bar) * 100:.0f}% 位置、量能 {volumes[ut_index]:.2f} 倍。"
                    "这是「冲高失败」：追高的人被套在上面，卖压正式接管。"
                ),
                observation="UT/UTAD 之后跌破区间下沿就是 SOW，那才是派发完成的确认。",
            )
        )

    sow_level = tr_low
    sow_index = _find_sow_after(bars, volumes, utad_index or ut_index or st_index or ar_index or bc_index, sow_level)
    if sow_index is not None:
        sow_bar = bars[sow_index]
        result.events.append(
            WyckoffEvent(
                code="SOW",
                name="弱势信号",
                date=sow_bar.date,
                price=sow_bar.close,
                volume_ratio=round(volumes[sow_index], 2),
                phase="下跌段",
                status="已成立",
                meaning=(
                    f"收盘 {sow_bar.close:,.2f} 跌破派发区间下沿 {sow_level:,.2f}"
                    f"（当日跌 {sow_bar.pct_chg:.2f}%、量能 {volumes[sow_index]:.2f} 倍、"
                    f"收在当日 K 线 {close_position(sow_bar) * 100:.0f}% 位置）。"
                    "支撑变成压力，派发链条走完，进入 Markdown。"
                ),
                observation="SOW 之后任何反弹都只是修复；要等新的 SC–AR 区间才谈得上吸筹。",
            )
        )
        lpsy_start = sow_index
    else:
        lpsy_start = utad_index or ut_index or st_index or ar_index or bc_index

    lpsy_index = _find_lpsy(bars, volumes, lpsy_start, tr_low, tr_high)
    if lpsy_index is not None:
        lpsy_bar = bars[lpsy_index]
        result.events.append(
            WyckoffEvent(
                code="LPSY",
                name="最后供应点",
                date=lpsy_bar.date,
                price=lpsy_bar.high,
                volume_ratio=round(volumes[lpsy_index], 2),
                phase="Phase C",
                status="已成立",
                meaning=(
                    f"缩量反弹到 {lpsy_bar.high:,.2f}（量能 {volumes[lpsy_index]:.2f} 倍），"
                    f"收盘被压回 {lpsy_bar.close:,.2f}。"
                    "连反弹都卖不动了——这是派发链条的最后一环。"
                ),
                observation="LPSY 之后若再破 SOW 低点，下跌会加速；站回区间上沿才谈得上否定派发。",
            )
        )

    result.events.sort(key=lambda event: event.date)
    _attach_confirm_dates(result.events, bars)
    result.tr_low, result.tr_high = tr_low, tr_high
    result.tr_start = bars[ar_index].date if ar_index is not None else bc_bar.date
    result.tr_end = bars[-1].date
    result.support, result.resistance = _support_resistance(
        bars, _tradable_events(result.events), tr_low, tr_high
    )
    result.volume_facts = _volume_facts(bars, volumes, constants.RANGE_MID)
    _classify_distribution(result, bars, volumes, sow_index, utad_index, ut_index)
    return result


def _classify_distribution(
    result: WyckoffScan,
    bars: list[Bar],
    volumes: list[float],
    sow_index: int | None,
    utad_index: int | None,
    ut_index: int | None,
) -> None:
    """派发侧阶段判定与"下一步看什么"。"""
    close = bars[-1].close
    if sow_index is not None and close < result.tr_low:
        result.phase_code = "Markdown"
        result.phase_label = "下跌段（派发完成，SOW 已成立）"
        result.detail = (
            f"派发链条已走完：BC {result.tr_high:,.2f} → 区间下沿 {result.tr_low:,.2f} 被跌破。"
            "按威科夫，这一段只能等新的 SC 出现，中间任何反弹都是 Markdown 段内的修复。"
        )
        result.bias = "偏空"
    elif utad_index is not None:
        result.phase_code = "Distribution"
        result.phase_label = "派发（Phase C：UTAD 已现，等 SOW）"
        result.detail = (
            f"上冲 {result.tr_high:,.2f} 失败并收回区间，卖压已接管；"
            f"跌破 {result.tr_low:,.2f} 即 SOW，届时派发完成。"
        )
        result.bias = "偏空"
    elif ut_index is not None:
        result.phase_code = "Distribution"
        result.phase_label = "派发（Phase B：UT 已现，等 ST 确认卖压）"
        result.detail = (
            f"第一次上冲回落（UT）出现在 {result.tr_high:,.2f} 附近，"
            "还需要一次 ST 确认上沿卖压，才谈得上派发成立。"
        )
        result.bias = "偏空"
    else:
        result.phase_code = "Distribution"
        result.phase_label = "派发（Phase A：BC + AR 刚划出区间）"
        result.detail = (
            f"买入高潮 {result.tr_high:,.2f} 与自动回落 {result.tr_low:,.2f} 划出派发区间，"
            "接下来等 ST 测试上沿卖压。"
        )
        result.bias = "偏空"

    result.missing = []
    if ut_index is None:
        result.missing.append(
            f"UT/UTAD：再次冲上 {result.tr_high:,.2f} 后收回，且量能不缩、收盘落在下沿"
        )
    if sow_index is None:
        result.missing.append(
            f"SOW：收盘跌破 {result.tr_low:,.2f} 且量比 ≥ {constants.WYCKOFF_SOS_VOLUME:.1f}"
        )
    result.next_watch = [
        f"向下确认：收盘 < {result.tr_low:,.2f} 且量能放大 → SOW 成立，派发完成，只做减法",
        f"向上否定：收盘站回 {result.tr_high:,.2f} 之上并放量 → 派发假设作废，重新按吸筹看",
    ]
    result.volume_facts = result.volume_facts or _volume_facts(bars, volumes, constants.RANGE_MID)


# ================================================================ 阶段与结论
def _support_resistance(
    bars: list[Bar], events: list[WyckoffEvent], tr_low: float, tr_high: float
) -> tuple[float, float]:
    """支撑优先取 ST（回到区间下沿的那次测试）低点，其次取其它测试低点。

    ST 是"回到 SC 附近还被买回来"的位置，跌破它就等于吸筹假设被否掉，
    所以它既是支撑，也是证伪线——比任何均线都更适合当止损参照。
    """
    close = bars[-1].close
    st_event = next((event for event in events if event.code == "ST"), None)
    if st_event and st_event.price < close:
        support = st_event.price
    else:
        lows = [
            event.price
            for event in events
            if event.code in ("Test", "Spring", "LPS") and event.price < close
        ]
        support = max(lows) if lows else tr_low
    resistance = tr_high if tr_high > close else max(bar.high for bar in bars[-20:])
    return round(support, 2), round(resistance, 2)


def _classify_phase(
    result: WyckoffScan,
    bars: list[Bar],
    volumes: list[float],
    sos_index: int | None,
    lps_index: int | None,
    st_index: int | None,
    test_index: int | None,
    spring_index: int | None,
    phase_e_index: int | None = None,
    sos_pending: bool = False,
    sc_index: int | None = None,
) -> None:
    """按"事件序列走到哪一步"给阶段，而不是按均线排列。"""
    close = bars[-1].close
    has_sc = any(event.code == "SC" for event in result.events)
    has_ar = any(event.code == "AR" for event in result.events)
    has_lps = lps_index is not None
    has_spring = spring_index is not None
    has_test = test_index is not None
    has_st = st_index is not None

    # ---------------- 先判"结构是否已经被否掉"（偏空分支）
    # 旧版只写偏多/中性，导致计划层的"偏空"分支永远走不到，风险被系统性低估。
    recent_spring = spring_index is not None and spring_index >= len(bars) - 3
    broke_lower = close < result.tr_low * (1 - constants.WYCKOFF_BREAK_BUFFER)
    sow_event = next((event for event in result.events if event.code == "SOW"), None)
    invalidated: list[str] = []

    if broke_lower and not recent_spring:
        # 收盘有效跌破交易区间下沿，且没有当天的 Spring 收回 → 吸筹假设作废。
        # 但没有 SC 的时候根本不存在"吸筹结构"，那只是下跌途中的新低；
        # 报成"吸筹结构失效"会让人以为曾经有过一个可以做多的区间。
        if not has_sc:
            result.phase_code = "Markdown"
            result.phase_label = "下跌段（跌破前低，尚未形成 SC–AR 区间）"
            result.detail = (
                f"收盘 {close:,.2f} 跌破前一段低点 {result.tr_low:,.2f}，"
                "还没有出现抛售高潮（SC）来承接——这段下跌没有可用的交易区间，"
                "任何反弹都只能算修复。"
            )
            result.bias = "偏空"
        else:
            for event in result.events:
                if event.code in ("ST", "Test", "LPS"):
                    event.status = "已失效"
                    invalidated.append(f"{event.code}（{event.date}）")
            result.phase_code = "Phase B-Fail"
            result.phase_label = "破位（吸筹结构失效）"
            result.detail = (
                f"收盘 {close:,.2f} 有效跌破交易区间下沿 {result.tr_low:,.2f}"
                f"（缓冲 {constants.WYCKOFF_BREAK_BUFFER * 100:.1f}%），且当天没有 Spring 式收回。"
                "按威科夫，区间下沿被有效击穿意味着「吸筹」这个前提不再成立，"
                "接下来要么是 Shakeout 后快速收回，要么直接进入 Markdown。"
            )
            result.bias = "偏空"
    elif not has_sc and sow_event is not None:
        # 只有 SOW、没有 SC：仍在下跌段，不能当"低位吸筹"讲
        result.phase_code = "Markdown"
        result.phase_label = "下跌段（SOW 之后，尚未出现 SC）"
        result.detail = (
            f"{sow_event.date} 已出现放量破位的 SOW，但至今没有形成 SC–AR 交易区间。"
            "按威科夫，派发结束后的 Markdown 段里任何反弹都只是修复，不是吸筹。"
        )
        result.bias = "偏空"
    elif phase_e_index is not None:
        # v4 新增：Phase E 是"原因已转化为结果"的趋势段，它比 Phase D 更靠后，
        # 因此必须排在 Phase D 之前判，否则永远走不到。
        result.phase_code = "Phase E"
        result.phase_label = "吸筹后（Phase E：趋势段展开）"
        result.detail = (
            f"LPS 之后已连续 {constants.WYCKOFF_PHASE_E_NEW_HIGHS} 次收在区间上沿 "
            f"{result.tr_high:,.2f} 之上，吸筹的'原因'正在兑现为'结果'。"
            "这一段的任务不再是找买点，而是用移动防守位拿住筹码。"
        )
        result.bias = "偏多"
    elif sos_pending and close >= result.tr_high:
        # 收盘已经站到区间上沿之上，却没有放量确认（量比不足或收盘位置太低）。
        # 这种情况既不能算 Phase A（价格早就出了区间），也不能算 Phase D（SOS 未成立），
        # 旧版会一路标成"Phase A：SC+AR 刚划出区间"，读起来像还在箱体里——
        # 逐日回放里那种"价格比上沿高 13% 还写 Phase A"就是这条分支缺失造成的。
        result.phase_code = "Phase D-待确认"
        result.phase_label = "突破未确认（收盘已在区间上沿之上，量能未达标）"
        result.detail = (
            f"收盘 {close:,.2f} 已站上区间上沿 {result.tr_high:,.2f}，"
            f"但当日量比 {volumes[-1]:.2f} 未达到 SOS 要求的 "
            f"{constants.WYCKOFF_SOS_VOLUME:.1f}（或收盘位置低于 "
            f"{constants.WYCKOFF_SOS_CLOSE_POSITION * 100:.0f}%）。"
            "按威科夫，缩量穿越上沿属于「未确认突破」：可能继续走，也可能回到箱体里。"
        )
        result.bias = "中性偏多"
    elif sos_index is not None and has_lps:
        result.phase_code = "Phase D"
        result.phase_label = "吸筹（Phase D：SOS + LPS 已确认）"
        result.detail = (
            f"序列已走到 LPS：放量站上 {result.tr_high:,.2f} 后缩量回踩不破。"
            "按威科夫，这是“原因”已经建立、“结果”开始展开的位置。"
        )
        result.bias = "偏多"
    elif sos_index is not None:
        result.phase_code = "Phase D"
        result.phase_label = "吸筹（Phase D：SOS 已确认，等 LPS）"
        result.detail = (
            f"放量站上区间上沿 {result.tr_high:,.2f}，SOS 成立；"
            "下一步等第一次缩量回踩不破，那里才是 LPS（第二笔加仓位）。"
        )
        result.bias = "偏多"
    elif has_sc and has_ar and (has_st or has_test):
        st_price = next((event.price for event in result.events if event.code == "ST"), None)
        test_price = next((event.price for event in result.events if event.code == "Test"), None)
        rising_tests = bool(st_price and test_price and test_price > st_price)

        if has_spring or (has_test and rising_tests):
            result.phase_code = "Phase C"
            tested = "Spring + Test" if has_spring and has_test else ("Spring" if has_spring else "Test")
            result.phase_label = f"吸筹（Phase C：{tested} 完成，低点抬高，等 SOS）"
            tail = "测试低点在抬高、量能在萎缩，说明供应已经消化得差不多，缺的只是放量收复上沿。"
        else:
            result.phase_code = "Phase B"
            result.phase_label = "吸筹（Phase B：区间内反复测试，等 SOS）"
            tail = "区间内还在反复测试，供应是否出清没有定论。"
        result.detail = (
            f"SC {result.tr_low:,.2f} → AR {result.tr_high:,.2f} 的区间已经成立，"
            f"现价 {close:,.2f} 在区间 {(close - result.tr_low) / (result.tr_high - result.tr_low) * 100:.0f}% 位置；"
            f"ST/Test 已把“还有多少人要卖”测过一遍。{tail}"
        )
        result.bias = "中性偏多" if rising_tests or has_spring else "中性"
    elif has_sc and has_ar:
        # 区间形成后迟迟没有合格测试（例如唯一那次 ST 是放量回踩被判失效），
        # 不能一直写"刚划出区间"——那是 Phase A 的措辞，会让人以为结构还在起点。
        recent_climax = sc_index is not None and sc_index >= len(bars) - 15
        if recent_climax:
            result.phase_code = "Phase A"
            result.phase_label = "吸筹（Phase A：SC + AR 刚划出区间）"
            result.detail = (
                f"抛售高潮 {result.tr_low:,.2f} 与自动反弹 {result.tr_high:,.2f} 刚刚划出交易区间，"
                "还需要 ST 来测试供应是否还在。"
            )
            result.bias = "中性"
        else:
            result.phase_code = "Phase B"
            result.phase_label = "吸筹（Phase B：区间已成立，尚无合格测试）"
            result.detail = (
                f"SC {result.tr_low:,.2f} → AR {result.tr_high:,.2f} 的区间已经成立一段时间，"
                f"但至今没有一次「缩量回踩」的合格测试（放量回踩按 v4 判据不算）。"
                "在出现缩量测试或缩量 Spring 之前，供应是否出清没有证据。"
            )
            result.bias = "中性"
    else:
        result.phase_code = "Phase A"
        result.phase_label = "过渡（事件序列不完整）"
        result.detail = "量价没有给出足够清晰的事件，按'没有结构'处理，不预判方向。"
        result.bias = "中性"

    # ---- 缺失环节与盯盘提示在 `_finalize_guidance` 里生成
    # 为什么拆开：这些文案要引用"区间内有效支撑"，而支撑位必须在
    # 事件失效判定**之后**才能算准。旧版在这里直接写 result.support，
    # 读到的是尚未赋值的 0.00，于是"最近的有效参照是 0.00"这种句子进了报告。
    result.missing = list(result.missing)


def _finalize_guidance(
    result: WyckoffScan,
    volumes: list[float],
    *,
    sos_index: int | None,
    lps_index: int | None,
    spring_index: int | None,
    st_index: int | None,
    phase_e_index: int | None,
) -> None:
    """生成"缺什么"和"下一步盯什么"。必须在 support/resistance 算完之后调用。"""
    has_st = st_index is not None
    has_lps = lps_index is not None
    has_spring = spring_index is not None
    sow_event = next((event for event in result.events if event.code == "SOW"), None)
    # 放量回踩的 ST 下面会单独写一条更具体的说明，这里先排除，避免同一件事说两遍
    faded_st = [event for event in result.events if event.code == "ST" and "放量回踩" in event.status]
    invalidated = [
        f"{event.code}（{event.date}）"
        for event in result.events
        if event.is_invalidated and event not in faded_st
    ]

    missing: list[str] = list(result.missing)
    if result.bias == "偏空":
        # 结构已破时，缺的不再是"买点"，而是"重新建立结构的证据"
        missing.append(
            f"重新建区：先要一根放量阳线把收盘拉回 {result.tr_low:,.2f} 上方，"
            "否则任何反弹都只算 Markdown 段内的修复"
        )
        if sow_event is None:
            missing.append("SOW：本轮下跌的起点尚未被量价确认（通常是放量跌破前一段箱体下沿）")
    else:
        if sos_index is None:
            missing.append(f"SOS：收盘 > {result.tr_high:,.2f} 且量比 ≥ {constants.WYCKOFF_SOS_VOLUME:.1f}")
        if sos_index is not None and not has_lps:
            missing.append(f"LPS：SOS 后回踩不破 {result.tr_high:,.2f}，且量能萎缩")
        if not has_spring and sos_index is None:
            missing.append(
                "Spring/Shakeout：跌破 "
                f"{result.tr_low:,.2f} 后当天收回（本轮低点在抬高，也可能跳过 Spring 直接由 SOS 进入 Phase D）"
            )
    if invalidated:
        missing.append("已失效事件：" + "、".join(invalidated) + "（不再作为支撑依据）")
    # ST 被判定为"放量回踩"时，证伪线会整体下移，这一点必须在报告里说清楚，
    # 否则用户会以为原来的 3,4xx 止损位还成立。
    for event in faded_st:
        missing.append(
            f"ST（{event.date}，{event.price:,.2f}）因放量回踩被判失效："
            f"它不再是止损参照，最近的有效参照是 {result.support:,.2f}"
        )
    result.missing = missing

    next_watch = [
        f"向上确认：收盘 > {result.tr_high:,.2f}，且当日量比 ≥ {constants.WYCKOFF_SOS_VOLUME:.1f}"
        f"（当前 {volumes[-1]:.2f}）→ SOS 成立，可按突破档加仓",
        f"向下证伪：收盘 < {result.tr_low:,.2f} 且次日收不回 → 吸筹假设作废，"
        "这一段就不是吸筹而是下跌中继，补仓要退回档位表等更低价",
    ]
    if result.support and result.support > result.tr_low * 1.005 and result.bias != "偏空":
        # 区间内还有一层有效支撑（Test/LPS/ST 低点）时，必须给出来：
        # 只写"跌破 3,367 才作废"会让人在 3,572 破位后仍然加仓。
        next_watch.insert(
            1,
            f"区间内支撑：{result.support:,.2f}（有效 Test/ST/LPS 低点）——"
            "回踩到这里缩量止跌 = 健康；放量跌破则先停手，等下一个档位",
        )
    if has_st:
        st_event = next(event for event in result.events if event.code == "ST")
        next_watch.append(
            f"回踩确认：守住 {st_event.price:,.2f}（ST 低点）之上的回踩都算健康，"
            "跌破它才需要重新数浪"
        )
    if phase_e_index is not None:
        result.missing = [item for item in missing if "已失效事件" in item]
        next_watch = [
            f"持有依据：回踩不破 {result.tr_high:,.2f}（原区间上沿如今变支撑），趋势段就还在",
            "减速信号：放量却收不住（收盘落在当日 K 线 40% 以下）且次日不收复，先减一档",
            f"趋势结束：收盘跌回 {result.tr_high:,.2f} 之下并不再站上，Phase E 按结束处理",
        ]
    result.next_watch = next_watch


def _volume_facts(bars: list[Bar], volumes: list[float], window: int) -> list[str]:
    """把"努力与结果"写成可核对的三条量能事实。"""
    recent = bars[-window:]
    ups = [bar.turnover_raw for bar in recent if bar.pct_chg > 0]
    downs = [bar.turnover_raw for bar in recent if bar.pct_chg < 0]
    facts = [
        f"最新量能 {volumes[-1]:.2f} 倍（当日 ÷ 20 日均量）：< 0.8 缩量、> 1.3 放量。"
        "威科夫要求突破必须放量，缩量突破一律按假动作处理。"
    ]
    if ups and downs:
        up_avg, down_avg = sum(ups) / len(ups), sum(downs) / len(downs)
        ratio = up_avg / down_avg if down_avg else 0
        facts.append(
            f"近 {window} 日上涨日均量 ÷ 下跌日均量 = {ratio:.2f}"
            f"（{len(ups)} 涨 / {len(downs)} 跌）。"
            + ("买方更积极，符合吸筹特征。" if ratio > 1.1
               else "卖方更积极，吸筹尚未完成。" if ratio < 0.9
               else "多空量能相当，方向未选。")
        )
    biggest = max(recent, key=lambda bar: bar.turnover_raw)
    facts.append(
        f"区间最大量出现在 {biggest.date}（{biggest.pct_chg:+.2f}%，收盘位于当日 K 线 "
        f"{close_position(biggest) * 100:.0f}% 位置）。"
        + ("放量收在高位 = 有人在收筹码。" if close_position(biggest) > 0.6 and biggest.pct_chg > 0
           else "放量收在低位 = 有人在这个价位派发，上方成为压力。" if close_position(biggest) < 0.4
           else "放量但收在中位，多空在该价位激烈换手。")
    )
    return facts
