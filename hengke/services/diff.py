"""方案对比层：拿今天的结论与"昨天保存的快照"逐项比对。

这是需求里"对前一天的方案做完善、备注和偏移的解释"的实现方式：
程序每天收盘后存一份轻量快照（日期、收盘、阶段、箱体位置、量比、建议），
第二天再算完，就能自动指出"哪里变了、为什么变、原方案要不要改"。
"""

from __future__ import annotations

from typing import Any

from .. import constants
from ..models import Change, IndicatorSnapshot, WyckoffView
from ..utils import read_json, write_json


def state_path(key: str):
    return constants.STATE_DIR / f"{key}_state.json"


def load_previous_state(key: str) -> dict[str, Any] | None:
    """读昨日快照；没有则返回 None（首次运行）。"""
    return read_json(state_path(key))


def save_current_state(
    key: str,
    *,
    report_date: str,
    ind: IndicatorSnapshot,
    wyckoff: WyckoffView,
    headline: str,
) -> None:
    """保存当日快照，供下一个交易日比对。"""
    write_json(
        state_path(key),
        {
            "report_date": report_date,
            "close": ind.close,
            "pct_chg": ind.pct_chg,
            "ma20": ind.ma.get(20),
            "phase": wyckoff.phase,
            "position_in_range": round(ind.position_in_mid_range * 100, 1),
            "volume_ratio": round(ind.volume_ratio, 2),
            "headline": headline,
        },
    )


def build_changes(
    previous: dict[str, Any] | None,
    *,
    report_date: str,
    ind: IndicatorSnapshot,
    wyckoff: WyckoffView,
    headline: str,
) -> list[Change]:
    """生成偏移说明列表。"""
    if not previous:
        return [
            Change(
                item="历史基线",
                yesterday="无（首次运行）",
                today="已建立快照",
                note="从明天起，报告会自动对比前一日的结论并解释偏移原因。",
            )
        ]

    changes: list[Change] = []

    prev_date = previous.get("report_date", "—")
    if prev_date != report_date:
        changes.append(
            Change(
                item="数据截止日",
                yesterday=str(prev_date),
                today=report_date,
                note="已切换到最新可得交易日的数据。",
            )
        )

    prev_close = float(previous.get("close") or 0)
    if prev_close:
        move = (ind.close - prev_close) / prev_close * 100
        changes.append(
            Change(
                item="收盘价",
                yesterday=f"{prev_close:,.2f}",
                today=f"{ind.close:,.2f}",
                note=f"较上一份报告{'上涨' if move >= 0 else '下跌'} {abs(move):.2f}%"
                + ("，价格重心上移。" if move > 1 else ("，价格重心下移。" if move < -1 else "，基本持平。")),
            )
        )

    prev_phase = str(previous.get("phase", "—"))
    if prev_phase != wyckoff.phase:
        changes.append(
            Change(
                item="威科夫阶段",
                yesterday=prev_phase,
                today=wyckoff.phase,
                note="阶段切换意味着操作策略要跟着变，请以今日情景表为准。",
            )
        )

    prev_pos = previous.get("position_in_range")
    if prev_pos is not None:
        delta = ind.position_in_mid_range * 100 - float(prev_pos)
        if abs(delta) >= 5:
            changes.append(
                Change(
                    item="箱体位置",
                    yesterday=f"{float(prev_pos):.0f}%",
                    today=f"{ind.position_in_mid_range * 100:.0f}%",
                    note=("价格向上离开箱体下沿，补仓的紧迫性下降。" if delta > 0 else "价格向箱体下沿靠拢，补仓档位更近了。"),
                )
            )

    prev_volume = previous.get("volume_ratio")
    if prev_volume is not None:
        delta = ind.volume_ratio - float(prev_volume)
        if abs(delta) >= 0.2:
            changes.append(
                Change(
                    item="量比",
                    yesterday=f"{float(prev_volume):.2f}",
                    today=f"{ind.volume_ratio:.2f}",
                    note=("量能明显放大，方向选择可能临近。" if delta > 0 else "量能萎缩，短期难有大行情。"),
                )
            )

    prev_headline = str(previous.get("headline", ""))
    if prev_headline and prev_headline != headline:
        changes.append(
            Change(
                item="当日结论",
                yesterday=prev_headline,
                today=headline,
                note="结论变化需追溯原因：若因价格波动导致，按新情景执行；若因规则调整导致，以最新规则为准。",
            )
        )

    if not changes:
        changes.append(
            Change(
                item="结论",
                yesterday="与今日一致",
                today="维持不变",
                note="各项指标变化都在噪声范围内，原有方案继续有效。",
            )
        )
    return changes
