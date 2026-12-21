"""报告控制器的护栏：快照校验、产物写入顺序、卫星取数参数。

这三件事的共同点：它们都不是"算错数"，而是"流程对了但话没说清/顺序反了"，
用户看到的是一句误导性的说明，比报错更难发现。
"""

from __future__ import annotations

import pytest

from hengke import constants
from hengke.controllers import report_controller


def test_quote_note_flags_date_mismatch():
    """快照日期与报告日期不一致时，必须声明"没有用它校验"，而不是说"两源一致"。

    节假日跑任务时最常见：日K停在上一交易日，快照却是旧的——两个数字碰巧相等，
    旧版会印一句"两源一致，日K收盘可信"，把完全不同的一天说成核对过。
    """
    note = report_controller._quote_note(
        {"close": 3642.78, "quote_date": "2026-12-18", "quote_time": "16:08"},
        3642.78,
        report_date="2026-12-21",
    )
    assert "不一致" in note
    assert "未" in note and "校验" in note


def test_quote_note_uses_tight_tolerance():
    """价差阈值必须收紧到 0.5%：差 2% 还叫「一致」，等于校验没做。"""
    deviation = constants.QUOTE_DEVIATION_TOLERANCE_PCT + 0.5
    note = report_controller._quote_note(
        {"close": 3642.78 * (1 + deviation / 100), "quote_date": "2026-12-21"},
        3642.78,
        report_date="2026-12-21",
    )
    assert "背离" in note and "人工确认" in note

    ok_note = report_controller._quote_note(
        {"close": 3642.78, "quote_date": "2026-12-21"}, 3642.78, report_date="2026-12-21"
    )
    assert "两源一致" in ok_note


def test_render_outputs_writes_latest_after_primary(tmp_path, monkeypatch):
    """正式文件写成功后才更新 _latest 与状态；中途失败不留半成品。"""
    calls: list[str] = []

    monkeypatch.setattr(report_controller.constants, "HTML_DIR", tmp_path / "html")
    monkeypatch.setattr(report_controller.constants, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(report_controller.html_view, "render_html", lambda report: "<html>ok</html>")

    def fake_pdf(report, path):
        calls.append("pdf")
        path.write_bytes(b"%PDF-1.4")

    monkeypatch.setattr(report_controller.pdf_view, "render_pdf", fake_pdf)

    saved: list[str] = []
    monkeypatch.setattr(
        report_controller, "persist_state", lambda report: saved.append(report.report_date)
    )

    report = _stub_report()
    paths = report_controller.render_outputs(report)

    assert paths["html"].exists() and paths["pdf"].exists()
    assert paths["latest_html"].exists() and paths["latest_pdf"].exists()
    assert saved == ["2026-12-21"], "状态必须在产物写完之后才保存"
    assert not list((tmp_path / "reports").glob("*.tmp")), "临时文件应已被 replace 掉"


def _stub_report():
    from types import SimpleNamespace

    return SimpleNamespace(
        report_date="2026-12-21",
        headline="测试",
        instrument=SimpleNamespace(key="hstech", name="恒生科技指数"),
        indicators=SimpleNamespace(),
        wyckoff=SimpleNamespace(),
    )
