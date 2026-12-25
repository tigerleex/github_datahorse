"""投递层的测试（P0-0 的护栏）。

为什么单独一个文件：上一轮 22 项测试全绿，但**根本没有覆盖投递层**，
``delivery_controller`` 里漏了 ``from .. import constants``，
``should_deliver()`` 一调用就 NameError，正常日报永远发不出去，而测试毫无察觉。

这里不构造完整 DailyReport（那要几十个字段），只造"投递层真正读到的属性"，
属性缺失会让测试立刻失败——这正是我们想要的效果。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from hengke.controllers import delivery_controller
from hengke.delivery import mailer
from hengke.models import Position


@pytest.fixture()
def stub_report(monkeypatch, tmp_path):
    """一个"够投递层用"的最小报告对象，并把 state 目录指到 tmp_path。"""
    monkeypatch.setattr(delivery_controller.constants, "STATE_DIR", tmp_path)

    tranches = [
        SimpleNamespace(label=f"第{i + 1}档", trigger_price=price, drop_pct=drop)
        for i, (price, drop) in enumerate([(92.0, -8.0), (84.0, -16.0), (74.0, -26.0)])
    ]
    indicators = SimpleNamespace(close=100.0, pct_chg=1.23, low_mid=95.0, high_mid=105.0)
    # 用真实的 Position，不用 SimpleNamespace：投递层现在读 pnl_text()/has_cost_basis，
    # 假对象会把"接口被改坏了"这种真问题掩盖成一条普通的 AttributeError。
    position = Position(currency="HKD", drawdown_ratio=-0.2, cost_price=None)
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
    """邮件/微信都关闭时，deliver() 必须安静跳过，而不是抛异常。

    并且**不能**记为已投递：v3 抓的就是这一点——旧版无论成功与否都写状态，
    用户看到"今天已发过"，其实一条消息都没出去。
    """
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
    assert len(results) == 3                       # 邮件、微信、以及"未记为已投递"的说明
    assert any("邮件未启用" in item for item in results)
    assert any("微信未启用" in item for item in results)
    assert any("不记为已投递" in item for item in results)
    # 没有渠道送达 → 状态文件里不该出现"今天已投"
    assert delivery_controller.should_deliver(stub_report)[0] is True


def test_deliver_marks_delivered_only_when_a_channel_succeeds(
    stub_report, tmp_path, monkeypatch
):
    """只要有一个渠道真送达，就记为已投递，并写明是哪个渠道。"""
    html_path = tmp_path / "report.html"
    html_path.write_text("<html>ok</html>", encoding="utf-8")
    pdf_path = tmp_path / "report.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")

    monkeypatch.setattr(
        delivery_controller.mailer,
        "send_report",
        lambda *a, **k: mailer.DeliveryOutcome(True, "邮件已发送（测试替身）"),
    )
    monkeypatch.setattr(
        delivery_controller.wechat,
        "push_summary",
        lambda *a, **k: mailer.DeliveryOutcome(False, "微信未启用，跳过推送。"),
    )

    settings = {"email": {"enabled": True}, "wechat": {"enabled": False}}
    delivery_controller.deliver(stub_report, settings, html_path=html_path, pdf_path=pdf_path)

    allowed, reason = delivery_controller.should_deliver(stub_report)
    assert allowed is False and "已投递过" in reason
    state = json.loads(
        (tmp_path / "hstech_delivery.json").read_text(encoding="utf-8")
    )
    assert state["channels"] == ["email"]


def test_recipients_string_is_not_split_into_characters():
    """recipients 写成 "a@x.com, b@y.com" 时不能逐字符拼接。"""
    assert mailer._normalize_recipients("a@x.com, b@y.com") == ["a@x.com", "b@y.com"]
    assert mailer._normalize_recipients(["a@x.com"]) == ["a@x.com"]
    assert mailer._normalize_recipients(None) == []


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


def test_mailer_failure_text_does_not_leak_password(monkeypatch):
    """SMTP 失败时异常文本会进日志/告警，授权码不能原样出现。

    旧版的测试只测 ``mask_secret()`` 这个工具函数，没有验证 mailer 异常路径
    **真的调用了**它——工具测通了、调用点没接，等于没修。
    """
    secret = "SUPERSECRET123456"

    class BoomSMTP:
        def __init__(self, *args, **kwargs):
            raise OSError(f"connection refused for user with password {secret}")

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", BoomSMTP)
    outcome = mailer.send_report(
        {
            "enabled": True,
            "smtp_host": "smtp.example.com",
            "smtp_port": 465,
            "use_ssl": True,
            "username": "u@example.com",
            "password": secret,
            "recipients": ["u@example.com"],
        },
        subject="测试",
        html_body="<p>x</p>",
        pdf_path=None,
    )

    assert outcome.ok is False
    assert secret not in outcome.detail
    assert "SUPE" in outcome.detail          # 只留首尾几位，便于定位是哪个账号


def test_wechat_failure_text_does_not_leak_webhook(monkeypatch):
    """企业微信 webhook 里带 key：异常信息必须脱敏。"""
    webhook = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abcdef1234567890"

    def boom(*args, **kwargs):
        raise ConnectionError(f"failed POST {webhook}")

    monkeypatch.setattr(delivery_controller.wechat.requests, "post", boom)
    outcome = delivery_controller.wechat.push_summary(
        {"enabled": True, "channel": "wecom_webhook", "webhook_url": webhook},
        title="t",
        content="c",
    )

    assert outcome.ok is False
    assert "abcdef1234567890" not in outcome.detail
