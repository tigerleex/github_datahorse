"""数据模型层（MVC 中的 M）。

这一层只负责"数据长什么样"，不含任何联网、计算或渲染逻辑。
好处：换个数据源、换个渲染方式，模型都不用动。
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any


# ================================================================ 市场数据
@dataclass
class Instrument:
    """一个可跟踪的标的（指数/股票）。"""

    key: str                 # 内部唯一键，如 hstech
    name: str                # 中文名
    market: str              # hk / cn / us
    tencent_code: str        # 腾讯行情代码，如 hkHSTECH
    sina_code: str           # 新浪行情代码
    currency: str            # HKD / CNY
    role: str = "core"       # core=核心持仓 / satellite=观察标的


@dataclass
class Bar:
    """一根日K线。

    turnover_raw 的含义随市场而变（港股接口给成交额、A股接口给成交量），
    所以程序里只拿它做**相对**比较（量比），不显示绝对金额。
    """

    date: str
    open: float
    close: float
    high: float
    low: float
    turnover_raw: float
    pct_chg: float = 0.0     # 相对前一交易日收盘的涨跌幅（%）

    @property
    def amplitude(self) -> float:
        """当日振幅（%）。"""
        if self.low <= 0:
            return 0.0
        return (self.high - self.low) / self.low * 100


@dataclass
class IndicatorSnapshot:
    """某一交易日收盘后的一组指标快照。报告里的数字全部来自这里，避免重复计算。"""

    close: float
    prev_close: float
    pct_chg: float
    ma: dict[int, float] = field(default_factory=dict)          # 各周期均线
    ma_deviation: dict[int, float] = field(default_factory=dict)  # 收盘价相对均线偏离（%）
    atr: float = 0.0
    atr_pct: float = 0.0
    rsi: float = 50.0
    volume_ratio: float = 1.0         # 近5日均量 / 近20日均量
    high_short: float = 0.0           # 20日最高
    low_short: float = 0.0            # 20日最低
    high_mid: float = 0.0             # 60日最高
    low_mid: float = 0.0              # 60日最低
    high_long: float = 0.0            # 250日最高
    low_long: float = 0.0             # 250日最低
    position_in_mid_range: float = 0.5   # 在60日箱体中的位置 0..1
    drawdown_from_long_high: float = 0.0  # 距250日最高点的回撤（%，负值）
    percentile_long: float = 0.5          # 收盘价在近250日中的分位 0..1
    consecutive_up: int = 0
    consecutive_down: int = 0
    range_width_mid: float = 0.0          # 60日箱体宽度（%）
    last_5_returns: list[float] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        # JSON 的 key 只能是字符串，均线周期转成字符串
        data["ma"] = {str(k): v for k, v in self.ma.items()}
        data["ma_deviation"] = {str(k): v for k, v in self.ma_deviation.items()}
        return data


# ================================================================ 持仓与计划
@dataclass
class Position:
    """持仓状态。

    cost_price 允许为空：为空时按"当前浮亏比例"反推成本价，
    这样只要告诉我浮亏多少，程序就能自己算出成本线。
    """

    currency: str
    drawdown_ratio: float = -0.20     # 当前浮动盈亏比例，-0.20 表示浮亏 20%
    position_units: float = 1.0       # 现有底仓，按"份"计
    planned_add_units: float = 1.0    # 计划用于补仓的总份数
    cost_price: float | None = None

    def resolve_cost(self, current_price: float) -> float:
        """确定成本价：优先用配置值，否则由浮亏比例反推。"""
        if self.cost_price and self.cost_price > 0:
            return float(self.cost_price)
        if self.drawdown_ratio >= 0:
            return current_price
        if self.drawdown_ratio <= -1.0:
            # 浮亏 -100% 意味着成本无论多高都推不出来（且现实中已归零），
            # 直接返回现价，避免 current_price / 0 抛 ZeroDivisionError 把整份报告带崩。
            return current_price
        return current_price / (1.0 + self.drawdown_ratio)

    def floating_pnl(self, current_price: float) -> float:
        cost = self.resolve_cost(current_price)
        if cost <= 0:
            return 0.0
        return (current_price - cost) / cost * 100

    @property
    def has_cost_basis(self) -> bool:
        """有没有真实的成本基准。

        两种情况下"浮亏"是编出来的，不能当成事实展示：
        ① 配置没给 cost_price，也没给负的 drawdown_ratio（观察标的、新加的标的都是这种）；
        ② 给了 -100% 这种无意义的比例（已归零，反推不出成本）。
        这时 ``resolve_cost`` 会退回现价，盈亏必然显示 +0.0%——
        如果不加区分，报告会出现"浮亏 +0.0%"这种自相矛盾的读法。
        """
        if self.cost_price and self.cost_price > 0:
            return True
        return -1.0 < self.drawdown_ratio < 0

    def pnl_text(self, current_price: float) -> str:
        """统一的盈亏措辞：有成本基准说"浮亏/浮盈"，没有就明说按现价起算。"""
        pnl = self.floating_pnl(current_price)
        if not self.has_cost_basis:
            return f"浮动 {pnl:+.1f}%（未设成本基准，按现价起算）"
        return f"{'浮亏' if pnl < 0 else '浮盈'} {pnl:+.1f}%"


@dataclass
class Tranche:
    """一个补仓档位。"""

    label: str
    trigger_price: float
    drop_pct: float          # 相对最新收盘的跌幅（%）
    weight: float            # 占补仓总资金的比例
    condition: str           # 执行条件说明


@dataclass
class Scenario:
    """三种走势下的应对。"""

    name: str                # 下跌 / 横盘 / 上涨
    condition: str           # 触发条件
    action: str              # 动作
    detail: str              # 具体价位与份数


@dataclass
class Plan:
    """当天的完整操作计划。"""

    tranches: list[Tranche] = field(default_factory=list)
    scenarios: list[Scenario] = field(default_factory=list)
    today_actions: list[str] = field(default_factory=list)
    watch_items: list[str] = field(default_factory=list)
    risk_notes: list[str] = field(default_factory=list)


# ================================================================ 圆桌与分析
@dataclass
class Opinion:
    """圆桌会议的单个发言。"""

    persona: str
    framework: str
    stance: str              # 偏多 / 中性 / 偏空
    points: list[str] = field(default_factory=list)
    one_liner: str = ""
    rules: list[str] = field(default_factory=list)   # 该流派的"条件清单"（可量化、可执行）


@dataclass
class ChartMark:
    """威科夫图上要标出来的一个点（SC、AR、ST、Spring、SOS、现价……）。"""

    date: str
    price: float
    label: str               # 图上的短标签，如 "SC 3,367"
    kind: str                # sc / ar / st / spring / test / sos / sos_pending / lps / sow / now
    number: str = ""         # 圈码，如 "①"；图上画在标记圆点里
    note: str = ""           # 给图例用的解释
    invalidated: bool = False  # True 表示这个点事后被判失效（如放量回踩的 ST）


@dataclass
class WyckoffEvent:
    """威科夫事件序列中的一个事件。

    威科夫方法不是看均线，而是看"价格与成交量在交易区间里做了什么动作"。
    标准吸筹序列是 PS → SC → AR → ST →（Spring/Test）→ SOS → LPS；
    派发序列是 PSY → BC → AR → ST →（UT/UTAD）→ SOW → LPSY。
    本程序只识别能够用日线量价客观量化的事件，识别不到的就写进 missing_events，
    交给报告里的"下一步看什么"。
    """

    code: str                # SC / AR / ST / Spring / Test / SOS / LPS / UT / SOW
    name: str                # 中文名，如"抛售高潮"
    date: str
    price: float             # 该事件的代表价（SC 取最低价、AR 取最高价、SOS 取收盘）
    volume_ratio: float      # 当日量 ÷ 20 日均量
    phase: str               # 该事件在威科夫阶段中的位置，如 "Phase A"
    status: str              # 已成立 / 待确认 / 已失效
    meaning: str             # 这个动作为什么重要
    observation: str = ""    # 之后需要看到什么才算数
    confirm_date: str = ""   # 信号真正"可用"的日期（通常是事件次一交易日）

    @property
    def is_confirmed(self) -> bool:
        """事件是否已经跨过确认日。

        why 需要这个字段：事件是"事后看量价"标出来的，标注当天收盘时人还不知道它成立。
        回测只能用 confirm_date 之后的价格，否则就是把未来信息喂给策略（前视偏差）。

        注意两个边界：
        1. ``status`` 除了"已成立"，还有"已成立（量能偏大）"这类带括注的变体，
           所以用 ``startswith`` 而不是精确相等——否则量能偏大的 ST 会被回测静默丢掉；
        2. 最后一根 K 线上的事件没有"次日"，``confirm_date`` 为空视为尚未可交易。
        """
        return self.status.startswith("已成立") and bool(self.confirm_date)

    @property
    def is_invalidated(self) -> bool:
        """事件是否已被后续结构否掉（如破位后的 ST/Test/LPS、放量回踩的 ST）。

        用前缀匹配而非精确等于：v4 起状态会带原因，例如"已失效（放量回踩）"，
        精确比较会让这类事件仍然参与支撑位计算。
        """
        return self.status.startswith("已失效")


@dataclass
class WyckoffView:
    """威科夫结构判定结果（事件序列版）。

    判定链条：先识别事件（SC/AR/ST/Spring/SOS…），再由"已完成到哪个事件"
    推出阶段（Phase A~E），最后由"缺哪一环"推出下一步该盯什么价、什么量。
    """

    phase: str               # 吸筹 / 上升 / 派发 / 下跌 / 过渡
    phase_detail: str
    phase_code: str = ""     # Phase A / Phase B / Phase C / Phase D / Phase E
    evidence: list[str] = field(default_factory=list)
    support: float = 0.0
    resistance: float = 0.0
    bias: str = "中性"

    # ---- 事件序列（按时间排序：含已成立、待确认、量能偏大、已失效——状态见 status 字段，
    #      视图层负责把"已失效"画成灰色并标注，不能只挑"已成立"的传进来）
    events: list[WyckoffEvent] = field(default_factory=list)
    missing_events: list[str] = field(default_factory=list)   # 序列里还缺哪一环
    next_watch: list[str] = field(default_factory=list)       # 下一步该盯的价格/量能条件

    # ---- 图上要画的结构（交易区间 + 标记点）
    range_upper: float = 0.0
    range_lower: float = 0.0
    range_start: str = ""
    range_end: str = ""
    marks: list[ChartMark] = field(default_factory=list)

    # ---- 图表解读与操作含义（报告正文会逐条列出）
    chart_notes: list[str] = field(default_factory=list)
    volume_notes: list[str] = field(default_factory=list)
    action_implication: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Change:
    """与昨日方案相比的变化项。"""

    item: str
    yesterday: str
    today: str
    note: str


@dataclass
class SatelliteView:
    """观察标的（如创业板指）的对比信息。"""

    name: str
    close: float
    pct_chg: float
    ma20_deviation: float
    drawdown_from_high: float
    comment: str


@dataclass
class DailyReport:
    """一份日报的完整数据集合。视图层只读它，不再做任何计算。"""

    report_date: str
    generated_at: str
    instrument: Instrument
    bars: list[Bar]
    indicators: IndicatorSnapshot
    wyckoff: WyckoffView
    position: Position
    opinions: list[Opinion]
    plan: Plan
    changes: list[Change]
    quality_issues: list[str]
    satellite: SatelliteView | None
    headline: str
    summary_lines: list[str]
    # 数据质量等级：OK / WARN / BLOCK。BLOCK 时不应给出任何操作建议
    quality_level: str = "OK"
    # 实际用到的数据源（写进报告页眉，避免"声明了但没调用"）
    data_source: str = ""
    # 最新一根K线距今天数，用于在报告里标注"数据截至"
    data_lag_days: int = 0
    # 新浪实时快照（原样保存，视图层展示；空 dict 表示没取到）
    quote: dict[str, Any] = field(default_factory=dict)
    # 快照与日K收盘的一致性说明（不一致时提醒"最后一根日K可能没更新"）
    quote_note: str = ""

    @property
    def last_bar(self) -> Bar:
        return self.bars[-1]
