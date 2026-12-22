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
from pathlib import Path
from typing import Any

from .. import constants
from ..models import Bar, Instrument
from ..utils import http_get, is_cache_fresh, now_str, read_json, write_json

# 腾讯日K：param=代码,周期,,,条数
TENCENT_KLINE_URL = (
    "https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={code},day,,,{num}"
)
# 腾讯日K（指定起止日期）：param=代码,day,起,止,条数,
# 与上面那个"只给条数"的接口不同，这个能按窗口往回翻，用来拼长历史。
# 注意：条数超过 2000 两个接口都会返回 param error，故窗口按 640 根切。
TENCENT_FQKLINE_URL = (
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},day,{start},{end},{num},"
)
HISTORY_CHUNK_BARS = 640           # 单次窗口最多要多少根；640 个自然日约 430 根交易日，够用且不触上限
# 新浪实时行情：必须带 Referer，否则 403
SINA_QUOTE_URL = "https://hq.sinajs.cn/list={code}"
SINA_REFERER = "https://finance.sina.com.cn"

# 缓存结构版本：字段含义变化时 +1，旧缓存会被自动忽略而不是被误读
CACHE_SCHEMA_VERSION = 2
# 复权口径：腾讯 day 接口返回的是不复权价格；换成 qfq 时必须同时改这里以生成新缓存
ADJUSTMENT = "none"


class DataUnavailableError(RuntimeError):
    """取不到可用数据（无缓存且联网失败，或缓存已陈旧到不可用）。"""


# ---------------------------------------------------------------- 对外接口
def fetch_daily_bars(
    instrument: Instrument,
    *,
    force_refresh: bool = False,
    history_bars: int | None = None,
    cache_ttl_hours: float | None = None,
) -> tuple[list[Bar], dict[str, Any]]:
    """取得某标的的日K序列。

    返回 (bars, meta)，meta 里记录数据来源、抓取时间、是否命中缓存、复权口径，
    报告里会把这些信息打出来，做到"数据可追溯"。

    ``cache_ttl_hours`` / ``history_bars`` 由配置（config/settings.json）传入，
    缺省才退回 constants —— 否则模板里的字段就是摆设。
    """
    cache_path = constants.CACHE_DIR / f"{instrument.key}_daily.json"
    cached = _read_valid_cache(cache_path)
    ttl_hours = constants.CACHE_TTL_HOURS if cache_ttl_hours is None else float(cache_ttl_hours)

    if cached and not force_refresh and is_cache_fresh(cached.get("fetched_at"), ttl_hours):
        bars = _bars_from_cache(cached)
        if bars:
            return bars, _cache_meta(cached, bars, degraded=False)

    # 缓存缺失或过期 → 联网
    try:
        bars = _download_tencent_kline(
            instrument.tencent_code,
            int(history_bars or constants.HISTORY_BARS),
        )
        payload = _build_cache_payload(instrument, bars)
        write_json(cache_path, payload)
        meta = {
            "source": "tencent_kline",
            "fetched_at": payload["fetched_at"],
            "from_cache": False,
            "bar_count": len(bars),
            "turnover_kind": payload["turnover_kind"],
            "adjustment": ADJUSTMENT,
        }
        return bars, meta
    except Exception as exc:                # noqa: BLE001
        # 联网失败是常态（网络受限时尤其如此），有旧缓存就降级使用——但不能无限降级：
        # 缓存里的最后一根K线如果已经太旧，用它算出来的"今天该买在哪"就是误导。
        if not cached:
            raise DataUnavailableError(f"{instrument.name} 取数失败且无本地缓存：{exc}") from exc
        bars = _bars_from_cache(cached)
        if not bars:
            # 缓存结构合法但里面没有K线：不能落到 bars[-1] 上抛 IndexError
            raise DataUnavailableError(
                f"{instrument.name} 本地缓存里没有可用的K线，且联网失败：{exc}"
            ) from exc
        stale_days = _staleness_days(bars)
        if stale_days > constants.CACHE_MAX_STALE_DAYS:
            raise DataUnavailableError(
                f"{instrument.name} 联网失败，本地缓存最后一根为 {bars[-1].date}"
                f"（距今 {stale_days} 天，超过 {constants.CACHE_MAX_STALE_DAYS} 天上限），"
                "已拒绝使用陈旧数据生成报告。"
            ) from exc
        return bars, _cache_meta(cached, bars, degraded=True, reason=str(exc))


