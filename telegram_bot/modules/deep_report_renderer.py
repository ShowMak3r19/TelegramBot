from __future__ import annotations

import html
import math
from dataclasses import dataclass, field

from .deep_report_analytics import DeepReportAnalytics, MemberMetricRow, TimelineBucket


@dataclass(frozen=True)
class KpiMetric:
    label: str
    value: str
    unit: str = ""
    sub: str = ""
    tone: str = "info"  # "info" | "danger" | "warn" | "ok" | "neutral"


@dataclass(frozen=True)
class BehaviorCard:
    title: str
    detail: str
    quote_label: str = ""
    quote_text: str = ""
    quote_link: str = ""


@dataclass(frozen=True)
class GlossaryEntry:
    raw_term: str
    standard_term: str
    note: str


@dataclass(frozen=True)
class FactCheckItem:
    kind: str  # "err" | "warn" | "ok" | "info"
    badge_text: str
    domain: str
    claim: str
    verdict: str


@dataclass(frozen=True)
class EvidenceQuote:
    text: str
    speaker: str = ""
    link: str = ""


@dataclass(frozen=True)
class DebateCase:
    case_no: str
    time_range: str
    opponents: str
    title: str
    score: int  # 0..100
    score_label: str
    pro_title: str
    pro_points: list[str] = field(default_factory=list)
    con_title: str = ""
    con_points: list[str] = field(default_factory=list)
    evidence_quotes: list[EvidenceQuote] = field(default_factory=list)


@dataclass(frozen=True)
class RadarAxis:
    label: str
    score: float  # 0.0..10.0


@dataclass(frozen=True)
class SummaryPoint:
    title: str
    detail: str


@dataclass(frozen=True)
class DeepReportData:
    report_id: str
    dossier_code: str
    mode: str  # "member" | "group"
    forensic_mode: bool
    brand_label: str
    title: str
    subtitle: str
    verdict_label: str
    verdict: str
    question: str = ""
    kpi_cards: list[KpiMetric] = field(default_factory=list)
    section1_title: str = "量化行为画像与节奏曲线"
    section1_desc: str = ""
    chart_left_title: str = ""
    chart_left_sub: str = ""
    chart_left_note: str = ""
    chart_right_title: str = ""
    chart_right_sub: str = ""
    chart_right_note: str = ""
    timeline_tags: dict[str, str] = field(default_factory=dict)
    timeline_callout: str = ""
    section2_title: str = ""
    section2_desc: str = ""
    behavior_cards: list[BehaviorCard] = field(default_factory=list)
    glossary_title: str = ""
    glossary_sub: str = ""
    glossary: list[GlossaryEntry] = field(default_factory=list)
    section3_title: str = ""
    section3_desc: str = ""
    fact_filter_err_label: str = "明显错误 / 争议"
    fact_filter_ok_label: str = "准确 / 亮点"
    fact_checks: list[FactCheckItem] = field(default_factory=list)
    section4_title: str = ""
    section4_desc: str = "点击卡片可展开/收起详细证据链与复盘评估"
    debates: list[DebateCase] = field(default_factory=list)
    section5_title: str = "五维能力雷达与最终结论"
    section5_desc: str = "脱离情绪，客观还原真实画像"
    radar_title: str = "综合评估五维图（10 分制）"
    radar_sub: str = ""
    radar_axes: list[RadarAxis] = field(default_factory=list)
    closing_title: str = "总结陈词"
    closing_sub: str = ""
    summary_points: list[SummaryPoint] = field(default_factory=list)
    model: str = ""
    total_tokens: int = 0
    elapsed_seconds: float = 0.0
    generated_at: str = ""


def _esc(value: str) -> str:
    return html.escape(str(value or ""), quote=True)


def _clip(value: str, limit: int) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _nice_ceil(value: int) -> int:
    if value <= 10:
        return 10
    magnitude = 10 ** int(math.floor(math.log10(value)))
    for factor in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        candidate = int(math.ceil(magnitude * factor))
        if candidate >= value:
            return candidate
    return int(math.ceil(value / magnitude) * magnitude)


def _render_kpi_cards(cards: list[KpiMetric]) -> str:
    items: list[str] = []
    for card in cards[:4]:
        tone = card.tone if card.tone in {"danger", "info", "warn", "ok", "neutral"} else "info"
        tone_class = "" if tone == "neutral" else f" {tone}"
        unit_html = (
            f' <span class="kpi-unit">{_esc(card.unit)}</span>'
            if card.unit.strip()
            else ""
        )
        items.append(
            f"""        <div class="kpi-card">
          <div class="kpi-label">{_esc(card.label)}</div>
          <div class="kpi-value{tone_class}">{_esc(card.value)}{unit_html}</div>
          <div class="kpi-sub">{_esc(card.sub)}</div>
        </div>"""
        )
    return "\n".join(items)


def _render_member_bar_chart(analytics: DeepReportAnalytics) -> str:
    if analytics.mode == "member":
        rows: list[MemberMetricRow] = analytics.top_members_by_reply_rate[:12]
        if not rows:
            return '<div class="empty-note">当前时间窗口内暂无足够的多人对比数据。</div>'
        max_ratio = max((row.reply_ratio for row in rows), default=0.01) or 0.01
        scale_max = max(max_ratio, 0.1)
        rendered: list[str] = []
        for idx, row in enumerate(rows):
            width_pct = max(2.0, min(100.0, (row.reply_ratio / scale_max) * 100.0)) if row.reply_ratio > 0 else 1.5
            row_cls = "bar-row"
            if row.is_target:
                row_cls += " highlight"
            elif idx < 3 and row.reply_ratio > 0:
                row_cls += " top"
            rendered.append(
                f'            <div class="{row_cls}" title="{_esc(row.label)}：发言 {row.count} 条，引用回复 {row.reply_count} 次">'
                f'<span class="bar-name">{_esc(_clip(row.label, 14))}</span>'
                f'<div class="bar-track"><div class="bar-fill" style="width:{width_pct:.1f}%"></div></div>'
                f'<span class="bar-val">{row.reply_ratio * 100:.1f}%</span></div>'
            )
        return "\n".join(rendered)

    rows = analytics.top_members_by_count[:12]
    if not rows:
        return '<div class="empty-note">当前时间窗口内暂无足够的多人活跃数据。</div>'
    max_count = max((row.count for row in rows), default=1) or 1
    rendered = []
    for idx, row in enumerate(rows):
        width_pct = max(3.0, min(100.0, (row.count / max_count) * 100.0))
        row_cls = "bar-row"
        if idx == 0:
            row_cls += " highlight"
        elif idx < 3:
            row_cls += " top"
        rendered.append(
            f'            <div class="{row_cls}" title="{_esc(row.label)}：占全群 {row.share_pct:.1f}%，引用回复率 {row.reply_ratio * 100:.1f}%">'
            f'<span class="bar-name">{_esc(_clip(row.label, 14))}</span>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{width_pct:.1f}%"></div></div>'
            f'<span class="bar-val">{row.count} 条</span></div>'
        )
    return "\n".join(rendered)


