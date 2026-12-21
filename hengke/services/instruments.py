"""标的解析：``constants.WATCHLIST`` 与 ``Instrument`` 之间的唯一桥。

为什么单独成模块
----------------
旧版把 ``build_instrument()`` 写在 ``controllers/report_controller.py`` 里，
而回测入口（``backtest/__main__.py``）要 import 它——于是"回测"反向依赖"报告控制器"，
在分层上等于让历史复盘工具把整条报告流水线拖下水。解析标的本来就是数据层的事：
它只读 ``constants.WATCHLIST``，不碰行情、不碰渲染。
"""

from __future__ import annotations

from .. import constants
from ..models import Instrument


def build_instrument(key: str) -> Instrument:
    """按 key（hstech / chinext …）取标的定义，找不到就抛 KeyError。"""
    for item in constants.WATCHLIST:
        if item["key"] == key:
            return Instrument(**item)
    raise KeyError(
        f"WATCHLIST 中没有标的：{key}；可选：{', '.join(i['key'] for i in constants.WATCHLIST)}"
    )


def available_keys() -> list[str]:
    """所有可选标的的 key，用于 CLI 的 --help 与错误提示。"""
    return [item["key"] for item in constants.WATCHLIST]
