"""威科夫结构图：一根 K 线一根 K 线地画，把"结构"变成看得见的东西。

一张图里同时回答四个问题：
    ① 现在在箱体的哪个位置       → 灰色虚线矩形（60 日箱体）
    ② 短中期趋势谁在上面         → MA20 蓝线、MA60 橙线
    ③ 上面压着谁、下面托着谁     → 红虚线阻力、绿虚线支撑
    ④ 关键事件发生在哪天、什么价 → ①②③… 圈码标记（低点、高点、Spring、站上MA20、当前）

实现上刻意做了"几何与渲染分离"：
    build_chart_geometry()  只算坐标，不关心输出格式
    render_svg()            给网页用（报告里那个内嵌图）
    render_reportlab()      给 PDF 用（同一个几何，改用 reportlab 图元）
这样网页和 PDF 的图**必然一致**，不会出现"两边图形不一样"的尴尬。
"""

from __future__ import annotations

from ..models import Bar, IndicatorSnapshot, WyckoffView
from ..services.indicators import simple_moving_average

# 逻辑画布尺寸（渲染时再缩放到实际宽度，单位无关）
WIDTH = 1000
HEIGHT = 520

MARGIN_LEFT = 58
MARGIN_RIGHT = 96
MARGIN_TOP = 26
PRICE_BOTTOM = 352          # 价格区下边界
VOLUME_TOP = 372            # 成交量区上边界
VOLUME_BOTTOM = 474
AXIS_Y = 496                # 日期标签基线

COLOR_UP = "#d94a38"
COLOR_DOWN = "#2f9e6f"
COLOR_MA20 = "#4a7dff"
COLOR_MA60 = "#f0a63c"
COLOR_GRID = "#2a2f3a"
COLOR_TEXT = "#c9ced8"
COLOR_MUTED = "#7b8291"
COLOR_BOX = "#8a8f99"
COLOR_BG = "#12151c"


