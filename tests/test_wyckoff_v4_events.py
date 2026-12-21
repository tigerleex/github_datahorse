"""v4 威科夫事件体系的合成夹具测试。

为什么单独一个文件：v4 把判据从"差不多"收紧到"逐条可断言"，
每个判据都必须有"刚好够 / 刚好不够"两边的样例，否则下次改动又会悄悄放水。
这里的夹具全部用显式 OHLC 构造（不用收盘价倒推），因为 v4 的判据
依赖收盘位置（close_position）与量能比，靠 ±1% 自动生成的 K 线无法控制这两个量。
"""

from __future__ import annotations

from datetime import date, timedelta

from hengke import constants
from hengke.models import Bar
from hengke.services import wyckoff_events


# ================================================================ 造数据的工具
def _bars(rows: list[tuple[float, float, float, float]]) -> list[Bar]:
    """rows 每项 = (close, high, low, turnover_multiple)，按连续交易日生成。

    开高低不动手算：open 取前收，pct_chg 按前收计算，保持 OHLC 自洽；
    high/low 由调用方显式给出，这样 close_position 完全可控。
    """
    bars: list[Bar] = []
    current = date(2025, 1, 6)          # 周一
    previous_close = rows[0][0]
    for close, high, low, volume_multiple in rows:
        while current.weekday() >= 5:
            current += timedelta(days=1)
        bars.append(
            Bar(
                date=current.isoformat(),
                open=round(previous_close, 2),
                close=round(close, 2),
                high=round(high, 2),
                low=round(low, 2),
                turnover_raw=1_000_000_000.0 * volume_multiple,
                pct_chg=round((close / previous_close - 1) * 100, 2),
            )
        )
        previous_close = close
        current += timedelta(days=1)
    return bars


def _flat(count: int, price: float, volume_multiple: float = 1.0) -> list[tuple[float, float, float, float]]:
    """横盘：高低各留 0.5% 的振幅，避免出现零振幅 K 线。"""
    return [(price, price * 1.005, price * 0.995, volume_multiple) for _ in range(count)]


def _codes(result: wyckoff_events.WyckoffScan) -> list[str]:
    return [event.code for event in result.events]


def _event(result: wyckoff_events.WyckoffScan, code: str):
    return next((event for event in result.events if event.code == code), None)


# ================================================================ SC 判据
def test_sc_requires_climax_volume_or_low_close():
    """普通新低阴线（量 1.05、收在中位）不应再被标成抛售高潮。

    这是 v4-3 的核心：旧条件量能 ≥1.0 就算高潮，几乎每根阴跌都合格。
    """
    rows = _flat(70, 100.0)
    rows += [(97.0, 97.5, 96.5, 1.05)]          # 跌 3%，但量能只略高、收盘在中位
    bars = _bars(rows)
    volumes = wyckoff_events.relative_volume(bars)
    assert wyckoff_events._find_selling_climax(bars, volumes, 0) is None


def test_sc_accepts_low_close_without_huge_volume():
    """收盘压在当日最低 25% 以内，即使量能不到 1.3，也算恐慌释放。"""
    rows = _flat(70, 100.0)
    rows += [(96.0, 97.0, 95.9, 1.05)]          # 收在最低附近
    bars = _bars(rows)
    volumes = wyckoff_events.relative_volume(bars)
    index = wyckoff_events._find_selling_climax(bars, volumes, 0)
    assert index == len(bars) - 1


# ================================================================ AR 判据
def _scenario_with_ar(ar_offset: int, retrace: float) -> list[Bar]:
    """造一段 SC 之后第 ar_offset 根反弹到 retrace 比例的走势。

    retrace 是"收复进入高潮前那段跌幅的比例"，参照高点是 SC 前 5 根的最高价
    （这里是 100.5，即横盘段的 100 × 1.005）。
    """
    sc_low, sc_high = 90.0, 96.0
    rows = _flat(70, 100.0)
    rows += [(100.0, 100.5, 99.5, 1.0)]          # SC 前最后一根（参照高点基准）
    rows += [((sc_low + sc_high) / 2, sc_high, sc_low, 2.0)]   # SC：放量长阴
    sc_close = (sc_low + sc_high) / 2
    target = sc_low + (100.5 - sc_low) * retrace
    for offset in range(1, 12):
        if offset == ar_offset:
            rows.append((target, target, target * 0.995, 1.0))   # 反弹到目标位
        else:
            rows.append((sc_close, sc_close * 1.003, sc_close * 0.997, 1.0))
    return _bars(rows)


