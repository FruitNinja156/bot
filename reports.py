#!/usr/bin/env python3
"""
reports.py - monthly, quarterly, mid-year and annual ESX market reports (PDF, ~10 pages),
plus a 1080x1350 summary card and a caption for social media.

  python reports.py --period 2026-11              # build November 2026 (nothing posted)
  python reports.py --period 2026-Q4 --publish    # build Q4 2026 and post it (REPORT_TARGETS)
  python reports.py --due --publish               # what the pre-opening run does (see below)
  python reports.py --list-due --today 2027-01-04 # show what --due would do on a given day

Saved to reports/<monthly|quarterly|half-year|annual>/<period>.pdf / .png / .txt

--due: looks for the most recent month, quarter, half-year and year that have ended. One that
ended within the last DUE_WINDOW_DAYS days, has enough data (MIN_COVERAGE of its weekdays) and
hasn't gone out yet is built - and posted with --publish. Only ONE report per run, smallest period
first, so at year end the December, Q4, H2 and annual reports go out on consecutive mornings.
Set REPORTS_AUTOPUBLISH=false to build them without posting (review first, then use the
workflow's "report" mode with publish ticked).

Periods are calendar (Gregorian) months/quarters/halves/years.
Everything is descriptive (what happened), never investment advice.
"""
import argparse
import io
import os
import sys
from datetime import date, datetime, timezone

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402

import analytics as A  # noqa: E402
import recap as R  # noqa: E402
from market import EAT, load_history  # noqa: E402

DUE_WINDOW_DAYS = 10
MIN_COVERAGE = 0.6
MAX_ATTEMPTS = 3
FOLDERS = {"month": "monthly", "quarter": "quarterly", "half": "half-year", "year": "annual"}
UP, DOWN, FLAT, INK, MUTED, GRID, NAVY, TILE = R.UP, R.DOWN, R.FLAT, R.INK, R.MUTED, R.GRID, R.NAVY, R.TILE
SERIES = R.SERIES
CW = 7.15  # content width, inches (A4 minus margins)


# ---- charts (matplotlib -> PNG bytes) -------------------------------------------------------------
plt.rcParams.update({"font.size": 8.5, "axes.titlesize": 10, "axes.titleweight": "bold",
                     "axes.titlecolor": NAVY, "axes.titlelocation": "left", "axes.edgecolor": GRID,
                     "axes.labelcolor": MUTED, "xtick.color": MUTED, "ytick.color": MUTED,
                     "xtick.major.size": 0, "ytick.major.size": 0})


def _png(fig, dpi=200):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, facecolor="white", bbox_inches="tight", pad_inches=0.06,
                metadata={"Software": None})
    plt.close(fig)
    buf.seek(0)
    return buf


def _clean(ax, grid="y"):
    for s in ax.spines.values():
        s.set_visible(False)
    if grid:
        ax.grid(axis=grid, color=GRID, lw=0.8, zorder=0)
    ax.set_axisbelow(True)


def _date_axis(ax, r):
    span = (r.days[-1] - r.days[0]).days
    if span <= 45:
        ax.xaxis.set_major_locator(mdates.WeekdayLocator(byweekday=mdates.MO))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
    else:
        ax.xaxis.set_major_locator(mdates.MonthLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y" if span > 200 else "%b"))


def chart_index(r, h=2.6, title="ESX equal-weighted equity index (start of period = 100)"):
    fig, ax = plt.subplots(figsize=(CW, h))
    xs, ys = zip(*r.index)
    c = UP if ys[-1] >= ys[0] else DOWN
    ax.plot(xs, ys, color=NAVY, lw=2)
    ax.fill_between(xs, ys, min(ys) - (max(ys) - min(ys) or 1) * 0.15, color=NAVY, alpha=0.06)
    ax.axhline(100, color=MUTED, lw=0.8, ls=(0, (3, 3)))
    ax.scatter([xs[-1]], [ys[-1]], color=c, s=28, zorder=4)
    ax.annotate(f"{ys[-1]:.2f}", (xs[-1], ys[-1]), xytext=(6, 0), textcoords="offset points",
                va="center", color=c, weight="bold")
    ax.set_title(title)
    _date_axis(ax, r)
    _clean(ax)
    return _png(fig)


def chart_index_days(r, h=1.9):
    fig, ax = plt.subplots(figsize=(CW, h))
    pts = [(d, (b / a - 1) * 100) for (_, a), (d, b) in zip(r.index, r.index[1:])]
    if pts:
        xs, ys = zip(*pts)
        ax.bar(xs, ys, color=[UP if y > 0 else DOWN if y < 0 else FLAT for y in ys], width=0.8)
    ax.axhline(0, color=MUTED, lw=0.6)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:+.1f}%"))
    ax.set_title("Daily index change")
    _date_axis(ax, r)
    _clean(ax)
    return _png(fig)