def build_chart_geometry(
    bars: list[Bar],
    ind: IndicatorSnapshot,
    wyckoff: WyckoffView,
    *,
    window: int = 120,
) -> dict:
    """算出图上所有图元的坐标（1000×520 逻辑坐标系，y 轴向下）。"""
    subset = bars[-window:]
    if len(subset) < 5:
        return {}

    closes_all = [bar.close for bar in bars]
    ma20_all = simple_moving_average(closes_all, 20)
    ma60_all = simple_moving_average(closes_all, 60)
    ma20 = ma20_all[-len(subset):]
    ma60 = ma60_all[-len(subset):]

    highs = [bar.high for bar in subset]
    lows = [bar.low for bar in subset]
    price_max = max(highs)
    price_min = min(lows)
    pad = (price_max - price_min) * 0.06 or 1.0
    price_max += pad
    price_min -= pad
    span = price_max - price_min

    plot_left = MARGIN_LEFT
    plot_right = WIDTH - MARGIN_RIGHT
    plot_width = plot_right - plot_left
    price_height = PRICE_BOTTOM - MARGIN_TOP

    def to_x(index: int) -> float:
        return plot_left + plot_width * index / max(len(subset) - 1, 1)

    def to_y(price: float) -> float:
        return MARGIN_TOP + price_height * (1 - (price - price_min) / span)

    # ---- K 线
    body_width = max(1.1, plot_width / len(subset) * 0.58)
    candles = []
    for index, bar in enumerate(subset):
        x = to_x(index)
        up = bar.close >= bar.open
        top = to_y(max(bar.open, bar.close))
        bottom = to_y(min(bar.open, bar.close))
        candles.append(
            {
                "x": x,
                "wick_top": to_y(bar.high),
                "wick_bottom": to_y(bar.low),
                "body_top": top,
                "body_height": max(bottom - top, 0.9),
                "width": body_width,
                "up": up,
            }
        )

    # ---- 均线（取整段算完再截取，保证边缘不断线）
    def to_points(series: list[float | None]) -> list[tuple[float, float]]:
        return [
            (to_x(index), to_y(value))
            for index, value in enumerate(series)
            if value is not None
        ]

    # ---- 箱体
    box = {
        "x0": plot_left,
        "x1": plot_right,
        "y_top": to_y(wyckoff.range_upper or price_max),
        "y_bottom": to_y(wyckoff.range_lower or price_min),
    }

    # ---- 关键水平线
    levels = []
    if wyckoff.support:
        levels.append(
            {
                "y": to_y(wyckoff.support),
                "color": COLOR_DOWN,
                "label": f"支撑 {wyckoff.support:,.0f}",
            }
        )
    if wyckoff.resistance:
        levels.append(
            {
                "y": to_y(wyckoff.resistance),
                "color": COLOR_UP,
                "label": f"阻力 {wyckoff.resistance:,.0f}",
            }
        )

    # ---- 标记点：圈码放在价格点旁边，引线连过去
    raw_marks = []
    for mark in wyckoff.marks:
        try:
            index = next(i for i, bar in enumerate(subset) if bar.date == mark.date)
        except StopIteration:
            continue
        x = to_x(index)
        y = to_y(mark.price)
        number, _, text = mark.label.partition(" ")
        # 图面空间有限：现价与突破点的价格在 KPI/图例里都有，图上只留动作名，
        # 避免右端好几组数字互相压住。
        if mark.kind == "now":
            text = "现价"
        elif mark.kind == "breakout":
            text = "站上 MA20"
        above = mark.kind in ("high", "breakout", "now")
        raw_marks.append(
            {
                "x": x,
                "y": y,
                "number": number,
                "text": _shorten(text),
                "label_y": y - 22 if above else y + 32,
                "above": above,
                "kind": mark.kind,
            }
        )

    # 标注防重叠：同一水平带里挤不下就往上下错开，避免文字叠在一起看不清
    placed: list[tuple[float, float, float]] = []
    for mark in sorted(raw_marks, key=lambda item: item["x"]):
        left_side = mark["x"] >= WIDTH * 0.60
        width_est = len(mark["text"]) * 7.0 + 16
        label_x = mark["x"] - 13 if left_side else mark["x"] + 13
        x0 = label_x - width_est if left_side else label_x
        x1 = label_x if left_side else label_x + width_est
        step = -16 if mark["above"] else 16
        guard = 0
        while guard < 12 and any(
            abs(mark["label_y"] - prev_y) < 13 and not (x1 < prev_x0 - 4 or x0 > prev_x1 + 4)
            for prev_y, prev_x0, prev_x1 in placed
        ):
            mark["label_y"] += step
            guard += 1
        placed.append((mark["label_y"], x0, x1))
        mark["label_x"] = label_x
        mark["anchor"] = "end" if left_side else "start"
    marks = raw_marks

    # ---- 成交量
    turnovers = [bar.turnover_raw for bar in subset]
    max_turnover = max(turnovers) or 1.0
    volume_height = VOLUME_BOTTOM - VOLUME_TOP
    volumes = []
    for index, bar in enumerate(subset):
        height = max(bar.turnover_raw / max_turnover * volume_height, 0.8)
        volumes.append(
            {
                "x": to_x(index) - body_width / 2,
                "y": VOLUME_BOTTOM - height,
                "width": body_width,
                "height": height,
                "up": bar.pct_chg >= 0,
            }
        )

    # ---- 网格与刻度
    grid_lines = []
    for ratio in (0.0, 0.25, 0.5, 0.75, 1.0):
        price = price_max - span * ratio
        grid_lines.append(
            {"y": to_y(price), "label": f"{price:,.0f}"}
        )

    return {
        "width": WIDTH,
        "height": HEIGHT,
        "plot_left": plot_left,
        "plot_right": plot_right,
        "candles": candles,
        "ma20": to_points(ma20),
        "ma60": to_points(ma60),
        "box": box,
        "levels": levels,
        "marks": marks,
        "volumes": volumes,
        "grid": grid_lines,
        "dates": [subset[0].date, subset[-1].date],
        "current_price": ind.close,
        "volume_top": VOLUME_TOP,
        "volume_bottom": VOLUME_BOTTOM,
    }