def _render_timeline_svg(
    analytics: DeepReportAnalytics,
    timeline_tags: dict[str, str],
    callout: str,
) -> str:
    buckets: list[TimelineBucket] = analytics.timeline_buckets
    if not buckets:
        return '<div class="empty-note">当前样本缺少时间戳，暂无法绘制节奏趋势图。</div>'

    is_member = analytics.mode == "member"
    values = [b.target_count if is_member else b.total_count for b in buckets]
    max_val = max(values) if values else 0
    y_max = _nice_ceil(max(max_val, 5))

    width = 500
    height = 250
    left = 48
    right = 478
    top = 32
    bottom = 180
    plot_w = right - left
    plot_h = bottom - top

    lines: list[str] = [
        f'          <svg class="chart-svg" viewBox="0 0 {width} {height}" role="img" aria-label="时间节奏发言量柱状图">'
    ]

    # 网格线与 Y 轴刻度（3 档）
    for step_idx in range(4):
        frac = step_idx / 3.0
        y = bottom - plot_h * frac
        tick_val = int(round(y_max * frac))
        if step_idx == 0:
            lines.append(
                f'            <line x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}" '
                f'stroke="currentColor" stroke-opacity="0.22" />'
            )
        else:
            lines.append(
                f'            <line x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}" '
                f'stroke="currentColor" stroke-opacity="0.1" stroke-dasharray="3 3" />'
            )
        lines.append(
            f'            <text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="11" '
            f'fill="currentColor" opacity="0.55" font-family="monospace">{tick_val}</text>'
        )

    count_n = len(buckets)
    slot_w = plot_w / max(count_n, 1)
    bar_w = min(44.0, max(16.0, slot_w * 0.56))
    peak_idx = values.index(max_val) if values and max_val > 0 else -1
    sorted_vals = sorted(values, reverse=True)
    second_threshold = sorted_vals[1] if len(sorted_vals) >= 2 else max_val

    for idx, bucket in enumerate(buckets):
        val = values[idx]
        bar_h = max(3.0, (val / y_max) * plot_h) if val > 0 else 2.0
        cx = left + slot_w * (idx + 0.5)
        bx = cx - bar_w / 2.0
        by = bottom - bar_h

        is_peak = idx == peak_idx and val > 0
        if is_peak:
            fill = "#b91c1c"
            val_color = "#b91c1c"
            weight = "800"
        elif val > 0 and val >= max(1, second_threshold * 0.72) and count_n >= 3:
            fill = "#d97706" if is_member else "#1d4ed8"
            val_color = "currentColor"
            weight = "700"
        else:
            fill = "#94a3b8"
            val_color = "currentColor"
            weight = "700"

        raw_tag = (
            timeline_tags.get(bucket.key)
            or timeline_tags.get(bucket.label)
            or timeline_tags.get(bucket.label.rstrip("*"))
            or ""
        )
        short_tag = _clip(raw_tag, 7 if count_n <= 6 else 5)
        label_fill = "#b91c1c" if is_peak else "currentColor"
        label_opacity = "1" if is_peak else "0.72"
        lines.append(
            f'            <rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bar_h:.1f}" rx="4" fill="{fill}" />'
        )
        lines.append(
            f'            <text x="{cx:.1f}" y="{max(16.0, by - 6.0):.1f}" text-anchor="middle" font-size="12" '
            f'font-weight="{weight}" fill="{val_color}" font-family="monospace">{val}</text>'
        )
        lines.append(
            f'            <text x="{cx:.1f}" y="198" text-anchor="middle" font-size="11" '
            f'font-weight="{"700" if is_peak else "500"}" fill="{label_fill}" opacity="{label_opacity}" '
            f'font-family="monospace">{_esc(bucket.label)}</text>'
        )
        if short_tag:
            lines.append(
                f'            <text x="{cx:.1f}" y="216" text-anchor="middle" font-size="10.5" '
                f'fill="{label_fill}" opacity="{"0.95" if is_peak else "0.58"}">{_esc(short_tag)}</text>'
            )

    clean_callout = _clip(callout.strip(), 26)
    if clean_callout:
        # 避开最高柱子的半侧，防止标注遮挡柱顶数字
        place_left = peak_idx >= max(1, count_n // 2)
        box_w = min(220, max(128, len(clean_callout) * 11 + 24))
        box_x = left + 10 if place_left else right - box_w - 6
        box_y = 24
        lines.append(
            f'            <rect x="{box_x:.1f}" y="{box_y}" width="{box_w}" height="26" rx="6" '
            f'fill="#fef2f2" stroke="#fecaca" />'
        )
        lines.append(
            f'            <text x="{box_x + box_w / 2:.1f}" y="{box_y + 17}" text-anchor="middle" '
            f'font-size="11" font-weight="700" fill="#b91c1c">{_esc(clean_callout)}</text>'
        )

    lines.append("          </svg>")
    return "\n".join(lines)


def _render_radar_svg(axes: list[RadarAxis], *, forensic_mode: bool) -> str:
    effective_axes = axes[:6]
    if len(effective_axes) < 3:
        return '<div class="empty-note">当前维度不足，暂不绘制雷达图。</div>'

    cx, cy, radius = 175.0, 152.0, 92.0
    k = len(effective_axes)
    angles = [-math.pi / 2.0 + (2.0 * math.pi * idx / k) for idx in range(k)]

    def _poly(scale: float) -> str:
        pts = [
            f"{cx + radius * scale * math.cos(ang):.1f},{cy + radius * scale * math.sin(ang):.1f}"
            for ang in angles
        ]
        return " ".join(pts)

    accent_stroke = "#b91c1c" if forensic_mode else "#1d4ed8"
    accent_fill = "rgba(185, 28, 28, 0.22)" if forensic_mode else "rgba(29, 78, 216, 0.20)"

    data_pts: list[tuple[float, float]] = []
    for axis, ang in zip(effective_axes, angles):
        norm = max(0.05, min(1.0, float(axis.score) / 10.0))
        data_pts.append((cx + radius * norm * math.cos(ang), cy + radius * norm * math.sin(ang)))
    data_poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in data_pts)

    lines = [
        '          <svg viewBox="0 0 350 304" width="320" height="278" role="img" aria-label="综合五维能力雷达图">',
        '            <g fill="none" stroke="currentColor" stroke-opacity="0.14" stroke-width="1">',
    ]
    for ring in (1.0, 0.8, 0.6, 0.4, 0.2):
        lines.append(f'              <polygon points="{_poly(ring)}" />')
    for ang in angles:
        ex = cx + radius * math.cos(ang)
        ey = cy + radius * math.sin(ang)
        lines.append(f'              <line x1="{cx:.1f}" y1="{cy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" />')
    lines.append("            </g>")

    lines.append(
        f'            <polygon points="{data_poly}" fill="{accent_fill}" stroke="{accent_stroke}" stroke-width="2.2" />'
    )
    lines.append(f'            <g fill="{accent_stroke}">')
    for x, y in data_pts:
        lines.append(f'              <circle cx="{x:.1f}" cy="{y:.1f}" r="4" />')
    lines.append("            </g>")

    for axis, ang in zip(effective_axes, angles):
        cos_a = math.cos(ang)
        sin_a = math.sin(ang)
        lx = cx + (radius + 22.0) * cos_a
        ly = cy + (radius + 22.0) * sin_a
        if abs(cos_a) < 0.22:
            anchor = "middle"
            ly += -6.0 if sin_a < 0 else 12.0
        elif cos_a > 0:
            anchor = "start"
            lx += 4.0
        else:
            anchor = "end"
            lx -= 4.0

        is_low = axis.score <= 3.5 and forensic_mode
        lbl_fill = "#b91c1c" if is_low else "currentColor"
        score_text = f"{axis.score:.1f} / 10"
        short_label = _clip(axis.label, 8)
        if anchor == "middle":
            lines.append(
                f'            <text x="{lx:.1f}" y="{ly:.1f}" text-anchor="middle" font-size="11.5" '
                f'font-weight="700" fill="{lbl_fill}">{_esc(short_label)} ({axis.score:.1f})</text>'
            )
        else:
            lines.append(
                f'            <text x="{lx:.1f}" y="{ly - 2:.1f}" text-anchor="{anchor}" font-size="11.5" '
                f'font-weight="700" fill="{lbl_fill}">{_esc(short_label)}</text>'
            )
            lines.append(
                f'            <text x="{lx:.1f}" y="{ly + 13:.1f}" text-anchor="{anchor}" font-size="10.5" '
                f'fill="{lbl_fill}" opacity="{"0.95" if is_low else "0.65"}" font-family="monospace">{score_text}</text>'
            )

    lines.append("          </svg>")
    return "\n".join(lines)


