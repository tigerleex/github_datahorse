# -*- coding: utf-8 -*-
"""临时探针：把最近 120 根日线的量价打出来，用于校准威科夫事件识别阈值。

不属于项目正式模块，校准完即可删除。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hengke import constants                      # noqa: E402
from hengke.services.data_provider import fetch_daily_bars  # noqa: E402

from hengke.models import Instrument  # noqa: E402
instrument = Instrument(**constants.WATCHLIST[0])
bars, meta = fetch_daily_bars(instrument, history_bars=250)
print(f"bars={len(bars)} source={meta['source']} from_cache={meta['from_cache']}")
print(f"first={bars[0].date} last={bars[-1].date}")

window = bars[-120:]
vols = [b.turnover_raw for b in bars]
rows = []
for i, b in enumerate(window):
    idx = len(bars) - len(window) + i
    ma20v = sum(vols[max(0, idx - 19): idx + 1]) / len(vols[max(0, idx - 19): idx + 1])
    rng = max(b.high - b.low, 1e-9)
    close_pos = (b.close - b.low) / rng
    rows.append({
        "date": b.date, "o": b.open, "h": b.high, "l": b.low, "c": b.close,
        "pct": round(b.pct_chg, 2), "vr": round(b.turnover_raw / ma20v, 2),
        "cpos": round(close_pos, 2),
    })

for r in rows:
    print(f"{r['date']} O{r['o']:>8.2f} H{r['h']:>8.2f} L{r['l']:>8.2f} C{r['c']:>8.2f} "
          f"{r['pct']:>+6.2f}% vr{r['vr']:>5.2f} cpos{r['cpos']:>4.2f}")