def test_ar_accepts_third_to_seventh_bar_with_enough_retrace():
    bars = _scenario_with_ar(ar_offset=4, retrace=0.6)
    volumes = wyckoff_events.relative_volume(bars)
    sc_index = wyckoff_events._find_selling_climax(bars, volumes, 0)
    assert sc_index is not None
    assert wyckoff_events._find_automatic_rally(bars, sc_index) == sc_index + 4


def test_ar_rejects_too_fast_rebound():
    """第 1—2 根还在恐慌余波里，不算"自动反弹"。"""
    bars = _scenario_with_ar(ar_offset=1, retrace=0.9)
    volumes = wyckoff_events.relative_volume(bars)
    sc_index = wyckoff_events._find_selling_climax(bars, volumes, 0)
    assert wyckoff_events._find_automatic_rally(bars, sc_index) is None


def test_ar_rejects_weak_retrace():
    """只弹 20% 就回落：上沿会窄到没有意义。"""
    bars = _scenario_with_ar(ar_offset=4, retrace=0.2)
    volumes = wyckoff_events.relative_volume(bars)
    sc_index = wyckoff_events._find_selling_climax(bars, volumes, 0)
    assert wyckoff_events._find_automatic_rally(bars, sc_index) is None


# ================================================================ ST 判据
def _accumulation_before_st(st_volume: float) -> list[Bar]:
    """SC → AR → 回踩。回踩那根的量能由参数控制。"""
    rows = _flat(70, 100.0)
    rows += [(93.0, 94.0, 92.0, 2.0)]                       # SC
    rows += [(97.0, 98.0, 96.5, 1.2), (98.0, 99.0, 97.5, 1.2), (98.5, 99.0, 98.0, 1.2)]  # AR
    rows += [(93.5, 94.0, 93.2, st_volume)]                 # 回踩到 SC 低点上方 1.3%
    return _bars(rows)


def test_st_with_more_volume_than_sc_is_invalidated():
    """放量回踩：事件照记，但状态写"已失效（放量回踩）"，且不参与支撑位。"""
    bars = _accumulation_before_st(st_volume=2.6)   # SC 是 2.0，这里用 2.6
    result = wyckoff_events.scan(bars)
    st_event = _event(result, "ST")
    assert st_event is not None
    assert st_event.status == "已失效（放量回踩）"
    assert st_event.is_invalidated is True
    # 失效的 ST 不再充当支撑：支撑位不应等于这根回踩的低点
    assert result.support != st_event.price


def test_st_with_less_volume_than_sc_is_valid():
    bars = _accumulation_before_st(st_volume=1.0)
    result = wyckoff_events.scan(bars)
    st_event = _event(result, "ST")
    assert st_event is not None
    assert st_event.status == "已成立"
    assert st_event.is_invalidated is False


def test_invalidated_prefix_is_recognised_by_model():
    """状态只要以"已失效"开头就算失效，v4 会带原因后缀。"""
    from hengke.models import WyckoffEvent

    event = WyckoffEvent(
        code="ST",
        name="二次测试",
        date="2026-01-01",
        price=1.0,
        volume_ratio=1.0,
        phase="Phase B",
        status="已失效（放量回踩）",
        meaning="",
        observation="",
    )
    assert event.is_invalidated is True


# ================================================================ Test 判据
def test_test_accepts_shrinking_down_bar_with_high_close():
    """缩量阴线但收盘收在当日 40% 以上：这才是"没人卖了"的典型形态。"""
    rows = _flat(70, 100.0)
    rows += [(93.0, 94.0, 92.0, 2.0)]                       # SC
    rows += [(97.0, 98.0, 96.5, 1.2), (98.0, 99.0, 97.5, 1.2), (98.5, 99.0, 98.0, 1.2)]  # AR
    rows += [(96.0, 96.5, 94.5, 0.6)]                       # 缩量下探，收盘在 40% 上方
    bars = _bars(rows)
    volumes = wyckoff_events.relative_volume(bars)
    sc_index = wyckoff_events._find_selling_climax(bars, volumes, 0)
    index = wyckoff_events._find_test(bars, volumes, bars[sc_index].low, sc_index + 1)
    assert index == len(bars) - 1