def _render_behavior_cards(cards: list[BehaviorCard]) -> str:
    rendered: list[str] = []
    for idx, card in enumerate(cards, start=1):
        quote_html = ""
        if card.quote_text:
            q_label = f"<strong>{_esc(card.quote_label)}：</strong>" if card.quote_label else ""
            link_html = (
                f' <a class="ev-link" href="{_esc(card.quote_link)}" target="_blank" rel="noopener noreferrer">原消息 ↗</a>'
                if card.quote_link
                else ""
            )
            quote_html = f'\n          <div class="quote-chip">{q_label}{_esc(card.quote_text)}{link_html}</div>'
        rendered.append(
            f"""        <article class="reason-card">
          <div class="reason-head">
            <span class="reason-idx">{idx:02d}</span>
            <h3>{_esc(card.title)}</h3>
          </div>
          <p>{_esc(card.detail)}</p>{quote_html}
        </article>"""
        )
    return "\n".join(rendered)


def _render_glossary_panel(title: str, sub: str, entries: list[GlossaryEntry]) -> str:
    if not entries:
        return ""
    items: list[str] = []
    for entry in entries[:12]:
        std_html = f'\n            <div class="gloss-std">{_esc(entry.standard_term)}</div>' if entry.standard_term else ""
        note_html = f'\n            <div class="gloss-note">{_esc(entry.note)}</div>' if entry.note else ""
        items.append(
            f"""          <div class="gloss-item">
            <div class="gloss-raw">{_esc(entry.raw_term)}</div>{std_html}{note_html}
          </div>"""
        )
    return f"""      <div class="panel">
        <h3 class="panel-title">{_esc(title or '高频专属词与群聊黑话词典')}</h3>
        <p class="panel-sub">{_esc(sub or '摘自样本中最具辨识度的自造词、高频术语、口头禅或热梗')}</p>
        <div class="glossary-grid">
{chr(10).join(items)}
        </div>
      </div>"""


def _render_fact_checks_section(data: DeepReportData) -> str:
    if not data.fact_checks:
        return ""
    err_count = sum(1 for item in data.fact_checks if item.kind in {"err", "warn"})
    ok_count = sum(1 for item in data.fact_checks if item.kind in {"ok", "info"})
    total_count = len(data.fact_checks)

    cards_html: list[str] = []
    for item in data.fact_checks:
        tag_cls = item.kind if item.kind in {"err", "warn", "ok", "info"} else "info"
        filter_bucket = "err" if tag_cls in {"err", "warn"} else "ok"
        cards_html.append(
            f"""        <article class="fact-card" data-kind="{filter_bucket}">
          <div class="fact-top">
            <span class="tag {tag_cls}">{_esc(item.badge_text)}</span>
            <span class="fact-domain">{_esc(item.domain)}</span>
          </div>
          <p class="fact-claim">{_esc(item.claim)}</p>
          <p class="fact-verdict"><strong>核查与点评：</strong>{_esc(item.verdict)}</p>
        </article>"""
        )

    return f"""    <section class="section" id="sec-facts">
      <div class="section-head">
        <div>
          <span class="section-num">03</span>
          <h2 class="section-title">{_esc(data.section3_title)}</h2>
        </div>
        <span class="section-desc">{_esc(data.section3_desc)}</span>
      </div>

      <div class="filter-bar">
        <div class="filter-group" id="factFilters">
          <button class="filter-btn active" data-filter="all" type="button">全部 ({total_count})</button>
          <button class="filter-btn" data-filter="err" type="button">{_esc(data.fact_filter_err_label)} ({err_count})</button>
          <button class="filter-btn" data-filter="ok" type="button">{_esc(data.fact_filter_ok_label)} ({ok_count})</button>
        </div>
      </div>

      <div class="fact-list" id="factList">
{chr(10).join(cards_html)}
      </div>
    </section>"""