# ================================================================ SVG 渲染
def render_svg(geometry: dict, *, background: str | None = None, font: str = "Microsoft YaHei") -> str:
    """把几何渲染成自包含 SVG（网页报告用）。"""
    if not geometry:
        return "<p style='color:#8a8f99'>K 线不足，无法绘图。</p>"

    parts: list[str] = []
    add = parts.append

    add(
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {geometry['width']} {geometry['height']}'"
        f" width='100%' preserveAspectRatio='xMidYMid meet'>"
    )
    if background:
        add(
            f"<rect x='0' y='0' width='{geometry['width']}' height='{geometry['height']}'"
            f" fill='{background}' rx='10'/>"
        )

    # 网格 + 右侧价格刻度
    for line in geometry["grid"]:
        add(
            f"<line x1='{geometry['plot_left']}' y1='{line['y']:.1f}' x2='{geometry['plot_right']}'"
            f" y2='{line['y']:.1f}' stroke='{COLOR_GRID}' stroke-width='0.8'/>"
        )
        add(
            f"<text x='{geometry['plot_right'] + 10}' y='{line['y'] + 4:.1f}' fill='{COLOR_MUTED}'"
            f" font-size='11' font-family='{font}'>{line['label']}</text>"
        )

    # 箱体
    box = geometry["box"]
    add(
        f"<rect x='{box['x0']}' y='{box['y_top']:.1f}' width='{box['x1'] - box['x0']}'"
        f" height='{box['y_bottom'] - box['y_top']:.1f}' fill='none' stroke='{COLOR_BOX}'"
        f" stroke-width='1' stroke-dasharray='6 5' opacity='0.75'/>"
    )
    add(
        f"<text x='{box['x0'] + 6}' y='{box['y_top'] - 6:.1f}' fill='{COLOR_BOX}' font-size='11'"
        f" font-family='{font}'>60 日箱体</text>"
    )

    # 成交量柱
    for volume in geometry["volumes"]:
        color = COLOR_UP if volume["up"] else COLOR_DOWN
        add(
            f"<rect x='{volume['x']:.1f}' y='{volume['y']:.1f}' width='{volume['width']:.1f}'"
            f" height='{volume['height']:.1f}' fill='{color}' opacity='0.55'/>"
        )
    add(
        f"<line x1='{geometry['plot_left']}' y1='{geometry['volume_bottom']}'"
        f" x2='{geometry['plot_right']}' y2='{geometry['volume_bottom']}'"
        f" stroke='{COLOR_GRID}' stroke-width='0.8'/>"
    )
    add(
        f"<text x='{geometry['plot_left']}' y='{geometry['volume_top'] - 6}' fill='{COLOR_MUTED}'"
        f" font-size='11' font-family='{font}'>成交量（柱高=成交额/量的相对大小）</text>"
    )

    # K 线
    for candle in geometry["candles"]:
        color = COLOR_UP if candle["up"] else COLOR_DOWN
        add(
            f"<line x1='{candle['x']:.1f}' y1='{candle['wick_top']:.1f}'"
            f" x2='{candle['x']:.1f}' y2='{candle['wick_bottom']:.1f}'"
            f" stroke='{color}' stroke-width='0.9'/>"
        )
        add(
            f"<rect x='{candle['x'] - candle['width'] / 2:.1f}' y='{candle['body_top']:.1f}'"
            f" width='{candle['width']:.1f}' height='{candle['body_height']:.1f}' fill='{color}'/>"
        )

    # 均线
    for series, color in ((geometry["ma20"], COLOR_MA20), (geometry["ma60"], COLOR_MA60)):
        if len(series) < 2:
            continue
        points = " ".join(f"{x:.1f},{y:.1f}" for x, y in series)
        add(
            f"<polyline points='{points}' fill='none' stroke='{color}' stroke-width='1.8'"
            f" opacity='0.95'/>"
        )

    # 支撑/阻力
    for level in geometry["levels"]:
        add(
            f"<line x1='{geometry['plot_left']}' y1='{level['y']:.1f}'"
            f" x2='{geometry['plot_right']}' y2='{level['y']:.1f}'"
            f" stroke='{level['color']}' stroke-width='1.1' stroke-dasharray='5 4' opacity='0.9'/>"
        )
        add(
            f"<text x='{geometry['plot_right'] + 10}' y='{level['y'] + 4:.1f}' fill='{level['color']}'"
            f" font-size='11' font-family='{font}'>{level['label']}</text>"
        )

    # 标记点
    for mark in geometry["marks"]:
        color = _mark_color(mark["kind"])
        add(
            f"<line x1='{mark['x']:.1f}' y1='{mark['y']:.1f}' x2='{mark['x']:.1f}'"
            f" y2='{mark['label_y'] + 4:.1f}' stroke='{color}' stroke-width='0.9' opacity='0.7'/>"
        )
        add(
            f"<circle cx='{mark['x']:.1f}' cy='{mark['label_y']:.1f}' r='9' fill='{COLOR_BG}'"
            f" stroke='{color}' stroke-width='1.3'/>"
        )
        add(
            f"<text x='{mark['x']:.1f}' y='{mark['label_y'] + 4:.1f}' fill='{color}' font-size='11'"
            f" text-anchor='middle' font-family='{font}'>{mark['number']}</text>"
        )
        add(
            f"<text x='{mark['label_x']:.1f}' y='{mark['label_y'] + 4:.1f}' fill='{COLOR_TEXT}'"
            f" font-size='10.5' text-anchor='{mark['anchor']}' font-family='{font}'>{mark['text']}</text>"
        )

    # 日期轴
    add(
        f"<text x='{geometry['plot_left']}' y='{AXIS_Y}' fill='{COLOR_MUTED}' font-size='11'"
        f" font-family='{font}'>{geometry['dates'][0]}</text>"
    )
    add(
        f"<text x='{geometry['plot_right']}' y='{AXIS_Y}' fill='{COLOR_MUTED}' font-size='11'"
        f" text-anchor='end' font-family='{font}'>{geometry['dates'][1]}</text>"
    )

    add("</svg>")
    return "".join(parts)


