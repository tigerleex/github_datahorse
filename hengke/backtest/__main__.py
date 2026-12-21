"""回测入口：python -m hengke.backtest [--symbols hstech] [--refresh]

输出：
- 控制台：策略 / 买入持有 / 按月定投 的对比表；
- data/backtest/<key>_backtest_<日期>.md：可读报告（含交易流水）；
- data/backtest/<key>_backtest_<日期>.json：机器可复算的原始结果。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .. import constants
from ..controllers.report_controller import build_instrument
from ..services import data_provider
from ..utils import now_str, setup_logging
from .engine import RULE_COMPARISON, RunConfig, run_backtest


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="hengke-backtest", description="按档位补仓规则做历史回放")
    parser.add_argument("--symbols", default=constants.CORE_INSTRUMENT_KEY, help="标的 key，逗号分隔")
    parser.add_argument("--refresh", action="store_true", help="强制重新下载行情")
    parser.add_argument("--bars", type=int, default=800, help="回溯多少根日K（默认 800，约三年）")
    parser.add_argument("--stop-loss", type=float, default=None, help="硬止损比例，例如 -0.15；默认不设")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:                       # noqa: BLE001
        pass

    args = parse_args(argv)
    setup_logging()          # 放在 main 里：import 期配置日志会吃掉外层的 --verbose
    out_dir = constants.PROJECT_ROOT / "data" / "backtest"
    out_dir.mkdir(parents=True, exist_ok=True)

    for key in [item.strip() for item in args.symbols.split(",") if item.strip()]:
        instrument = build_instrument(key)
        try:
            bars, meta = data_provider.fetch_daily_bars(
                instrument, force_refresh=args.refresh, history_bars=args.bars
            )
        except data_provider.DataUnavailableError as exc:
            print(f"{instrument.name}：取数失败 - {exc}")
            continue

        config = RunConfig(stop_loss_pct=args.stop_loss)
        result = run_backtest(bars, config)

        print(f"\n{'=' * 70}\n{instrument.name} 回测（{bars[config.warmup_bars].date} → {bars[-1].date}）")
        print(f"数据来源 {meta.get('source')}　区间 {len(bars) - config.warmup_bars} 个交易日\n")
        print(f"{'口径':<26}{'累计':>10}{'年化':>10}{'最大回撤':>12}{'夏普':>8}")
        for name, (total, cagr, mdd, sharpe) in result.summary_rows():
            print(f"{name:<26}{total:>10}{cagr:>10}{mdd:>12}{sharpe:>8}")

        markdown = _render_markdown(instrument.name, bars, result)
        stamp = now_str()[:10]
        md_path = out_dir / f"{key}_backtest_{stamp}.md"
        json_path = out_dir / f"{key}_backtest_{stamp}.json"
        md_path.write_text(markdown, encoding="utf-8")
        json_path.write_text(
            json.dumps(_to_json(result), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n报告：{md_path}\n原始结果：{json_path}")
    return 0


def _render_markdown(name: str, bars, result) -> str:
    config = result.config
    lines = [
        f"# {name} 档位补仓策略回测",
        "",
        f"- 区间：{result.equity_curve[0][0]} → {result.equity_curve[-1][0]}"
        f"（{len(result.equity_curve)} 个交易日）",
        f"- 初始资金：{config.initial_capital:,.0f}；单边成本：{config.fee_rate * 100:.2f}%",
        f"- 档位：{', '.join(f'{drop * 100:+.0f}%' for drop in config.tranche_drops)}"
        f"，权重 {', '.join(f'{weight * 100:.0f}%' for weight in config.tranche_weights)}",
        f"- 硬止损：{'未设' if config.stop_loss_pct is None else f'{config.stop_loss_pct * 100:.0f}%'}；"
        f"结构离场：{'启用' if config.structure_exit else '关闭'}",
        "",
        "## 绩效对比",
        "",
        "| 口径 | 累计收益 | 年化 | 最大回撤 | 夏普 | Calmar |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    metrics_list = [("策略（档位补仓+结构离场）", result.metrics)]
    metrics_list += list(result.benchmarks.items())
    for label, metrics in metrics_list:
        lines.append(
            f"| {label} | {metrics.total_return * 100:+.1f}% | {metrics.cagr * 100:+.1f}% | "
            f"{metrics.max_drawdown * 100:.1f}% | {metrics.sharpe:.2f} | {metrics.calmar:.2f} |"
        )

    lines += ["", "## 规则对照表（日报 vs 回测）", "",
              "| 规则 | 日报计划 | 回测实现 |", "|---|---|---|"]
    for rule, daily, backtest in RULE_COMPARISON:
        lines.append(f"| {rule} | {daily} | {backtest} |")

    lines += ["", "## 交易流水", "", "| 日期 | 动作 | 价格 | 份数 | 金额 | 理由 |", "|---|---|---:|---:|---:|---|"]
    for trade in result.trades:
        lines.append(
            f"| {trade.date} | {trade.action} | {trade.price:,.2f} | {trade.units:,.2f} | "
            f"{trade.amount:,.0f} | {trade.reason} |"
        )

    lines += [
        "",
        "## 读这份结果时要注意",
        "",
        "- 区间只有约三年，且恒生科技这三年是单边下跌后修复，**样本外结论不成立**；",
        "- 没有考虑汇率、港股通额度、分红与跟踪误差；",
        "- 交易按收盘价成交，真实执行会滑点，尤其实大跌日；",
        "- 回测证明的是「规则在历史上是否自洽」，不是「未来会赚钱」。",
        "",
    ]
    return "\n".join(lines)


def _to_json(result) -> dict:
    return {
        "config": {
            "initial_capital": result.config.initial_capital,
            "base_position_ratio": result.config.base_position_ratio,
            "tranche_drops": list(result.config.tranche_drops),
            "tranche_weights": list(result.config.tranche_weights),
            "breakout_weight": result.config.breakout_weight,
            "fee_rate": result.config.fee_rate,
            "warmup_bars": result.config.warmup_bars,
            "structure_exit": result.config.structure_exit,
            "stop_loss_pct": result.config.stop_loss_pct,
        },
        "metrics": result.metrics.to_dict(),
        "benchmarks": {name: metrics.to_dict() for name, metrics in result.benchmarks.items()},
        "trades": [trade.__dict__ for trade in result.trades],
        "trade_pnls": result.trade_pnls,
        "equity_curve": result.equity_curve,
    }


if __name__ == "__main__":
    raise SystemExit(main())
