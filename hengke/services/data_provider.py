"""数据提供层：负责"从哪儿拿数据"以及"怎么缓存"。

设计要点
1. **先本地后网络**：每次运行先看 data/cache 里的 JSON，未过期就直接用，过期才联网。
   这样 9:00 定时任务不会因为接口抖动而失败，也方便你在断网时回看历史。
2. **数据源可替换**：对外只暴露 `fetch_daily_bars()`，换成别的接口不影响上层。
3. **原始数据原样落盘**：缓存保存的是抓到的K线，不做任何加工，
   指标永远从原始K线重新计算，避免"改了一个公式旧缓存算错"的隐患。
"""

from __future__ import annotations

import json
from typing import Any

from .. import constants
from ..models import Bar, Instrument
from ..utils import http_get, is_cache_fresh, now_str, read_json, write_json

# 腾讯日K：param=代码,周期,,,条数
TENCENT_KLINE_URL = (
    "https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={code},day,,,{num}"
)
# 新浪实时行情：必须带 Referer，否则 403
SINA_QUOTE_URL = "https://hq.sinajs.cn/list={code}"
SINA_REFERER = "https://finance.sina.com.cn"


# ---------------------------------------------------------------- 对外接口
def fetch_daily_bars(
    instrument: Instrument,
    *,
    force_refresh: bool = False,
    history_bars: int | None = None,
) -> tuple[list[Bar], dict[str, Any]]:
    """取得某标的的日K序列。

    返回 (bars, meta)，meta 里记录数据来源、抓取时间、是否命中缓存，
    报告里会把这些信息打出来，做到"数据可追溯"。
    """
    cache_path = constants.CACHE_DIR / f"{instrument.key}_daily.json"
    cached = read_json(cache_path)

    if cached and not force_refresh and is_cache_fresh(
        cached.get("fetched_at"), constants.CACHE_TTL_HOURS
    ):
        bars = _bars_from_cache(cached)
        if bars:
            meta = {
                "source": cached.get("source", "cache"),
                "fetched_at": cached.get("fetched_at"),
                "from_cache": True,
                "bar_count": len(bars),
                "turnover_kind": cached.get("turnover_kind", "unknown"),
            }
            return bars, meta

    # 缓存缺失或过期 → 联网
    try:
        bars = _download_tencent_kline(
            instrument.tencent_code, history_bars or constants.HISTORY_BARS
        )
        turnover_kind = "amount" if instrument.market == "hk" else "volume_lot"
        payload = {
            "instrument": instrument.__dict__,
            "source": "tencent_kline",
            "turnover_kind": turnover_kind,
            "fetched_at": now_str(),
            "bars": [b.__dict__ for b in bars],
        }
        write_json(cache_path, payload)
        meta = {
            "source": "tencent_kline",
            "fetched_at": payload["fetched_at"],
            "from_cache": False,
            "bar_count": len(bars),
            "turnover_kind": turnover_kind,
        }
        return bars, meta
    except Exception as exc:                # noqa: BLE001
        # 联网失败是常态（网络受限时尤其如此），有旧缓存就降级使用并记录
        if cached:
            bars = _bars_from_cache(cached)
            meta = {
                "source": f"cache(降级：{exc})",
                "fetched_at": cached.get("fetched_at"),
                "from_cache": True,
                "bar_count": len(bars),
                "turnover_kind": cached.get("turnover_kind", "unknown"),
            }
            return bars, meta
        raise


def fetch_quote_snapshot(instrument: Instrument) -> dict[str, Any]:
    """抓一条实时行情快照，用于补充成交额、52周高低等信息。

    失败不抛异常：这是"锦上添花"的数据，缺了报告照样能出。
    """
    try:
        raw = http_get(SINA_QUOTE_URL.format(code=instrument.sina_code), referer=SINA_REFERER)
    except Exception:                       # noqa: BLE001
        return {}

    # 形如：var hq_str_hkHSTECH="HSTECH,恒生科技指数,开盘,昨收,最高,最低,现价,涨跌,涨跌幅,...,成交额,成交量,...,52周高,52周低,日期,时间";
    start, end = raw.find('"'), raw.rfind('"')
    if start < 0 or end <= start:
        return {}
    fields = raw[start + 1 : end].split(",")
    if len(fields) < 17:
        return {}

    try:
        quote = {
            "open": float(fields[2]),
            "prev_close": float(fields[3]),
            "high": float(fields[4]),
            "low": float(fields[5]),
            "close": float(fields[6]),
            "change": float(fields[7]),
            "pct_chg": float(fields[8]),
            # 港股接口的成交额单位是千港元，乘以 1000 还原成港元
            "amount": float(fields[11]) * 1000 if instrument.market == "hk" else float(fields[11]),
            "volume": float(fields[12]),
            "high_52w": float(fields[15]),
            "low_52w": float(fields[16]),
            "quote_date": fields[17].replace("/", "-") if len(fields) > 17 else "",
            "quote_time": fields[18] if len(fields) > 18 else "",
        }
    except (ValueError, IndexError):
        return {}
    return quote


# ---------------------------------------------------------------- 内部实现
def _download_tencent_kline(tencent_code: str, num: int) -> list[Bar]:
    """腾讯日K接口解析。

    返回结构：{"data": {"hkHSTECH": {"day": [[日期,开,收,高,低,量或额], ...]}}}
    注意顺序是"开、收、高、低"，不是常见的 OHLC，容易写错。
    """
    url = TENCENT_KLINE_URL.format(code=tencent_code, num=num)
    text = http_get(url)
    payload = json.loads(text)

    node = payload.get("data", {}).get(tencent_code) or {}
    rows = node.get("day") or node.get("qfqday") or []
    if not rows:
        raise RuntimeError(f"腾讯接口未返回K线数据：{tencent_code}")

    bars = _rows_to_bars(rows)
    if not bars:
        raise RuntimeError(f"K线解析后为空：{tencent_code}")
    return bars


def _rows_to_bars(rows: list[list[str]]) -> list[Bar]:
    """把接口的字符串数组转成 Bar 对象，并按日期排序、去重。"""
    bars: list[Bar] = []
    for row in rows:
        if len(row) < 6:
            continue
        try:
            bars.append(
                Bar(
                    date=str(row[0]),
                    open=float(row[1]),
                    close=float(row[2]),
                    high=float(row[3]),
                    low=float(row[4]),
                    turnover_raw=float(row[5]),
                )
            )
        except (ValueError, TypeError):
            continue

    bars.sort(key=lambda b: b.date)
    deduped: list[Bar] = []
    for bar in bars:
        if deduped and deduped[-1].date == bar.date:
            deduped[-1] = bar
        else:
            deduped.append(bar)

    # 补上相对前一日的涨跌幅
    for index, bar in enumerate(deduped):
        if index == 0:
            bar.pct_chg = 0.0
        else:
            prev = deduped[index - 1].close
            bar.pct_chg = (bar.close - prev) / prev * 100 if prev else 0.0
    return deduped


def _bars_from_cache(cached: dict[str, Any]) -> list[Bar]:
    bars = []
    for item in cached.get("bars", []):
        try:
            bars.append(Bar(**item))
        except TypeError:
            continue
    return bars
