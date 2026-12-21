"""字体注册：PDF 与图表共用。

本机中文字体：微软雅黑（msyh.ttc）。reportlab 注册 ttc 需要指定 subfontIndex。
注册一次即可，重复调用是幂等的。
"""

from __future__ import annotations

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

FONT_NAME = "MSYH"
FONT_BOLD = "MSYH-Bold"

# (字体名, 路径, ttc 子字体序号)
_FONT_SPECS = [
    (FONT_NAME, "C:/Windows/Fonts/msyh.ttc", 0),
    (FONT_BOLD, "C:/Windows/Fonts/msyhbd.ttc", 0),
]
_FALLBACK = [
    (FONT_NAME, "C:/Windows/Fonts/simhei.ttf", 0),
    (FONT_BOLD, "C:/Windows/Fonts/simhei.ttf", 0),
]

_registered = False


def ensure_fonts() -> tuple[str, str]:
    """注册中文字体并返回 (常规, 粗体) 字体名。"""
    global _registered
    if _registered:
        return FONT_NAME, FONT_BOLD

    for spec_set in (_FONT_SPECS, _FALLBACK):
        try:
            for name, path, index in spec_set:
                pdfmetrics.registerFont(TTFont(name, path, subfontIndex=index))
            _registered = True
            return FONT_NAME, FONT_BOLD
        except Exception:                   # noqa: BLE001 - 换下一组字体继续试
            continue

    # 全都失败时退回内置字体（中文会缺字，但至少能出文件）
    return "Helvetica", "Helvetica-Bold"
