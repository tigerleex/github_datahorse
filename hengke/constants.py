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

# ---------------------------------------------------------------- 展示
COLOR_UP = "#d94a38"
COLOR_DOWN = "#2f9e6f"
COLOR_NEUTRAL = "#8a8f99"
COLOR_BG = "#0f1115"

DISCLAIMER = (
    "本报告由本地程序按固定规则自动生成，仅用于个人复盘与方法论练习，不构成任何投资建议。"
    "圆桌部分中的“威科夫 / CIS / 李大霄 / 大摩分析师 / 高盛分析师”均为**框架模拟**，"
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
