"""字体注册：PDF 与图表共用（唯一实现）。

本机中文字体：微软雅黑（msyh.ttc）。reportlab 注册 ttc 需要指定 subfontIndex。
注册一次即可，重复调用是幂等的。

为什么要返回字体名而不是只"注册"：
reportlab 的样式必须引用**真实注册过**的名字。旧版把回退字体注册成常量名 "MSYH"，
再用 "MSYH" 建样式——这条路其实能跑；真正的问题是**两处重复实现**，
且全部候选都失败时静默降级成 Helvetica（中文全变方框）却没有任何告警。
现在改成：唯一实现 + 返回真实字体名 + 失败明确告警。
"""

from __future__ import annotations

import logging
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

logger = logging.getLogger("hengke")

FONT_NAME = "MSYH"
FONT_BOLD = "MSYH-Bold"

# 候选字体组：(常规 (路径, ttc 子字体序号), 粗体 (路径, ttc 子字体序号))。
# 只留"路径 + 序号"：注册时统一用 FONT_NAME / FONT_BOLD，候选里的显示名从来没用上。
_FONT_CANDIDATES: list[tuple[tuple[str, int], tuple[str, int]]] = [
    (("/c/Windows/Fonts/msyh.ttc", 0), ("/c/Windows/Fonts/msyhbd.ttc", 0)),
    (("/c/Windows/Fonts/simhei.ttf", 0), ("/c/Windows/Fonts/simhei.ttf", 0)),
    (("/c/Windows/Fonts/simsun.ttc", 0), ("/c/Windows/Fonts/simsun.ttc", 0)),
    (("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
     ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0)),
    (("/System/Library/Fonts/PingFang.ttc", 0), ("/System/Library/Fonts/PingFang.ttc", 0)),
]

_registered: tuple[str, str] | None = None


def ensure_fonts() -> tuple[str, str]:
    """注册中文字体并返回**实际可用**的 (常规, 粗体) 字体名。

    返回 "Helvetica" 表示没有找到任何中文字体：此时 PDF 里的中文会缺字，
    调用方应当显式告警，而不是当成成功。
    """
    global _registered
    if _registered is not None:
        return _registered

    for normal, bold in _FONT_CANDIDATES:
        normal_path = _resolve(normal[0])
        bold_path = _resolve(bold[0])
        if not normal_path or not bold_path:
            continue
        try:
            pdfmetrics.registerFont(TTFont(FONT_NAME, str(normal_path), subfontIndex=normal[1]))
            pdfmetrics.registerFont(TTFont(FONT_BOLD, str(bold_path), subfontIndex=bold[1]))
        except Exception as exc:            # noqa: BLE001 - 换下一组字体继续试
            logger.debug("字体 %s 注册失败：%s", normal_path, exc)
            continue
        logger.debug("PDF 字体：%s（%s）", FONT_NAME, normal_path)
        _registered = (FONT_NAME, FONT_BOLD)
        return _registered

    logger.warning(
        "未找到可用中文字体，PDF 将使用 Helvetica，中文会显示为空白/方框。"
        "请安装微软雅黑、黑体，或 Noto Sans CJK 任一字体。"
    )
    _registered = ("Helvetica", "Helvetica-Bold")
    return _registered


def fonts_available() -> bool:
    """是否成功注册了中文字体（供测试与启动自检使用）。"""
    normal, _ = ensure_fonts()
    return normal != "Helvetica"


def _resolve(path_text: str) -> Path | None:
    """把候选路径转成真实路径；兼容 Windows 盘符与类 Unix 写法。"""
    candidates = [path_text]
    # "/c/Windows/..." 是 MSYS 风格；在 Windows 上换成 "C:/Windows/..."
    if len(path_text) > 3 and path_text.startswith("/") and path_text[2] == "/":
        candidates.append(path_text[1].upper() + ":" + path_text[2:])
    for item in candidates:
        path = Path(item)
        if path.exists():
            return path
    return None