def chart_breadth(r, h=1.9):
    fig, ax = plt.subplots(figsize=(CW, h))
    d = [b[0] for b in r.breadth]
    ax.bar(d, [b[1] for b in r.breadth], color=UP, width=0.8, label="Advancers")
    ax.bar(d, [-b[2] for b in r.breadth], color=DOWN, width=0.8, label="Decliners")
    ax.axhline(0, color=MUTED, lw=0.6)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{abs(v):.0f}"))
    ax.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(integer=True, nbins=4))
    ax.set_title("Market breadth: advancing vs declining equities each day")
    ax.legend(frameon=False, loc="upper left", ncol=2, fontsize=8)
    _date_axis(ax, r)
    _clean(ax)
    return _png(fig)


def chart_returns(r, h=None):
    eq = r.equities
    h = h or max(1.8, 0.32 * len(eq) + 0.7)
    fig, ax = plt.subplots(figsize=(CW, h))
    ys = list(range(len(eq)))[::-1]
    vals = [st.ret for st in eq]
    lim = max([abs(v) for v in vals] + [1]) * 1.3
    ax.barh(ys, [v if abs(v) > 0.004 else lim * 0.01 for v in vals], color=[R.color(v) for v in vals], height=0.6)
    for y, v in zip(ys, vals):
        ax.text(v + (lim * 0.02 if v >= 0 else -lim * 0.02), y, A.fp(v), va="center",
                ha="left" if v >= 0 else "right", fontsize=8.5, color=INK)
    ax.set_yticks(ys)
    ax.set_yticklabels([st.sym + (" *" if st.new else "") for st in eq], color=INK)
    ax.set_xlim(-lim, lim)
    ax.set_xticks([])
    ax.axvline(0, color=MUTED, lw=0.6)
    ax.set_title(f"Return over the {r.period.noun} by equity")
    _clean(ax, grid=None)
    return _png(fig)


def chart_small_multiples(r):
    eq = sorted(r.equities, key=lambda st: st.sym)
    n = len(eq)
    cols = 2
    rows = max(1, -(-n // cols))
    fig, axes = plt.subplots(rows, cols, figsize=(CW, min(9.2, 1.55 * rows + 0.3)), squeeze=False)
    for ax, st in zip(axes.flat, eq):
        xs, ys = zip(*st.series)
        c = UP if st.ret > 0.005 else DOWN if st.ret < -0.005 else MUTED
        ax.plot(xs, ys, color=c, lw=1.6)
        ax.fill_between(xs, ys, min(ys), color=c, alpha=0.07)
        ax.set_title(f"{st.sym}   ETB {st.end:,.2f}   {A.fp(st.ret)}", fontsize=9, color=INK)
        span = max(ys) - min(ys)
        dec = 0 if span >= 20 else 1 if span >= 2 else 2
        ax.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(3))
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _, d=dec: f"{v:,.{d}f}"))
        if span == 0:
            ax.set_ylim(ys[0] * 0.98, ys[0] * 1.02)
        _date_axis(ax, r)
        ax.tick_params(labelsize=7.5)
        _clean(ax)
    for ax in list(axes.flat)[n:]:
        ax.axis("off")
    fig.tight_layout(h_pad=1.2, w_pad=2)
    return _png(fig)


def chart_risk(r, h=3.2):
    pts = [st for st in r.equities if st.vol is not None]
    fig, ax = plt.subplots(figsize=(CW, h))
    xr = max([s.vol for s in pts] + [1])
    yr = (max([s.ret for s in pts] + [0]) - min([s.ret for s in pts] + [0])) or 1
    placed = []
    for i, st in enumerate(sorted(pts, key=lambda s: (s.vol, s.ret))):
        ax.scatter(st.vol, st.ret, s=46, color=SERIES[i % len(SERIES)], zorder=3)
        # nudge labels of points sitting on top of each other
        near = sum(abs(st.vol - v) < 0.04 * xr and abs(st.ret - r_) < 0.06 * yr for v, r_ in placed)
        ax.annotate(st.sym, (st.vol, st.ret), xytext=(5, 4 - 11 * near), textcoords="offset points",
                    fontsize=8.5, color=INK)
        placed.append((st.vol, st.ret))
    ax.axhline(0, color=MUTED, lw=0.6)
    ax.set_xlabel("Annualised volatility (%)")
    ax.set_ylabel(f"Return over the {r.period.noun} (%)")
    ax.set_title("Return vs volatility")
    _clean(ax, grid="both")
    return _png(fig)


def chart_drawdown(r, h=None):
    eq = sorted(r.equities, key=lambda st: st.max_dd)
    h = h or max(1.6, 0.27 * len(eq) + 0.6)
    fig, ax = plt.subplots(figsize=(CW, h))
    ys = list(range(len(eq)))[::-1]
    ax.barh(ys, [st.max_dd for st in eq], color=DOWN, alpha=0.85, height=0.6)
    for y, st in zip(ys, eq):
        ax.text(st.max_dd - 0.1, y, f"{st.max_dd:.2f}%", va="center", ha="right", fontsize=8)
    ax.set_yticks(ys)
    ax.set_yticklabels([st.sym for st in eq], color=INK)
    lo = min([st.max_dd for st in eq] + [-1])
    ax.set_xlim(lo * 1.3, 0)
    ax.set_xticks([])
    ax.set_title("Maximum drawdown (largest fall from a peak)")
    _clean(ax, grid=None)
    return _png(fig)


