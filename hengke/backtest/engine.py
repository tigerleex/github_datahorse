"""逐日事件驱动回测引擎（point-in-time）。

三条硬纪律
----------
1. **只用当日及之前的数据**：第 i 天决策时，只能看 ``bars[:i+1]``；
2. **只用"已经能看见"的信号**：威科夫事件在当天收盘时还只是候选，
   要等次日（``confirm_date``）才算成立；所以凡是用到事件结论的地方
   （如"下跌段不买"这条闸门），读的都是**上一交易日收盘**的扫描结果，
   绝不用当天收盘才得出的判断去触发当天的成交；
3. **成交按当日收盘价 + 双边成本**：不假设盘中更低的价格，也不忽略手续费。

策略（与日报里的补仓方案一一对应）
--------------------------------
- 底仓：回测起点用 1/3 资金建底仓（模拟"已经浮亏 20% 的持仓"之前的建仓）；
- 档位补仓：以起点价格为锚，向下 -8% / -16% / -26% / -36% 四档，权重 25/30/30/15，
  每档只执行一次；
- 补仓闸门：昨日收盘若判定为 **Markdown（SOW 之后、尚无 SC 的下跌段）**，当天不买
  ——对应日报"下跌段里任何反弹都只是修复，不构成买点"；
- 突破加仓：收盘站上 MA20 且量比（5日/20日，与日报同口径）达标；
- 结构离场：收盘有效跌破**同一条冻结的**交易区间下沿、且连续两日收不回 → 清仓；
  这条规则让"补仓"不至于变成"无限接刀"。

与日报口径的差异逐条列在 ``RULE_COMPARISON``，回测报告会把这张表原样印出来，
避免"日报说一套、回测跑另一套"。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .. import constants
from ..models import Bar, WyckoffEvent
from ..services import wyckoff_events
from .metrics import PerformanceMetrics, compute_metrics

# 日报规则 vs 回测规则：报告里原样输出，凡是"简化"都写在明面上。
# 每一行的"回测实现"都必须能在代码里指到具体位置（tests/test_backtest.py 会校验收敛）。
RULE_COMPARISON: list[tuple[str, str, str]] = [
    (
        "档位触发",
        "-8/-16/-26/-36% 四档，池内权重 25/30/30/15，合计占总权益 "
        f"{constants.ADD_POOL_SHARE * 100:.0f}%；每档一次；锚点=你的成本线",
        "同档位同权重（已乘补仓池占比）；锚点=回测起点收盘价（回测没有真实成本，只能以起点为锚）",
    ),
    (
        "恐慌长阴",
        f"单日跌幅 > ATR{constants.ATR_WINDOW}×2% 当天不买，等次日缩量止跌",
        f"一致：逐日用前 {constants.ATR_WINDOW} 根算 ATR，阈值 = ATR{constants.ATR_WINDOW}×2%",
    ),
    (
        "突破加仓",
        f"收盘站上 MA20 且量比（{constants.VOLUME_FAST}日/{constants.VOLUME_SLOW}日）≥ "
        f"{constants.BREAKOUT_VOLUME_RATIO}",
        f"一致：MA20 + 量比 {constants.VOLUME_FAST}日均额/{constants.VOLUME_SLOW}日均额，同一阈值",
    ),
    (
        "结构离场",
        f"收盘跌破区间下沿 {constants.WYCKOFF_BREAK_BUFFER * 100:.1f}% 且次日仍收不回 → 清仓",
        "一致：连续 2 日收在**冻结**下沿（缓冲 -0.5%）之下即清仓；下沿在结构存续期内不动",
    ),
    (
        "补仓闸门",
        "结构处于下跌段（SOW 之后、尚无 SC）时只挂单不主动买",
        "一致：用**上一交易日收盘**的扫描结果判断，当日 Markdown 则暂停档位与突破档买入",
    ),
    (
        "事件确认",
        "报告里的事件都带确认日，未确认的只作「待确认」提示",
        "一致：事件只在 confirm_date 之后才被引用；当日事件不进决策",
    ),
    (
        "异常成交额",
        "成交额异常的日期从量比窗口中剔除",
        "未做：剔除基线取的是全样本中位数，回测里照做会引入前视，故保留原始成交额",
    ),
    (
        "硬止损",
        "未设（三年持有 + 分批补仓）",
        "默认关闭，可用 --stop-loss 打开",
    ),
    (
        "底仓",
        "你已有 1 单位底仓且浮亏 20%",
        f"简化：回测起点按 {constants.BASE_POSITION_SHARE * 100:.0f}% 资金建底仓、浮亏 0 起步",
    ),
    (
        "总暴露与现金",
        f"补仓池 {constants.ADD_POOL_SHARE * 100:.0f}% + 突破档 {constants.BREAKOUT_WEIGHT * 100:.0f}%"
        f" + 底仓 {constants.BASE_POSITION_SHARE * 100:.0f}% = "
        f"{(constants.ADD_POOL_SHARE + constants.BREAKOUT_WEIGHT + constants.BASE_POSITION_SHARE) * 100:.0f}%"
        f"，现金缓冲 ≥ {constants.RISK_CASH_BUFFER_MIN * 100:.0f}%",
        "一致：买入额仍受 cash×0.98 截断，不融资、不产生负现金",
    ),
    (
        "威科夫判据版本",
        "v4：SC 需高潮量或低位收盘；AR 限 3—7 根且收复 50%；ST 须缩量；"
        "Spring 须缩量；Test 看收盘位置；SOS 需收盘 ≥0.6；含 PS/BC/UT/UTAD/LPSY/Phase E",
        "一致：回测直接调用 wyckoff_events.scan，判据只有一套",
    ),
]


@dataclass
class RunConfig:
    """回测参数。默认值就是日报里正在用的那套规则。"""

    initial_capital: float = 1_000_000.0
    base_position_ratio: float = constants.BASE_POSITION_SHARE   # 起点建底仓的比例
    tranche_drops: tuple[float, ...] = constants.TRANCHE_DROP_RATIOS
    # 回测必须与日报同口径：日报的档位权重已乘过补仓池占比，这里保持一致，
    # 否则回测出来的收益属于"120% 暴露"这个不存在的账户。
    tranche_weights: tuple[float, ...] = tuple(
        weight * constants.ADD_POOL_SHARE for weight in constants.TRANCHE_WEIGHTS
    )
    breakout_weight: float = constants.BREAKOUT_WEIGHT
    fee_rate: float = 0.001                      # 单边成本（佣金+印花税+滑点，简化）
    warmup_bars: int = 130                       # 前 N 根只用于建立结构，不交易
    structure_exit: bool = True                  # 跌破区间下沿是否清仓
    stop_loss_pct: float | None = None           # 硬止损（相对持仓成本），None 表示不设


@dataclass
class Trade:
    """一笔成交。卖出记负数份数与实际到账金额，方便和券商流水对账。"""

    date: str
    action: str          # 建仓 / 补仓 / 突破加仓 / 结构离场 / 止损
    price: float
    units: float         # 买入为正、卖出为负
    amount: float        # 买入为付出金额、卖出为到账金额（均已扣成本）
    reason: str


@dataclass
class BacktestResult:
    equity_curve: list[tuple[str, float]]
    trades: list[Trade]
    metrics: PerformanceMetrics
    benchmarks: dict[str, PerformanceMetrics]
    config: RunConfig
    trade_pnls: list[float] = field(default_factory=list)

    def summary_rows(self) -> list[tuple[str, str, str, str]]:
        """给控制台/文档用的对比表：策略 vs 买入持有 vs 按月定投。"""
        rows = [("策略（档位补仓+结构离场）", _fmt(self.metrics))]
        for name, metrics in self.benchmarks.items():
            rows.append((name, _fmt(metrics)))
        return rows


def _fmt(metrics: PerformanceMetrics) -> tuple[str, str, str, str]:
    return (
        f"{metrics.total_return * 100:+.1f}%",
        f"{metrics.cagr * 100:+.1f}%",
        f"{metrics.max_drawdown * 100:.1f}%",
        f"{metrics.sharpe:.2f}",
    )


def confirmed_events(scan: wyckoff_events.WyckoffScan, as_of: str) -> list[WyckoffEvent]:
    """挑出"到 ``as_of`` 这天为止，已经可以当作已知事实"的事件。

    事件的 ``confirm_date`` 是它次一交易日：当天收盘才成立的东西，第二天才算数。
    所以最后一个交易日上的事件永远不会出现在这个列表里——这正是我们要的纪律，
    旧版把这份列表算出来又丢给一个没人用的下划线变量，等于承诺了却没落地。
    """
    return [
        event
        for event in scan.events
        if event.is_confirmed and event.confirm_date and event.confirm_date <= as_of
    ]


def _event_suffix(events: list[WyckoffEvent]) -> str:
    """把"当日已确认的事件"写进成交理由，便于事后审计这笔钱是为什么花的。"""
    if not events:
        return ""
    recent = events[-3:]
    return "；已确认事件：" + "、".join(f"{item.code}({item.date})" for item in recent)


# ================================================================ 主流程
def run_backtest(bars: list[Bar], config: RunConfig | None = None) -> BacktestResult:
    """在给定日K上逐日回放策略。

    ``bars`` 必须按日期升序，且是**同一标的、同一复权口径**的连续序列。
    """
    config = config or RunConfig()
    if len(bars) <= config.warmup_bars + 5:
        raise ValueError(
            f"K线只有 {len(bars)} 根，不足以回测（至少需要 warmup {config.warmup_bars} + 5 根）"
        )

    start_index = config.warmup_bars
    anchor_price = bars[start_index].close            # 档位锚点 = 回测起点价
    cash = config.initial_capital
    units = 0.0
    avg_cost = 0.0
    executed_tranches: set[int] = set()
    breakout_done = False
    break_streak = 0                                   # 连续收在"冻结下沿"之下的天数
    trades: list[Trade] = []
    trade_pnls: list[float] = []
    equity_curve: list[tuple[str, float]] = []
    exposure_series: list[float] = []

    # 当前交易区间的下沿：**冻结**，只在"新 SC 出现（区间重建）"时更新。
    # 旧版每天用 scan.tr_low 重算，等于拿一根移动的尺子量"连续两日跌破"，
    # 判定会在"破了—没破—又破了"之间来回跳。
    init_scan = wyckoff_events.scan(bars[: start_index + 1])
    structure_low = init_scan.tr_low
    structure_start = init_scan.tr_start

    def _reset_position_state(new_anchor: float) -> None:
        """清仓/止损之后统一归零：锚点、档位、突破标记、破位计数。

        why 必须统一：旧版只清了锚点和档位，漏了 ``break_streak``，
        于是"今天补仓、明天凭前天的破位计数就清仓"这种自相矛盾交易还会冒出来。
        """
        nonlocal anchor_price, break_streak, breakout_done
        anchor_price = new_anchor
        break_streak = 0
        breakout_done = False
        executed_tranches.clear()

    def _reset_after_buy() -> None:
        """买入之后只重置破位计数：新的一笔承诺，不该被买之前的计数立刻清掉。"""
        nonlocal break_streak
        break_streak = 0

    # ---- 起点：建底仓（模拟"已有持仓、正在浮亏"的状态）
    base_amount = config.initial_capital * config.base_position_ratio
    units, cash = _buy(base_amount, anchor_price, config.fee_rate, cash, units)
    avg_cost = _effective_price(anchor_price, config.fee_rate)
    trades.append(
        Trade(
            date=bars[start_index].date,
            action="建仓",
            price=anchor_price,
            units=round(units, 2),
            amount=round(base_amount, 2),
            reason=f"回测起点建底仓（{config.base_position_ratio * 100:.0f}% 资金）",
        )
    )
    # 起点净值与基准同一天开始，否则两边 days 差一天，年化不可比
    start_equity = cash + units * anchor_price
    equity_curve.append((bars[start_index].date, start_equity))
    exposure_series.append(units * anchor_price / start_equity if start_equity > 0 else 0.0)

    for index in range(start_index + 1, len(bars)):
        bar = bars[index]
        prefix = bars[: index + 1]

        # ---- ① 当日可见的结构（只用前缀数据，事件还必须已过确认日）
        scan = wyckoff_events.scan(prefix[-constants.WYCKOFF_WINDOW - 30 :])
        confirmed = confirmed_events(scan, bar.date)

        # ---- ①b 上一交易日收盘的结构结论（"已经能看见"的信号）
        # 为什么不用当日的 scan：当日 bias/phase 是**收盘后**才得出的，
        # 拿它去触发当日收盘的成交，等于用当天结果解释当天的动作。
        # 这里读前一根 K 线为止的扫描，其事件全部已过确认日，才允许影响当天决策。
        prev_scan = wyckoff_events.scan(prefix[-constants.WYCKOFF_WINDOW - 31 : -1])
        markdown_regime = prev_scan.phase_code == "Markdown"

        # 区间重建（出现了新的 SC）→ 换一条新的下沿，破位计数重新开始
        if scan.tr_start and scan.tr_start != structure_start:
            structure_start = scan.tr_start
            structure_low = scan.tr_low
            break_streak = 0
        elif structure_low <= 0:
            structure_low = scan.tr_low

        # ---- ② 结构离场（优先级最高：先保命，再谈加仓）
        # 与日报口径完全一致：跌破"同一条"下沿 + 次日仍收不回，就算吸筹假设作废。
        # 这里刻意**不再**叠加当日 bias 条件——那会让"日报说该清、回测不清"重演。
        just_exited = False
        if config.structure_exit and units > 0 and structure_low > 0:
            if bar.close < structure_low * (1 - constants.WYCKOFF_BREAK_BUFFER):
                break_streak += 1
            else:
                break_streak = 0

            if break_streak >= 2:
                sold = units
                proceeds = sold * bar.close * (1 - config.fee_rate)
                trade_pnls.append((bar.close * (1 - config.fee_rate) - avg_cost) * sold)
                cash, units = _sell_all(bar.close, config.fee_rate, cash, units)
                avg_cost = 0.0
                trades.append(
                    Trade(
                        date=bar.date,
                        action="结构离场",
                        price=bar.close,
                        units=-round(sold, 2),
                        amount=round(proceeds, 2),
                        reason=(
                            f"连续 2 日收在冻结下沿 {structure_low:,.2f} 之下"
                            f"（缓冲 {constants.WYCKOFF_BREAK_BUFFER * 100:.1f}%），吸筹假设作废"
                            + _event_suffix(confirmed)
                        ),
                    )
                )
                just_exited = True
                _reset_position_state(bar.close)
                structure_low = scan.tr_low          # 结构已废，等新 SC 重新划区间

        # ---- ③ 硬止损（可选，默认关闭——用户的计划是三年持有+分批补仓）
        if config.stop_loss_pct is not None and units > 0 and avg_cost > 0:
            if bar.close <= avg_cost * (1 + config.stop_loss_pct):
                sold = units
                proceeds = sold * bar.close * (1 - config.fee_rate)
                trade_pnls.append((bar.close * (1 - config.fee_rate) - avg_cost) * sold)
                cash, units = _sell_all(bar.close, config.fee_rate, cash, units)
                avg_cost = 0.0
                trades.append(
                    Trade(
                        date=bar.date,
                        action="止损",
                        price=bar.close,
                        units=-round(sold, 2),
                        amount=round(proceeds, 2),
                        reason=f"触发 {config.stop_loss_pct * 100:.0f}% 硬止损",
                    )
                )
                just_exited = True
                _reset_position_state(bar.close)
                structure_low = scan.tr_low

        # ---- ④ 档位补仓：跌到锚点下方第 N 档，且当日不是恐慌长阴
        if (
            not just_exited
            and not markdown_regime
            and cash > config.initial_capital * 0.01
        ):
            panic_threshold = _atr_pct(prefix) * 2     # 与日报"ATR14×2"同一口径
            panic = bar.pct_chg <= -panic_threshold
            for order, drop in enumerate(config.tranche_drops):
                if order in executed_tranches:
                    continue
                trigger = anchor_price * (1 + drop)
                if bar.close <= trigger and not panic:
                    amount = min(
                        config.initial_capital * config.tranche_weights[order], cash * 0.98
                    )
                    if amount <= 0:
                        continue
                    cash, units, avg_cost, new_units = _apply_buy(
                        cash, units, avg_cost, amount, bar.close, config.fee_rate
                    )
                    executed_tranches.add(order)
                    _reset_after_buy()
                    trades.append(
                        Trade(
                            date=bar.date,
                            action="补仓",
                            price=bar.close,
                            units=round(new_units, 2),
                            amount=round(amount, 2),
                            reason=(
                                f"触及第 {order + 1} 档 {trigger:,.2f}（{drop * 100:+.0f}%），"
                                f"当日跌 {bar.pct_chg:+.2f}% 未达恐慌线 -{panic_threshold:.1f}%"
                                + _event_suffix(confirmed)
                            ),
                        )
                    )
                    break                       # 一天最多执行一档，避免同一天把子弹打光

        # ---- ⑤ 突破加仓：收盘站上 MA20 且量比达标（与日报"突破档"同口径）
        if (
            not breakout_done
            and not just_exited
            and not markdown_regime
            and cash > config.initial_capital * 0.01
        ):
            ma20 = _moving_average(prefix, 20)
            vol_ratio = _volume_ratio(prefix, constants.VOLUME_SLOW)
            if (
                ma20 > 0
                and bar.close > ma20
                and vol_ratio >= constants.BREAKOUT_VOLUME_RATIO
            ):
                amount = min(config.initial_capital * config.breakout_weight, cash * 0.98)
                cash, units, avg_cost, new_units = _apply_buy(
                    cash, units, avg_cost, amount, bar.close, config.fee_rate
                )
                breakout_done = True
                _reset_after_buy()
                trades.append(
                    Trade(
                        date=bar.date,
                        action="突破加仓",
                        price=bar.close,
                        units=round(new_units, 2),
                        amount=round(amount, 2),
                        reason=(
                            f"收盘 {bar.close:,.2f} 站上 MA20 {ma20:,.2f}，"
                            f"量比 {vol_ratio:.2f} ≥ {constants.BREAKOUT_VOLUME_RATIO}"
                            + _event_suffix(confirmed)
                        ),
                    )
                )

        equity = cash + units * bar.close
        equity_curve.append((bar.date, equity))
        exposure_series.append(units * bar.close / equity if equity > 0 else 0.0)

    calendar_days = _days_between(equity_curve[0][0], equity_curve[-1][0])
    metrics = compute_metrics(
        [value for _, value in equity_curve],
        calendar_days=calendar_days,
        positions=exposure_series,
        trade_pnls=trade_pnls,
    )
    benchmarks = {
        "买入持有（同区间、含一次买入成本）": _buy_and_hold(
            bars, start_index, calendar_days, config.fee_rate
        ),
        "按月定投（12 期）": _monthly_dca(
            bars, start_index, calendar_days, config.fee_rate
        ),
    }
    return BacktestResult(
        equity_curve=equity_curve,
        trades=trades,
        metrics=metrics,
        benchmarks=benchmarks,
        config=config,
        trade_pnls=trade_pnls,
    )


# ================================================================ 交易与基准
def _effective_price(price: float, fee_rate: float) -> float:
    """含成本的每股实际买入价。

    买入时先扣成本再按市价折份数（``units = 金额×(1-fee)/价格``），
    所以每股真实成本是 ``价格/(1-fee)``，而不是 ``价格×(1+fee)``。
    旧版两者混用，虽然 0.1% 的量级只差万分之一，但会让"成本线"和"份数"对不上账。
    """
    return price / (1 - fee_rate) if fee_rate < 1 else price


def _buy(amount: float, price: float, fee_rate: float, cash: float, units: float) -> tuple[float, float]:
    """按金额买入，返回 (新持仓份数, 剩余现金)。"""
    spend = min(amount, cash)
    if price <= 0 or spend <= 0:
        return units, cash
    net = spend * (1 - fee_rate)
    return units + net / price, cash - spend


def _apply_buy(
    cash: float,
    units: float,
    avg_cost: float,
    amount: float,
    price: float,
    fee_rate: float,
) -> tuple[float, float, float, float]:
    """买入并更新持仓成本。

    返回 (现金, 份数, 平均成本, 本次新增份数)。
    平均成本按"含手续费的实际成交价"加权——否则回测会系统性高估收益。
    """
    total_units, cash_left = _buy(amount, price, fee_rate, cash, units)
    added = total_units - units
    if added <= 0:
        return cash, units, avg_cost, 0.0
    effective_price = _effective_price(price, fee_rate)
    denominator = total_units if total_units else 1.0
    avg_cost = (avg_cost * units + effective_price * added) / denominator
    return cash_left, total_units, avg_cost, added


def _sell_all(
    price: float,
    fee_rate: float,
    cash: float,
    units: float,
) -> tuple[float, float]:
    """清仓，返回 (现金, 份数=0)。"""
    proceeds = units * price * (1 - fee_rate)
    return cash + proceeds, 0.0


def _buy_and_hold(
    bars: list[Bar], start_index: int, calendar_days: int, fee_rate: float
) -> PerformanceMetrics:
    """买入持有基准：起点一次性买入，**同样扣一次买入成本**。

    旧版基准零成本、策略双边成本，等于让基准白嫖手续费，比较不公平。
    """
    base = bars[start_index].close
    invested = 1_000_000.0 * (1 - fee_rate)
    equity = [invested * (bar.close / base) for bar in bars[start_index:]]
    return compute_metrics(equity, calendar_days=calendar_days, positions=[1.0] * len(equity))


def _monthly_dca(
    bars: list[Bar], start_index: int, calendar_days: int, fee_rate: float
) -> PerformanceMetrics:
    """每月第一个交易日投入等额资金，共 12 期；未投部分留作现金。

    仓位暴露按**实际**持仓市值 / 总权益记录，而不是写死 0.5：
    前几个月基本是空仓，硬写 0.5 会让夏普/卡玛失真。
    """
    total = 1_000_000.0
    monthly = total / 12
    cash = total
    units = 0.0
    last_month = ""
    equity: list[float] = []
    positions: list[float] = []
    for bar in bars[start_index:]:
        month = bar.date[:7]
        if month != last_month and cash > 1:
            spend = min(monthly, cash)
            units += spend * (1 - fee_rate) / bar.close
            cash -= spend
            last_month = month
        value = cash + units * bar.close
        equity.append(value)
        positions.append(units * bar.close / value if value > 0 else 0.0)
    return compute_metrics(equity, calendar_days=calendar_days, positions=positions)


# ================================================================ 指标工具
def _moving_average(bars: list[Bar], period: int) -> float:
    """收盘价简单均线（用于"突破档"触发，与日报同一口径）。"""
    if len(bars) < period:
        return 0.0
    return sum(bar.close for bar in bars[-period:]) / period


def _volume_ratio(bars: list[Bar], period: int = constants.VOLUME_SLOW) -> float:
    """量比 = 近 5 日均额 ÷ 近 20 日均额。

    必须与 ``services.indicators.volume_ratio`` 同一公式：日报的量比是"5 日对 20 日"，
    旧回测却写成"当日对 20 日（含当日）"，于是同一个"放量突破"在两边结论相反。
    """
    if len(bars) < period or period < constants.VOLUME_FAST:
        return 1.0
    fast = sum(bar.turnover_raw for bar in bars[-constants.VOLUME_FAST:]) / constants.VOLUME_FAST
    slow = sum(bar.turnover_raw for bar in bars[-period:]) / period
    return fast / slow if slow > 0 else 1.0


def _atr_pct(bars: list[Bar], period: int = constants.ATR_WINDOW) -> float:
    """ATR(14) 占收盘价的百分比，用于定义"恐慌长阴"。

    日报里这条线是 ``atr_pct * 2``（``constants.ATR_WINDOW`` = 14）；回测若用别的周期，
    就会出现"日报说今天不买、回测却在今天买入"的口径分裂。旧版默认值误用了
    ``VOLUME_SLOW``（=20），对照表却写 ATR14——表跟代码各说各话。
    """
    if len(bars) < 2:
        return 1.0
    window = min(period, len(bars) - 1)
    if window < 1:
        return 1.0
    true_ranges: list[float] = []
    for index in range(len(bars) - window, len(bars)):
        bar = bars[index]
        prev_close = bars[index - 1].close
        true_ranges.append(
            max(bar.high - bar.low, abs(bar.high - prev_close), abs(bar.low - prev_close))
        )
    atr = sum(true_ranges) / len(true_ranges)
    return atr / bars[-1].close * 100 if bars[-1].close > 0 else 1.0


def _days_between(start: str, end: str) -> int:
    fmt = "%Y-%m-%d"
    return max(1, (datetime.strptime(end, fmt) - datetime.strptime(start, fmt)).days)