def _render_debates_section(data: DeepReportData) -> str:
    if not data.debates:
        return ""
    cards_html: list[str] = []
    for idx, case in enumerate(data.debates):
        is_open = " open" if idx < 2 else ""
        score = max(0, min(100, int(case.score)))
        if score <= 35:
            meter_cls = "low"
        elif score <= 65:
            meter_cls = "mid"
        else:
            meter_cls = "high"

        pro_items = "\n".join(f"                  <li>{_esc(p)}</li>" for p in case.pro_points) or "                  <li>无显著加分项。</li>"
        con_items = "\n".join(f"                  <li>{_esc(p)}</li>" for p in case.con_points) or "                  <li>无显著硬伤。</li>"

        ev_parts: list[str] = []
        for quote in case.evidence_quotes[:5]:
            prefix = f"{_esc(quote.speaker)}：" if quote.speaker else ""
            snippet = f"<code>“{_esc(_clip(quote.text, 90))}”</code>"
            if quote.link:
                snippet += f'<a class="ev-link" href="{_esc(quote.link)}" target="_blank" rel="noopener noreferrer">↗</a>'
            ev_parts.append(prefix + snippet)
        evidence_html = ""
        if ev_parts:
            evidence_html = (
                '\n            <div class="evidence-strip">原话证据链：'
                + " → ".join(ev_parts)
                + "</div>"
            )

        meta_bits = [bit for bit in (case.case_no, case.time_range, case.opponents) if bit]
        cards_html.append(
            f"""        <article class="debate-card{is_open}">
          <div class="debate-header">
            <div class="debate-head-left">
              <span class="debate-time">{_esc(' · '.join(meta_bits))}</span>
              <h3 class="debate-title">{_esc(case.title)}</h3>
            </div>
            <div class="debate-head-right">
              <div class="score-meter">
                <span class="score-label">{_esc(case.score_label)}</span>
                <div class="meter-track"><div class="meter-fill {meter_cls}" style="width:{score}%"></div></div>
              </div>
              <span class="chevron">▼</span>
            </div>
          </div>
          <div class="debate-body">
            <div class="debate-grid">
              <div class="debate-box pro">
                <h4>{_esc(case.pro_title or '支撑点 / 合理之处')}</h4>
                <ul>
{pro_items}
                </ul>
              </div>
              <div class="debate-box con">
                <h4>{_esc(case.con_title or '分歧焦点 / 核心问题')}</h4>
                <ul>
{con_items}
                </ul>
              </div>
            </div>{evidence_html}
          </div>
        </article>"""
        )

    return f"""    <section class="section" id="sec-debates">
      <div class="section-head">
        <div>
          <span class="section-num">04</span>
          <h2 class="section-title">{_esc(data.section4_title)}</h2>
        </div>
        <span class="section-desc">{_esc(data.section4_desc)}</span>
      </div>

      <div class="filter-bar">
        <div class="filter-group">
          <button class="filter-btn" id="expandAllBtn" type="button">全部展开</button>
          <button class="filter-btn" id="collapseAllBtn" type="button">全部收起</button>
        </div>
      </div>

      <div class="debate-list">
{chr(10).join(cards_html)}
      </div>
    </section>"""


def _render_summary_points(points: list[SummaryPoint]) -> str:
    rendered: list[str] = []
    for idx, item in enumerate(points, start=1):
        title = item.title
        if not title.startswith(f"{idx}.") and not title.startswith(f"{idx}、"):
            title = f"{idx}. {title}"
        rendered.append(
            f"""            <div class="summary-item">
              <h4>{_esc(title)}</h4>
              <p>{_esc(item.detail)}</p>
            </div>"""
        )
    return "\n".join(rendered)


