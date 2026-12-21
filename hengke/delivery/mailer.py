"""邮件投递：把 HTML 正文 + PDF 附件发出去。

安全提醒：SMTP 密码（多为"授权码"）只从 config/settings.json 读取，
而这个文件被 .gitignore 排除，不会被提交到 GitHub。
"""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

from .. import constants
from ..utils import mask_secret


def send_report(
    email_config: dict,
    *,
    subject: str,
    html_body: str,
    pdf_path: Path,
    plain_text: str = "",
) -> str:
    """发送邮件，返回结果描述。配置不全时直接返回说明，不抛异常。"""
    if not email_config or not email_config.get("enabled"):
        return "邮件未启用（config/settings.json 中 email.enabled = false），跳过发送。"

    sender = email_config.get("sender") or email_config.get("username")
    recipients = email_config.get("recipients") or []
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
        return f"邮件配置不完整，缺少：{', '.join(missing) or 'recipients'}，已跳过。"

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
        return (
            f"邮件已发送至 {', '.join(recipients)}"
            f"（{host}:{candidate_port}）"
        )

    return "邮件发送失败（三个端口都试过）：" + "；".join(errors)
