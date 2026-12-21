"""微信推送：支持三种常见通道，配置里二选一即可。

为什么不在代码里直接调"微信个人号"：微信官方不提供个人号接口，
第三方协议登录既违反用户协议也有封号风险。合规且稳定的做法是：

    ① Server酱（sct.ftqq.com）      —— 最简单，扫码绑定后拿一个 key
    ② PushPlus（pushplus.plus）     —— 免费额度大，支持 Markdown
    ③ 企业微信群机器人 webhook       —— 最稳，适合长期自动化

三者都只是"发一条消息到你的微信"，不需要登录你的账号。
"""

from __future__ import annotations

import requests

from .. import constants
from ..utils import mask_secret


def push_summary(wechat_config: dict, *, title: str, content: str) -> str:
    """推送一条 Markdown 摘要，返回结果描述。"""
    if not wechat_config or not wechat_config.get("enabled"):
        return "微信未启用（config/settings.json 中 wechat.enabled = false），跳过推送。"

    channel = (wechat_config.get("channel") or "").strip().lower()
    try:
        if channel == "serverchan":
            return _push_serverchan(wechat_config, title, content)
        if channel == "pushplus":
            return _push_pushplus(wechat_config, title, content)
        if channel in ("wecom_webhook", "wecom"):
            return _push_wecom(wechat_config, title, content)
        return f"未知的微信通道：{channel or '(空)'}，可选 serverchan / pushplus / wecom_webhook。"
    except Exception as exc:                # noqa: BLE001
        # 异常里可能带完整 webhook URL（含 key），日志与告警里必须脱敏
        detail = f"{type(exc).__name__}: {exc}"
        for key_name in ("webhook_url", "serverchan_key", "pushplus_token"):
            secret = str(wechat_config.get(key_name) or "")
            if secret:
                detail = detail.replace(secret, mask_secret(secret))
        return f"微信推送失败：{detail}"


# ---------------------------------------------------------------- 各通道实现
def _push_serverchan(config: dict, title: str, content: str) -> str:
    key = config.get("serverchan_key")
    if not key:
        return "Server酱 缺少 serverchan_key，已跳过。"
    response = requests.post(
        f"https://sctapi.ftqq.com/{key}.send",
        data={"title": title[:32], "desp": content},
        timeout=constants.HTTP_TIMEOUT,
    )
    payload = response.json()
    if payload.get("code") == 0:
        return "Server酱 推送成功。"
    return f"Server酱 返回异常：{payload}"


def _push_pushplus(config: dict, title: str, content: str) -> str:
    token = config.get("pushplus_token")
    if not token:
        return "PushPlus 缺少 pushplus_token，已跳过。"
    response = requests.post(
        "https://www.pushplus.plus/send",
        json={
            "token": token,
            "title": title,
            "content": content,
            "template": "markdown",
        },
        timeout=constants.HTTP_TIMEOUT,
    )
    payload = response.json()
    if payload.get("code") == 200:
        return "PushPlus 推送成功。"
    return f"PushPlus 返回异常：{payload}"


def _push_wecom(config: dict, title: str, content: str) -> str:
    webhook = config.get("webhook_url")
    if not webhook:
        return "企业微信 缺少 webhook_url，已跳过。"
    # 企业微信 markdown 消息上限 4096 **字节**，中文一字 3 字节，
    # 按字节而不是字符截断，否则照样会被 40058 拒收。
    body = _truncate_bytes(f"**{title}**\n{content}", 3800)
    response = requests.post(
        webhook,
        json={"msgtype": "markdown", "markdown": {"content": body}},
        timeout=constants.HTTP_TIMEOUT,
    )
    payload = response.json()
    if payload.get("errcode") == 0:
        return "企业微信机器人 推送成功。"
    return f"企业微信 返回异常：{payload}"


def _truncate_bytes(text: str, limit: int) -> str:
    """按 UTF-8 字节数截断，保证不切断半个汉字。"""
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    return encoded[:limit].decode("utf-8", errors="ignore") + "…"
