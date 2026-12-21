"""邮件投递：把 HTML 正文 + PDF 附件发出去。

安全提醒：SMTP 密码（多为"授权码"）只从 config/settings.json 读取，
而这个文件被 .gitignore 排除，不会被提交到 GitHub。

返回 ``DeliveryOutcome`` 而不是字符串：投递去重必须区分"发成功了"和"试过了"。
旧版两者都写"已投递"，于是邮件挂掉的那天，程序以为发过了，第二天照样跳过。
"""

from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path

from .. import constants
from ..utils import mask_secret


@dataclass(frozen=True)
class DeliveryOutcome:
    """一次投递的结果：``ok`` 决定要不要记成"已送达"，``detail`` 给人看。"""

    ok: bool
    detail: str

    def __str__(self) -> str:               # 打印/日志里直接用，不必写 .detail
        return self.detail

    @property
    def skipped(self) -> bool:
        """渠道未启用/配置不全：不算成功，但也不该当成"发送失败"去告警。"""
        return not self.ok and "跳过" in self.detail


def _normalize_recipients(raw: object) -> list[str]:
    """收件人统一成列表。

    配置里写成 ``"a@x.com, b@y.com"`` 很常见；旧版直接 ``", ".join(字符串)``，
    会把它逐字拆成单个字符，最后发出去的邮件收件人是 "a"、"@"、"x"。
    """
    if isinstance(raw, str):
        return [item.strip() for item in raw.split(",") if item.strip()]
    if isinstance(raw, (list, tuple)):
        return [str(item).strip() for item in raw if str(item).strip()]
    return []


def send_report(
    email_config: dict,
    *,
    subject: str,
    html_body: str,
    pdf_path: Path,
    plain_text: str = "",
) -> DeliveryOutcome:
    """发送邮件，返回结果。配置不全时直接返回说明，不抛异常。"""
    if not email_config or not email_config.get("enabled"):
        return DeliveryOutcome(
            False, "邮件未启用（config/settings.json 中 email.enabled = false），跳过发送。"
        )

    sender = email_config.get("sender") or email_config.get("username")
    recipients = _normalize_recipients(email_config.get("recipients"))
    missing = [
        key
        for key, value in {
            "smtp_host": email_config.get("smtp_host"),
            "username": email_config.get("username"),
            "password": email_config.get("password"),
            "sender": sender,
        }.items()
        if not value
    ]
    if missing or not recipients:
        return DeliveryOutcome(
            False, f"邮件配置不完整，缺少：{', '.join(missing) or 'recipients'}，已跳过。"
        )

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message.set_content(plain_text or "本邮件包含 PDF 附件，请用支持 HTML 的邮件客户端查看完整内容。")
    message.add_alternative(html_body, subtype="html")

    if pdf_path and Path(pdf_path).exists():
        message.add_attachment(
            Path(pdf_path).read_bytes(),
            maintype="application",
            subtype="pdf",
            filename=Path(pdf_path).name,
        )

    host = email_config["smtp_host"]
    port = int(email_config.get("smtp_port", 465))
    use_ssl = bool(email_config.get("use_ssl", True))

    # 一次不通不代表封了：465 被网络拦时，994（SSL）或 25（STARTTLS）常还能走。
    # 旧项目 C:\python_learn\work buddy\get_BSpoint 就是这么回退才始终发得出去。
    candidates = [(port, use_ssl)]
    for fallback in ((994, True), (25, False)):
        if fallback not in candidates:
            candidates.append(fallback)

    errors: list[str] = []
    # 异常文本会进日志、也可能进"告警微信"，授权码绝不能原样出现
    secret = str(email_config.get("password") or "")
    for candidate_port, candidate_ssl in candidates:
        try:
            if candidate_ssl:
                context = ssl.create_default_context()
                with smtplib.SMTP_SSL(host, candidate_port, timeout=30, context=context) as server:
                    server.login(email_config["username"], email_config["password"])
                    server.send_message(message)
            else:
                with smtplib.SMTP(host, candidate_port, timeout=30) as server:
                    server.starttls(context=ssl.create_default_context())
                    server.login(email_config["username"], email_config["password"])
                    server.send_message(message)
        except Exception as exc:            # noqa: BLE001 - 换下一个端口继续试
            detail = f"{candidate_port}: {type(exc).__name__} {exc}"
            if secret:
                detail = detail.replace(secret, mask_secret(secret))
            errors.append(detail)
            continue
        return DeliveryOutcome(
            True,
            f"邮件已发送至 {', '.join(recipients)}（{host}:{candidate_port}）",
        )

    return DeliveryOutcome(False, "邮件发送失败（三个端口都试过）：" + "；".join(errors))
