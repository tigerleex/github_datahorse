"""威科夫结构图：一根 K 线一根 K 线地画，把"结构"变成看得见的东西。

一张图里同时回答四个问题：
    ① 现在在交易区间的哪个位置   → 灰色虚线矩形（SC→AR 划出的区间，不是固定 60 日箱体）
    ② 上下边界在哪               → 红虚线阻力（区间上沿）、绿虚线支撑（最近有效测试低点）
    ③ 关键事件发生在哪天、什么价 → ①②③… 圈码标记（SC/AR/ST/Spring/Test/SOS/LPS/SOW）
    ④ 量能配合不配合             → 下方成交额柱，放量/缩量直接看得出来

刻意**不画均线**：威科夫的图形语言是"区间 + 量 + 事件节点"，均线不属于这套工具箱。
需要时可打开 ``constants.CHART_SHOW_MA`` 作为个人参考叠加（默认关闭，
代码里保留了这个开关，但默认路径不会画出 MA20/MA60，别把默认行为当成"画了均线"）。

实现上刻意做了"几何与渲染分离"：
    build_chart_geometry()  只算坐标，不关心输出格式
    render_svg()            给网页用（报告里那个内嵌图）
    render_reportlab()      给 PDF 用（同一个几何，改用 reportlab 图元）
这样网页和 PDF 的图**必然一致**，不会出现"两边图形不一样"的尴尬。
"""

from __future__ import annotations

from .. import constants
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

# 涨跌配色与报告其它部分共用 constants 里的定义（此前这里另存一份同值常量，
# 改一处忘一处就会出现"网页红、PDF 绿"）
COLOR_UP = constants.COLOR_UP
COLOR_DOWN = constants.COLOR_DOWN
COLOR_MA20 = "#4a7dff"
COLOR_MA60 = "#f0a63c"
COLOR_GRID = "#2a2f3a"
COLOR_TEXT = "#c9ced8"
COLOR_MUTED = "#7b8291"
COLOR_BOX = constants.COLOR_NEUTRAL
COLOR_BG = constants.COLOR_BG


