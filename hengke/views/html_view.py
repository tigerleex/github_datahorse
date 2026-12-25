"""网页视图：把 DailyReport 渲染成一份**自包含**的 HTML。

自包含的意思是：样式内联、图表用 SVG 现画，不引用任何外部图片或 CDN，
你把 .html 拷到任何电脑上双击都能打开，断网也能看。
"""

from __future__ import annotations

from html import escape

from .. import constants
from ..models import DailyReport
from ..utils import fmt_amount, fmt_pct, fmt_price, strip_label_prefix
from . import wyckoff_chart


def render_html(report: DailyReport) -> str:
    """返回完整 HTML 文本。"""
    ind = report.indicators
    plan = report.plan
    wyckoff = report.wyckoff
    position = report.position
    pnl = position.floating_pnl(ind.close)
    cost = position.resolve_cost(ind.close)
    # 无成本基准时不能显示"成本线（推算）＋浮亏 +0.0%"：那是把现价当成本
    cost_note = (
        f"{'浮亏' if pnl < 0 else '浮盈'} {pnl:+.1f}%"
        if position.has_cost_basis
        else "未设成本基准（按现价起算）"
    )
    cost_label = "成本线（推算）" if position.has_cost_basis else "成本线"

    change_class = "up" if ind.pct_chg >= 0 else "down"

    kpis = [
        ("最新收盘", fmt_price(ind.close), fmt_pct(ind.pct_chg), change_class),
        (cost_label, fmt_price(cost), cost_note, "down" if pnl < 0 else "up"),
        ("MA20 偏离", fmt_pct(ind.ma_deviation.get(20, 0.0)), f"MA20 {fmt_price(ind.ma.get(20, 0))}（趋势参考，非威科夫指标）", ""),
        ("ATR(14)", fmt_price(ind.atr), f"日均波动 {ind.atr_pct:.2f}%", ""),
        ("RSI(14)", f"{ind.rsi:.1f}", _rsi_word(ind.rsi), ""),
        ("量比", f"{ind.volume_ratio:.2f}", _volume_word(ind.volume_ratio), ""),
        ("250日分位", f"{ind.percentile_long * 100:.0f}%", "价格分位，非估值", ""),
        ("距250日高点", fmt_pct(ind.drawdown_from_long_high), f"高点 {fmt_price(ind.high_long)}", "down"),
    ]

    kpi_html = "".join(
        f"""<div class="kpi"><div class="kpi-label">{escape(label)}</div>
        <div class="kpi-value {cls}">{escape(value)}</div>
        <div class="kpi-note">{escape(note)}</div></div>"""
        for label, value, note, cls in kpis
    )

    opinions_html = "".join(
        f"""<div class="opinion">
            <div class="opinion-head">
              <span class="persona">{escape(o.persona)}</span>
              <span class="badge {_stance_class(o.stance)}">{escape(o.stance)}</span>
            </div>
            <div class="framework">{escape(o.framework)}</div>
            <ul>{''.join(f'<li>{escape(p)}</li>' for p in o.points)}</ul>
            {_rules_block(o.rules)}
            <div class="one-liner">“{escape(o.one_liner)}”</div>
        </div>"""
        for o in report.opinions
    )

    tranche_rows = "".join(
        f"""<tr><td>{escape(t.label)}</td><td class="num">{t.trigger_price:,.2f}</td>
        <td class="num">{t.drop_pct:+.1f}%</td><td class="num">{t.weight * 100:.0f}%</td>
        <td>{escape(t.condition)}</td></tr>"""
        for t in plan.tranches
    )

    scenario_rows = "".join(
        f"""<tr><td><strong>{escape(s.name)}</strong></td><td>{escape(s.condition)}</td>
        <td><strong>{escape(s.action)}</strong></td><td>{escape(s.detail)}</td></tr>"""
        for s in plan.scenarios
    )

    change_rows = "".join(
        f"""<tr><td>{escape(c.item)}</td><td>{escape(c.yesterday)}</td>
        <td>{escape(c.today)}</td><td>{escape(c.note)}</td></tr>"""
        for c in report.changes
    )

    actions_html = "".join(f"<li>{escape(a)}</li>" for a in plan.today_actions)
    watch_html = "".join(f"<li>{escape(w)}</li>" for w in plan.watch_items)
    risk_html = "".join(f"<li>{escape(r)}</li>" for r in plan.risk_notes)
    evidence_html = "".join(f"<li>{escape(e)}</li>" for e in wyckoff.evidence)
    quality_html = (
        "".join(f"<li>{escape(q)}</li>" for q in report.quality_issues)
        if report.quality_issues
        else "<li>未发现明显异常。</li>"
    )

    satellite_html = ""
    if report.satellite:
        s = report.satellite
        satellite_html = f"""
        <section>
          <h2>观察标的：{escape(s.name)}</h2>
          <table><tr>
            <th>收盘</th><th>涨跌幅</th><th>MA20 偏离</th><th>距高点</th><th>解读</th>
          </tr><tr>
            <td class="num">{s.close:,.2f}</td><td class="num">{fmt_pct(s.pct_chg)}</td>
            <td class="num">{fmt_pct(s.ma20_deviation)}</td><td class="num">{fmt_pct(s.drawdown_from_high)}</td>
            <td>{escape(s.comment)}</td>
          </tr></table>
        </section>"""

    chart_svg = wyckoff_chart.render_svg(
        wyckoff_chart.build_chart_geometry(report.bars, ind, wyckoff),
        background="#0d1016",
    )

    chart_notes_html = "".join(f"<li>{escape(n)}</li>" for n in wyckoff.chart_notes)
    volume_notes_html = "".join(f"<li>{escape(n)}</li>" for n in wyckoff.volume_notes)
    marks_html = "".join(
        f"""<div class="mark-row"><span class="mark-badge k-{escape(m.kind)}">{escape(m.number)}</span>
        <div><strong>{escape(m.label)}</strong>　
        <span class="mark-date">{escape(m.date)}</span>
        <div class="mark-note">{escape(m.note)}</div></div></div>"""
        for m in wyckoff.marks
    )

    # ---- 事件表：每个威科夫事件一行，日期/价格/量能/状态/含义都能复核
    # 已失效事件（破位后的 ST/Test/LPS）整行置灰 + 划掉价格，避免"看到 ST 就以为支撑还在"
    def _event_row(event) -> str:
        invalid = event.is_invalidated
        row_style = ' style="color:#9aa0a6;"' if invalid else ""
        price_style = ' style="text-decoration:line-through;"' if invalid else ""
        status_text = escape(event.status)
        return (
            f"""<tr{row_style}><td><strong>{escape(event.code)}</strong><br>
            <span style="color:#8a8f99;font-size:12px;">{escape(event.name)}</span></td>
            <td>{escape(event.date)}</td>
            <td class="num"{price_style}>{event.price:,.2f}</td>
            <td class="num">{event.volume_ratio:.2f}×</td>
            <td>{status_text}</td>
            <td class="note-cell">{escape(event.meaning)}
            {f"<br><span style='color:#8a8f99;'>要确认：{escape(event.observation)}</span>" if event.observation else ""}</td></tr>"""
        )

    event_rows = "".join(_event_row(event) for event in wyckoff.events) or (
        "<tr><td colspan='6'>窗口内没有识别到清晰事件。</td></tr>"
    )

    missing_html = "".join(f"<li>{escape(item)}</li>" for item in wyckoff.missing_events) or "<li>序列完整。</li>"
    next_watch_html = "".join(f"<li>{escape(item)}</li>" for item in wyckoff.next_watch)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(report.instrument.name)} 跟踪日报 {escape(report.report_date)}</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; padding:32px 20px 64px; background:{constants.COLOR_BG}; color:#e6e8ee;
         font-family:"Microsoft YaHei","PingFang SC","Helvetica Neue",Arial,sans-serif;
         line-height:1.7; font-size:15px; }}
  .wrap {{ max-width:1040px; margin:0 auto; }}
  header {{ border-bottom:1px solid #262a33; padding-bottom:18px; margin-bottom:26px; }}
  h1 {{ font-size:26px; margin:0 0 8px; letter-spacing:.5px; }}
  .meta {{ color:#8a8f99; font-size:13px; }}
  h2 {{ font-size:18px; margin:34px 0 14px; padding-left:10px; border-left:3px solid #4a7dff; }}
  .headline {{ background:linear-gradient(135deg,#1a1f2b,#151922); border:1px solid #262a33;
               border-radius:14px; padding:20px 22px; font-size:17px; line-height:1.8; }}
  .grid {{ display:grid; grid-template-columns:repeat(4,1fr); gap:12px; }}
  .kpi {{ background:#151922; border:1px solid #262a33; border-radius:12px; padding:14px 16px; }}
  .kpi-label {{ color:#8a8f99; font-size:12px; }}
  .kpi-value {{ font-size:20px; font-weight:600; margin:4px 0 2px; }}
  .kpi-note {{ color:#6f747f; font-size:12px; }}
  .up {{ color:{constants.COLOR_UP}; }} .down {{ color:{constants.COLOR_DOWN}; }}
  table {{ width:100%; border-collapse:collapse; background:#151922; border-radius:12px;
           overflow:hidden; font-size:14px; }}
  th, td {{ padding:10px 12px; text-align:left; border-bottom:1px solid #22262f; vertical-align:top; }}
  th {{ background:#1b202b; color:#aeb4c0; font-weight:500; font-size:13px; }}
  tr:last-child td {{ border-bottom:none; }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  .card {{ background:#151922; border:1px solid #262a33; border-radius:12px; padding:18px 20px; }}
  .opinion {{ background:#151922; border:1px solid #262a33; border-radius:12px;
              padding:16px 18px; margin-bottom:12px; }}
  .opinion-head {{ display:flex; justify-content:space-between; align-items:center; }}
  .persona {{ font-weight:600; font-size:15px; }}
  .framework {{ color:#6f747f; font-size:12px; margin:2px 0 8px; }}
  .opinion ul {{ margin:6px 0 8px; padding-left:20px; }}
  .one-liner {{ color:#9fb4ff; font-size:14px; border-left:2px solid #4a7dff; padding-left:10px; }}
  .badge {{ font-size:12px; padding:2px 10px; border-radius:20px; border:1px solid; }}
  .badge.bull {{ color:{constants.COLOR_UP}; border-color:{constants.COLOR_UP}; }}
  .badge.bear {{ color:{constants.COLOR_DOWN}; border-color:{constants.COLOR_DOWN}; }}
  .badge.flat {{ color:{constants.COLOR_NEUTRAL}; border-color:{constants.COLOR_NEUTRAL}; }}
  ul {{ padding-left:20px; }}
  .two-col {{ display:grid; grid-template-columns:1fr 1fr; gap:14px; }}
  .caption {{ color:#6f747f; font-size:12.5px; margin-top:8px; line-height:1.7; }}
  .sub-title {{ color:#9fb4ff; font-size:13.5px; font-weight:600; margin:14px 0 6px;
                padding-bottom:4px; border-bottom:1px dashed #262a33; }}
  .sub-title:first-child {{ margin-top:0; }}
  .mark-row {{ display:flex; gap:10px; align-items:flex-start; padding:8px 0;
               border-bottom:1px solid #1e232d; }}
  .mark-row:last-child {{ border-bottom:none; }}
  .mark-badge {{ flex:none; width:24px; height:24px; border-radius:50%; display:flex;
                 align-items:center; justify-content:center; font-size:12px;
                 border:1px solid #4a7dff; color:#9fb4ff; }}
  .mark-badge.k-sc {{ border-color:{constants.COLOR_DOWN}; color:{constants.COLOR_DOWN}; }}
  .mark-badge.k-spring {{ border-color:{constants.COLOR_DOWN}; color:{constants.COLOR_DOWN}; }}
  .mark-badge.k-ar {{ border-color:{constants.COLOR_UP}; color:{constants.COLOR_UP}; }}
  .mark-badge.k-sos {{ border-color:{constants.COLOR_UP}; color:{constants.COLOR_UP}; }}
  .mark-badge.k-sow {{ border-color:#e0773c; color:#e0773c; }}
  .mark-badge.k-st, .mark-badge.k-test, .mark-badge.k-lps {{
    border-color:#8f7bff; color:#8f7bff; }}
  .mark-badge.k-sos_pending {{ border-color:#f0a63c; color:#f0a63c; }}
  .note-cell {{ color:#aeb4c0; font-size:13px; }}
  .mark-date {{ color:#6f747f; font-size:12px; }}
  .mark-note {{ color:#aeb4c0; font-size:13px; margin-top:2px; }}
  .implication {{ margin-top:16px; padding:14px 16px; background:#1a1f2b; border:1px solid #2a3140;
                  border-left:3px solid #f0a63c; border-radius:8px; color:#d9dee8; font-size:14px; }}
  .rules {{ margin:10px 0 8px; padding:12px 14px; background:#11151d; border:1px solid #232833;
            border-radius:8px; }}
  .rules .rules-title {{ color:#f0a63c; font-size:12.5px; margin-bottom:6px; letter-spacing:.5px; }}
  .rules ol {{ margin:0; padding-left:20px; }}
  .rules li {{ font-size:13.5px; color:#c9ced8; margin:3px 0; }}
  footer {{ margin-top:44px; border-top:1px solid #262a33; padding-top:16px;
            color:#6f747f; font-size:12px; line-height:1.8; }}
  @media (max-width:760px) {{
    .grid {{ grid-template-columns:repeat(2,1fr); }}
    .two-col {{ grid-template-columns:1fr; }}
  }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>{escape(report.instrument.name)} · 持仓跟踪日报</h1>
    <div class="meta">
      数据截止 <strong>{escape(report.report_date)}</strong>（收盘）　·　
      生成时间 {escape(report.generated_at)}　·　
      数据源 {escape(report.data_source or "腾讯日K")}　·　计价 {escape(report.instrument.currency)}
      {_quality_badge(report)}
    </div>
    {f'<div class="meta quote-note">{escape(report.quote_note)}</div>' if report.quote_note else ""}
  </header>

  <section class="headline">{escape(report.headline)}</section>

  <h2>关键指标</h2>
  <div class="grid">{kpi_html}</div>

  <h2>威科夫结构图（近 90 个交易日）</h2>
  <div class="card" style="padding:10px;">{chart_svg}</div>
  <div class="caption">K 线红涨绿跌；灰色虚线框为交易区间（起点 = SC 抛售高潮，上沿 = AR 自动反弹最高价）；
  绿虚线为最近一次有效测试（Test/ST/LPS）的低点＝当下证伪线，红虚线为区间上沿；灰圈虚线为事后判失效的节点；①②③… 为威科夫事件节点，逐条解释见下。
  本图不叠加均线——威科夫不靠均线判断。</div>

  <h2>威科夫结构判定</h2>
  <div class="card">
    <div style="font-size:16px;font-weight:600;margin-bottom:6px;">{escape(wyckoff.phase)}</div>
    <div style="color:#8a8f99;margin-bottom:10px;">{escape(wyckoff.phase_detail)}</div>
    <ul>{evidence_html}</ul>
    <div style="margin-top:10px;color:#aeb4c0;">
      区间下沿 <strong>{wyckoff.range_lower:,.2f}</strong>　·　
      区间上沿 <strong>{wyckoff.range_upper:,.2f}</strong>　·　
      回踩支撑 <strong>{wyckoff.support:,.2f}</strong>　·　
      当前倾向 <strong>{escape(wyckoff.bias)}</strong>
    </div>
  </div>

  <h2>威科夫事件表（序列逐条可复核）</h2>
  <table>
    <tr><th style="width:9%">事件</th><th style="width:11%">日期</th>
        <th style="width:11%">价格</th><th style="width:9%">量能</th>
        <th style="width:12%">状态</th><th>含义与要确认的动作</th></tr>
    {event_rows}
  </table>
  <div class="card" style="margin-top:14px;">
    <div class="sub-title">序列里还缺哪一环</div>
    <ul>{missing_html}</ul>
    <div class="sub-title">下一步只盯这几件事</div>
    <ul>{next_watch_html}</ul>
  </div>

  <h2>图表解读：图上的每一根线在说什么</h2>
  <div class="card">
    <div class="sub-title">一、结构与划线</div>
    <ul>{chart_notes_html}</ul>
    <div class="sub-title">二、量能（努力与结果）</div>
    <ul>{volume_notes_html}</ul>
    <div class="sub-title">三、标记点图例</div>
    {marks_html}
    <div class="implication">对操作的含义：{escape(strip_label_prefix(wyckoff.action_implication))}</div>
  </div>

  <h2>圆桌会议（框架模拟）</h2>
  {opinions_html}

  <h2>今天怎么做</h2>
  <div class="card"><ul>{actions_html}</ul></div>

  <h2>三种走势的应对</h2>
  <table>
    <tr><th style="width:12%">情景</th><th style="width:26%">触发条件</th>
        <th style="width:18%">动作</th><th>具体做法</th></tr>
    {scenario_rows}
  </table>

  <h2>补仓档位表</h2>
  <table>
    <tr><th style="width:12%">档位</th><th style="width:14%">触发价</th>
        <th style="width:12%">距现价</th><th style="width:12%">资金占比</th><th>执行条件</th></tr>
    {tranche_rows}
  </table>

  <h2>与上一份方案的对比</h2>
  <table>
    <tr><th style="width:16%">项目</th><th style="width:24%">上一份</th>
        <th style="width:24%">本次</th><th>偏移说明</th></tr>
    {change_rows}
  </table>

  <h2>需要持续关注</h2>
  <div class="card"><ul>{watch_html}</ul></div>

  <div class="two-col" style="margin-top:26px;">
    <div class="card"><h2 style="margin-top:0;">风险控制</h2><ul>{risk_html}</ul></div>
    <div class="card"><h2 style="margin-top:0;">数据校验</h2><ul>{quality_html}</ul></div>
  </div>

  {satellite_html}

  <footer>{escape(constants.DISCLAIMER)}</footer>
</div>
</body>
</html>
"""


# ---------------------------------------------------------------- 小工具
def _quality_badge(report: DailyReport) -> str:
    """数据质量徽章：OK 不显示；WARN 黄；BLOCK 红（BLOCK 实际不会走到这里）。"""
    if report.quality_level == "WARN":
        return '　·　<span style="color:#f0a63c;">数据存疑（见文末校验）</span>'
    if report.quality_level == "BLOCK":
        return '　·　<span style="color:#e05b4b;">数据异常，本次不建议操作</span>'
    return ""


def _rules_block(rules: list[str]) -> str:
    """把某位发言人的"条件清单"渲染成带编号的小卡片；没有就返回空串。"""
    if not rules:
        return ""
    items = "".join(f"<li>{escape(rule)}</li>" for rule in rules)
    return f"""<div class="rules"><div class="rules-title">条件清单（可逐条对照明天验证）</div>
        <ol>{items}</ol></div>"""


def _stance_class(stance: str) -> str:
    if "多" in stance:
        return "bull"
    if "空" in stance:
        return "bear"
    return "flat"


def _rsi_word(rsi: float) -> str:
    if rsi >= constants.RSI_OVERBOUGHT:
        return "偏热，短期涨多了"
    if rsi <= constants.RSI_OVERSOLD:
        return "偏冷，超卖区"
    return "中性区间"


def _volume_word(ratio: float) -> str:
    if ratio >= constants.VOLUME_EXPAND:
        return "放量"
    if ratio <= constants.VOLUME_SHRINK:
        return "缩量"
    return "量能平稳"