def render_deep_report_html(data: DeepReportData, analytics: DeepReportAnalytics) -> str:
    """Render a completely self-contained, zero-CDN offline interactive HTML dossier."""
    nav_items: list[tuple[str, str]] = [
        ("sec-overview", "数据画像"),
        ("sec-reasons", "行为归因" if data.mode == "member" else "核心议题"),
    ]
    if data.fact_checks:
        nav_items.append(("sec-facts", "事实核查" if data.forensic_mode else "观点检验"))
    if data.debates:
        nav_items.append(("sec-debates", "争论复盘" if data.forensic_mode else "名场面复盘"))
    nav_items.append(("sec-verdict", "综合画像" if data.mode == "member" else "生态总评"))

    nav_buttons = "\n".join(
        f'        <button class="nav-link{" active" if idx == 0 else ""}" data-target="{sec_id}" type="button">{_esc(label)}</button>'
        for idx, (sec_id, label) in enumerate(nav_items)
    )

    question_banner = ""
    if data.question.strip():
        question_banner = (
            f'\n      <div class="question-strip">'
            f'<strong>分析聚焦问题：</strong>{_esc(data.question.strip())}</div>'
        )

    bar_chart_html = _render_member_bar_chart(analytics)
    timeline_svg_html = _render_timeline_svg(analytics, data.timeline_tags, data.timeline_callout)
    radar_svg_html = _render_radar_svg(data.radar_axes, forensic_mode=data.forensic_mode)
    glossary_html = _render_glossary_panel(data.glossary_title, data.glossary_sub, data.glossary)
    facts_section_html = _render_fact_checks_section(data)
    debates_section_html = _render_debates_section(data)

    left_note_html = (
        f'\n          <div class="chart-note">{_esc(data.chart_left_note)}</div>'
        if data.chart_left_note.strip()
        else ""
    )
    right_note_html = (
        f'\n          <div class="chart-note">{_esc(data.chart_right_note)}</div>'
        if data.chart_right_note.strip()
        else ""
    )

    footer_meta = [f"{analytics.total_messages:,} MESSAGES ANALYZED"]
    if data.model:
        footer_meta.append(f"MODEL: {data.model}")
    if data.total_tokens:
        footer_meta.append(f"{data.total_tokens:,} TOKENS")
    if data.elapsed_seconds > 0:
        footer_meta.append(f"{data.elapsed_seconds:.1f}S")

    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{_esc(data.title)}</title>
  <style>
    :root {{
      --bg: #f6f4ef;
      --bg-elevated: #ffffff;
      --bg-subtle: #efece5;
      --bg-quote: #faf8f4;
      --fg: #18181b;
      --fg-muted: #52525b;
      --fg-soft: #71717a;
      --border: #e2ddd3;
      --border-strong: #cdc6b8;

      --red: #b91c1c;
      --red-bg: #fef2f2;
      --red-border: #fecaca;

      --green: #15803d;
      --green-bg: #f0fdf4;
      --green-border: #bbf7d0;

      --amber: #b45309;
      --amber-bg: #fffbeb;
      --amber-border: #fde68a;

      --blue: #1d4ed8;
      --blue-bg: #eff6ff;
      --blue-border: #bfdbfe;

      --accent: {"#9f1239" if data.forensic_mode else "#1d4ed8"};
      --shadow-sm: 0 1px 2px rgba(24, 24, 27, 0.05);
      --shadow-md: 0 6px 20px rgba(24, 24, 27, 0.06);

      --font-sans: "PingFang SC", "Microsoft YaHei", "Noto Sans SC", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      --font-serif: "Songti SC", "Noto Serif SC", "STSong", Georgia, "Times New Roman", serif;
      --font-mono: "JetBrains Mono", "Cascadia Code", Consolas, "SFMono-Regular", Menlo, monospace;

      --radius-sm: 6px;
      --radius-md: 12px;
      --radius-lg: 16px;
    }}

    [data-theme="dark"] {{
      --bg: #111215;
      --bg-elevated: #181a1f;
      --bg-subtle: #22252c;
      --bg-quote: #1d2026;
      --fg: #f1f3f5;
      --fg-muted: #a8b0bc;
      --fg-soft: #7d8694;
      --border: #2a2e37;
      --border-strong: #3b414d;

      --red: #f87171;
      --red-bg: rgba(185, 28, 28, 0.16);
      --red-border: rgba(248, 113, 113, 0.32);

      --green: #4ade80;
      --green-bg: rgba(21, 128, 61, 0.16);
      --green-border: rgba(74, 222, 128, 0.30);

      --amber: #fbbf24;
      --amber-bg: rgba(180, 83, 9, 0.16);
      --amber-border: rgba(251, 191, 36, 0.30);

      --blue: #60a5fa;
      --blue-bg: rgba(29, 78, 216, 0.16);
      --blue-border: rgba(96, 165, 250, 0.30);

      --accent: {"#fb7185" if data.forensic_mode else "#60a5fa"};
      --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.35);
      --shadow-md: 0 8px 24px rgba(0, 0, 0, 0.45);
    }}

    *, *::before, *::after {{ box-sizing: border-box; }}

    html {{
      scroll-behavior: smooth;
      background-color: var(--bg);
      color: var(--fg);
    }}

    body {{
      margin: 0;
      font-family: var(--font-sans);
      font-size: 15px;
      line-height: 1.72;
      background-color: var(--bg);
      color: var(--fg);
      -webkit-font-smoothing: antialiased;
      transition: background-color 0.2s ease, color 0.2s ease;
    }}

    .progress-track {{
      position: fixed; top: 0; left: 0; width: 100%; height: 3px; background: transparent; z-index: 100;
    }}
    .progress-fill {{
      height: 100%; width: 0%;
      background: linear-gradient(90deg, var(--accent), var(--blue));
      transition: width 0.1s linear;
    }}

    .topbar {{
      position: sticky; top: 0; z-index: 90;
      background: var(--bg); border-bottom: 1px solid var(--border); backdrop-filter: blur(10px);
    }}
    .topbar-inner {{
      max-width: 1120px; margin: 0 auto; padding: 12px 24px;
      display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap;
    }}
    .brand {{
      display: flex; align-items: center; gap: 10px;
      font-family: var(--font-mono); font-size: 12.5px; font-weight: 700;
      letter-spacing: 0.06em; text-transform: uppercase; color: var(--fg);
    }}
    .brand-dot {{
      width: 9px; height: 9px; border-radius: 50%; background: var(--accent); display: inline-block;
    }}
    .nav-links {{ display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }}
    .nav-link {{
      padding: 5px 11px; border-radius: 999px; font-size: 13px; font-weight: 500;
      color: var(--fg-muted); text-decoration: none; cursor: pointer;
      border: 1px solid transparent; background: transparent; transition: all 0.15s ease;
    }}
    .nav-link:hover, .nav-link.active {{
      background: var(--bg-elevated); color: var(--fg); border-color: var(--border);
    }}
    .theme-btn {{
      display: inline-flex; align-items: center; gap: 6px; padding: 6px 12px; border-radius: 999px;
      border: 1px solid var(--border-strong); background: var(--bg-elevated); color: var(--fg);
      font-size: 12.5px; font-weight: 600; cursor: pointer; transition: all 0.15s ease;
    }}
    .theme-btn:hover {{ border-color: var(--fg-muted); }}

    .container {{ max-width: 1120px; margin: 0 auto; padding: 36px 24px 80px; }}

    .hero {{
      background: var(--bg-elevated); border: 1px solid var(--border);
      border-top: 4px solid var(--accent); border-radius: var(--radius-lg);
      padding: 36px 40px 32px; box-shadow: var(--shadow-md); margin-bottom: 32px;
    }}
    .hero-meta {{
      display: flex; flex-wrap: wrap; align-items: center; gap: 10px 18px;
      font-family: var(--font-mono); font-size: 12px; color: var(--fg-soft); margin-bottom: 16px;
    }}
    .badge-mono {{
      display: inline-flex; align-items: center; padding: 2px 9px; border-radius: 4px;
      background: var(--bg-subtle); color: var(--fg); font-weight: 700; letter-spacing: 0.04em;
    }}
    .hero h1 {{
      margin: 0 0 14px; font-family: var(--font-serif);
      font-size: clamp(24px, 3.4vw, 36px); line-height: 1.25; letter-spacing: -0.01em; color: var(--fg);
    }}
    .hero-subtitle {{ margin: 0 0 20px; font-size: 15.5px; color: var(--fg-muted); max-width: 860px; }}
    .question-strip {{
      margin: 0 0 18px; padding: 10px 14px; border-radius: var(--radius-sm);
      background: var(--blue-bg); border: 1px solid var(--blue-border); color: var(--fg); font-size: 13.5px;
    }}
    .verdict-banner {{
      background: var(--bg-quote); border-left: 4px solid var(--accent);
      border-radius: 0 var(--radius-sm) var(--radius-sm) 0; padding: 16px 20px; margin-bottom: 26px;
    }}
    .verdict-label {{
      font-family: var(--font-mono); font-size: 11.5px; font-weight: 700;
      letter-spacing: 0.08em; text-transform: uppercase; color: var(--accent); margin-bottom: 6px;
    }}
    .verdict-text {{ margin: 0; font-size: 15.5px; font-weight: 600; color: var(--fg); }}

    .kpi-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; }}
    .kpi-card {{
      background: var(--bg); border: 1px solid var(--border); border-radius: var(--radius-md); padding: 16px 18px;
    }}
    .kpi-label {{ font-size: 12.5px; color: var(--fg-soft); margin-bottom: 6px; }}
    .kpi-value {{
      font-family: var(--font-mono); font-size: 26px; font-weight: 800; line-height: 1.15; color: var(--fg);
    }}
    .kpi-unit {{ font-size: 13.5px; font-weight: 500; color: var(--fg-muted); }}
    .kpi-value.danger {{ color: var(--red); }}
    .kpi-value.info {{ color: var(--blue); }}
    .kpi-value.warn {{ color: var(--amber); }}
    .kpi-value.ok {{ color: var(--green); }}
    .kpi-sub {{ margin-top: 6px; font-size: 12px; color: var(--fg-muted); }}

    .section {{ margin-top: 44px; }}
    .section-head {{
      display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap;
      gap: 12px; padding-bottom: 12px; margin-bottom: 22px; border-bottom: 2px solid var(--fg);
    }}
    .section-num {{
      font-family: var(--font-mono); font-size: 12.5px; font-weight: 700;
      color: var(--accent); letter-spacing: 0.08em; margin-right: 10px;
    }}
    .section-title {{
      margin: 0; font-family: var(--font-serif); font-size: 24px; line-height: 1.3; color: var(--fg); display: inline;
    }}
    .section-desc {{ font-size: 13.5px; color: var(--fg-soft); }}

    .grid-2 {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 20px; margin-bottom: 22px; }}
    .panel {{
      background: var(--bg-elevated); border: 1px solid var(--border);
      border-radius: var(--radius-md); padding: 22px 24px; box-shadow: var(--shadow-sm);
    }}
    .panel-title {{ margin: 0 0 4px; font-size: 16px; font-weight: 700; color: var(--fg); }}
    .panel-sub {{ margin: 0 0 18px; font-size: 13px; color: var(--fg-soft); }}

    .bar-list {{ display: flex; flex-direction: column; gap: 9px; }}
    .bar-row {{
      display: grid; grid-template-columns: 104px 1fr 62px; align-items: center; gap: 10px; font-size: 13px;
    }}
    .bar-name {{
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: var(--fg-muted); text-align: right;
    }}
    .bar-row.highlight .bar-name {{ color: var(--red); font-weight: 700; }}
    .bar-track {{
      height: 14px; background: var(--bg-subtle); border-radius: 4px; overflow: hidden; position: relative;
    }}
    .bar-fill {{ height: 100%; border-radius: 4px; background: #94a3b8; transition: width 0.5s ease; }}
    .bar-row.top .bar-fill {{ background: var(--blue); opacity: 0.82; }}
    .bar-row.highlight .bar-fill {{ background: var(--red); }}
    .bar-val {{ font-family: var(--font-mono); font-size: 12.5px; color: var(--fg-muted); text-align: right; }}
    .bar-row.highlight .bar-val {{ color: var(--red); font-weight: 800; }}

    .chart-svg {{ width: 100%; height: auto; display: block; }}
    .chart-note {{
      margin-top: 12px; padding: 10px 14px; border-radius: var(--radius-sm);
      background: var(--bg-quote); border: 1px solid var(--border); font-size: 12.5px; color: var(--fg-muted);
    }}
    .empty-note {{
      padding: 20px; text-align: center; color: var(--fg-soft); font-size: 13.5px;
      background: var(--bg-quote); border-radius: var(--radius-sm); border: 1px dashed var(--border-strong);
    }}

    .reasons-grid {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(310px, 1fr)); gap: 16px; margin-bottom: 24px;
    }}
    .reason-card {{
      background: var(--bg-elevated); border: 1px solid var(--border); border-radius: var(--radius-md);
      padding: 20px 22px; box-shadow: var(--shadow-sm); display: flex; flex-direction: column; gap: 10px;
    }}
    .reason-head {{ display: flex; align-items: center; gap: 10px; }}
    .reason-idx {{
      width: 28px; height: 28px; border-radius: 7px;
      background: var(--red-bg); color: var(--red); border: 1px solid var(--red-border);
      font-family: var(--font-mono); font-size: 13px; font-weight: 800;
      display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
    }}
    .reason-card h3 {{ margin: 0; font-size: 15.5px; line-height: 1.35; color: var(--fg); }}
    .reason-card p {{ margin: 0; font-size: 14px; color: var(--fg-muted); }}
    .quote-chip {{
      margin-top: auto; padding: 9px 12px; border-radius: var(--radius-sm);
      background: var(--bg-quote); border-left: 3px solid var(--border-strong); font-size: 12.5px; color: var(--fg-muted);
    }}
    .quote-chip strong {{ color: var(--fg); }}
    .ev-link {{
      color: var(--blue); text-decoration: none; font-family: var(--font-mono); font-size: 11.5px; margin-left: 4px;
    }}
    .ev-link:hover {{ text-decoration: underline; }}

    .glossary-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 12px; }}
    .gloss-item {{
      background: var(--bg); border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 12px 14px;
    }}
    .gloss-raw {{ font-family: var(--font-mono); font-size: 14px; font-weight: 700; color: var(--accent); margin-bottom: 4px; }}
    .gloss-std {{ font-size: 12.5px; font-weight: 600; color: var(--fg); margin-bottom: 4px; }}
    .gloss-note {{ font-size: 12px; color: var(--fg-soft); line-height: 1.5; }}

    .filter-bar {{
      display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; margin-bottom: 18px;
    }}
    .filter-group {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    .filter-btn {{
      padding: 7px 14px; border-radius: 999px; border: 1px solid var(--border-strong);
      background: var(--bg-elevated); color: var(--fg-muted); font-size: 13px; font-weight: 600;
      cursor: pointer; transition: all 0.15s ease;
    }}
    .filter-btn:hover {{ color: var(--fg); border-color: var(--fg-muted); }}
    .filter-btn.active {{ background: var(--fg); color: var(--bg-elevated); border-color: var(--fg); }}

    .fact-list {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(440px, 1fr)); gap: 16px; }}
    .fact-card {{
      background: var(--bg-elevated); border: 1px solid var(--border); border-radius: var(--radius-md);
      padding: 18px 20px; box-shadow: var(--shadow-sm); display: flex; flex-direction: column; gap: 10px;
    }}
    .fact-card.is-hidden {{ display: none; }}
    .fact-top {{ display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }}
    .tag {{
      display: inline-flex; align-items: center; gap: 5px; padding: 3px 10px; border-radius: 999px;
      font-size: 12px; font-weight: 700; border: 1px solid transparent;
    }}
    .tag.err {{ background: var(--red-bg); color: var(--red); border-color: var(--red-border); }}
    .tag.ok {{ background: var(--green-bg); color: var(--green); border-color: var(--green-border); }}
    .tag.warn {{ background: var(--amber-bg); color: var(--amber); border-color: var(--amber-border); }}
    .tag.info {{ background: var(--blue-bg); color: var(--blue); border-color: var(--blue-border); }}
    .fact-domain {{ font-family: var(--font-mono); font-size: 11.5px; color: var(--fg-soft); }}
    .fact-claim {{ margin: 0; font-size: 15px; font-weight: 700; color: var(--fg); line-height: 1.45; }}
    .fact-verdict {{ margin: 0; font-size: 14px; color: var(--fg-muted); }}
    .fact-verdict strong {{ color: var(--fg); }}

    .debate-list {{ display: flex; flex-direction: column; gap: 16px; }}
    .debate-card {{
      background: var(--bg-elevated); border: 1px solid var(--border);
      border-radius: var(--radius-md); box-shadow: var(--shadow-sm); overflow: hidden;
    }}
    .debate-header {{
      padding: 18px 22px; display: flex; align-items: center; justify-content: space-between;
      gap: 16px; cursor: pointer; user-select: none; background: var(--bg-elevated); transition: background-color 0.15s ease;
    }}
    .debate-header:hover {{ background: var(--bg-quote); }}
    .debate-head-left {{ display: flex; flex-direction: column; gap: 5px; min-width: 0; }}
    .debate-time {{ font-family: var(--font-mono); font-size: 12px; color: var(--fg-soft); }}
    .debate-title {{ margin: 0; font-size: 16.5px; font-weight: 700; color: var(--fg); }}
    .debate-head-right {{ display: flex; align-items: center; gap: 14px; flex-shrink: 0; }}
    .score-meter {{ display: flex; flex-direction: column; align-items: flex-end; gap: 4px; min-width: 128px; }}
    .score-label {{ font-family: var(--font-mono); font-size: 11.5px; color: var(--fg-soft); }}
    .meter-track {{ width: 116px; height: 7px; border-radius: 999px; background: var(--bg-subtle); overflow: hidden; }}
    .meter-fill {{ height: 100%; border-radius: 999px; }}
    .meter-fill.low {{ background: var(--red); }}
    .meter-fill.mid {{ background: var(--amber); }}
    .meter-fill.high {{ background: var(--green); }}
    .chevron {{
      width: 24px; height: 24px; display: inline-flex; align-items: center; justify-content: center;
      border-radius: 50%; background: var(--bg-subtle); color: var(--fg-muted); font-size: 12px; transition: transform 0.2s ease;
    }}
    .debate-card.open .chevron {{ transform: rotate(180deg); }}
    .debate-body {{
      display: none; padding: 0 22px 22px; border-top: 1px solid var(--border); background: var(--bg-elevated);
    }}
    .debate-card.open .debate-body {{ display: block; }}
    .debate-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; margin-top: 16px; }}
    .debate-box {{
      background: var(--bg-quote); border: 1px solid var(--border); border-radius: var(--radius-sm);
      padding: 13px 15px; font-size: 13.5px; color: var(--fg-muted);
    }}
    .debate-box h4 {{
      margin: 0 0 6px; font-size: 12.5px; font-family: var(--font-mono);
      text-transform: uppercase; letter-spacing: 0.04em; color: var(--fg);
    }}
    .debate-box.pro {{ border-left: 3px solid var(--green); }}
    .debate-box.con {{ border-left: 3px solid var(--red); }}
    .debate-box ul {{ margin: 0; padding-left: 18px; }}
    .debate-box li {{ margin-bottom: 4px; }}
    .evidence-strip {{
      margin-top: 14px; padding: 11px 14px; border-radius: var(--radius-sm);
      background: var(--bg); border: 1px dashed var(--border-strong); font-size: 12.5px; color: var(--fg-muted);
      line-height: 1.8;
    }}
    .evidence-strip code {{
      font-family: var(--font-mono); font-size: 12px; padding: 1px 5px; border-radius: 4px;
      background: var(--bg-elevated); border: 1px solid var(--border); color: var(--fg);
    }}

    .closing-grid {{ display: grid; grid-template-columns: 370px 1fr; gap: 22px; align-items: stretch; }}
    .radar-panel {{ display: flex; flex-direction: column; justify-content: center; align-items: center; }}
    .radar-panel .panel-title, .radar-panel .panel-sub {{ align-self: flex-start; }}
    .summary-points {{ display: flex; flex-direction: column; gap: 14px; }}
    .summary-item {{
      padding: 16px 18px; border-radius: var(--radius-sm); background: var(--bg-quote); border: 1px solid var(--border);
    }}
    .summary-item h4 {{ margin: 0 0 6px; font-size: 15px; color: var(--fg); }}
    .summary-item p {{ margin: 0; font-size: 14px; color: var(--fg-muted); }}

    .footer {{
      margin-top: 56px; padding-top: 20px; border-top: 1px solid var(--border);
      display: flex; justify-content: space-between; flex-wrap: wrap; gap: 10px;
      font-family: var(--font-mono); font-size: 12px; color: var(--fg-soft);
    }}

    @media (max-width: 900px) {{
      .kpi-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .grid-2, .fact-list, .debate-grid, .closing-grid {{ grid-template-columns: 1fr; }}
    }}
    @media (max-width: 600px) {{
      .hero {{ padding: 24px 18px; }}
      .container {{ padding: 20px 14px 60px; }}
      .topbar-inner {{ padding: 10px 14px; }}
      .debate-header {{ flex-direction: column; align-items: flex-start; }}
      .debate-head-right {{ width: 100%; justify-content: space-between; }}
    }}
  </style>