def build_chart_geometry(
    bars: list[Bar],
    ind: IndicatorSnapshot,
    wyckoff: WyckoffView,
    *,
    window: int = 90,
) -> dict:
    """算出图上所有图元的坐标（1000×520 逻辑坐标系，y 轴向下）。"""
    subset = bars[-window:]
    if len(subset) < 5:
        return {}

    # ---- 均线：默认不画。威科夫的图形语言是"区间 + 量 + 事件节点"，
    # 均线不属于这套工具箱；需要时可打开 constants.CHART_SHOW_MA 作为个人参考叠加。
    if constants.CHART_SHOW_MA:
        closes_all = [bar.close for bar in bars]
        ma20_all = simple_moving_average(closes_all, 20)
        ma60_all = simple_moving_average(closes_all, 60)
        ma20 = ma20_all[-len(subset):]
        ma60 = ma60_all[-len(subset):]
    else:
        ma20, ma60 = [], []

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

    # ---- 交易区间：从 SC（区间下沿的起点）画到最后一根，而不是铺满整张图，
    # 否则会误导成"整张图都在同一个箱体里"。
    box_left_index = 0
    if wyckoff.range_start:
        for index, bar in enumerate(subset):
            if bar.date == wyckoff.range_start:
                box_left_index = index
                break
    box = {
        "x0": to_x(box_left_index),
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
                "label": f"上沿 {wyckoff.resistance:,.0f}",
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
        number = mark.number
        text = mark.label
        # 图面空间有限：价格在图例与 KPI 里都有，右侧几组数字容易互相压住，
        # 所以"现价"只留动作名。
        if mark.kind == "now":
            text = "现价"
        invalid = bool(getattr(mark, "invalidated", False))
        if invalid:
            text = f"{text} 失效"
        above = mark.kind in ("ar", "sow", "sos", "sos_pending", "now", "bc", "ut", "utad", "psy")
        raw_marks.append(
            {
                "x": x,
                "y": y,
                "number": number,
                "text": _shorten(text),
                "label_y": y - 22 if above else y + 32,
                "above": above,
                "kind": mark.kind,
                "invalid": invalid,
            }
        )

    # 标注防重叠：同一水平带里挤不下就往上下错开，避免文字叠在一起看不清
    placed: list[tuple[float, float, float]] = []
    for mark in sorted(raw_marks, key=lambda item: item["x"]):
        left_side = mark["x"] >= WIDTH * 0.60
        width_est = len(mark["text"]) * 7.0 + 16
        label_x = mark["x"] - 26 if left_side else mark["x"] + 13
        x0 = label_x - width_est if left_side else label_x
        x1 = label_x if left_side else label_x + width_est
        step = -18 if mark["above"] else 18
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

    # ---- 网格与刻度（跳过与关键水平线重合的刻度，避免右侧标签打架）
    grid_lines = []
    avoid = [value for value in (wyckoff.support, wyckoff.resistance) if value]
    for ratio in (0.0, 0.25, 0.5, 0.75, 1.0):
        price = price_max - span * ratio
        if any(abs(price - value) < span * 0.02 for value in avoid):
            continue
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
        f"<text x='{box['x0'] + 6}' y='{box['y_top'] + 13:.1f}' fill='{COLOR_BOX}' font-size='10'"
        f" opacity='0.85' font-family='{font}'>交易区间 TR</text>"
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
        # 事后被判失效的点（例如放量回踩的 ST）不能和有效点一样实心实线画——
        # 否则图上看起来"支撑还在 3,435"，而正文的证伪线其实已经上移到 3,572。
        if mark.get("invalid"):
            color = COLOR_MUTED
            ring = " stroke-dasharray='3 2.5'"
            text_color = COLOR_MUTED
        else:
            color = _mark_color(mark["kind"])
            ring = ""
            text_color = COLOR_TEXT
        add(
            f"<line x1='{mark['x']:.1f}' y1='{mark['y']:.1f}' x2='{mark['x']:.1f}'"
            f" y2='{mark['label_y'] + 4:.1f}' stroke='{color}' stroke-width='0.9' opacity='0.7'/>"
        )
        add(
            f"<circle cx='{mark['x']:.1f}' cy='{mark['label_y']:.1f}' r='9' fill='{COLOR_BG}'"
            f" stroke='{color}' stroke-width='1.3'{ring}/>"
        )
        add(
            f"<text x='{mark['x']:.1f}' y='{mark['label_y'] + 4:.1f}' fill='{color}' font-size='11'"
            f" text-anchor='middle' font-family='{font}'>{mark['number']}</text>"
        )
        add(
            f"<text x='{mark['label_x']:.1f}' y='{mark['label_y'] + 4:.1f}' fill='{text_color}'"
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
        if mark.get("invalid"):
            # 失效点用灰色虚线圈：图上一眼能看出"这个低点已经不作数了"
            color = rl_colors.HexColor(COLOR_MUTED)
            dash = [1.6, 1.2]
            label_color = COLOR_MUTED
        else:
            color = rl_colors.HexColor(_mark_color(mark["kind"]))
            dash = None
            label_color = COLOR_TEXT
        drawing.add(
            Line(sx(mark["x"]), sy(mark["y"]), sx(mark["x"]), sy(mark["label_y"] + 4),
                 strokeColor=color, strokeWidth=0.5)
        )
        ring = Circle(sx(mark["x"]), sy(mark["label_y"]), 5.5,
                      fillColor=rl_colors.HexColor(COLOR_BG), strokeColor=color, strokeWidth=0.7)
        if dash:
            # Circle 不接受构造参数传虚线，只能落成后再挂属性
            ring.strokeDashArray = dash
        drawing.add(ring)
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
                fillColor=rl_colors.HexColor(label_color),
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
    """事件配色：弱势/低点用绿、强势/高点用红，测试类用紫，现价用白。

    威科夫的图上不该出现"均线颜色"，所以这里只按事件性质取色。
    v4 新增派发侧：PSY/BC/UT/UTAD/LPSY 一律走"卖出/压力"色系，
    与吸筹侧的买入色系区分开，读者不必靠文字判断这句是多是空。
    """
    if kind in ("sc", "spring"):
        return COLOR_DOWN          # 恐慌/假破：最低点
    if kind in ("st", "test"):
        return "#8f7bff"           # 测试类：紫
    if kind in ("lps", "ps", "phase_e"):
        return "#4ea8de"           # 吸筹侧的支撑/趋势：蓝
    if kind in ("ar", "sos"):
        return COLOR_UP            # 反弹/强势：红
    if kind == "sow":
        return "#e0773c"           # 弱势信号：橙
    if kind in ("psy", "bc", "ut", "utad", "lpsy"):
        return "#e0773c"           # 派发侧一律走"压力"色系
    if kind == "sos_pending":
        return "#f0a63c"
    return "#e6e8ee"