# ================================================================ PDF 渲染
def render_reportlab(geometry: dict, *, width: float, height: float):
    """用 reportlab 图元画出同一张图（PDF 用），返回可放进 platypus 的 Drawing。"""
    from reportlab.graphics.shapes import Circle, Drawing, Line, PolyLine, Rect, String
    from reportlab.lib import colors as rl_colors

    from .fonts import ensure_fonts

    font_name, _ = ensure_fonts()

    if not geometry:
        return None

    drawing = Drawing(width, height)
    scale_x = width / geometry["width"]
    scale_y = height / geometry["height"]

    def sx(value: float) -> float:
        return value * scale_x

    def sy(value: float) -> float:
        # SVG 的 y 轴向下，reportlab 向上，这里翻一次
        return height - value * scale_y

    drawing.add(
        Rect(0, 0, width, height, fillColor=rl_colors.HexColor(COLOR_BG), strokeColor=None, rx=4, ry=4)
    )

    # 网格
    for line in geometry["grid"]:
        y = sy(line["y"])
        drawing.add(
            Line(sx(geometry["plot_left"]), y, sx(geometry["plot_right"]), y,
                 strokeColor=rl_colors.HexColor(COLOR_GRID), strokeWidth=0.5)
        )
        drawing.add(
            String(sx(geometry["plot_right"] + 10), y - 3, line["label"],
                   fontName=font_name, fontSize=6.5, fillColor=rl_colors.HexColor(COLOR_MUTED))
        )

    # 箱体
    box = geometry["box"]
    drawing.add(
        Rect(
            sx(box["x0"]), sy(box["y_bottom"]),
            sx(box["x1"]) - sx(box["x0"]), sy(box["y_top"]) - sy(box["y_bottom"]),
            fillColor=None,
            strokeColor=rl_colors.HexColor(COLOR_BOX),
            strokeWidth=0.7,
            strokeDashArray=[3, 3],
        )
    )
    drawing.add(
        String(sx(box["x0"] + 6), sy(box["y_top"]) + 2, "60 日箱体",
               fontName=font_name, fontSize=6.5, fillColor=rl_colors.HexColor(COLOR_BOX))
    )

    # 成交量
    for volume in geometry["volumes"]:
        color = rl_colors.HexColor(COLOR_UP if volume["up"] else COLOR_DOWN)
        drawing.add(
            Rect(
                sx(volume["x"]), sy(volume["y"] + volume["height"]),
                sx(volume["width"]), volume["height"] * scale_y,
                fillColor=color, strokeColor=None,
            )
        )
    drawing.add(
        Line(sx(geometry["plot_left"]), sy(geometry["volume_bottom"]),
             sx(geometry["plot_right"]), sy(geometry["volume_bottom"]),
             strokeColor=rl_colors.HexColor(COLOR_GRID), strokeWidth=0.5)
    )

    # K 线
    for candle in geometry["candles"]:
        color = rl_colors.HexColor(COLOR_UP if candle["up"] else COLOR_DOWN)
        drawing.add(
            Line(sx(candle["x"]), sy(candle["wick_top"]), sx(candle["x"]), sy(candle["wick_bottom"]),
                 strokeColor=color, strokeWidth=0.35)
        )
        body_h = max(candle["body_height"] * scale_y, 0.5)
        drawing.add(
            Rect(
                sx(candle["x"] - candle["width"] / 2), sy(candle["body_top"]) - body_h,
                max(sx(candle["width"]), 0.7), body_h,
                fillColor=color, strokeColor=None,
            )
        )

    # 均线
    for series, color in ((geometry["ma20"], COLOR_MA20), (geometry["ma60"], COLOR_MA60)):
        if len(series) < 2:
            continue
        points: list[float] = []
        for x, y in series:
            points.extend([sx(x), sy(y)])
        drawing.add(
            PolyLine(points, strokeColor=rl_colors.HexColor(color), strokeWidth=0.9)
        )

    # 支撑/阻力
    for level in geometry["levels"]:
        y = sy(level["y"])
        drawing.add(
            Line(sx(geometry["plot_left"]), y, sx(geometry["plot_right"]), y,
                 strokeColor=rl_colors.HexColor(level["color"]), strokeWidth=0.6,
                 strokeDashArray=[3, 2])
        )
        drawing.add(
            String(sx(geometry["plot_right"] + 10), y - 3, level["label"],
                   fontName=font_name, fontSize=6.5, fillColor=rl_colors.HexColor(level["color"]))
        )

    # 标记点
    for mark in geometry["marks"]:
        color = rl_colors.HexColor(_mark_color(mark["kind"]))
        drawing.add(
            Line(sx(mark["x"]), sy(mark["y"]), sx(mark["x"]), sy(mark["label_y"] + 4),
                 strokeColor=color, strokeWidth=0.5)
        )
        drawing.add(
            Circle(sx(mark["x"]), sy(mark["label_y"]), 5.5,
                   fillColor=rl_colors.HexColor(COLOR_BG), strokeColor=color, strokeWidth=0.7)
        )
        drawing.add(
            String(sx(mark["x"]) - 2.2, sy(mark["label_y"]) - 2.4, mark["number"],
                   fontName=font_name, fontSize=5.6, fillColor=color)
        )
        left_side = mark["anchor"] == "end"
        drawing.add(
            String(
                sx(mark["label_x"]),
                sy(mark["label_y"]) - 2.4,
                mark["text"],
                fontName=font_name,
                fontSize=6.0,
                fillColor=rl_colors.HexColor(COLOR_TEXT),
                textAnchor="end" if left_side else "start",
            )
        )

    # 日期
    drawing.add(
        String(sx(geometry["plot_left"]), sy(AXIS_Y), geometry["dates"][0],
               fontName=font_name, fontSize=6.5, fillColor=rl_colors.HexColor(COLOR_MUTED))
    )
    drawing.add(
        String(sx(geometry["plot_right"]), sy(AXIS_Y), geometry["dates"][1],
               fontName=font_name, fontSize=6.5, fillColor=rl_colors.HexColor(COLOR_MUTED),
               textAnchor="end")
    )
    return drawing


def _shorten(text: str, limit: int = 13) -> str:
    """图上的标签只留前 13 个字，完整表述留给图例，避免图上文字糊成一片。"""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _mark_color(kind: str) -> str:
    if kind == "spring":
        return "#f0a63c"
    if kind == "high":
        return COLOR_UP
    if kind == "low":
        return COLOR_DOWN
    if kind == "breakout":
        return "#b57bff"
    return "#e6e8ee"
