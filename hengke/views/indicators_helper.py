"""视图层公用的小算法封装。

单独放一层是为了**只有一份实现**：HTML 画图要用均线，PDF 也要用，
如果各写一遍，将来改公式就会出现"网页和 PDF 数字不一样"的尴尬。
真正的算法在 services/indicators.py，这里只是薄薄一层转发。
"""

from __future__ import annotations

from ..services.indicators import simple_moving_average


def moving_average_series(values: list[float], window: int) -> list[float | None]:
    """返回与 values 等长的移动平均序列（前 window-1 位为 None）。"""
    return simple_moving_average(values, window)