# ---------------------------------------------------------------- 缓存辅助
def _read_valid_cache(cache_path) -> dict[str, Any] | None:
    """读缓存并校验结构版本 + 复权口径；不兼容就当作没有缓存。"""
    cached = read_json(cache_path)
    if not cached:
        return None
    if cached.get("schema_version") != CACHE_SCHEMA_VERSION:
        return None
    if cached.get("adjustment") != ADJUSTMENT:
        return None
    return cached


def _build_cache_payload(instrument: Instrument, bars: list[Bar]) -> dict[str, Any]:
    """缓存不只存K线，还要能自解释"这批数据是什么口径"。"""
    turnover_kind = "amount" if instrument.market == "hk" else "volume_lot"
    return {
        "schema_version": CACHE_SCHEMA_VERSION,
        "instrument": instrument.__dict__,
        "source": "tencent_kline",
        "turnover_kind": turnover_kind,
        "adjustment": ADJUSTMENT,
        "fetched_at": now_str(),
        "bars": [bar.__dict__ for bar in bars],
    }


def _cache_meta(
    cached: dict[str, Any], bars: list[Bar], *, degraded: bool, reason: str = ""
) -> dict[str, Any]:
    stale_days = _staleness_days(bars)
    source = cached.get("source", "cache")
    return {
        "source": f"{source}(降级：{reason})" if degraded else source,
        "fetched_at": cached.get("fetched_at"),
        "from_cache": True,
        "degraded": degraded,
        "bar_count": len(bars),
        "turnover_kind": cached.get("turnover_kind", "unknown"),
        "adjustment": cached.get("adjustment", "unknown"),
        "stale_days": stale_days,
        "last_bar_date": bars[-1].date if bars else "",
    }


def _staleness_days(bars: list[Bar], today: str | None = None) -> int:
    if not bars:
        return 9999
    from ..utils import days_between, today_str

    return days_between(bars[-1].date, today or today_str())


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


# ---------------------------------------------------------------- 长历史
def download_long_history(
    instrument: Instrument,
    start_date: str,
    *,
    end_date: str | None = None,
    chunk_bars: int = HISTORY_CHUNK_BARS,
) -> list[Bar]:
    """按"起止日期窗口"分段抓取长历史，合并成一条连续日线序列。

    为什么要分段：``kline`` 接口只认"最近 N 根"且 N 上限 2000，
    想拿到 2018 年那种更早的起点，必须用 ``fqkline`` 的 ``起,止`` 形态一窗一窗往回翻。
    实测 2018-01 起的窗口每个约 430 根交易日，640 根的请求量既够用也不会触到 2000 上限。

    返回按日期升序、去重后的 ``Bar`` 列表；某一段窗口没有数据（例如标的尚未发布）就跳过，
    因此在指数发布日之前请求，结果会是"从发布日开始"，而不是报错——这一点对样本外很重要：
    恒生科技 2020-07-27 之前根本没有日线，能拿到多少就是多少。
    """
    from datetime import date, timedelta

    end = end_date or date.today().isoformat()
    cursor = date.fromisoformat(start_date)
    stop = date.fromisoformat(end)
    collected: list[list[str]] = []
    while cursor <= stop:
        window_end = min(cursor + timedelta(days=chunk_bars), stop)
        param = TENCENT_FQKLINE_URL.format(
            code=instrument.tencent_code,
            start=cursor.isoformat(),
            end=window_end.isoformat(),
            num=chunk_bars,
        )
        payload = json.loads(http_get(param))
        node = payload.get("data", {}).get(instrument.tencent_code) or {}
        rows = node.get("day") or node.get("qfqday") or []
        collected.extend(rows)
        cursor = window_end + timedelta(days=1)

    if not collected:
        raise RuntimeError(f"分段抓取未返回任何K线：{instrument.tencent_code} from {start_date}")
    return _rows_to_bars(collected)


def save_daily_cache(instrument: Instrument, bars: list[Bar]) -> Path:
    """把一批日线写成标准缓存文件，供日报/回测/回放共用。

    单独暴露出来，是为了让"长历史下载"和"日报取数"落到同一份缓存格式里：
    否则回放脚本会读一份自己造的 JSON，字段一旦漂移就是两套口径。
    """
    cache_path = constants.CACHE_DIR / f"{instrument.key}_daily.json"
    write_json(cache_path, _build_cache_payload(instrument, bars))
    return cache_path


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