def test_test_rejects_shrinking_bar_closing_at_low():
    """缩量但收在最低：这不是"没人卖"，是"没人接"。"""
    rows = _flat(70, 100.0)
    rows += [(93.0, 94.0, 92.0, 2.0)]
    rows += [(97.0, 98.0, 96.5, 1.2), (98.0, 99.0, 97.5, 1.2), (98.5, 99.0, 98.0, 1.2)]
    rows += [(94.6, 96.5, 94.5, 0.6)]                       # 收在最低 10%
    bars = _bars(rows)
    volumes = wyckoff_events.relative_volume(bars)
    sc_index = wyckoff_events._find_selling_climax(bars, volumes, 0)
    assert wyckoff_events._find_test(bars, volumes, bars[sc_index].low, sc_index + 1) is None


# ================================================================ Spring 判据
def _spring_scenario(spring_volume: float) -> list[Bar]:
    rows = _flat(70, 100.0)
    rows += [(93.0, 94.0, 92.0, 2.0)]                       # SC，低点 92
    rows += [(97.0, 98.0, 96.5, 1.2), (98.0, 99.0, 97.5, 1.2), (98.5, 99.0, 98.0, 1.2)]  # AR
    rows += [(93.5, 94.0, 93.0, 1.0)]                       # ST
    rows += [(93.0, 93.4, 91.0, spring_volume)]             # 跌破 92 后收回 93 上方
    return _bars(rows)


def test_spring_requires_shrinking_volume():
    volumes_ok = _spring_scenario(spring_volume=0.8)
    volumes_bad = _spring_scenario(spring_volume=2.6)
    for bars, expect in ((volumes_ok, True), (volumes_bad, False)):
        volumes = wyckoff_events.relative_volume(bars)
        sc_index = wyckoff_events._find_selling_climax(bars, volumes, 0)
        found = wyckoff_events._find_spring(bars, volumes, sc_index, sc_index + 4, bars[sc_index].low)
        assert (found is not None) is expect


# ================================================================ SOS 判据
def _sos_scenario(sos_close: float, sos_high: float) -> list[Bar]:
    rows = _flat(70, 100.0)
    rows += [(93.0, 94.0, 92.0, 2.0)]
    rows += [(97.0, 98.0, 96.5, 1.2), (98.0, 99.0, 97.5, 1.2), (98.5, 99.0, 98.0, 1.2)]  # AR 上沿 99
    rows += [(98.0, 98.5, 97.5, 1.0)]                       # 区间内回踩
    rows += [(sos_close, sos_high, 97.6, 1.6)]              # 放量上攻，收盘位置由参数决定
    return _bars(rows)


def test_sos_requires_close_in_top_of_bar():
    strong = _sos_scenario(sos_close=100.2, sos_high=100.4)   # 收在最高附近
    weak = _sos_scenario(sos_close=99.8, sos_high=101.5)      # 冲上去又砸回来
    for bars, expect in ((strong, True), (weak, False)):
        volumes = wyckoff_events.relative_volume(bars)
        sc_index = wyckoff_events._find_selling_climax(bars, volumes, 0)
        ar_index = wyckoff_events._find_automatic_rally(bars, sc_index)
        tr_high = bars[ar_index].high
        index, _ = wyckoff_events._find_sos(bars, volumes, ar_index, tr_high, start=sc_index)
        assert (index is not None) is expect

def test_sos_never_scans_before_sc():
    """AR 缺失时不得从第一根开始扫：否则 2023 年的高价会被当成今天的 SOS。"""
    rows = _flat(70, 100.0)
    rows += [(93.0, 94.0, 92.0, 2.0)]
    bars = _bars(rows)
    volumes = wyckoff_events.relative_volume(bars)
    sc_index = wyckoff_events._find_selling_climax(bars, volumes, 0)
    index, _ = wyckoff_events._find_sos(bars, volumes, None, 99.0, start=sc_index)
    assert index is None


# ================================================================ 新事件词汇表
def test_ps_is_recorded_before_sc():
    """PS：SC 之前那根放量下跌且低点高于 SC 的 K 线。"""
    rows = _flat(70, 100.0)
    rows += [(94.0, 94.5, 93.0, 1.8)]                       # PS：放量下跌，低点 93
    rows += [(93.0, 93.5, 92.5, 1.0)]
    rows += [(89.0, 90.0, 88.5, 2.2)]                       # SC：更低、更小的收盘位置
    rows += [(94.0, 95.0, 93.5, 1.2), (95.5, 96.0, 95.0, 1.2), (96.0, 96.5, 95.5, 1.2)]
    bars = _bars(rows)
    result = wyckoff_events.scan(bars)
    assert "PS" in _codes(result)
    ps_event = _event(result, "PS")
    assert ps_event.price == 93.0
    assert ps_event.date < _event(result, "SC").date