def _heat(ax, data, rows, cols, cmap, lim, fmt):
    import numpy as np
    arr = np.array([[np.nan if v is None else v for v in row] for row in data], dtype=float)
    ax.imshow(arr, cmap=cmap, vmin=-lim, vmax=lim, aspect="auto")
    for i in range(len(rows)):
        for j in range(len(cols)):
            v = data[i][j]
            ax.text(j, i, "–" if v is None else fmt(v), ha="center", va="center", fontsize=7.5,
                    color=INK if v is None or abs(v) < lim * 0.6 else "white")
    ax.set_xticks(range(len(cols)))
    ax.set_xticklabels(cols, fontsize=8)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels(rows, fontsize=8, color=INK)
    for s in ax.spines.values():
        s.set_visible(False)


def chart_corr(r):
    names, mat = r.corr
    cmap = LinearSegmentedColormap.from_list("corr", ["#eb6834", "#ffffff", "#2a78d6"])
    fig, ax = plt.subplots(figsize=(min(CW, 0.55 * len(names) + 1.6), 0.45 * len(names) + 0.8))
    _heat(ax, mat, names, names, cmap, 1.0, lambda v: f"{v:.2f}")
    ax.set_title("Correlation of daily returns")
    return _png(fig)


def chart_sub(r):
    labels, table, idx = r.sub
    rows = ["ESX EW index"] + list(table)
    data = [idx] + [table[s] for s in table]
    vals = [abs(v) for row in data for v in row if v is not None]
    lim = max(vals + [1])
    cmap = LinearSegmentedColormap.from_list("ret", [DOWN, "#ffffff", UP])
    fig, ax = plt.subplots(figsize=(CW, 0.32 * len(rows) + 0.9))
    _heat(ax, data, rows, labels, cmap, lim, lambda v: A.fp(v, 1))
    ax.set_title("Returns by " + ("week" if r.period.kind == "month" else "month"))
    return _png(fig)


def chart_rate(r, h=2.2):
    rt = r.rate
    fig, ax = plt.subplots(figsize=(CW, h))
    xs, ys = zip(*rt["series"])
    ax.step(xs, ys, where="post", color=NAVY, lw=1.8)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:.1f}%"))
    ax.set_title(f"{rt['sym']} ({rt['desc']}), daily close")
    _date_axis(ax, r)
    _clean(ax)
    return _png(fig)


def chart_inception(r, h=2.6):
    inc = r.inception["index"]
    fig, ax = plt.subplots(figsize=(CW, h))
    xs, ys = zip(*inc)
    ax.plot(xs, ys, color=NAVY, lw=1.8)
    ax.axhline(100, color=MUTED, lw=0.8, ls=(0, (3, 3)))
    ax.axvspan(r.days[0], r.days[-1], color=NAVY, alpha=0.07, lw=0)
    ax.set_title(f"ESX equal-weighted index since {r.inception['start']:%d %b %Y} (= 100); "
                 f"shaded: {r.period.label}")
    span = (xs[-1] - xs[0]).days
    ax.xaxis.set_major_locator(mdates.MonthLocator() if span > 45 else mdates.WeekdayLocator(byweekday=mdates.MO))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y" if span > 200 else "%d %b"))
    _clean(ax)
    return _png(fig)