</head>
<body>
  <div class="progress-track"><div class="progress-fill" id="progressFill"></div></div>

  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <span class="brand-dot"></span>
        <span>{_esc(data.brand_label)}</span>
      </div>
      <nav class="nav-links" aria-label="章节导航">
{nav_buttons}
      </nav>
      <button class="theme-btn" id="themeToggle" type="button" aria-label="切换明暗主题">
        <span id="themeIcon">🌙</span>
        <span id="themeLabel">暗夜模式</span>
      </button>
    </div>
  </header>

  <main class="container">
    <section class="hero" id="sec-overview">
      <div class="hero-meta">
        <span class="badge-mono">{_esc(data.dossier_code)}</span>
        <span>样本来源：{_esc(analytics.chat_title)}（{_esc(analytics.scope_label)}）</span>
        <span>时间跨度：{_esc(analytics.time_span)}</span>
      </div>
      <h1>{_esc(data.title)}</h1>
      <p class="hero-subtitle">{_esc(data.subtitle)}</p>{question_banner}

      <div class="verdict-banner">
        <div class="verdict-label">{_esc(data.verdict_label)}</div>
        <p class="verdict-text">{_esc(data.verdict)}</p>
      </div>

      <div class="kpi-grid">
{_render_kpi_cards(data.kpi_cards)}
      </div>
    </section>

    <section class="section">
      <div class="section-head">
        <div>
          <span class="section-num">01</span>
          <h2 class="section-title">{_esc(data.section1_title)}</h2>
        </div>
        <span class="section-desc">{_esc(data.section1_desc)}</span>
      </div>

      <div class="grid-2">
        <div class="panel">
          <h3 class="panel-title">{_esc(data.chart_left_title)}</h3>
          <p class="panel-sub">{_esc(data.chart_left_sub)}</p>
          <div class="bar-list">
{bar_chart_html}
          </div>{left_note_html}
        </div>

        <div class="panel">
          <h3 class="panel-title">{_esc(data.chart_right_title)}</h3>
          <p class="panel-sub">{_esc(data.chart_right_sub)}</p>
{timeline_svg_html}{right_note_html}
        </div>
      </div>
    </section>

    <section class="section" id="sec-reasons">
      <div class="section-head">
        <div>
          <span class="section-num">02</span>
          <h2 class="section-title">{_esc(data.section2_title)}</h2>
        </div>
        <span class="section-desc">{_esc(data.section2_desc)}</span>
      </div>

      <div class="reasons-grid">
{_render_behavior_cards(data.behavior_cards)}
      </div>

