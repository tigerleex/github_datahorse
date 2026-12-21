"""全局常量模块。

集中的好处：所有"魔法数字"和路径只在这里定义一次，其它模块只引用、不重复计算。
以后要加标的（创业板指、恒生指数等），只改 WATCHLIST；要调节补仓档位，只改 TRANCHE_*
"""

from __future__ import annotations

from pathlib import Path

# ---------------------------------------------------------------- 路径
PROJECT_ROOT = Path(__file__).resolve().parent.parent

CACHE_DIR = PROJECT_ROOT / "data" / "cache"      # 行情 JSON 缓存（首次下载后落盘）
STATE_DIR = PROJECT_ROOT / "data" / "state"      # 每日快照，用于对比"昨天的方案"
REPORT_DIR = PROJECT_ROOT / "data" / "reports"   # 生成的 PDF
HTML_DIR = PROJECT_ROOT / "data" / "html"        # 生成的网页版
LOG_DIR = PROJECT_ROOT / "data" / "logs"
CONFIG_PATH = PROJECT_ROOT / "config" / "settings.json"
CONFIG_EXAMPLE_PATH = PROJECT_ROOT / "config" / "settings.example.json"

# ---------------------------------------------------------------- 标的定义
# tencent_code: 腾讯行情接口用的代码；calendar: 该市场的交易日历标识
WATCHLIST: list[dict] = [
    {
        "key": "hstech",
        "name": "恒生科技指数",
        "market": "hk",
        "tencent_code": "hkHSTECH",
        "sina_code": "hkHSTECH",
        "currency": "HKD",
        "role": "core",          # 核心持仓，报告主体
    },
    {
        "key": "chinext",
        "name": "创业板指",
        "market": "cn",
        "tencent_code": "sz399006",
        "sina_code": "sz399006",
        "currency": "CNY",
        "role": "satellite",     # 观察/对冲标的，报告里做相对强弱对比
    },
]

CORE_INSTRUMENT_KEY = "hstech"

# ---------------------------------------------------------------- 指标参数
MA_WINDOWS: tuple[int, ...] = (5, 10, 20, 60, 120, 250)   # 均线周期
ATR_WINDOW = 14                    # 真实波幅均值周期
RSI_WINDOW = 14                    # 相对强弱周期
RSI_OVERBOUGHT = 70.0
RSI_OVERSOLD = 30.0
RANGE_SHORT = 20                   # 短期箱体窗口
RANGE_MID = 60                     # 中期箱体窗口
RANGE_LONG = 250                   # 长期分位窗口
VOLUME_FAST = 5                    # 量比分子窗口
VOLUME_SLOW = 20                   # 量比分母窗口
VOLUME_SHRINK = 0.80               # 量比低于此值视为"缩量"
VOLUME_EXPAND = 1.30               # 量比高于此值视为"放量"

# ---------------------------------------------------------------- 威科夫事件参数
# 威科夫方法看的是"事件序列"（PS/SC/AR/ST/Spring/SOS/LPS），不是均线。
# 下面这些阈值只用来把事件从日线量价里客观地找出来，全部可调：
WYCKOFF_WINDOW = 120               # 扫描窗口（交易日），够覆盖一轮"下跌—吸筹—突破"
WYCKOFF_SC_DROP_PCT = -2.0         # 抛售高潮（SC）单日最小跌幅
WYCKOFF_SC_VOLUME = 1.00           # SC 当日量能下限（÷20日均量），至少不能缩量
WYCKOFF_ST_TOLERANCE = 0.05        # 二次测试（ST）允许在 SC 低点上方多少（5% 以内算回到同一区域）
WYCKOFF_TEST_VOLUME = 0.80         # 缩量测试（Test / No Supply）的量能上限
WYCKOFF_SOS_VOLUME = 1.20          # 强势信号（SOS）突破时要求的量能
WYCKOFF_SOS_BUFFER = 0.002         # 突破 AR 高点多少算有效（0.2%）
WYCKOFF_SOS_PENDING_GAP = 0.02     # 距 AR 高点 2% 以内算"SOS 待确认"
WYCKOFF_SPRING_BUFFER = 0.005      # Spring 收回的容差（收盘回到前低上方 0.5% 内也算勉强收回）
WYCKOFF_BREAK_BUFFER = 0.005       # 收盘跌破区间下沿多少算"有效破位"（0.5%）；破位即否定吸筹假设

