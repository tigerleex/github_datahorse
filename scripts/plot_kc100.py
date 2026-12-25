"""临时：科创100（000698）威科夫结构统计 + 标注图。产出 data/html/kc100_wyckoff.png。"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

from hengke.models import Instrument
from hengke.services import data_provider

OUT = Path(r"C:\python_learn\github_datahorse\data\html\kc100_wyckoff.png")

FONT = r"C:\Windows\Fonts\msyh.ttc"
font_manager.fontManager.addfont(FONT)
plt.rcParams["font.family"] = font_manager.FontProperties(fname=FONT).get_name()
plt.rcParams["axes.unicode_minus"] = False

INST = Instrument(key="kc100", name="科创100", market="cn", tencent_code="sh000698",
                  sina_code="sh000698", currency="CNY", role="satellite")


def load():
    bars, _ = data_provider.fetch_daily_bars(INST)
    return bars


def stats(bars) -> None:
    closes = [b.close for b in bars]
    vols = [b.turnover_raw for b in bars]
    avg5 = sum(vols[-5:]) / 5
    avg20 = sum(vols[-20:]) / 20
    print(f"昨收 {closes[-1]:,.2f}")
    print(f"5日均量 {avg5:,.0f} 手 | 20日均量 {avg20:,.0f} 手 | 昨日 {vols[-1]:,.0f} 手 "
          f"→ 量比 {vols[-1]/avg20:.2f}")
    print(f"成交额≈ {506.87/ (vols[-1]/avg20):.1f} 亿（20日均）")
    hi250 = max(closes[-250:])
    lo250 = min(closes[-250:])
    print(f"250日收盘高点 {hi250:,.2f} 低点 {lo250:,.2f} 分位 {(closes[-1]-lo250)/(hi250-lo250):.2f}")
    print(f"距昨日最低 {closes[-1]-bars[-1].low:,.2f}")
    for level in (1443.60, 1429.61, 1387.51, 1365.74, 1345.00, 1299.42, 1173.77):
        print(f"  距 {level:,.2f}: {(closes[-1]/level-1)*100:+.2f}%")
    # 最近 30 根里收盘新低统计
    print("\n量比（近 8 根，对 20 日均量）：")
    for b in bars[-8:]:
        idx = bars.index(b)
        avg = sum(vols[max(0, idx - 19):idx + 1]) / min(20, idx + 1)
        print(f"  {b.date} {b.close:,.2f} ({b.pct_chg:+.2f}%) 量比 {b.turnover_raw/avg:.2f}")


def chart(bars) -> None:
    sel = [b for b in bars if b.date >= "2026-09-01"]
    vols = [b.turnover_raw / 1e4 for b in sel]  # 万手
    avg20 = []
    for i, b in enumerate(sel):
        idx = bars.index(b)
        window = [x.turnover_raw for x in bars[max(0, idx - 19):idx + 1]]
        avg20.append(sum(window) / len(window) / 1e4)

    fig, (ax, ax2) = plt.subplots(
        2, 1, figsize=(16.2, 10.2), dpi=150,
        gridspec_kw={"height_ratios": [3.2, 1], "hspace": 0.05},
    )
    fig.patch.set_facecolor("#0f1216")
    for a in (ax, ax2):
        a.set_facecolor("#0f1216")
        a.tick_params(colors="#9aa4b2", labelsize=9)
        for spine in a.spines.values():
            spine.set_color("#2a3038")
        a.grid(True, color="#1e242c", linewidth=0.6)
    ax.set_xlim(-2.5, len(sel) + 1.5)
    ax2.set_xlim(-2.5, len(sel) + 1.5)
    ax.set_ylim(1115, 2010)

    for i, b in enumerate(sel):
        up = b.close >= b.open
        color = "#e5534b" if up else "#2ea86f"
        ax.plot([i, i], [b.low, b.high], color=color, linewidth=0.9, zorder=3)
        body_low, body_high = sorted([b.open, b.close])
        ax.add_patch(plt.Rectangle((i - 0.32, body_low), 0.64, max(body_high - body_low, 0.8),
                                   facecolor=color, edgecolor=color, zorder=4))
        ax2.bar(i, vols[i], width=0.64, color=color, alpha=0.85, zorder=3)

    ma20 = []
    for i, b in enumerate(sel):
        idx = bars.index(b)
        window = [x.close for x in bars[max(0, idx - 19):idx + 1]]
        ma20.append(sum(window) / len(window))
    ax.plot(range(len(sel)), ma20, color="#7f8fa6", linewidth=1.1, linestyle=(0, (4, 3)), zorder=2)
    ax2.plot(range(len(sel)), avg20, color="#c9a227", linewidth=1.0, zorder=4)

    def idx_of(day):
        for i, b in enumerate(sel):
            if b.date == day:
                return i
        raise KeyError(day)

    def hline(price, color, label):
        ax.axhline(price, color=color, linewidth=1.0, linestyle=(0, (5, 4)), alpha=0.75, zorder=1)
        ax.text(-2.2, price + 7, label, color=color, fontsize=9.5, ha="left", va="bottom",
                zorder=8, bbox=dict(boxstyle="round,pad=0.22", facecolor="#0f1216",
                                    edgecolor=color, linewidth=0.8, alpha=0.92))

    hline(1505.63, "#e5534b", "区间上沿 1,505.63（12-04 冲高失败）")
    hline(1345.00, "#2ea86f", "第一支撑 1,345.00（12-07 低点）")
    hline(1299.42, "#3f8fd2", "次级支撑 1,299.42（11-03 低点）")
    hline(1173.77, "#8b8fa3", "最终防线 1,173.77（11-26 恐慌低）")

    def note(xy, xytext, text, color):
        ax.annotate(
            text, xy=xy, xytext=xytext, fontsize=9.2, color="#e6e9ee",
            ha="left", va="center", zorder=9, linespacing=1.45,
            arrowprops=dict(arrowstyle="-|>", color=color, linewidth=1.1,
                            connectionstyle="arc3,rad=0.18", shrinkB=3),
            bbox=dict(boxstyle="round,pad=0.35", facecolor="#171c23", edgecolor=color,
                      linewidth=1.0, alpha=0.95),
        )

    i0 = idx_of("2026-09-28")
    note((i0, sel[i0].high), (i0 + 2, 1935),
         "① 9-28 破位起跌\n两个月 1,845 → 1,173.77（-36%）", "#8b8fa3")

    i1 = idx_of("2026-11-26")
    note((i1, sel[i1].low), (i1 - 19, 1135),
         "② 11-26 恐慌低 1,173.77\n收 1,192.79（-0.94%），量比不放大", "#3f8fd2")

    i2 = idx_of("2026-11-27")
    note((i2, sel[i2].close), (i2 - 6, 1600),
         "③ 11-27 反转巨阳 +13.53%\n收在全日最高 1,354.20（AR 起点）", "#e5534b")

    i3 = idx_of("2026-12-04")
    i4 = idx_of("2026-12-10")
    ax.annotate("", xy=(i3, sel[i3].high + 20), xytext=(i3 + 0.6, 1855),
                arrowprops=dict(arrowstyle="-", color="#c9a227", linewidth=1.0,
                                linestyle=(0, (2, 2))))
    note((i4, sel[i4].high + 10), (i4 - 12, 1860),
         "④ 两次冲高都被砸回\n12-04 高 1,505.63 收 1,404.82（-4.01%）\n"
         "12-10 高 1,483.28 收 1,417.02（-0.21%）\n＝ UT / UTAD，区间上沿确认有效", "#c9a227")

    i6 = idx_of("2026-12-22")
    note((i6, sel[i6].close), (i6 - 15, 1245),
         "⑤ 12-22 破位阴线 -3.66%\n高 1,429.61 低 1,364.24\n收 1,364.89＝几乎当日最低", "#e5534b")

    ax.plot([i6], [sel[i6].close], marker="o", markersize=5, color="#ffffff", zorder=10)
    ax.annotate("现价", xy=(i6, sel[i6].close), xytext=(i6 - 1.0, 1272),
                fontsize=9.5, color="#dfe3e8", ha="center", va="center", zorder=9,
                arrowprops=dict(arrowstyle="-", color="#5b6472", linewidth=0.9,
                                linestyle=(0, (2, 2))),
                bbox=dict(boxstyle="round,pad=0.28", facecolor="#232a33", edgecolor="#5b6472"))

    fig.suptitle("科创100（000698）威科夫结构 · 日线 · 2026-09-01 → 2026-12-22",
                 color="#e6e9ee", fontsize=15.5, x=0.006, ha="left", y=0.968)
    ax.set_ylabel("指数点位", color="#9aa4b2")
    ax2.set_ylabel("成交量（万手）", color="#9aa4b2")
    ticks = list(range(0, len(sel), 5))
    ax2.set_xticks(ticks)
    ax2.set_xticklabels([sel[i].date[5:] for i in ticks], rotation=45, ha="right")
    ax.set_xticks(ticks)
    ax.set_xticklabels([])

    from matplotlib.lines import Line2D
    legend = [
        Line2D([0], [0], color="#7f8fa6", linestyle=(0, (4, 3)), label="MA20（仅趋势参照，非威科夫指标）"),
        Line2D([0], [0], color="#c9a227", label="20日均量线"),
        Line2D([0], [0], color="#e5534b", linestyle=(0, (5, 4)), label="区间上沿 / 阻力"),
        Line2D([0], [0], color="#2ea86f", linestyle=(0, (5, 4)), label="第一支撑 1,345"),
    ]
    ax.legend(handles=legend, loc="lower left", bbox_to_anchor=(0.0, 1.005), ncol=4,
              frameon=False, labelcolor="#c8cdd6", fontsize=9.2, handlelength=2.6,
              columnspacing=1.8)

    ax2.axhline(0, color="#2a3038", linewidth=0.8)
    fig.text(0.012, 0.012, "数据：腾讯日线（成交量）＋同花顺成交额核对　|　判定为框架模拟，不构成投资建议",
             color="#6d7683", fontsize=8.5)
    fig.subplots_adjust(top=0.885, left=0.058, right=0.985, bottom=0.085)
    fig.savefig(OUT, facecolor=fig.get_facecolor())
    print(f"图已保存 {OUT}")


if __name__ == "__main__":
    bars = load()
    stats(bars)
    chart(bars)
