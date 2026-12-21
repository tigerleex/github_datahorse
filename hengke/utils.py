"""通用工具：日志、JSON 读写、HTTP 请求、日期与格式化。

这些是与业务无关的"基础设施"，放在一处，避免各模块各写一套。
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from . import constants


# ---------------------------------------------------------------- 日志
def setup_logging(verbose: bool = False) -> logging.Logger:
    """控制台 + 文件双输出。定时任务运行时靠日志文件排查问题。

    必须在程序入口调用一次。重复调用不会重复加 handler，但会**更新日志级别**
    ——旧版遇到已有 handler 就直接 return，导致各模块 import 期的默认配置
    把 ``--verbose`` 永久锁死，参数形同虚设。
    """
    constants.LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("hengke")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)

    if logger.handlers:                     # 已配置过：只更新级别即可
        return logger

    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter(constants.LOG_FORMAT, constants.LOG_DATE_FORMAT))
    logger.addHandler(console)

    # 单一日志文件策略：data/logs/daily.log（按月切分的 run_YYYYMM.log 已废弃）
    log_file = constants.LOG_DIR / "daily.log"
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(constants.LOG_FORMAT, constants.LOG_DATE_FORMAT))
    logger.addHandler(file_handler)
    return logger


def mask_secret(text: str, keep: int = 4) -> str:
    """把日志里的 webhook key / 授权码 / 密码抹掉，只留首尾几位。

    定时任务日志会被长期保存，完整的 key 落盘等于把推送权限写在文件里。
    """
    if not text:
        return text
    if len(text) <= keep * 2:
        return "*" * len(text)
    return f"{text[:keep]}{'*' * (len(text) - keep * 2)}{text[-keep:]}"


# ---------------------------------------------------------------- JSON 读写
def read_json(path: Path, default: Any = None) -> Any:
    """读 JSON；文件不存在或损坏时返回 default，不抛异常。"""
    try:
        with path.open("r", encoding="utf-8") as fp:
            return json.load(fp)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path: Path, payload: Any) -> None:
    """原子写入：先写临时文件 → flush+fsync → 再替换。

    为什么要把 ``fsync`` 写出来：只做 ``replace`` 能保证"不会读到半个文件"，
    但断电时数据可能还在操作系统的页缓存里没落盘，重启后就是"文件在、内容旧"。
    状态文件一旦这样，第二天去重与对比都会用到错的数据。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=2)
        fp.flush()
        os.fsync(fp.fileno())
    tmp.replace(path)


# ---------------------------------------------------------------- HTTP
def http_get(url: str, *, referer: str | None = None, timeout: int | None = None) -> str:
    """带重试的 GET，返回文本。

    重试的意义：行情接口偶尔抖动，定时任务没人盯着，必须自己能扛一次失败。
    注意 Referer：新浪行情接口不加它会直接返回 403。
    """
    timeout = timeout or constants.HTTP_TIMEOUT
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
        ),
        "Accept": "*/*",
    }
    if referer:
        headers["Referer"] = referer

    last_error: Exception | None = None
    for attempt in range(1, constants.HTTP_RETRY + 1):
        try:
            response = requests.get(url, headers=headers, timeout=timeout)
            response.raise_for_status()
            # 行情接口多为 GBK，但 JSON 部分是 UTF-8，交由调用方按需解码
            return response.content.decode("utf-8", errors="replace")
        except Exception as exc:            # noqa: BLE001 - 网络异常种类多，统一兜住重试
            last_error = exc
            if attempt < constants.HTTP_RETRY:
                time.sleep(1.5 * attempt)   # 退避：1.5s、3s
    raise RuntimeError(f"请求失败（已重试 {constants.HTTP_RETRY} 次）: {url} -> {last_error}")


# ---------------------------------------------------------------- 日期
def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def days_between(date_a: str, date_b: str) -> int:
    """两个 YYYY-MM-DD 之间相差的自然日数。"""
    fmt = "%Y-%m-%d"
    return abs((datetime.strptime(date_b, fmt) - datetime.strptime(date_a, fmt)).days)


def is_cache_fresh(fetched_at: str | None, ttl_hours: int) -> bool:
    """缓存是否仍在有效期内。"""
    if not fetched_at:
        return False
    try:
        fetched = datetime.strptime(fetched_at, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return datetime.now() - fetched < timedelta(hours=ttl_hours)


# ---------------------------------------------------------------- 格式化
def fmt_amount(value: float, currency: str = "HKD") -> str:
    """把金额格式化成"亿/万亿"，便于阅读。"""
    unit = "港元" if currency == "HKD" else "元"
    if value >= 1e12:
        return f"{value / 1e12:.2f}万亿{unit}"
    if value >= 1e8:
        return f"{value / 1e8:.1f}亿{unit}"
    if value >= 1e4:
        return f"{value / 1e4:.1f}万{unit}"
    return f"{value:.0f}{unit}"


def fmt_pct(value: float, digits: int = 2) -> str:
    """百分比，自动带正负号。"""
    return f"{value:+.{digits}f}%"


def fmt_price(value: float, digits: int = 2) -> str:
    return f"{value:,.{digits}f}"


def strip_label_prefix(text: str, prefixes: tuple[str, ...] = ("结构含义：", "结构对操作的含义：")) -> str:
    """去掉正文自带的小标题词，避免和版面标签重复。

    视图层要给每段配标签，服务层也喜欢在句子开头写"结构含义："，两边都写一遍
    就会印成"结构对操作的含义：结构含义：…"。标签归视图层，内容归服务层。
    """
    for prefix in prefixes:
        if text.startswith(prefix):
            return text[len(prefix):]
    return text
