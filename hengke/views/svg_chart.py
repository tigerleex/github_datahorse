"""用纯 SVG 画走势图。

为什么不用 matplotlib：matplotlib 要额外装几个包、中文字体还要单独配，
而这里只需要一条收盘线 + 一条均线 + 两条关键位，
手写 SVG 更轻、更可控，还能直接内嵌进 HTML 与 PDF 之外的任何地方。
"""

from __future__ import annotations

from ..models import Bar
from .indicators_helper import moving_average_series

WIDTH = 1000
HEIGHT = 280
PADDING_LEFT = 8
PADDING_RIGHT = 104     # 右侧留白放"支撑/阻力"标签，留足宽度避免文字被裁
PADDING_TOP = 16
PADDING_BOTTOM = 26


def build_price_svg(
    bars: list[Bar],
    *,
    support: float | None = None,
    resistance: float | None = None,
    window: int = 120,
) -> str:
    """返回一段 <svg> 字符串。"""
    subset = bars[-window:]
    if len(subset) < 2:
        return "<p style='color:#8a8f99'>数据不足，无法绘制走势图。</p>"

    closes = [b.close for b in subset]
    highs = [b.high for b in subset]
    lows = [b.low for b in subset]

    price_min = min(lows)
    price_max = max(highs)
    extra = [v for v in (support, resistance) if v]
    if extra:
        price_min = min(price_min, min(extra))
        price_max = max(price_max, max(extra))
    span = price_max - price_min or 1.0
    price_min -= span * 0.05
    price_max += span * 0.05
    span = price_max - price_min

    plot_width = WIDTH - PADDING_LEFT - PADDING_RIGHT
    plot_height = HEIGHT - PADDING_TOP - PADDING_BOTTOM

    def to_x(index: int) -> float:
        return PADDING_LEFT + plot_width * index / (len(subset) - 1)

    def to_y(price: float) -> float:
        return PADDING_TOP + plot_height * (1 - (price - price_min) / span)

    # ---- 收盘线与填充
    points = " ".join(f"{to_x(i):.1f},{to_y(c):.1f}" for i, c in enumerate(closes))
    area = (
        f"{PADDING_LEFT:.1f},{to_y(price_min):.1f} "
        + points
        + f" {to_x(len(subset) - 1):.1f},{to_y(price_min):.1f}"
    )

    # ---- MA20（对全量K线算完再截取，避免开头 19 个点缺失造成断层）
    ma20_full = moving_average_series([b.close for b in bars], 20)
    ma20_subset = ma20_full[-len(subset) :]
    segments, current = [], []
    for index, value in enumerate(ma20_subset):
        if value is None:
            if current:
                segments.append(current)
                current = []
            continue
        current.append(f"{to_x(index):.1f},{to_y(value):.1f}")
    if current:
        segments.append(current)
    ma_paths = "".join(
        f"<polyline points='{' '.join(seg)}' fill='none' stroke='#f0a63c' stroke-width='1.4' "
        f"stroke-dasharray='5 4' opacity='0.9'/>"
        for seg in segments
    )

    # ---- 支撑/阻力（标签放在坐标区右侧留白内，不压住走势线）
    levels = []
    if support:
        y = to_y(support)
        levels.append(
            f"<line x1='{PADDING_LEFT}' y1='{y:.1f}' x2='{WIDTH - PADDING_RIGHT}' y2='{y:.1f}' "
            f"stroke='#2f9e6f' stroke-width='1' stroke-dasharray='3 5' opacity='0.8'/>"
            f"<text x='{WIDTH - PADDING_RIGHT + 8}' y='{y + 4:.1f}' fill='#2f9e6f' "
            f"font-size='11' font-family='Microsoft YaHei'>支撑 {support:,.0f}</text>"
        )
    if resistance:
        y = to_y(resistance)
        levels.append(
            f"<line x1='{PADDING_LEFT}' y1='{y:.1f}' x2='{WIDTH - PADDING_RIGHT}' y2='{y:.1f}' "
            f"stroke='#d94a38' stroke-width='1' stroke-dasharray='3 5' opacity='0.8'/>"
            f"<text x='{WIDTH - PADDING_RIGHT + 8}' y='{y + 4:.1f}' fill='#d94a38' "
            f"font-size='11' font-family='Microsoft YaHei'>阻力 {resistance:,.0f}</text>"
        )

    # ---- 最高/最低刻度
    grid = []
    for ratio in (0.0, 0.5, 1.0):
        price = price_max - span * ratio
        y = to_y(price)
        grid.append(
            f"<line x1='{PADDING_LEFT}' y1='{y:.1f}' x2='{WIDTH - PADDING_RIGHT}' y2='{y:.1f}' "
            f"stroke='#262a33' stroke-width='1'/>"
        )

    last_x, last_y = to_x(len(subset) - 1), to_y(closes[-1])

    return f"""<svg viewBox="0 0 {WIDTH} {HEIGHT}" width="100%" preserveAspectRatio="xMidYMid meet"
     style="background:#12151c;border-radius:10px" xmlns="http://www.w3.org/2000/svg">
  {''.join(grid)}
  <polygon points="{area}" fill="url(#fade)" opacity="1"/>
  <defs>
    <linearGradient id="fade" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#4a7dff" stop-opacity="0.28"/>
      <stop offset="100%" stop-color="#4a7dff" stop-opacity="0.01"/>
    </linearGradient>
  </defs>
  <polyline points="{points}" fill="none" stroke="#4a7dff" stroke-width="2"/>
  {ma_paths}
  {''.join(levels)}
  <circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="4" fill="#4a7dff"/>
  <text x="{last_x - 10:.1f}" y="{last_y - 12:.1f}" fill="#e6e8ee" font-size="13"
        text-anchor="end" font-family="Microsoft YaHei">{closes[-1]:,.0f}</text>
  <text x="{PADDING_LEFT}" y="{HEIGHT - 6}" fill="#6f747f" font-size="12"
        font-family="Microsoft YaHei">{subset[0].date}</text>
  <text x="{WIDTH - PADDING_RIGHT}" y="{HEIGHT - 6}" fill="#6f747f" font-size="12"
        text-anchor="end" font-family="Microsoft YaHei">{subset[-1].date}</text>
  <text x="{WIDTH - PADDING_RIGHT - 120}" y="{HEIGHT - 6}" fill="#f0a63c" font-size="12"
        text-anchor="end" font-family="Microsoft YaHei">— — MA20</text>
</svg>"""
