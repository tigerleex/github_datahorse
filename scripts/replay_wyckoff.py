# -*- coding: utf-8 -*-
"""全历史回放入口：python -m scripts.replay_wyckoff --output data/backtest/wyckoff_replay_v4.md"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from hengke.backtest import replay
from hengke.services import data_provider
from hengke.services.instruments import build_instrument


def main() -> int:
    parser = argparse.ArgumentParser(description="威科夫判定全历史回放（旧基线 vs 当前实现）")
    parser.add_argument("--symbol", default="hstech")
    parser.add_argument("--bars", type=int, default=900)
    parser.add_argument("--commit", default=replay.BASELINE_COMMIT)
    parser.add_argument(
        "--output",
        default="data/backtest/wyckoff_replay_v4.md",
        help="输出 markdown 路径（相对仓库根目录）",
    )
    args = parser.parse_args()

    instrument = build_instrument(args.symbol)
    bars, _ = data_provider.fetch_daily_bars(instrument, history_bars=args.bars)
    rows = replay.replay(bars, commit=args.commit)
    text = replay.to_markdown(rows, bars, commit=args.commit)

    target = Path(args.output)
    if not target.is_absolute():
        target = replay.REPO_ROOT / target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")

    changed = sum(1 for row in rows if row.changed)
    print(f"回放 {len(rows)} 个交易日，差异 {changed} 天 → {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
