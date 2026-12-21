"""投递层的测试（P0-0 的护栏）。

为什么单独一个文件：上一轮 22 项测试全绿，但**根本没有覆盖投递层**，
``delivery_controller`` 里漏了 ``from .. import constants``，
``should_deliver()`` 一调用就 NameError，正常日报永远发不出去，而测试毫无察觉。

这里不构造完整 DailyReport（那要几十个字段），只造"投递层真正读到的属性"，
属性缺失会让测试立刻失败——这正是我们想要的效果。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hengke.controllers import delivery_controller


@pytest.fixture()
def stub_report(monkeypatch, tmp_path):
    """一个"够投递层用"的最小报告对象，并把 state 目录指到 tmp_path。"""
    monkeypatch.setattr(delivery_controller.constants, "STATE_DIR", tmp_path)

    tranches = [
        SimpleNamespace(label=f"第{i + 1}档", trigger_price=price, drop_pct=drop)
        for i, (price, drop) in enumerate([(92.0, -8.0), (84.0, -16.0), (74.0, -26.0)])
    ]
    indicators = SimpleNamespace(close=100.0, pct_chg=1.23, low_mid=95.0, high_mid=105.0)
    position = SimpleNamespace(floating_pnl=lambda price: -20.0)
    wyckoff = SimpleNamespace(phase="吸筹", bias="中性", support=92.0, resistance=110.0)
    plan = SimpleNamespace(today_actions=["不主动买，等回踩"], tranches=tranches)

    return SimpleNamespace(
        instrument=SimpleNamespace(key="hstech", name="恒生科技指数", currency="HKD"),
        report_date="2026-12-21",
        headline="多空僵持，维持底仓",
        indicators=indicators,
        position=position,
        wyckoff=wyckoff,
        plan=plan,
    )


def test_should_deliver_first_time_true(stub_report):
    allowed, reason = delivery_controller.should_deliver(stub_report)
    assert allowed is True
    assert reason == ""


def test_should_deliver_same_day_false(stub_report):
    delivery_controller.mark_delivered(stub_report)
    allowed, reason = delivery_controller.should_deliver(stub_report)
    assert allowed is False
    assert "已投递过" in reason


def test_should_deliver_force_overrides(stub_report):
    delivery_controller.mark_delivered(stub_report)
    allowed, reason = delivery_controller.should_deliver(stub_report, force=True)
    assert allowed is True
    assert "强制" in reason


def test_deliver_skips_disabled_channels(stub_report, tmp_path):
    """邮件/微信都关闭时，deliver() 必须安静跳过，而不是抛异常。"""
    html_path = tmp_path / "report.html"
    html_path.write_text("<html>ok</html>", encoding="utf-8")
    pdf_path = tmp_path / "report.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")

    settings = {
        "email": {"enabled": False},
        "wechat": {"enabled": False},
    }
    results = delivery_controller.deliver(
        stub_report, settings, html_path=html_path, pdf_path=pdf_path
    )
    assert len(results) == 2
    assert any("邮件未启用" in item for item in results)
    assert any("微信未启用" in item for item in results)
    # 跳过也要记一次"已投递"，否则同一份报告会被反复尝试发送
    assert delivery_controller.should_deliver(stub_report)[0] is False


def test_wechat_markdown_uses_nearest_tranche(stub_report):
    """微信摘要必须显示"最近一档"（92），而不是循环覆盖后的最远一档。"""
    text = delivery_controller._build_wechat_markdown(stub_report)
    assert "92" in text
    assert "84" not in text


def test_mask_secret_hides_webhook_key():
    from hengke.utils import mask_secret

    key = "28b1d32c-1e93-4013-a609-fee3349c2b6a"
    masked = mask_secret(key)
    assert masked.startswith("28b1")
    assert key not in masked
