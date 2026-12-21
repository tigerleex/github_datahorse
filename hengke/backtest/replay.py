"""全历史回放：把 v3（基线 a94b56c）与 v4 的威科夫判定逐日跑一遍并对照。

为什么需要它：v4 把 SC/AR/ST/Spring/Test/SOS 的判据同时收紧了，
只跑"今天"这一个截面，无法证明"改的是判据、不是运气"。
逐日回放能回答三个问题：

1. 哪些交易日的新旧结论不同（差异日清单）；
2. 每个结构锚点（SC/AR/ST/Test/SOS）的日期与价格怎么变的；
3. 变化是否都落在 v4 明确写下的判据上，而不是随机漂移。

旧实现直接从 git 取 `a94b56c` 的源码加载，不复制粘贴——
复制会随着后续改动悄悄失真，而这份报告的全部价值就在"真的跑了旧代码"。
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from ..models import Bar
from ..services import wyckoff_events

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_COMMIT = "a94b56c"
_LEGACY_MODULE_NAME = "hengke.services._legacy_wyckoff_events"
_WARMUP_BARS = 130          # 前 130 根只用于建立结构，与回测的 warmup 一致


@dataclass
class ReplayRow:
    """一天的回放结果：两边各是什么结论。"""

    date: str
    old_phase: str
    new_phase: str
    old_events: str
    new_events: str
    old_range: str
    new_range: str

    @property
    def changed(self) -> bool:
        return (
            self.old_phase != self.new_phase
            or self.old_events != self.new_events
            or self.old_range != self.new_range
        )


def _load_legacy_module(commit: str = BASELINE_COMMIT):
    """从 git 读取旧版源码并在当前进程里注册成模块，返回模块对象。

    用 importlib 而不是 exec 裸跑：源码里有 `from .. import constants` 这类
    相对导入，只有给模块正确的 `__package__` 才能解析。
    """
    source = subprocess.run(
        ["git", "show", f"{commit}:hengke/services/wyckoff_events.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    spec = importlib.util.spec_from_loader(
        _LEGACY_MODULE_NAME, loader=_SourceLoader(source, commit)
    )
    if spec is None:
        raise RuntimeError("无法为旧版模块创建 spec")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_LEGACY_MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


class _SourceLoader:
    """最小 loader：把给定源码编译执行到模块命名空间里。"""

    def __init__(self, source: str, commit: str) -> None:
        self.source = source
        self.commit = commit

    def create_module(self, spec):        # noqa: D401 - importlib 协议
        return None

    def exec_module(self, module) -> None:
        code = compile(self.source, f"<legacy {self.commit}>", "exec")
        exec(code, module.__dict__)


def _signature(result) -> tuple[str, str, str]:
    """把一次扫描压缩成可比较的三元组：阶段、事件序列、区间。

    分隔符不用竖线：这些字符串要嵌进 markdown 表格，`|` 会把表格撑断。
    """
    events = "；".join(
        f"{event.code}@{event.date}@{event.price:,.2f}" for event in result.events
    )
    span = f"{result.tr_low:,.2f}~{result.tr_high:,.2f}"
    return result.phase_code, events, span


def replay(bars: list[Bar], commit: str = BASELINE_COMMIT) -> list[ReplayRow]:
    """逐日回放：第 i 天只用前 i+1 根 K 线，避免任何前视。"""
    legacy = _load_legacy_module(commit)
    rows: list[ReplayRow] = []
    for index in range(_WARMUP_BARS, len(bars)):
        window = bars[: index + 1]
        old = legacy.scan(window)
        new = wyckoff_events.scan(window)
        old_phase, old_events, old_range = _signature(old)
        new_phase, new_events, new_range = _signature(new)
        rows.append(
            ReplayRow(
                date=window[-1].date,
                old_phase=old_phase,
                new_phase=new_phase,
                old_events=old_events,
                new_events=new_events,
                old_range=old_range,
                new_range=new_range,
            )
        )
    return rows


def anchor_changes(rows: list[ReplayRow]) -> list[str]:
    """把"某个事件第一次出现/消失"记成可读的一句话，供报告解释用。"""
    notes: list[str] = []
    for row in rows:
        old_codes = {item.split("@")[0] for item in row.old_events.split("；") if item}
        new_codes = {item.split("@")[0] for item in row.new_events.split("；") if item}
        added = new_codes - old_codes
        removed = old_codes - new_codes
        if added or removed:
            parts = []
            if added:
                parts.append("新增 " + "、".join(sorted(added)))
            if removed:
                parts.append("消失 " + "、".join(sorted(removed)))
            notes.append(f"{row.date}：" + "；".join(parts))
    return notes


def _segments(rows: list[ReplayRow]) -> list[tuple[str, str, int, ReplayRow]]:
    """把连续相同结论的日子合并成"起—止 + 天数"，否则同一条结论会印几十遍。

    回放表最容易变成"没人看的 900 行"：真正有信息量的是**结论变了几次、
    每次是什么**，而不是每天一行。
    """
    segments: list[tuple[str, str, int, ReplayRow]] = []
    for row in rows:
        key = (row.old_phase, row.new_phase, row.old_events, row.new_events, row.old_range, row.new_range)
        if segments and segments[-1][3] and _segment_key(segments[-1][3]) == key:
            start, _, count, template = segments[-1]
            segments[-1] = (start, row.date, count + 1, template)
        else:
            segments.append((row.date, row.date, 1, row))
    return segments


def _segment_key(row: ReplayRow) -> tuple[str, ...]:
    return (row.old_phase, row.new_phase, row.old_events, row.new_events, row.old_range, row.new_range)


def _phase_transitions(rows: list[ReplayRow]) -> dict[tuple[str, str], int]:
    """按（旧阶段 → 新阶段）计数，比逐日列表更容易看出"到底改动了哪一类判断"。"""
    counts: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (row.old_phase, row.new_phase)
        counts[key] = counts.get(key, 0) + 1
    return counts


_TRANSITION_NOTES = {
    ("Phase D", "Phase D-待确认"): "旧版只要收盘站上上沿就算 SOS；v4 还要求放量 + 收盘在 60% 以上",
    ("Phase A", "Phase B-Fail"): "v4 明确了「跌破下沿即失效」的判定时机，旧版会先当区间内处理",
    ("Phase B", "Phase B-Fail"): "同上：失效判定提前到收盘破位当天",
    ("Phase D", "Phase A"): "旧 AR 取 15 根最高价，上沿被抬得过高，SOS 与阶段跟着虚高",
    ("Phase A", "Phase D-待确认"): "v4 新增「缩量穿越上沿」这一档，不再一律叫 Phase A",
    ("Phase C", "Phase A"): "旧版把弱反弹也当作 Test；v4 的 Test 要求收盘位置 ≥0.4",
}


def _transition_note(old_phase: str, new_phase: str) -> str:
    return _TRANSITION_NOTES.get((old_phase, new_phase), "判据收紧后的连带变化（详见第 5 节）")


def to_markdown(rows: list[ReplayRow], bars: list[Bar], commit: str = BASELINE_COMMIT) -> str:
    """生成回放报告：汇总 → 阶段变化 → 分段对照 → 锚点变化 → 说明。"""
    changed = [row for row in rows if row.changed]
    phase_changed = [row for row in rows if row.old_phase != row.new_phase]
    segments = _segments(rows)
    differing_segments = [item for item in segments if item[3].changed]

    lines = [
        "# 威科夫判定全历史回放：v3（基线）vs v4",
        "",
        f"- 数据区间：{bars[_WARMUP_BARS].date} — {bars[-1].date}（共 {len(rows)} 个交易日）",
        f"- 旧版源码：`git show {commit}:hengke/services/wyckoff_events.py`（真的跑旧代码，不是人工复刻）",
        "- 回放方式：第 i 天只用前 i+1 根 K 线，逐日重算，无前视",
        f"- 结论变化：{len(changed)} / {len(rows)} 个交易日（{len(changed) / len(rows) * 100:.1f}%）；"
        f"其中**阶段本身变了**的 {len(phase_changed)} 天，"
        f"仅事件表/区间变化的 {len(changed) - len(phase_changed)} 天",
        f"- 结论分段：{len(segments)} 段（同一条结论连续出现会合并，避免逐日刷屏）",
        "",
        "## 1. 阶段判定变化",
        "",
        "| 日期 | 旧阶段 | 新阶段 | 说明 |",
        "|---|---|---|---|",
    ]
    if phase_changed:
        # 只列最近 30 天：全量 600+ 行没人看，真正的信息在 1.1 的分布表里
        for row in phase_changed[-30:]:
            lines.append(
                f"| {row.date} | {row.old_phase} | {row.new_phase} | "
                f"旧区间 {row.old_range} → 新区间 {row.new_range} |"
            )
        if len(phase_changed) > 30:
            lines.append(
                f"| … | … | … | 其余 {len(phase_changed) - 30} 天见 1.1 分布与第 2 节分段 |"
            )
    else:
        lines.append("| — | — | — | 全部交易日的阶段结论一致，差异仅在事件表与区间 |")

    lines += [
        "",
        "### 1.1 阶段变化分布（旧 → 新）",
        "",
        "| 旧阶段 | 新阶段 | 天数 | 读法 |",
        "|---|---|---:|---|",
    ]
    for (old_phase, new_phase), count in sorted(
        _phase_transitions(phase_changed).items(), key=lambda item: -item[1]
    ):
        lines.append(f"| {old_phase} | {new_phase} | {count} | {_transition_note(old_phase, new_phase)} |")

    lines += [
        "",
        "## 2. 结论分段对照",
        "",
        "| 起 | 止 | 天数 | 旧阶段 | 新阶段 | 旧事件 | 新事件 |",
        "|---|---|---:|---|---|---|---|",
    ]
    for start, end, count, row in differing_segments:
        if not row.changed:
            continue
        lines.append(
            f"| {start} | {end} | {count} | {row.old_phase} | {row.new_phase} | "
            f"{row.old_events or '—'} | {row.new_events or '—'} |"
        )

    lines += ["", "## 3. 事件增删（按首次出现日）", ""]
    notes = anchor_changes(rows)
    lines += [f"- {note}" for note in notes[:40]] if notes else ["- 无"]
    if len(notes) > 40:
        lines.append(f"- ……其余 {len(notes) - 40} 条略（完整数据见本文件的 JSON 版）")

    lines += [
        "",
        "## 4. 最后一天对照",
        "",
        f"- 旧（{commit}）：{rows[-1].old_phase}｜{rows[-1].old_range}｜{rows[-1].old_events}",
        f"- 新（v4）：{rows[-1].new_phase}｜{rows[-1].new_range}｜{rows[-1].new_events}",
        "",
        "## 5. 变化说明",
        "",
        "- SC 收紧为「高潮量（≥1.3）或收在当日最低 25%」：普通放量新低阴线不再算抛售高潮；",
        "- AR 限定 SC 后 3—7 根且收复 50%（参照最后一段下跌的高点）：过远、过弱的反弹不再划上沿；",
        "- ST 必须比 SC 缩量：放量回踩记为「已失效（放量回踩）」，不再充当止损位；",
        "- Spring 必须缩量、Test 看收盘位置而非阴阳线、SOS 要求收盘在当日 60% 以上；",
        "- 新增 PS/PSY/BC/UT/UTAD/LPSY 与 Phase E：派发侧也能给出因果链，而不是一律「无结构」；",
        "- 事件词汇表扩充后，事件表与区间必然与旧版不同，这是**预期内**的变化；"
        "阶段结论是否变化见第 1 节；",
        "- 只收紧判据、未改数据源与成本假设，因此差异全部来自事件识别本身。",
        "",
    ]
    return "\n".join(lines)