# ---- PDF ------------------------------------------------------------------------------------------
def _fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    base = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
    if "DejaVu" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("DejaVu", os.path.join(base, "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("DejaVu-Bold", os.path.join(base, "DejaVuSans-Bold.ttf")))
        from reportlab.lib.fonts import addMapping
        addMapping("DejaVu", 0, 0, "DejaVu")
        addMapping("DejaVu", 1, 0, "DejaVu-Bold")


def _logo_bytes():
    import base64
    if os.path.exists(R.LOGO_FILE):
        with open(R.LOGO_FILE, "rb") as f:
            return io.BytesIO(f.read())
    return io.BytesIO(base64.b64decode(R.LOGO_PNG_BASE64))


def build_pdf(r, path, published):
    from reportlab import rl_config
    rl_config.invariant = 1  # identical input -> identical file (no needless git changes)
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import (BaseDocTemplate, Frame, Image, NextPageTemplate,
                                    PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle)
    _fonts()
    hx = colors.HexColor
    p = r.period
    W, H = A4
    M = 40
    title = f"ESX {p.title} Market Report"
    st = {
        "h1": ParagraphStyle("h1", fontName="DejaVu-Bold", fontSize=17, leading=21, textColor=hx(NAVY),
                             spaceAfter=8),
        "h2": ParagraphStyle("h2", fontName="DejaVu-Bold", fontSize=11, leading=14, textColor=hx(NAVY),
                             spaceBefore=6, spaceAfter=4),
        "body": ParagraphStyle("body", fontName="DejaVu", fontSize=9.3, leading=13.2, textColor=hx(INK),
                               alignment=TA_LEFT),
        "small": ParagraphStyle("small", fontName="DejaVu", fontSize=7.8, leading=10.5, textColor=hx(MUTED)),
        "bullet": ParagraphStyle("bullet", fontName="DejaVu", fontSize=9.5, leading=13.8, textColor=hx(INK),
                                 leftIndent=12, bulletIndent=0, spaceAfter=4),
        "tile_l": ParagraphStyle("tl", fontName="DejaVu", fontSize=8, leading=10, textColor=hx(MUTED)),
        "cover_t": ParagraphStyle("ct", fontName="DejaVu-Bold", fontSize=30, leading=34, textColor=hx(NAVY)),
        "cover_s": ParagraphStyle("cs", fontName="DejaVu", fontSize=14, leading=18, textColor=hx(MUTED)),
    }

    def img(buf, width=CW * inch):
        ir = ImageReader(buf)
        iw, ih = ir.getSize()
        buf.seek(0)
        return Image(buf, width=width, height=width * ih / iw)

    def tile(label, value, col):
        return [Paragraph(label, st["tile_l"]),
                Paragraph(f'<font name="DejaVu-Bold" size="12.5" color="{col}">{value}</font>', st["body"])]

    def tiles(items):
        t = Table([[tile(*it) for it in items]], colWidths=[(W - 2 * M) / len(items)] * len(items))
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), hx(TILE)),
                               ("LINEAFTER", (0, 0), (-2, -1), 4, colors.white),
                               ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
                               ("LEFTPADDING", (0, 0), (-1, -1), 10), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        return t

    def table(rows, widths, num_from=1, color_cols=()):
        t = Table(rows, colWidths=widths, repeatRows=1)
        style = [("FONT", (0, 0), (-1, 0), "DejaVu-Bold", 7.6), ("FONT", (0, 1), (-1, -1), "DejaVu", 8),
                 ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("BACKGROUND", (0, 0), (-1, 0), hx(NAVY)),
                 ("ALIGN", (num_from, 0), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                 ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
                 ("LINEBELOW", (0, 1), (-1, -1), 0.4, hx(GRID))]
        for i in range(1, len(rows)):
            if i % 2 == 0:
                style.append(("BACKGROUND", (0, i), (-1, i), hx("#f7f8fb")))
            for c in color_cols:
                v = str(rows[i][c])
                if v.startswith("+"):
                    style.append(("TEXTCOLOR", (c, i), (c, i), hx(UP)))
                elif v.startswith("-"):
                    style.append(("TEXTCOLOR", (c, i), (c, i), hx(DOWN)))
        t.setStyle(TableStyle(style))
        return t

    def header_footer(c, doc):
        c.saveState()
        c.setFillColor(hx(NAVY))
        c.rect(0, H - 8, W, 8, stroke=0, fill=1)
        c.setFont("DejaVu-Bold", 8.5)
        c.drawString(M, H - 26, f"{title} · {p.label}")
        c.setFont("DejaVu", 8.5)
        c.setFillColor(hx(MUTED))
        c.drawRightString(W - M, H - 26, "BirrN")
        c.setStrokeColor(hx(GRID))
        c.line(M, 40, W - M, 40)
        c.setFont("DejaVu", 7.5)
        c.drawString(M, 28, f"BirrN · {R.LINK} · Source: esx.et ticker · Informational only, not investment advice.")
        c.drawRightString(W - M, 28, f"Page {doc.page}")
        c.restoreState()

    def cover_deco(c, doc):
        c.saveState()
        c.setFillColor(hx(NAVY))
        c.rect(0, H - 16, W, 16, stroke=0, fill=1)
        c.rect(0, 0, W, 10, stroke=0, fill=1)
        c.drawImage(ImageReader(_logo_bytes()), W - M - 70, H - 105, width=70, height=70 * 260 / 219,
                    mask="auto", preserveAspectRatio=True)
        c.restoreState()

    doc = BaseDocTemplate(path, pagesize=A4, leftMargin=M, rightMargin=M, topMargin=46, bottomMargin=52,
                          title=f"{title} – {p.label}", author="BirrN", subject="Ethiopian Securities Exchange",
                          creator="BirrN ESX bot")
    frame = Frame(M, 52, W - 2 * M, H - 52 - 46, id="f", leftPadding=0, rightPadding=0, topPadding=0,
                  bottomPadding=0)
    doc.addPageTemplates([PageTemplate("cover", [frame], onPage=cover_deco),
                          PageTemplate("page", [frame], onPage=header_footer)])

    ix, eq = r.index_stats, r.equities
    up = sum(s.ret > 0.005 for s in eq)
    down = sum(s.ret < -0.005 for s in eq)
    best, worst = (eq[0], eq[-1]) if eq else (None, None)
    hexc = lambda v: UP if v > 0.005 else DOWN if v < -0.005 else INK  # noqa: E731
    S = []

    # 1. cover
    S += [NextPageTemplate("page"), Spacer(1, 60), Paragraph("ESX Market Report", st["cover_t"]), Spacer(1, 6),
          Paragraph(f"{p.title} review · {p.label}", st["cover_s"]),
          Paragraph(f"{r.days[0]:%d %B %Y} – {r.days[-1]:%d %B %Y} · {len(r.days)} trading days", st["small"]),
          Spacer(1, 22),
          tiles([("ESX EW index", A.fp(ix["ret"]), hexc(ix["ret"])),
                 ("Equities up / down", f"{up} / {down}", INK),
                 ("Best", f"{best.sym} {A.fp(best.ret)}" if best else "–", hexc(best.ret) if best else INK),
                 ("Worst", f"{worst.sym} {A.fp(worst.ret)}" if worst else "–", hexc(worst.ret) if worst else INK)]),
          Spacer(1, 16), img(chart_index(r, h=3.6)), Spacer(1, 14),
          Paragraph("In this report", st["h2"]),
          Paragraph("Executive summary · Market index &amp; breadth · Equity performance · Price paths · "
                    "Risk · Co-movement &amp; sub-period returns · Rates &amp; government securities · "
                    "Longer-term view · Methodology", st["body"]),
          Spacer(1, 30),
          Paragraph(f"Published {published:%d %B %Y} by BirrN ({R.LINK}). Data: Ethiopian Securities Exchange "
                    "public ticker (esx.et), recorded hourly. Informational only, not investment advice.",
                    st["small"]),
          PageBreak()]

    # 2. executive summary
    S += [Paragraph("Executive summary", st["h1"])]
    if r.partial or r.coverage < 0.9:
        S += [Table([[Paragraph(
            f"<b>Data coverage note:</b> this {p.noun} has price data for {len(r.days)} trading days"
            + (f"; recording started on {r.data_start:%d %B %Y}" if r.partial else "")
            + ". Figures cover only the days with data.", st["small"])]], colWidths=[W - 2 * M],
            style=[("BACKGROUND", (0, 0), (-1, -1), hx("#fff6e5")), ("LEFTPADDING", (0, 0), (-1, -1), 8),
                   ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]), Spacer(1, 8)]
    S += [Paragraph(s, st["bullet"], bulletText="•") for s in r.narrative]
    S += [Spacer(1, 10), Paragraph("Key figures", st["h2"])]
    kf = [["Measure", "Value"],
          ["Trading days with data", f"{len(r.days)}"],
          [f"ESX EW index, {p.label}", A.fp(ix["ret"])],
          [f"Previous {p.noun}", A.fp(r.prev_index_ret) if r.prev_index_ret is not None else "n/a"],
          [f"ESX EW index since {r.inception['start']:%d %b %Y}", A.fp(r.inception["ret"])],
          ["Index volatility (annualised)", f"{ix['vol']:.1f}%" if ix["vol"] else "n/a"],
          ["Index maximum drawdown", f"{ix['max_dd']:.2f}%"],
          ["Index up days / down days", f"{ix['up']} / {ix['down']}"],
          ["Listed equities (up / down / flat)", f"{len(eq)} ({up} / {down} / {len(eq) - up - down})"]]
    if r.rate:
        kf.append([f"{r.rate['sym']} at end of {p.noun}", f"{r.rate['end']:.2f}%"])
    kf.append(["Treasury bills on the ticker", str(len(r.tbills))])
    S += [table(kf, [(W - 2 * M) * 0.62, (W - 2 * M) * 0.38], color_cols=(1,)), PageBreak()]

    # 3. index & breadth
    S += [Paragraph("Market index &amp; breadth", st["h1"]),
          Paragraph("The ESX equal-weighted (EW) index gives every listed equity the same weight and tracks the "
                    "average daily price change. Breadth counts how many equities rose or fell each day.",
                    st["body"]), Spacer(1, 8),
          img(chart_index(r)), Spacer(1, 6), img(chart_index_days(r)), Spacer(1, 6), img(chart_breadth(r)),
          PageBreak()]

    # 4. performance table
    rows = [["Equity", "Start", "End", "Return", "High", "Low", "Off high", "Vol.", "Max DD", "Up/Dn/Flat"]]
    for s in eq:
        rows.append([s.sym + (" *" if s.new else ""), f"{s.start:,.2f}", f"{s.end:,.2f}", A.fp(s.ret),
                     f"{s.high:,.2f}", f"{s.low:,.2f}", A.fp(s.from_high), f"{s.vol:.1f}%" if s.vol is not None else "n/a",
                     f"{s.max_dd:.2f}%", f"{s.up}/{s.down}/{s.flat}"])
    cw = (W - 2 * M)
    S += [Paragraph("Equity performance", st["h1"]),
          Paragraph(f"Closing prices in ETB. Start = last close before the {p.noun} (or the first traded price "
                    f"for a new listing); High/Low = highest/lowest close in the {p.noun}.", st["body"]),
          Spacer(1, 8),
          table(rows, [cw * w for w in (.11, .1, .1, .09, .1, .1, .09, .08, .09, .14)], color_cols=(3, 6)),
          Spacer(1, 4)]
    if any(s.new for s in eq):
        S += [Paragraph("* New listing: statistics start from its first traded price (see Rates &amp; "
                        "government securities for the debut).", st["small"])]
    S += [Spacer(1, 10), img(chart_returns(r)), PageBreak()]

    # 5. price paths
    S += [Paragraph("Price paths", st["h1"]),
          Paragraph(f"Daily closing price of each listed equity over the {p.noun} (ETB).", st["body"]),
          Spacer(1, 8), img(chart_small_multiples(r)), PageBreak()]

    # 6. risk
    risk_bits = [Paragraph("Risk", st["h1"]),
                 Paragraph("Volatility measures how much daily prices moved (annualised standard deviation of "
                           "daily returns). Drawdown is the largest fall from a previous high. On a young, thinly "
                           "traded market a few large trades can dominate both.", st["body"]), Spacer(1, 8)]
    if any(s.vol is not None for s in eq):
        risk_bits += [img(chart_risk(r)), Spacer(1, 8)]
    else:
        risk_bits += [Paragraph("Not enough daily observations for volatility yet.", st["small"])]
    S += risk_bits + [img(chart_drawdown(r)), PageBreak()]

    # 7. co-movement & sub-period returns
    S += [Paragraph("Co-movement &amp; sub-period returns", st["h1"])]
    if r.corr:
        S += [Paragraph("How closely daily returns moved together: +1 = always in the same direction, "
                        "0 = unrelated, −1 = opposite. Equities with fewer than "
                        f"{A.MIN_MOVES_CORR} price-change days are left out.", st["body"]),
              Spacer(1, 6), img(chart_corr(r), width=min(CW, 0.55 * len(r.corr[0]) + 1.6) * inch), Spacer(1, 10)]
    else:
        S += [Paragraph(f"Not enough daily data in this {p.noun} to compute correlations "
                        f"(needs {A.MIN_OBS_CORR}+ days of price moves).", st["small"]), Spacer(1, 10)]
    if r.sub:
        S += [img(chart_sub(r))]
    S += [PageBreak()]

    # 8. rates & government securities
    S += [Paragraph("Rates &amp; government securities", st["h1"])]
    if r.rate:
        rt = r.rate
        S += [Paragraph(f"The {rt['desc']} ({rt['sym']}) shown on the ESX ticker moved from {rt['start']:.2f}% to "
                        f"{rt['end']:.2f}% (average {rt['avg']:.2f}%, range {rt['low']:.2f}%–{rt['high']:.2f}%).",
                        st["body"]), Spacer(1, 6), img(chart_rate(r)), Spacer(1, 10)]
    S += [Paragraph("Treasury bills on the ticker", st["h2"])]
    if r.tbills:
        tb = [["Symbol", "Tenor", "Maturity", "Last price (ETB)", "First seen"]]
        for t in r.tbills:
            tb.append([t["sym"], f"{t['tenor']} days" if t["tenor"] else "–",
                       f"{t['maturity']:%d %b %Y}" if t["maturity"] else "–", f"{t['price']:,.2f}",
                       f"{t['first_seen']:%d %b %Y}"])
        S += [table(tb, [cw * w for w in (.26, .14, .2, .22, .18)])]
    else:
        S += [Paragraph("None recorded in this period.", st["small"])]
    S += [Spacer(1, 10), Paragraph("Listings", st["h2"])]
    debuts = [s for s in eq if s.new and s.debut]
    if debuts or r.new_listings or r.exits:
        lr = [["Security", "Event", "Detail"]]
        for s in debuts:
            d = s.debut
            lr.append([s.sym, f"Listed {d['listed']:%d %b}",
                       f"Reference ETB {d['ref']:,.2f}" + (f" → first trade ETB {d['price']:,.2f} on "
                                                          f"{d['first_trade']:%d %b} ({A.fp(d['ret'])})"
                                                          if d["first_trade"] else ", not yet traded")])
        for s in r.new_listings:
            if not any(x.sym == s for x in debuts):
                lr.append([s, "New on the ticker", "Treasury bill" if s.startswith("TBL") else ""])
        for s in r.exits:
            lr.append([s, "Left the ticker", "e.g. matured or delisted"])
        S += [table(lr, [cw * .22, cw * .2, cw * .58], num_from=3)]
    else:
        S += [Paragraph(f"No new listings or removals in this {p.noun}.", st["small"])]
    S += [PageBreak()]

    # 9. longer-term view
    inc = r.inception
    S += [Paragraph("Longer-term view", st["h1"]),
          Paragraph(f"Since BirrN started recording the ticker on {inc['start']:%d %B %Y}, the ESX equal-weighted "
                    f"index has moved {A.fp(inc['ret'])}.", st["body"]), Spacer(1, 6), img(chart_inception(r)),
          Spacer(1, 10)]
    lt = [["Equity", "Counted from", "First price", f"Price at {r.days[-1]:%d %b %Y}", "Change"]]
    for s, (d0, a, b, ch) in sorted(inc["secs"].items(), key=lambda kv: -kv[1][3]):
        lt.append([s, f"{d0:%d %b %Y}", f"{a:,.2f}", f"{b:,.2f}", A.fp(ch)])
    S += [table(lt, [cw * w for w in (.2, .2, .2, .22, .18)], color_cols=(4,)), PageBreak()]

    # 10. methodology
    meth = [
        ("Source", "Prices are read from the public ticker on the Ethiopian Securities Exchange website (esx.et) "
                   "about every hour during trading (9:00 AM – 3:45 PM EAT) and stored with a timestamp."),
        ("Close", "The last recorded price of a day. Days whose close is identical to the previous day "
                  "(holidays, or days the ticker was not updated) are not counted as trading days."),
        ("Period return", f"Last close in the {p.noun} compared with the last close before it. New listings are "
                          "measured from their first traded price; the move from the listing reference price "
                          "to the first trade is reported separately as the debut."),
        ("ESX EW index", "Equal-weighted equity index: the average daily close-to-close change of all listed "
                         "equities, chained from 100. The ticker does not publish shares outstanding or traded "
                         "volume, so a market-capitalisation weighting is not possible. Treasury bills and the "
                         "interbank rate are excluded."),
        ("Volatility", "Standard deviation of daily returns × √250, in %. Shown when at least "
                       f"{A.MIN_OBS_VOL} daily returns exist."),
        ("Max drawdown", "Largest percentage fall from a running peak of daily closes."),
        ("Correlation", f"Pearson correlation of daily returns on common days (at least {A.MIN_OBS_CORR})."),
        ("Breadth", "Number of equities whose close rose (advancers) or fell (decliners) versus the previous "
                    "trading day."),
        ("Limitations", "No volume, turnover or market capitalisation data; a thin market means single trades can "
                        "move prices sharply; recording gaps reduce coverage (noted on the summary page)."),
    ]
    S += [Paragraph("Methodology &amp; notes", st["h1"])]
    for k, v in meth:
        S += [Paragraph(f"<b>{k}.</b> {v}", st["body"]), Spacer(1, 5)]
    S += [Spacer(1, 14), Paragraph("Disclaimer", st["h2"]),
          Paragraph("This report is produced automatically from publicly available exchange data for information "
                    "and education only. It describes past price movements and is not investment advice, a "
                    "recommendation or an offer to buy or sell any security. Past performance does not indicate "
                    "future results. Check figures against official ESX publications before relying on them.",
                    st["body"]),
          Spacer(1, 14), Paragraph(f"BirrN · {R.LINK} · {R.HANDLE}", st["small"])]

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    doc.build(S)
    return path


# ---- social card + caption ---------------------------------------------------------------------------
def build_card(r, path):
    p, ix, eq = r.period, r.index_stats, r.equities
    up = sum(s.ret > 0.005 for s in eq)
    down = sum(s.ret < -0.005 for s in eq)
    fig = R.new_canvas(f"ESX {p.title.lower()} report", f"{p.label} · {r.days[0]:%d %b} – {r.days[-1]:%d %b %Y}")
    R.tiles(fig, [("ESX EW index", A.fp(ix["ret"]), R.color(ix["ret"])), ("Equities up", str(up), UP),
                  ("Equities down", str(down), DOWN), ("Trading days", str(len(r.days)), INK)])
    lines = []
    if eq:
        lines += [("Best", f"{eq[0].sym} {A.fp(eq[0].ret)}"), ("Worst", f"{eq[-1].sym} {A.fp(eq[-1].ret)}")]
    vols = [s for s in eq if s.vol]
    if vols:
        v = max(vols, key=lambda s: s.vol)
        lines.append(("Most volatile", f"{v.sym} {v.vol:.0f}% ann."))
    if r.rate:
        lines.append((f"{r.rate['sym']} (interbank)", f"{r.rate['start']:.2f}% → {r.rate['end']:.2f}%"))
    facts_top = 0.085 + R.facts_height(lines)
    R.facts(fig, lines)
    line_h, line_bottom = 0.17, facts_top + 0.035
    n = len(r.index)
    step = max(1, n // 5)
    ticks = [(i, f"{r.index[i][0]:%d %b}") for i in range(0, n, step)]
    R.line_panel(fig, [0.1, line_bottom, 0.76, line_h], {"Index": [v for _, v in r.index]}, None,
                 "ESX equal-weighted index (start = 100)", lambda v, _: f"{v:.1f}", xpos=list(range(n)), xticks=ticks)
    bar_bottom = line_bottom + line_h + 0.07
    R.bar_panel(fig, [0.14, bar_bottom, 0.8, 0.73 - bar_bottom], [s.sym for s in eq], [s.ret for s in eq],
                f"Return over the {p.noun} by equity")
    R.footer(fig, " · full PDF report on Telegram")
    R.save_png(fig, path)
    return path


def captions(r):
    p, ix, eq = r.period, r.index_stats, r.equities
    up = sum(s.ret > 0.005 for s in eq)
    down = sum(s.ret < -0.005 for s in eq)
    head = [f"📘 ESX {p.title} Report · {p.label}", "",
            f"📊 ESX equal-weighted index: {A.fp(ix['ret'])}",
            f"🟢 {up} up · 🔴 {down} down · ⚪ {len(eq) - up - down} flat"]
    if eq:
        head += [f"🏆 Best: {eq[0].sym} {A.fp(eq[0].ret)}", f"📉 Worst: {eq[-1].sym} {A.fp(eq[-1].ret)}"]
    if r.rate:
        head.append(f"🏦 {r.rate['sym']}: {r.rate['start']:.2f}% → {r.rate['end']:.2f}%")
    tags = "#ESX #Ethiopia #EthiopianSecuritiesExchange #BirrN"
    full = "\n".join(head + ["", f"📄 Full report (PDF) attached · {R.LINK}", "",
                             "Informational only, not investment advice.", tags])
    short = "\n".join(head + ["", f"📄 Full PDF report: {R.LINK}", tags])
    return full, short


# ---- build / due / publish ---------------------------------------------------------------------------
def paths(p, out):
    base = os.path.join(out, FOLDERS[p.kind], p.key)
    return base + ".pdf", base + ".png", base + ".txt"


def build(snaps, p, out, today):
    r = A.compute(snaps, p)
    pdf, png, txt = paths(p, out)
    build_pdf(r, pdf, today)
    build_card(r, png)
    full, short = captions(r)
    with open(txt, "w", encoding="utf-8") as f:
        f.write(full + "\n")
    print(f"Saved {pdf}\n      {png}\n      {txt}")
    return r, pdf, png, full, short


def find_due(snaps, today, verbose=False):
    """The first period (month < quarter < half < year) that should go out today, or None."""
    import publish
    for k in ("month", "quarter", "half", "year"):
        p = A.last_completed(k, today)
        key = f"report:{p.key}"
        e = publish.entry(key)
        why = None
        if (today - p.end).days > DUE_WINDOW_DAYS:
            why = f"ended {(today - p.end).days} days ago (window {DUE_WINDOW_DAYS})"
        elif e.get("complete"):
            why = "already done"
        elif e.get("attempts", 0) >= MAX_ATTEMPTS:
            why = f"gave up after {MAX_ATTEMPTS} failed attempts (publish it manually)"
        else:
            try:
                cov = A.compute(snaps, p).coverage
            except ValueError:
                cov = 0
            if cov < MIN_COVERAGE:
                why = f"only {cov:.0%} of weekdays have data (needs {MIN_COVERAGE:.0%})"
        if verbose:
            print(f"  {p.key:<8} {'DUE' if not why else 'skip: ' + why}")
        if not why:
            return p
    return None


def do_publish(p, pdf, png, full, short):
    import publish
    key = f"report:{p.key}"
    publish.bump_attempts(key)
    return publish.publish(key, png, full, publish.targets_from_env("REPORT_TARGETS"), document=pdf,
                           title=f"ESX {p.title} Market Report – {p.label}", caption_x=short)


def main():
    ap = argparse.ArgumentParser(description="Build (and optionally post) ESX periodic market reports.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--period", help="2026-11 | 2026-Q4 | 2026-H1 | 2026")
    g.add_argument("--due", action="store_true", help="build the report that is due today, if any")
    g.add_argument("--list-due", action="store_true", help="only show what --due would do")
    ap.add_argument("--publish", action="store_true", help="post the report (see REPORT_TARGETS)")
    ap.add_argument("--force", action="store_true", help="with --period --publish: post again even if done")
    ap.add_argument("--today", help="YYYY-MM-DD, pretend today is this day (testing)")
    ap.add_argument("--csv", default="data/prices.csv")
    ap.add_argument("--out", default="reports")
    a = ap.parse_args()
    today = date.fromisoformat(a.today) if a.today else datetime.now(timezone.utc).astimezone(EAT).date()
    snaps = load_history(a.csv)

    if a.list_due:
        print(f"Reports due on {today}:")
        find_due(snaps, today, verbose=True)
        return
    if a.due:
        p = find_due(snaps, today, verbose=True)
        if not p:
            print("No report due today.")
            return
    else:
        try:
            p = A.parse_period(a.period)
        except ValueError as e:
            sys.exit(str(e))
        if p.end >= today and not a.publish:
            print(f"Note: {p.label} hasn't ended yet - building a to-date version.")
        if p.end >= today and a.publish:
            sys.exit(f"{p.label} hasn't ended yet - not publishing a partial report.")

    import publish
    try:
        r, pdf, png, full, short = build(snaps, p, a.out, today)
    except ValueError as e:
        sys.exit(f"Can't build {p.label}: {e}")

    autopublish = (os.environ.get("REPORTS_AUTOPUBLISH") or "true").strip().lower() not in ("false", "0", "no")
    if not a.publish:
        return
    if a.due and not autopublish:
        publish.set_fields(f"report:{p.key}", complete=True, review=True)
        print("REPORTS_AUTOPUBLISH is off: report built for review, not posted. Publish it with the "
              f"workflow's report mode (period {p.key}, publish ticked).")
        return
    if a.force:
        state = publish.load_state()
        state.pop(f"report:{p.key}", None)
        publish.save_state(state)
    try:
        do_publish(p, pdf, png, full, short)
    except Exception as e:  # noqa: BLE001
        import esx_bot
        sys.exit(f"❌ Couldn't post the {p.label} report: {esx_bot.redact(e)}")


if __name__ == "__main__":
    main()