def test_distribution_chain_is_reachable():
    """派发链条：PSY → BC → AR → ST → UTAD → SOW → LPSY。

    夹具要点：前面先走一段 60 根的上行（低点在 80 附近），
    这样后面区间下沿 97.5 被跌破时**不是 60 日新低**，SC 探测器不会响应，
    才能保证走的是派发路径而不是吸筹路径。
    """
    rows = [(80.0 + 20.0 * step / 59, 80.0 + 20.0 * step / 59 + 0.5, 80.0 + 20.0 * step / 59 - 0.5, 1.0)
            for step in range(60)]
    rows += _flat(10, 100.0)
    rows += [(101.0, 101.5, 100.5, 1.4)]                    # PSY
    rows += [(104.0, 105.0, 103.5, 2.0)]                    # BC：创 60 日新高 + 2.97% + 1.8 倍量
    rows += [(100.0, 100.5, 99.0, 1.2), (99.0, 99.5, 98.0, 1.2), (98.5, 99.0, 97.5, 1.2)]  # AR：下沿 97.5
    rows += [(103.5, 104.0, 103.0, 1.2)]                    # ST：反弹回 BC 附近但站不上
    rows += [(101.0, 105.5, 100.5, 1.6)]                    # UTAD：冲过 105 又收回
    rows += [(96.8, 97.5, 96.5, 1.6)]                       # SOW：放量破 97.5，收在下沿
    rows += [(101.0, 101.8, 100.5, 0.8)]                    # LPSY：缩量反抽上半部被压回
    bars = _bars(rows)
    result = wyckoff_events.scan(bars)
    codes = _codes(result)
    for expected in ("PSY", "BC", "AR", "ST", "UTAD", "SOW", "LPSY"):
        assert expected in codes, f"{expected} 未触发：{codes}"
    assert result.phase_code == "Distribution"
    assert result.bias == "偏空"
    assert result.tr_high == 105.0 and result.tr_low == 97.5


def test_accumulation_reaches_phase_e():
    """LPS 之后连续创新高 → Phase E，且盯盘重点从买点变为防守位。"""
    rows = _flat(70, 100.0)
    rows += [(93.0, 94.0, 92.0, 2.0)]                       # SC
    rows += [(97.0, 98.0, 96.5, 1.2), (98.0, 99.0, 97.5, 1.2), (98.5, 99.0, 98.0, 1.2)]  # AR，上沿 99
    rows += [(95.5, 96.0, 95.0, 1.0)]                       # ST：缩量回踩（1.0 < 2.0）
    rows += [(99.8, 100.0, 99.0, 1.5)]                      # SOS：放量收上 99，收在当日 80% 位
    rows += [(99.3, 99.8, 99.0, 1.0)]                       # LPS：缩量回踩不破 99
    rows += [(100.5, 101.0, 100.0, 1.2), (101.5, 102.0, 101.0, 1.2)]   # 连续新高 → Phase E
    bars = _bars(rows)
    result = wyckoff_events.scan(bars)
    codes = _codes(result)
    assert "SOS" in codes and "LPS" in codes and "Phase E" in codes
    assert result.phase_code == "Phase E"
    assert any("持有依据" in item for item in result.next_watch)


# ================================================================ 真实样例回归
def test_real_hstech_events_match_frozen_baseline():
    """离线回归：用仓库里缓存的真实日线跑一遍，锁定 v4 口径下的事件表。

    为什么不联网：日报依赖网络与交易时段，测试必须可重复。
    缓存由 data_provider 写入 data/cache，这里只读。
    """
    from hengke.services import data_provider
    from hengke.services.instruments import build_instrument

    instrument = build_instrument("hstech")
    bars, meta = data_provider.fetch_daily_bars(instrument, history_bars=320, cache_ttl_hours=24 * 365)
    if len(bars) < 200:                                    # 无缓存时跳过实际比对
        return
    result = wyckoff_events.scan(bars)
    codes = _codes(result)
    # 2026-11-25 的 SC 与 2026-11-30 的 AR 是 v4 口径下的确定结构
    sc_event = _event(result, "SC")
    ar_event = _event(result, "AR")
    assert sc_event is not None and ar_event is not None
    assert sc_event.price == 3367.15
    assert ar_event.price == 3686.18
    assert result.tr_low == 3367.15 and result.tr_high == 3686.18
    assert constants.WYCKOFF_SC_VOLUME_STRICT == 1.30
