"""威科夫事件识别：把"威科夫方法"翻译成可计算的量价条件。

为什么单独一个模块
------------------
威科夫原著的判定对象不是均线，而是**事件序列**：

    吸筹：PS(初步支撑) → SC(抛售高潮) → AR(自动反弹) → ST(二次测试)
          → Spring/Shakeout(弹簧/震仓) → Test(缩量测试) → SOS(强势信号) → LPS(最后支撑)

    派发：PSY → BC(买入高潮) → AR → ST → UT/UTAD(上冲回落) → SOW(弱势信号) → LPSY

每个事件都由三件事定义：**位置**（在区间的高/低/中）、**量能**（相对 20 日均量）、
**收盘位置**（收在当日 K 线的上沿还是下沿，代表谁赢了当天的争夺）。
所以这里全部用日线 OHLCV 计算，不引入任何均线。

程序只做"客观可复核"的部分：能被量价条件明确识别的才叫事件；
识别不到的写进 missing_events，交给报告的"下一步看什么"，而不是硬编一个结论。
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
    """在最近 WYCKOFF_WINDOW 根日线上识别事件并推断所处阶段。

    ``excluded_turnover_dates``：成交额被判定为异常的日期。这些日子的量能不可信，
    不能拿来触发 SC / Test / SOS（一条脏成交额足以伪造一次"放量高潮"）。
    """
    scan_result = WyckoffScan()
    if len(bars) < 40:
        scan_result.phase_code = "数据不足"
        scan_result.phase_label = "数据不足"
        scan_result.detail = "日线数量不足，无法做威科夫结构判定。"
        return scan_result

    volumes = relative_volume(bars, excluded_dates=excluded_turnover_dates)
    window_start = max(0, len(bars) - constants.WYCKOFF_WINDOW)

    # ---------------- ① 抛售高潮 SC：创新低 + 大跌 + 不缩量
    sc_index = _find_selling_climax(bars, volumes, window_start)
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
                f"量能是 20 日均量的 {volumes[sc_index]:.2f} 倍。"
                "恐慌盘在这里被一次性倒出，是做市商/大资金愿意接货的位置。"
            ),
            observation="SC 只说明'卖方一次性释放'，不代表立刻上涨；要看后面能不能走出 AR 和 ST。",
        )
    )

    # ---------------- ② 自动反弹 AR：SC 之后的最强反弹高点
    ar_index = _find_automatic_rally(bars, sc_index)
    tr_low = sc_bar.low
    tr_high = bars[ar_index].high if ar_index is not None else max(
        bar.high for bar in bars[sc_index:]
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
                    f"SC 之后买盘把价格推回 {ar_bar.high:,.2f}（较 SC 低点 +{(ar_bar.high / tr_low - 1) * 100:.1f}%）。"
                    "AR 的意义是「划出交易区间的上沿」：此后价格在这个框里来回，就是吸筹/派发的战场。"
                ),
                observation="AR 高点被放量收复 = SOS；反复冲不过 = 区间上沿有效。",
            )
        )

    # ---------------- ③ 二次测试 ST：回到 SC 附近，看供应是否还在
    st_index = _find_secondary_test(bars, volumes, sc_index, ar_index, tr_low)
    if st_index is not None:
        st_bar = bars[st_index]
        st_volume = volumes[st_index]
        shrink = st_volume < volumes[sc_index]
        scan_result.events.append(
            WyckoffEvent(
                code="ST",
                name="二次测试",
                date=st_bar.date,
                price=st_bar.low,
                volume_ratio=round(st_volume, 2),
                phase="Phase B",
                status="已成立" if shrink else "已成立（量能偏大）",
                meaning=(
                    f"价格回踩到 {st_bar.low:,.2f}（SC 低点上方 {(st_bar.low / tr_low - 1) * 100:.1f}%），"
                    f"量能 {st_volume:.2f} 倍"
                    + ("，小于 SC 当日——供应在减少，是健康测试。" if shrink
                       else "，仍大于 SC 当日——说明还有人在这个价位卖，测试不算干净。")
                ),
                observation="ST 之后缩量、低点抬高，才算吸筹的确认；放量破 SC 低点则整个假设作废。",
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
    sos_index, sos_pending = _find_sos(bars, volumes, ar_index, tr_high)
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

    # ---------------- 排序、补全区间与阶段
    # 顺序很关键：**先**判定结构是否失效（会把 ST/Test/LPS 标成"已失效"），
    # **再**挑支撑位。旧版先算支撑，导致已经作废的 ST 低点还被当成止损参照。
    scan_result.events.sort(key=lambda event: event.date)
    _attach_confirm_dates(scan_result.events, bars)
    scan_result.tr_low = tr_low
    scan_result.tr_high = tr_high
    scan_result.tr_start = sc_bar.date
    scan_result.tr_end = bars[-1].date
    _classify_phase(scan_result, bars, volumes, sos_index, lps_index, st_index, test_index, spring_index)
    scan_result.support, scan_result.resistance = _support_resistance(
        bars, _tradable_events(scan_result.events), tr_low, tr_high
    )
    scan_result.volume_facts = _volume_facts(bars, volumes, constants.RANGE_MID)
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
    """SC：跌幅够大 + 创 60 日新低 + 不缩量。取窗口内最后一根（最近的一次恐慌）。"""
    found: int | None = None
    for index in range(max(start, constants.RANGE_MID), len(bars)):
        bar = bars[index]
        prior_lows = [item.low for item in bars[index - constants.RANGE_MID : index]]
        if not prior_lows:
            continue
        makes_new_low = bar.low <= min(prior_lows)
        if (
            makes_new_low
            and bar.pct_chg <= constants.WYCKOFF_SC_DROP_PCT
            and volumes[index] >= constants.WYCKOFF_SC_VOLUME
        ):
            found = index
    return found


def _find_automatic_rally(bars: list[Bar], sc_index: int, horizon: int = 15) -> int | None:
    """AR：SC 之后 horizon 根内的最高点（自动反弹的顶点，划出区间上沿）。"""
    end = min(len(bars), sc_index + horizon + 1)
    if end <= sc_index + 1:
        return None
    return max(range(sc_index + 1, end), key=lambda index: bars[index].high)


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
    """Spring：跌破前低（含 SC 低点）后当天收回，收盘价重新站回前低上方。"""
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
        ):
            found = index
    return found


def _find_test(
    bars: list[Bar], volumes: list[float], tr_low: float, start: int
) -> int | None:
    """Test / No Supply：缩量回踩——最低价低于前一日、量能萎缩、且不破 SC 低点。

    "回踩"这个条件很关键：缩量上涨的阳线不是测试，缩量下探才说明卖压枯竭。
    """
    for index in range(max(start, 1), len(bars)):
        bar = bars[index]
        dips_below_prior = bar.low < bars[index - 1].low
        if (
            dips_below_prior
            and volumes[index] <= constants.WYCKOFF_TEST_VOLUME
            and bar.low > tr_low * (1 + constants.WYCKOFF_TEST_MIN_GAP)
            and bar.close > bar.open
        ):
            return index
    return None


def _find_sos(
    bars: list[Bar], volumes: list[float], ar_index: int | None, tr_high: float
) -> tuple[int | None, bool]:
    """SOS：放量收复 AR 高点。返回（确认的索引, 是否处于"待确认"状态）。"""
    start = (ar_index or 0) + 1
    for index in range(start, len(bars)):
        bar = bars[index]
        if (
            bar.close > tr_high * (1 + constants.WYCKOFF_SOS_BUFFER)
            and volumes[index] >= constants.WYCKOFF_SOS_VOLUME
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
        # 收盘有效跌破交易区间下沿，且没有当天的 Spring 收回 → 吸筹假设作废
        for event in result.events:
            if event.code in ("ST", "Test", "LPS"):
                event.status = "已失效"
                invalidated.append(f"{event.code}（{event.date}）")
        result.phase_code = "Phase B-Fail"
        result.phase_label = "破位（吸筹结构失效）"
        result.detail = (
            f"收盘 {close:,.2f} 有效跌破交易区间下沿 {result.tr_low:,.2f}"
            f"（缓冲 {constants.WYCKOFF_BREAK_BUFFER * 100:.1f}%），且当天没有 Spring 式收回。"
            "按威科夫，区间下沿被有效击穿意味着'吸筹'这个前提不再成立，"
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
        result.phase_code = "Phase A"
        result.phase_label = "吸筹（Phase A：SC + AR 刚划出区间）"
        result.detail = (
            f"抛售高潮 {result.tr_low:,.2f} 与自动反弹 {result.tr_high:,.2f} 刚刚划出交易区间，"
            "还需要 ST 来测试供应是否还在。"
        )
        result.bias = "中性"
    else:
        result.phase_code = "Phase A"
        result.phase_label = "过渡（事件序列不完整）"
        result.detail = "量价没有给出足够清晰的事件，按'没有结构'处理，不预判方向。"
        result.bias = "中性"

    # ---- 缺失环节 & 下一步盯什么
    missing: list[str] = []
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
        missing.append("已失效事件：" + "、".join(invalidated) + "（跌破下沿后不再作为支撑依据）")
    result.missing = missing

    next_watch = [
        f"向上确认：收盘 > {result.tr_high:,.2f}，且当日量比 ≥ {constants.WYCKOFF_SOS_VOLUME:.1f}"
        f"（当前 {volumes[-1]:.2f}）→ SOS 成立，可按突破档加仓",
        f"向下证伪：收盘 < {result.tr_low:,.2f} 且次日收不回 → 吸筹假设作废，"
        "这一段就不是吸筹而是下跌中继，补仓要退回档位表等更低价",
    ]
    if has_st:
        st_event = next(event for event in result.events if event.code == "ST")
        next_watch.append(
            f"回踩确认：守住 {st_event.price:,.2f}（ST 低点）之上的回踩都算健康，"
            "跌破它才需要重新数浪"
        )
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