# ---- Test / LPS / SOW 的量化条件
# 这些数字原来散落在函数体里（1.02 / 0.99 / 1.0），改阈值要读代码找位置，
# 现在集中在这里：调"测试要离下沿多远""LPS 量能上限""横盘多窄才算区间"
WYCKOFF_TEST_MIN_GAP = 0.02        # 缩量测试的最低点必须离区间下沿 2% 以上（否则是破位，不是测试）
WYCKOFF_LPS_TOLERANCE = 0.99       # LPS 回踩低点不低于区间上沿的 99%
WYCKOFF_LPS_VOLUME = 1.00          # LPS 必须缩量到 1.0 倍以下（量能萎缩才算"没人卖了"）
WYCKOFF_SOW_RANGE_WIDTH = 0.12     # SOW 之前必须有横盘区间：近 20 日振幅 ≤ 12% 才算"箱体"
WYCKOFF_SOW_MIN_DROP_PCT = -1.0    # SOW 当日最小跌幅（比 SC 温和：SOW 是破支撑，不是抛售高潮）
WYCKOFF_SOW_CLOSE_POSITION = 0.40  # SOW 收盘必须落在当日 K 线下方 40%（收在下沿 = 供应赢了）

# 是否在图上叠加均线：默认关闭。均线不属于威科夫工具箱，只作为个人参考的可选叠加。
CHART_SHOW_MA = False

# ---------------------------------------------------------------- 补仓计划
# 以"最新收盘价"为基准向下取档，跌到触发价才动手；权重合计 1.0
TRANCHE_DROP_RATIOS: tuple[float, ...] = (-0.08, -0.16, -0.26, -0.36)
TRANCHE_WEIGHTS: tuple[float, ...] = (0.25, 0.30, 0.30, 0.15)
TRANCHE_LABELS: tuple[str, ...] = ("第一档", "第二档", "第三档", "第四档")

# 突破确认档：站上 MA20 且放量，用剩余资金的固定比例追加
BREAKOUT_WEIGHT = 0.20
BREAKOUT_VOLUME_RATIO = 1.20

# ---------------------------------------------------------------- 数据抓取
HTTP_TIMEOUT = 20                  # 单次请求超时（秒）
HTTP_RETRY = 3                     # 失败重试次数
CACHE_TTL_HOURS = 12               # 缓存有效期：超过则重新下载
HISTORY_BARS = 320                 # 首次下载多少根日K（够算 250 日均线）
CACHE_MAX_STALE_DAYS = 10           # 断网降级时，缓存最多允许陈旧多少自然日；超过则不再降级

# ---------------------------------------------------------------- 数据质量
QUALITY_BLOCK_STALE_DAYS = 10       # 最新K线陈旧超过该天数 → 阻断（不出操作建议）
QUALITY_WARN_STALE_DAYS = 4         # 陈旧超过该天数 → 告警（提示可能未更新）
QUALITY_MAX_DAILY_JUMP_PCT = 12.0   # 单日涨跌幅超过该值视为可疑数据
QUALITY_MIN_BARS = 250              # 少于该根数，长期分位等指标可信度下降

# 收盘后取的新浪快照与日K收盘的允许偏差（%）。
# 收盘后再取一次快照，正常只差几分钱；旧版放到 3%，等于"差 2.9% 也叫一致"。
QUOTE_DEVIATION_TOLERANCE_PCT = 0.5

# ---------------------------------------------------------------- 展示
COLOR_UP = "#d94a38"
COLOR_DOWN = "#2f9e6f"
COLOR_NEUTRAL = "#8a8f99"
COLOR_BG = "#0f1115"

DISCLAIMER = (
    "本报告由本地程序按固定规则自动生成，仅用于个人复盘与方法论练习，不构成任何投资建议。"
    "圆桌部分中的“威科夫 / CIS / 李大霄 / 大摩分析师 / 高盛分析师”均为「框架模拟」，"
    "是以这些公开方法或公开观点风格套用当日本地数据推演出的思路，不代表相关机构或个人的真实观点、"
    "也不引用其最新研报结论。行情数据来自公开接口，可能存在延迟或缺失，请以交易所披露为准。"
)

# PDF 页脚用的精简免责声明（完整版见 DISCLAIMER，网页与邮件正文用完整版）
DISCLAIMER_SHORT = (
    "本报告由本地程序按固定规则自动生成，仅供个人复盘与方法练习，不构成投资建议；"
    "圆桌中的威科夫 / CIS / 李大霄 / 大摩 / 高盛均为框架模拟，不代表相关机构或个人的真实观点。"
    "行情来自公开接口，可能有延迟或缺失，请以交易所披露为准。"
)

# ---------------------------------------------------------------- 日志
LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
