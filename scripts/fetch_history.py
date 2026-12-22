"""把某只标的的**全量日线**下载到本地 JSON 缓存，供回放与样本外检验复用。

为什么单独一个脚本
------------------
日报只需要 320 根（够算 250 日均线），回放与样本外要的是"能拿到的全部"。
如果为了长历史去改 ``HISTORY_BARS``，日报每天的下载量会无谓变大；
如果直接调 ``fetch_daily_bars(history_bars=2000)``，缓存被覆盖成 2000 根之后，
日报没问题，但"当前缓存里到底有多少根"就没有单一入口可查了。故单列此脚本。

用法::

    py -3 -m scripts.fetch_history                    # 默认：hstech / hsi / chinext
    py -3 -m scripts.fetch_history --symbols hstech   # 只拉一个
    py -3 -m scripts.fetch_history --bars 2000        # 指定下载根数

产物：
    data/cache/<key>_daily.json   每只标的的日线（含 fetched_at、复权口径）
    data/cache/coverage.json      覆盖范围总表，回放/样本外文档直接引用它，避免手抄日期
"""

from __future__ import annotations

import argparse
import json

from hengke import constants
from hengke.services import data_provider, instruments
from hengke.utils import now_str, write_json

DEFAULT_SYMBOLS = ("hstech", "hsi", "chinext")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="fetch-history",
        description="下载全量日线到本地缓存，并输出覆盖范围",
    )
    parser.add_argument(
        "--symbols",
        default=",".join(DEFAULT_SYMBOLS),
        help="标的 key，逗号分隔（可选：" + ", ".join(instruments.available_keys()) + "）",
    )
    parser.add_argument(
        "--bars",
        type=int,
        default=constants.HISTORY_BARS_FULL,
        help=f"下载根数，默认 {constants.HISTORY_BARS_FULL}（单次接口上限，再大报 param error）",
    )
    parser.add_argument(
        "--start",
        default="",
        help="起始日期 YYYY-MM-DD；给了就按窗口分段往回翻（可追到 2018 年以前），否则只取最近 N 根",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    keys = [item.strip() for item in args.symbols.split(",") if item.strip()]

    rows: list[dict] = []
    for key in keys:
        try:
            instrument = instruments.build_instrument(key)
        except KeyError as exc:
            print(f"[跳过] {exc}")
            continue
        if args.start:
            # 分段抓取：指数在发布日之前没有日线，脚本不报错，按"实际拿到多少"如实报告
            bars = data_provider.download_long_history(instrument, args.start)
            data_provider.save_daily_cache(instrument, bars)
            meta = {"source": "tencent_fqkline_chunked", "adjustment": "none", "fetched_at": now_str()}
        else:
            bars, meta = data_provider.fetch_daily_bars(
                instrument, force_refresh=True, history_bars=args.bars
            )
        row = {
            "key": key,
            "name": instrument.name,
            "tencent_code": instrument.tencent_code,
            "first_date": bars[0].date,
            "last_date": bars[-1].date,
            "bar_count": len(bars),
            "source": meta.get("source"),
            "adjustment": meta.get("adjustment"),
            "fetched_at": meta.get("fetched_at"),
        }
        rows.append(row)
        print(
            f"{instrument.name:<10} {bar_count_text(row)} "
            f"{row['first_date']} → {row['last_date']}"
        )
    if rows:
        write_json(
            constants.CACHE_DIR / "coverage.json",
            {
                "generated_at": now_str(),
                "note": "腾讯 day 接口为不复权日线；>2000 根会返回 param error",
                "items": rows,
            },
        )
        print(f"\n覆盖总表：{constants.CACHE_DIR / 'coverage.json'}")
    return 0


def bar_count_text(row: dict) -> str:
    """对齐用的列宽：根数左对齐，方便肉眼比长度。"""
    return f"{row['bar_count']:>5} 根"


if __name__ == "__main__":
    raise SystemExit(main())