{glossary_html}
    </section>

{facts_section_html}

{debates_section_html}

    <section class="section" id="sec-verdict">
      <div class="section-head">
        <div>
          <span class="section-num">05</span>
          <h2 class="section-title">{_esc(data.section5_title)}</h2>
        </div>
        <span class="section-desc">{_esc(data.section5_desc)}</span>
      </div>

      <div class="closing-grid">
        <div class="panel radar-panel">
          <h3 class="panel-title">{_esc(data.radar_title)}</h3>
          <p class="panel-sub">{_esc(data.radar_sub)}</p>
{radar_svg_html}
        </div>

        <div class="panel">
          <h3 class="panel-title">{_esc(data.closing_title)}</h3>
          <p class="panel-sub">{_esc(data.closing_sub)}</p>
          <div class="summary-points">
{_render_summary_points(data.summary_points)}
          </div>
        </div>
      </div>
    </section>

    <footer class="footer">
      <span>{_esc(' · '.join(footer_meta))}</span>
      <span>SELF-CONTAINED OFFLINE HTML · ZERO EXTERNAL CDN</span>
    </footer>
  </main>

  <script>
    (function () {{
      const root = document.documentElement;
      const toggleBtn = document.getElementById('themeToggle');
      const themeIcon = document.getElementById('themeIcon');
      const themeLabel = document.getElementById('themeLabel');

      function applyTheme(theme) {{
        root.setAttribute('data-theme', theme);
        if (theme === 'dark') {{
          themeIcon.textContent = '☀️';
          themeLabel.textContent = '纸质浅色';
        }} else {{
          themeIcon.textContent = '🌙';
          themeLabel.textContent = '暗夜模式';
        }}
      }}

      if (toggleBtn) {{
        toggleBtn.addEventListener('click', function () {{
          const current = root.getAttribute('data-theme') || 'light';
          applyTheme(current === 'light' ? 'dark' : 'light');
        }});
      }}

      const progressFill = document.getElementById('progressFill');
      const navButtons = Array.from(document.querySelectorAll('.nav-link'));
      const sectionIds = navButtons.map(function (b) {{ return b.getAttribute('data-target'); }});

      function onScroll() {{
        const doc = document.documentElement;
        const maxScroll = doc.scrollHeight - window.innerHeight;
        const pct = maxScroll > 0 ? Math.min(100, Math.max(0, (window.scrollY / maxScroll) * 100)) : 0;
        if (progressFill) progressFill.style.width = pct.toFixed(1) + '%';

        let activeId = sectionIds[0];
        for (let i = 0; i < sectionIds.length; i++) {{
          const el = document.getElementById(sectionIds[i]);
          if (el && el.getBoundingClientRect().top <= 130) {{
            activeId = sectionIds[i];
          }}
        }}
        navButtons.forEach(function (btn) {{
          btn.classList.toggle('active', btn.getAttribute('data-target') === activeId);
        }});
      }}

      window.addEventListener('scroll', onScroll, {{ passive: true }});
      onScroll();

      navButtons.forEach(function (btn) {{
        btn.addEventListener('click', function () {{
          const target = document.getElementById(btn.getAttribute('data-target'));
          if (!target) return;
          const top = target.getBoundingClientRect().top + window.scrollY - 72;
          window.scrollTo({{ top: top, behavior: 'smooth' }});
        }});
      }});

      const factFilterBtns = Array.from(document.querySelectorAll('#factFilters .filter-btn'));
      const factCards = Array.from(document.querySelectorAll('#factList .fact-card'));
      factFilterBtns.forEach(function (btn) {{
        btn.addEventListener('click', function () {{
          const filter = btn.getAttribute('data-filter');
          factFilterBtns.forEach(function (b) {{ b.classList.toggle('active', b === btn); }});
          factCards.forEach(function (card) {{
            const kind = card.getAttribute('data-kind');
            const show = filter === 'all' || kind === filter;
            card.classList.toggle('is-hidden', !show);
          }});
        }});
      }});

      const debateCards = Array.from(document.querySelectorAll('.debate-card'));
      debateCards.forEach(function (card) {{
        const header = card.querySelector('.debate-header');
        if (header) {{
          header.addEventListener('click', function () {{
            card.classList.toggle('open');
          }});
        }}
      }});

      const expandAllBtn = document.getElementById('expandAllBtn');
      const collapseAllBtn = document.getElementById('collapseAllBtn');
      if (expandAllBtn) {{
        expandAllBtn.addEventListener('click', function () {{
          debateCards.forEach(function (c) {{ c.classList.add('open'); }});
        }});
      }}
      if (collapseAllBtn) {{
        collapseAllBtn.addEventListener('click', function () {{
          debateCards.forEach(function (c) {{ c.classList.remove('open'); }});
        }});
      }}
    }})();
  </script>
</body>
</html>
"""
