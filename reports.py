#!/usr/bin/env python3
"""
reports.py - monthly, quarterly, mid-year and annual ESX market reports, in two formats:

  Carousel   7 slides, 1080 x 1350 (midnight style) - posted as a Telegram album; also combined
             into <period>-carousel.pdf, which LinkedIn shows as a swipeable document post.
  Print PDF  10 A4 pages (navy guilloche cover, white pages) - the full report people download.

  python reports.py --period 2026-11              # build November 2026 (nothing posted)
  python reports.py --period 2026-Q4 --publish    # build Q4 2026 and post it (REPORT_TARGETS)
  python reports.py --due --publish               # what the pre-opening run does (see below)
  python reports.py --list-due --today 2027-01-04 # show what --due would do on a given day

Saved to reports/<monthly|quarterly|half-year|annual>/:
  <period>.pdf   <period>-carousel.pdf   <period>-slides/01.png ... 07.png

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
import os
import sys
from datetime import date, datetime, timezone

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402
from matplotlib.patches import FancyBboxPatch, Rectangle  # noqa: E402

import analytics as A  # noqa: E402
import design as D  # noqa: E402
import recap as R  # noqa: E402
from market import EAT, PRICES_CSV, REPORTS_DIR, load_history  # noqa: E402

DUE_WINDOW_DAYS = 10
MIN_COVERAGE = 0.6
MAX_ATTEMPTS = 3
FOLDERS = {"month": "monthly", "quarter": "quarterly", "half": "half-year", "year": "annual"}
A4 = (1240, 1754, 150)      # px, px, dpi -> 8.27 x 11.69 in
SLIDE = (1080, 1350, 100)
TAGS = "#ESX #Ethiopia #EthiopianSecuritiesExchange #BirrN"


# ---- words -----------------------------------------------------------------------------------------
def sig(v):
    return ("▲ " if v > 0.004 else "▼ " if v < -0.004 else "") + ("0.00%" if abs(v) < 0.005 else f"{abs(v):.2f}%")


def tone(st, v, tint=False):
    k = "up" if v > 0.004 else "down" if v < -0.004 else "flat"
    return st[k + ("_t" if tint else "")]


def short_label(p):
    return f"{p.start:%B}" if p.kind == "month" else p.label


class Facts:
    """Everything the pages need, worked out once from analytics.compute()."""

    def __init__(self, r):
        self.r, self.p, self.eq = r, r.period, r.equities
        base = r.base_day or r.days[0]
        self.levels = [(d, v) for d, v in r.inception["index"] if d >= base]
        self.l0, self.l1 = self.levels[0][1], self.levels[-1][1]
        self.base = self.levels[0][0]
        self.ret = r.index_stats["ret"]
        self.up = sum(s.ret > 0.005 for s in self.eq)
        self.down = sum(s.ret < -0.005 for s in self.eq)
        self.flat = len(self.eq) - self.up - self.down
        self.adv_days = sum(a > d for _, a, d, _ in r.breadth)
        self.dec_days = sum(d > a for _, a, d, _ in r.breadth)
        self.n = len(r.days)
        self.span = f"{r.days[0].day} {r.days[0]:%B} – {r.days[-1].day} {r.days[-1]:%B %Y}" \
            if r.days[0].year == r.days[-1].year else f"{r.days[0]:%d %B %Y} – {r.days[-1]:%d %B %Y}"
        self.when = short_label(self.p)

    # page takeaways: plain, factual sentences
    def t_index(self):
        verb = "rose" if self.ret > 0.005 else "fell" if self.ret < -0.005 else "was unchanged"
        s = (f"Listed equities {verb} {abs(self.ret):.2f}% on average in {self.when}" if verb != "was unchanged"
             else f"The average listed equity was unchanged in {self.when}")
        if self.dec_days > self.adv_days:
            s += f", though decliners led on {self.dec_days} of {self.n} days"
        elif self.adv_days > self.dec_days:
            s += f", with advancers leading on {self.adv_days} of {self.n} days"
        return s

    def t_perf(self):
        e, s = self.eq, f"{self.up} of {len(self.eq)} equities gained in {self.when}"
        if e and e[0].ret > 0.005:
            s += f"; {e[0].sym} led with {abs(e[0].ret):.2f}%"
        if e and e[-1].ret < -0.005:
            s += f", {e[-1].sym} lagged"
        return s

    def t_risk(self):
        vols = [s for s in self.eq if s.vol]
        dd = min(self.eq, key=lambda s: s.max_dd)
        hi = max(vols, key=lambda s: s.vol) if vols else None
        deep = dd.max_dd < -0.005
        if hi and deep and hi.sym == dd.sym:
            return f"{hi.sym} moved the most day to day and had the deepest fall from a peak ({abs(dd.max_dd):.2f}%)"
        a = f"{hi.sym} moved the most day to day" if hi else "Prices barely moved day to day"
        return a + (f"; {dd.sym} had the deepest fall from a peak ({abs(dd.max_dd):.2f}%)" if deep else "")

    def t_activity(self):
        act = sorted(self.eq, key=lambda s: -(s.up + s.down))
        if not act:
            return "No equity activity recorded"
        a, b = act[0], act[-1]
        na, nb = a.up + a.down, b.up + b.down
        first = f"{a.sym} changed price on " + (f"all {self.n} days" if na == self.n else f"{na} of {self.n} days")
        if nb == 0:
            return first + f"; {b.sym} did not change price at all"
        return first + f"; {b.sym} on only {nb}" if nb < na else first

    def t_gov(self):
        tb, rt = len(self.r.tbills), self.r.rate
        s = f"{tb} treasury bill{'s' * (tb != 1)} on the ticker"
        if rt:
            s += f"; the interbank rate ended at {rt['end']:.2f}%"
        return s

    def t_long(self):
        inc = self.r.inception
        v = inc["ret"]
        verb = "risen" if v > 0.005 else "fallen" if v < -0.005 else "held"
        return (f"Since {inc['start'].day} {inc['start']:%B %Y}, listed equities have {verb} {abs(v):.2f}% on average"
                if verb != "held" else f"Since {inc['start'].day} {inc['start']:%B %Y}, the average move is flat")


# ---- shared chart pieces ---------------------------------------------------------------------------
def _style(a, pg, grid="y"):
    for sp in a.spines.values():
        sp.set_visible(False)
    if grid:
        a.grid(axis=grid, color=pg.st["rule"], lw=1 * pg.fs)
    a.set_axisbelow(True)
    a.tick_params(length=0, labelsize=12 * pg.fs, colors=pg.st["ink2"])


def _dates(a, f):
    span = (f.r.days[-1] - f.r.days[0]).days
    if span <= 45:
        a.xaxis.set_major_locator(mdates.WeekdayLocator(byweekday=mdates.MO))
        a.xaxis.set_major_formatter(mdates.DateFormatter("%d %b"))
    else:
        a.xaxis.set_major_locator(mdates.MonthLocator())
        a.xaxis.set_major_formatter(mdates.DateFormatter("%b"))


def chart_index(pg, f, x, y, w, h):
    st, fs = pg.st, pg.fs
    a = pg.axes(x, y, w, h)
    xs = [d for d, _ in f.levels]
    ys = [(v / f.l0 - 1) * 100 for _, v in f.levels]  # cumulative average move, % since the start
    c = tone(st, ys[-1])
    a.plot(xs, ys, color=c, lw=2.6 * fs, zorder=3)
    a.fill_between(xs, ys, 0, color=c, alpha=0.12, lw=0)
    a.axhline(0, color=st["ref"], lw=1.1 * fs, ls=(0, (4, 3)))
    a.scatter([xs[-1]], [ys[-1]], s=70 * fs * fs, color=c, edgecolor=st["bg"], linewidth=2.5 * fs, zorder=4)
    a.annotate(sig(ys[-1]), (xs[-1], ys[-1]), xytext=(10, 0), textcoords="offset points", va="center",
               fontsize=15 * fs, weight="bold", color=st["ink"])
    a.annotate(f"{f.base.day} {f.base:%b} close", (xs[-1], 0), xytext=(-4, -16 * fs),
               textcoords="offset points", fontsize=11.5 * fs, color=st["ink2"], ha="right")
    _style(a, pg)
    _dates(a, f)
    a.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(4))
    a.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:+.1f}%" if abs(v) > 1e-9 else "0%"))
    return a


def chart_breadth(pg, f, x, y, w, h):
    st, fs = pg.st, pg.fs
    a = pg.axes(x, y, w, h)
    d = [b[0] for b in f.r.breadth]
    a.bar(d, [b[1] for b in f.r.breadth], color=st["up"], width=0.62)
    a.bar(d, [-b[2] for b in f.r.breadth], color=st["down"], width=0.62)
    a.axhline(0, color=st["ref"], lw=1 * fs)
    _style(a, pg)
    _dates(a, f)
    a.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(integer=True, nbins=4))
    a.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{abs(v):.0f}"))
    return a


def chart_line(pg, pts, x, y, w, h, fmt, step=False, shade=None, f=None, ref=None):
    st, fs = pg.st, pg.fs
    a = pg.axes(x, y, w, h)
    xs, ys = zip(*pts)
    (a.step if step else a.plot)(xs, ys, color=st["accent"], lw=2.2 * fs, **({"where": "post"} if step else {}))
    if ref is not None:
        a.axhline(ref, color=st["ref"], lw=1 * fs, ls=(0, (4, 3)))
    if shade:
        a.axvspan(shade[0], shade[1], color=st["accent"], alpha=0.08, lw=0)
    _style(a, pg)
    span = (xs[-1] - xs[0]).days
    a.xaxis.set_major_locator(mdates.MonthLocator() if span > 45 else mdates.WeekdayLocator(byweekday=mdates.MO))
    a.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y" if span > 200 else "%b" if span > 45 else "%d %b"))
    a.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(4))
    a.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(fmt))
    return a


def ranked(pg, rows, x, top, rh, zx, half, right_x, label_size=20, val_size=16, right_size=17):
    """Diverging ranked bars drawn on the page: rows = [(label, value %, right text)]."""
    st, ax = pg.st, pg.ax
    lim = max([abs(v) for _, v, _ in rows] + [0.01])
    ax.plot([zx, zx], [top, top + rh * len(rows)], color=st["rule"], lw=1.5 * pg.fs)
    for i, (lab, v, right) in enumerate(rows):
        cy = top + i * rh + rh / 2
        L = half * abs(v) / lim
        pg.t(x, cy, lab, label_size, st["ink"], "bold", va="center")
        if L > 1:
            ax.add_patch(FancyBboxPatch((zx if v > 0 else zx - L, cy - rh * 0.15), L, rh * 0.3,
                                        boxstyle=f"round,pad=0,rounding_size={rh * 0.07:.1f}", color=tone(st, v), lw=0))
        pg.t(zx + (L + 14 if v >= 0 else -L - 14), cy, sig(v), val_size, st["ink"],
             ha="left" if v >= 0 else "right", va="center")
        if right:
            pg.t(right_x, cy, right, right_size, st["ink2"], ha="right", va="center")


def plain_bars(pg, rows, x, top, rh, bx, bw, fmt, color, label_size=18):
    """Simple one-sided ranked bars: rows = [(label, value)]."""
    st, ax = pg.st, pg.ax
    lim = max([abs(v) for _, v in rows] + [1e-9])
    for i, (lab, v) in enumerate(rows):
        cy = top + i * rh + rh / 2
        L = bw * abs(v) / lim
        pg.t(x, cy, lab, label_size, st["ink"], "bold", va="center")
        if L > 1:
            ax.add_patch(FancyBboxPatch((bx, cy - rh * 0.16), L, rh * 0.32, boxstyle="round,pad=0,rounding_size=5",
                                        color=color, lw=0))
        pg.t(bx + L + 14, cy, fmt(v), 15, st["ink"], va="center")


def range_row(pg, s, cy, x0, x1, small=10.5):
    """Closing low-high track with the start (hollow) and end (filled) price."""
    st, ax, fs = pg.st, pg.ax, pg.fs
    lo, hi = min(s.low, s.start), max(s.high, s.start)
    span = (hi - lo) or 1
    fx = lambda v: x0 + (x1 - x0) * (v - lo) / span  # noqa: E731
    ax.plot([fx(s.low), fx(s.high)], [cy, cy], color=st["rule"], lw=8 * fs, solid_capstyle="round", zorder=1)
    ax.plot([fx(s.start)], [cy], marker="o", ms=10 * fs, mfc=st["bg"], mec=st["ref"], mew=2 * fs, zorder=2)
    ax.plot([fx(s.end)], [cy], marker="o", ms=11 * fs, color=tone(st, s.ret), zorder=3)
    pg.t(fx(s.low), cy + 30, f"{s.low:,.0f}", small, st["ink2"], ha="center")
    if fx(s.high) - fx(s.low) > 40:
        pg.t(fx(s.high), cy + 30, f"{s.high:,.0f}", small, st["ink2"], ha="center")


def range_legend(pg, x, y):
    st, ax, fs = pg.st, pg.ax, pg.fs
    ax.plot([x], [y], marker="o", ms=10 * fs, mfc=st["bg"], mec=st["ref"], mew=2 * fs)
    pg.t(x + 15, y + 5, "Start", 12, st["ink2"])
    ax.plot([x + 90], [y], marker="o", ms=11 * fs, color=st["ink2"])
    pg.t(x + 105, y + 5, "End", 12, st["ink2"])
    ax.plot([x + 160, x + 210], [y, y], color=st["rule"], lw=8 * fs, solid_capstyle="round")
    pg.t(x + 222, y + 5, "Closing Low–High", 12, st["ink2"])


# ---- A4 print report ---------------------------------------------------------------------------------
def _running(pg, f, n):
    st, ax = pg.st, pg.ax
    ax.add_patch(Rectangle((0, 0), pg.W, 70, color=st["band"]))
    D.braid(ax, -10, pg.W + 10, 58, 9, st["g_band"], n=14, periods=26, lw=0.6 * pg.fs, alpha=0.5)
    pg.t(80, 38, f"ESX {f.p.title} Market Report  ·  {f.p.label}", 13, "#ffffff", "bold")
    pg.t(pg.W - 80, 38, "BirrN", 13, "#c9d6f0", ha="right")
    ax.plot([80, pg.W - 80], [pg.H - 70, pg.H - 70], color=st["rule"], lw=1.2 * pg.fs)
    pg.t(80, pg.H - 38, "Source: ESX ticker  ·  Informational only, not investment advice", 11.5, st["ink2"])
    pg.t(pg.W - 80, pg.H - 38, f"{n}", 12, st["ink2"], ha="right")


def _title(pg, section, takeaway, y=170):
    pg.t(80, y, section, 17, pg.st["accent"], "bold")
    return pg.wrap(80, y + 60, takeaway, 32, pg.W - 160, pg.st["ink"], "bold", leading=1.3)


SECTIONS = ["Summary", "Average Move & Breadth", "Equity Performance", "Price Paths", "Risk",
            "Activity & Returns", "Rates & Government Securities", "Longer-Term View", "Methodology"]


def print_cover(f, logo, published):
    pg = D.Page(*A4[:2], D.LIGHT, dpi=A4[2])
    st, ax, W = pg.st, pg.ax, pg.W
    ax.add_patch(Rectangle((0, 0), W, 860, color=st["band"]))
    D.rosette(ax, 1000, 330, 470, st["g_band"], rings=40, m=20, lw=0.6 * pg.fs, alpha=0.25)
    D.lattice(ax, -20, W + 20, 790, 870, st["g_band"], alpha=0.45, lw=0.6 * pg.fs)
    pg.logo(110, 120, 52, logo)
    pg.t(80, 380, f"ESX {f.p.title}", 58, "#ffffff", "bold")
    pg.t(80, 460, "Market Report", 58, "#ffffff", "bold")
    pg.t(80, 530, f.p.label, 28, st["band_ink2"])
    pg.t(80, 580, f"{f.span}  ·  {f.n} Trading Days", 16, st["band_ink2"])
    tw = (W - 160 - 3 * 24) / 4
    e = f.eq
    for i, (lab, val, col, sub) in enumerate([
            ("Average Move", sig(f.ret), tone(st, f.ret), None),
            ("Equities Up / Down", f"{f.up} / {f.down}", None, None),
            ("Best", e[0].sym if e else "–", None, sig(e[0].ret) if e else None),
            ("Worst", e[-1].sym if e else "–", None, sig(e[-1].ret) if e else None)]):
        pg.tile(80 + i * (tw + 24), 940, tw, 140, lab, val, col, sub)
    pg.t(80, 1150, "In This Report", 18, st["accent"], "bold")
    for i, it in enumerate(SECTIONS):
        col, row = i % 2, i // 2
        x, y = 80 + col * 540, 1200 + row * 52
        pg.t(x, y, f"{i + 2}", 15, st["ink2"])
        pg.t(x + 40, y, it, 16, st["ink"])
        ax.plot([x, x + 500], [y + 18, y + 18], color=st["rule"], lw=1 * pg.fs)
    D.braid(ax, -10, W + 10, 1500, 10, st["g_body"], n=14, periods=28, lw=0.6 * pg.fs, alpha=0.35)
    pg.t(80, 1600, f"Published {published.day} {published:%B %Y}  ·  BirrN", 13, st["ink2"])
    pg.t(80, 1630, "Source: ESX ticker  ·  Not investment advice", 12, st["ink2"])
    pg.qrs(W - 80, 1560, 104)
    return pg


def print_summary(f):
    pg = D.Page(*A4[:2], D.LIGHT, dpi=A4[2])
    st, r = pg.st, f.r
    _running(pg, f, 2)
    y = _title(pg, "Summary", f"{f.when} at a Glance")
    if r.partial or r.coverage < 0.9:
        pg.ax.add_patch(FancyBboxPatch((80, y + 10), pg.W - 160, 74, boxstyle="round,pad=0,rounding_size=12",
                                       color="#fff6e5", lw=0))
        note = f"Data coverage: {f.n} trading days with data" + \
               (f"; recording started on {r.data_start.day} {r.data_start:%B %Y}." if r.partial else ".")
        pg.t(104, y + 55, note, 14, st["ink"])
        y += 100
    y += 40
    for s in r.narrative:
        pg.t(84, y, "•", 15, st["accent"], "bold")
        y = pg.wrap(110, y, s, 15, pg.W - 200, st["ink"]) + 14
    y += 30
    pg.t(80, y, "Key Figures", 18, st["accent"], "bold")
    ix = r.index_stats
    kf = [("Trading days with data", f"{f.n}"),
          (f"Average move in the {f.p.noun}", sig(f.ret)),
          (f"Previous {f.p.noun}", sig(r.prev_index_ret) if r.prev_index_ret is not None else "n/a"),
          (f"Since {r.inception['start'].day} {r.inception['start']:%b %Y}", sig(r.inception["ret"])),
          ("Days the average rose / fell", f"{ix['up']} / {ix['down']}"),
          ("Equities up / flat / down", f"{f.up} / {f.flat} / {f.down}"),
          ("Interbank rate at end", f"{r.rate['end']:.2f}%" if r.rate else "n/a"),
          ("Treasury bills on the ticker", f"{len(r.tbills)}")]
    y += 20
    for i, (k, v) in enumerate(kf):
        col, row = i % 2, i // 2
        x, yy = 80 + col * 550, y + 30 + row * 56
        pg.t(x, yy, k, 14, st["ink2"])
        c = tone(st, 1 if v.startswith("▲") else -1 if v.startswith("▼") else 0) if v[0] in "▲▼" else st["ink"]
        pg.t(x + 520, yy, v, 16, c, "bold", ha="right")
        pg.ax.plot([x, x + 520], [yy + 18, yy + 18], color=st["rule"], lw=1 * pg.fs)
    return pg


def print_index(f):
    pg = D.Page(*A4[:2], D.LIGHT, dpi=A4[2])
    st, r = pg.st, f.r
    _running(pg, f, 3)
    y = _title(pg, "Average Move & Breadth", f.t_index())
    tw = (pg.W - 160 - 2 * 24) / 3
    b, w = r.index_stats["best"], r.index_stats["worst"]
    pg.tile(80, y + 10, tw, 140, f"Average Move, {f.when}", sig(f.ret), tone(st, f.ret),
            f"since the {f.base.day} {f.base:%b} close")
    if b:
        pg.tile(80 + tw + 24, y + 10, tw, 140, "Best Day", sig(b[1]), tone(st, b[1]), f"{b[0]:%A %d %B}")
    if w:
        pg.tile(80 + 2 * (tw + 24), y + 10, tw, 140, "Worst Day", sig(w[1]), tone(st, w[1]), f"{w[0]:%A %d %B}")
    y += 220
    pg.t(80, y, "Cumulative Average Move of Listed Equities (%)", 17, st["ink"], "bold")
    pg.t(80, y + 28, "Equal-weighted, BirrN calculation (ESX publishes no index)  ·  Dashed: start of period", 12.5,
         st["ink2"])
    chart_index(pg, f, 110, y + 60, pg.W - 260, 440)
    y += 590
    pg.t(80, y, "Advancing vs Declining Equities, Each Day", 17, st["ink"], "bold")
    pg.t(80, y + 28, f"Up bars: advancers  ·  Down bars: decliners  ·  Advancers led on {f.adv_days} days, "
         f"decliners on {f.dec_days}", 12.5, st["ink2"])
    chart_breadth(pg, f, 110, y + 60, pg.W - 220, pg.H - 150 - (y + 60))
    return pg


def print_performance(f):
    pg = D.Page(*A4[:2], D.LIGHT, dpi=A4[2])
    st, ax = pg.st, pg.ax
    _running(pg, f, 4)
    y = _title(pg, "Equity Performance", f.t_perf())
    b = f.base
    cols = [("Equity", 80, "left"), (f"{b.day} {b:%b} (ETB)", 390, "right"),
            (f"{f.r.days[-1].day} {f.r.days[-1]:%b} (ETB)", 560, "right"), ("Change", 720, "right"),
            (f"Closing Range in the {f.p.noun.title()} (ETB)", 770, "left")]
    top = y + 30
    for lab, x, ha in cols:
        pg.t(x, top, lab, 13, st["ink2"], ha=ha)
    ax.plot([80, pg.W - 80], [top + 16, top + 16], color=st["ink"], lw=1.2 * pg.fs)
    rh = min(96, (pg.H - 260 - top) / max(1, len(f.eq)))
    for i, s in enumerate(f.eq):
        yy = top + 16 + i * rh
        if i % 2 == 0:
            ax.add_patch(Rectangle((70, yy), pg.W - 140, rh, color=st["row"], lw=0, zorder=0))
        cy = yy + rh / 2
        pg.t(80, cy, s.sym + (" *" if s.new else ""), 20, st["ink"], "bold", va="center")
        pg.t(390, cy, f"{s.start:,.2f}", 18, st["ink2"], ha="right", va="center")
        pg.t(560, cy, f"{s.end:,.2f}", 18, st["ink"], ha="right", va="center")
        ax.add_patch(FancyBboxPatch((598, cy - 19), 124, 38, boxstyle="round,pad=0,rounding_size=19",
                                    color=tone(st, s.ret, True), lw=0))
        pg.t(660, cy + 1, sig(s.ret), 14.5, tone(st, s.ret), "bold", ha="center", va="center")
        range_row(pg, s, cy, 790, pg.W - 120)
    yy = top + 16 + len(f.eq) * rh + 40
    range_legend(pg, 800, yy)
    news = [s for s in f.eq if s.new and s.debut and s.debut["first_trade"]]
    if news:
        s = news[0]
        pg.t(80, yy + 5, f"* New listing: measured from its first trade (ETB {s.debut['price']:,.0f} on "
             f"{s.debut['first_trade'].day} {s.debut['first_trade']:%b}).", 12, st["ink2"])
    return pg


def print_paths(f):
    pg = D.Page(*A4[:2], D.LIGHT, dpi=A4[2])
    st = pg.st
    _running(pg, f, 5)
    y = _title(pg, "Price Paths", f"Daily closing price of each listed equity through {f.when}, in ETB")
    eq = sorted(f.eq, key=lambda s: s.sym)
    rows = -(-len(eq) // 2)
    cw, gap = (pg.W - 160 - 60) / 2, 60
    ch = min(300, (pg.H - 160 - (y + 30)) / max(1, rows))
    for i, s in enumerate(eq):
        x = 80 + (i % 2) * (cw + gap)
        yy = y + 30 + (i // 2) * ch
        pg.t(x, yy + 26, s.sym, 18, st["ink"], "bold")
        pg.t(x + cw, yy + 26, f"{s.end:,.2f}  {sig(s.ret)}", 15, tone(st, s.ret), "bold", ha="right")
        a = pg.axes(x + 50, yy + 50, cw - 50, ch - 110)
        xs, ys = zip(*s.series)
        c = tone(st, s.ret)
        a.plot(xs, ys, color=c, lw=2 * pg.fs)
        a.fill_between(xs, ys, min(ys), color=c, alpha=0.10, lw=0)
        a.axhline(s.start, color=st["ref"], lw=1 * pg.fs, ls=(0, (4, 3)))
        span = max(ys) - min(ys)
        dec = 0 if span >= 20 else 1 if span >= 2 else 2
        a.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(3))
        a.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _, d=dec: f"{v:,.{d}f}"))
        if span == 0:
            a.set_ylim(ys[0] * 0.98, ys[0] * 1.02)
        _style(a, pg)
        a.tick_params(labelsize=10.5 * pg.fs)
        _dates(a, f)
    pg.t(80, pg.H - 100, "Dashed line: price at the start of the period. Each chart has its own price scale.", 12,
         st["ink2"])
    return pg


def print_risk(f):
    pg = D.Page(*A4[:2], D.LIGHT, dpi=A4[2])
    st = pg.st
    _running(pg, f, 6)
    y = _title(pg, "Risk", f.t_risk())
    pg.t(80, y + 20, "How much prices moved day to day (annualised volatility) and the largest fall from a "
         "previous high (maximum drawdown).", 13, st["ink2"])
    vols = sorted([s for s in f.eq if s.vol is not None], key=lambda s: -s.vol)
    top = y + 90
    pg.t(80, top, "Day-to-Day Volatility (Annualised)", 17, st["ink"], "bold")
    rh = min(58, 560 / max(1, len(f.eq)))
    plain_bars(pg, [(s.sym, s.vol) for s in vols], 80, top + 20, rh, 260, 700, lambda v: f"{v:.1f}%", st["accent"])
    top2 = top + 40 + rh * max(1, len(vols)) + 50
    pg.t(80, top2, "Largest Fall from a Peak (Maximum Drawdown)", 17, st["ink"], "bold")
    dds = sorted(f.eq, key=lambda s: s.max_dd)
    plain_bars(pg, [(s.sym, abs(s.max_dd)) for s in dds], 80, top2 + 20, rh, 260, 700, lambda v: f"−{v:.2f}%"
               if v > 0.004 else "0.00%", st["down"])
    pg.t(80, pg.H - 100, "On a young, thinly traded market a few trades can drive both measures.", 12, st["ink2"])
    return pg


def print_activity(f):
    pg = D.Page(*A4[:2], D.LIGHT, dpi=A4[2])
    st, ax = pg.st, pg.ax
    _running(pg, f, 7)
    y = _title(pg, "Activity & Returns", f.t_activity())
    top = y + 40
    pg.t(80, top, "Days with a Price Change", 17, st["ink"], "bold")
    act = sorted(f.eq, key=lambda s: -(s.up + s.down))
    rh = min(52, 470 / max(1, len(act)))
    plain_bars(pg, [(s.sym, s.up + s.down) for s in act], 80, top + 20, rh, 260, 700,
               lambda v: f"{v:.0f} of {f.n}", st["accent"])
    sub = f.r.sub
    top2 = top + 40 + rh * len(act) + 60
    if sub:
        labels, table, idx = sub
        unit = "Week" if f.p.kind == "month" else "Month"
        pg.t(80, top2, f"Returns by {unit}", 17, st["ink"], "bold")
        names = ["Average"] + list(table)
        data = [idx] + [table[s] for s in table]
        n = len(labels)
        x0, cw = 300, (pg.W - 80 - 300) / n
        rr = min(48, (pg.H - 160 - top2 - 70) / (len(names) + 1))
        for j, lab in enumerate(labels):
            pg.t(x0 + j * cw + cw / 2, top2 + 46, lab, 12, st["ink2"], ha="center")
        lim = max([abs(v) for row in data for v in row if v is not None] + [0.5])
        for i, (nm, row) in enumerate(zip(names, data)):
            cy = top2 + 60 + (i + 0.5) * rr
            pg.t(80, cy, nm, 15, st["ink"], "bold" if i else "bold", va="center")
            for j, v in enumerate(row):
                if v is not None:
                    a = min(1, abs(v) / lim)
                    ax.add_patch(FancyBboxPatch((x0 + j * cw + 4, cy - rr / 2 + 3), cw - 8, rr - 6,
                                                boxstyle="round,pad=0,rounding_size=6",
                                                color=tone(st, v) if abs(v) >= 0.005 else st["flat_t"],
                                                alpha=0.15 + 0.55 * a if abs(v) >= 0.005 else 1, lw=0))
                pg.t(x0 + j * cw + cw / 2, cy, "–" if v is None else sig(v), 12.5, st["ink"], ha="center",
                     va="center")
    return pg


def print_gov(f):
    pg = D.Page(*A4[:2], D.LIGHT, dpi=A4[2])
    st, ax, r = pg.st, pg.ax, f.r
    _running(pg, f, 8)
    y = _title(pg, "Rates & Government Securities", f.t_gov())
    if r.rate:
        rt = r.rate
        pg.t(80, y + 30, f"Interbank Rate ({rt['sym']}), Daily Close", 17, st["ink"], "bold")
        pg.t(80, y + 58, f"From {rt['start']:.2f}% to {rt['end']:.2f}%  ·  average {rt['avg']:.2f}%  ·  range "
             f"{rt['low']:.2f}%–{rt['high']:.2f}%", 13, st["ink2"])
        chart_line(pg, rt["series"], 110, y + 90, pg.W - 220, 380, lambda v, _: f"{v:.1f}%", step=True)
        y += 540
    pg.t(80, y, "Treasury Bills on the Ticker", 17, st["ink"], "bold")
    cols = [("Bill", 80, "left"), ("Tenor", 470, "right"), ("Matures", 680, "right"),
            ("Days Left", 840, "right"), ("Last Price (ETB)", 1160, "right")]
    top = y + 40
    for lab, x, ha in cols:
        pg.t(x, top, lab, 13, st["ink2"], ha=ha)
    ax.plot([80, pg.W - 80], [top + 14, top + 14], color=st["ink"], lw=1.2 * pg.fs)
    end = r.days[-1]
    for i, tb in enumerate(r.tbills[:10]):
        cy = top + 14 + (i + 0.5) * 50
        if i % 2 == 0:
            ax.add_patch(Rectangle((70, cy - 25), pg.W - 140, 50, color=st["row"], lw=0, zorder=0))
        left = (tb["maturity"] - end).days if tb["maturity"] else None
        pg.t(80, cy, tb["sym"], 15, st["ink"], "bold", va="center")
        pg.t(470, cy, f"{tb['tenor']} days" if tb["tenor"] else "–", 15, st["ink"], ha="right", va="center")
        pg.t(680, cy, f"{tb['maturity']:%d %b %Y}" if tb["maturity"] else "–", 15, st["ink"], ha="right", va="center")
        pg.t(840, cy, "matured" if left is not None and left < 0 else (str(left) if left is not None else "–"), 15,
             st["ink"], ha="right", va="center")
        pg.t(1160, cy, f"{tb['price']:,.2f}", 15, st["ink"], ha="right", va="center")
    if not r.tbills:
        pg.t(80, top + 50, "None recorded in this period.", 14, st["ink2"])
    yy = top + 14 + max(1, min(10, len(r.tbills))) * 50 + 60
    pg.t(80, yy, "Listings", 17, st["ink"], "bold")
    events = []
    for s in f.eq:
        if s.new and s.debut:
            d = s.debut
            events.append(f"{s.sym}: listed {d['listed'].day} {d['listed']:%b} at ETB {d['ref']:,.2f}" +
                          (f"; first traded {d['first_trade'].day} {d['first_trade']:%b} at ETB {d['price']:,.2f} "
                           f"({sig(d['ret'])})" if d["first_trade"] else "; not yet traded"))
    events += [f"{s}: new on the ticker (treasury bill)" for s in r.new_listings if s.startswith("TBL")]
    events += [f"{s}: left the ticker" for s in r.exits]
    for i, e in enumerate(events[:6] or [f"No new listings or removals in this {f.p.noun}."]):
        pg.t(80, yy + 40 + i * 34, e, 14, st["ink"] if events else st["ink2"])
    pg.t(80, pg.H - 100, "Yields are not shown until ESX's T-bill price convention is confirmed.", 12, st["ink2"])
    return pg


def print_long(f):
    pg = D.Page(*A4[:2], D.LIGHT, dpi=A4[2])
    st, ax, r = pg.st, pg.ax, f.r
    _running(pg, f, 9)
    y = _title(pg, "Longer-Term View", f.t_long())
    inc = r.inception
    pg.t(80, y + 30, f"Cumulative Average Move since {inc['start'].day} {inc['start']:%B %Y} (%)", 17, st["ink"],
         "bold")
    pg.t(80, y + 58, f"Shaded: {f.p.label}  ·  Equal-weighted, BirrN calculation", 13, st["ink2"])
    chart_line(pg, [(d, v - 100) for d, v in inc["index"]], 110, y + 90, pg.W - 220, 420,
               lambda v, _: f"{v:+.1f}%" if abs(v) > 1e-9 else "0%", shade=(r.days[0], r.days[-1]), ref=0)
    top = y + 600
    cols = [("Equity", 80, "left"), ("Counted From", 470, "right"), ("First Price (ETB)", 720, "right"),
            (f"{r.days[-1].day} {r.days[-1]:%b} (ETB)", 950, "right"), ("Change", 1160, "right")]
    for lab, x, ha in cols:
        pg.t(x, top, lab, 13, st["ink2"], ha=ha)
    ax.plot([80, pg.W - 80], [top + 14, top + 14], color=st["ink"], lw=1.2 * pg.fs)
    for i, (s, (d0, a0, b0, ch)) in enumerate(sorted(inc["secs"].items(), key=lambda kv: -kv[1][3])):
        cy = top + 14 + (i + 0.5) * 52
        if i % 2 == 0:
            ax.add_patch(Rectangle((70, cy - 26), pg.W - 140, 52, color=st["row"], lw=0, zorder=0))
        pg.t(80, cy, s, 15, st["ink"], "bold", va="center")
        pg.t(470, cy, f"{d0:%d %b %Y}", 15, st["ink"], ha="right", va="center")
        pg.t(720, cy, f"{a0:,.2f}", 15, st["ink2"], ha="right", va="center")
        pg.t(950, cy, f"{b0:,.2f}", 15, st["ink"], ha="right", va="center")
        pg.t(1160, cy, sig(ch), 15, tone(st, ch), "bold", ha="right", va="center")
    return pg


def print_method(f):
    pg = D.Page(*A4[:2], D.LIGHT, dpi=A4[2])
    st = pg.st
    _running(pg, f, 10)
    pg.t(80, 170, "Methodology", 17, st["accent"], "bold")
    pg.t(80, 230, "How the numbers are made", 32, st["ink"], "bold")
    items = [
        ("Source", "Prices are read from the public ticker on the Ethiopian Securities Exchange website about every "
                   "hour during trading (9:00 AM – 3:45 PM EAT) and stored with a timestamp."),
        ("Close", "The last recorded price of a day. Days whose close is identical to the previous day (holidays, "
                  "or days the ticker was not updated) are not counted as trading days."),
        ("Average move", "BirrN's own calculation, not an ESX index (ESX does not publish one): the average daily "
                         "close-to-close change of all listed equities, each weighted equally and compounded over "
                         "the period. Shares outstanding and volume are not on the ticker, so market-cap weighting "
                         "is not possible. Treasury bills and the interbank rate are excluded."),
        ("Period change", "Last close in the period against the last close before it. New listings count from "
                          "their first traded price; the move from the listing reference price is reported as "
                          "the debut."),
        ("Volatility", f"Standard deviation of daily returns × √250, in %, shown with at least {A.MIN_OBS_VOL} "
                       "daily returns."),
        ("Maximum drawdown", "Largest percentage fall from a running peak of daily closes."),
        ("Breadth", "Equities whose close rose (advancers) or fell (decliners) against the previous trading day."),
        ("Limitations", "No volume, turnover or market value data; in a thin market single trades can move prices "
                        "sharply; recording gaps reduce coverage (noted on the summary page)."),
    ]
    y = 310
    for k, v in items:
        pg.t(80, y, k, 16, st["ink"], "bold")
        y = pg.wrap(330, y, v, 14, pg.W - 410, st["ink"]) + 22
    y += 30
    pg.t(80, y, "Disclaimer", 18, st["accent"], "bold")
    pg.wrap(80, y + 44, "This report is produced automatically from publicly available exchange data for "
            "information and education only. It describes past price movements and is not investment advice, a "
            "recommendation or an offer to buy or sell any security. Past performance does not indicate future "
            "results. Check figures against official ESX publications before relying on them.", 14,
            pg.W - 160, st["ink"])
    pg.qrs(pg.W - 80, pg.H - 300, 104)
    pg.t(80, pg.H - 220, "BirrN", 24, st["ink"], "bold")
    pg.t(80, pg.H - 186, "ESX market data, every trading day", 14, st["ink2"])
    return pg


def build_print(f, path, logo, published):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    makers = [lambda: print_cover(f, logo, published), lambda: print_summary(f), lambda: print_index(f),
              lambda: print_performance(f), lambda: print_paths(f), lambda: print_risk(f),
              lambda: print_activity(f), lambda: print_gov(f), lambda: print_long(f), lambda: print_method(f)]
    with PdfPages(path, metadata={"Title": f"ESX {f.p.title} Market Report – {f.p.label}", "Author": "BirrN",
                                  "Subject": "Ethiopian Securities Exchange", "Creator": "BirrN ESX bot",
                                  "CreationDate": None}) as pdf:
        for make in makers:
            pg = make()
            pdf.savefig(pg.fig, dpi=200, facecolor=pg.st["bg"])
            pg.close()
    return path


# ---- carousel (midnight slides) ------------------------------------------------------------------------
N_SLIDES = 7


def _slide(f, n, section=None, takeaway=None):
    pg = D.Page(*SLIDE[:2], D.THEME, dpi=SLIDE[2])
    st, ax = pg.st, pg.ax
    if n > 1:
        D.braid(ax, -10, 1090, 70, 10, st["g_band"], n=14, periods=24, lw=0.6, alpha=0.45)
        D.braid(ax, -10, 1090, 1180, 10, st["g_body"], n=14, periods=24, lw=0.6, alpha=0.35)
        pg.t(64, 1262, f"BirrN  ·  ESX {f.p.title} Report, {f.p.label}", 14, st["ink2"])
        pg.t(1016, 1262, f"{n} / {N_SLIDES}", 14, st["ink2"], ha="right")
    if section:
        pg.t(64, 160, section, 18, st["band_ink2"], "bold")
    y = 225
    if takeaway:
        y = pg.wrap(64, 225, takeaway, 36, 952, st["ink"], "bold", leading=1.25)
    return pg, y


def slide_cover(f, logo):
    pg, _ = _slide(f, 1)
    st, ax = pg.st, pg.ax
    D.rosette(ax, 540, 560, 470, st["g_band"], rings=44, m=24, alpha=0.20)
    D.lattice(ax, -20, 1100, 1060, 1130, st["g_band"], alpha=0.38)
    pg.logo(540, 150, 58, logo)
    pg.t(540, 330, f"ESX {f.p.title} Report", 34, st["band_ink2"], ha="center")
    pg.t(540, 420, f.p.label, 56, st["ink"], "bold", ha="center")
    pg.t(540, 560, "Average Move of Listed Equities", 18, st["ink2"], ha="center")
    pg.t(540, 680, sig(f.ret), 96, tone(st, f.ret), "bold", ha="center")
    pg.t(540, 760, f"in the {f.p.noun}", 30, st["ink2"], ha="center")
    pg.t(540, 860, f"▲ {f.up} Up   ·   {f.flat} Flat   ·   ▼ {f.down} Down", 22, st["ink"], ha="center")
    pg.t(540, 920, "Swipe for the full review  →", 17, st["ink2"], ha="center")
    pg.t(64, 1220, "BirrN", 24, st["ink"], "bold")
    pg.t(64, 1258, "Source: ESX ticker  ·  Not investment advice", 12.5, st["ink2"])
    pg.qrs(1016, 1170, 100, gap=24)
    return pg


def slide_glance(f):
    pg, y = _slide(f, 2, "At a Glance", f"{f.p.label} in four numbers")
    st, r = pg.st, f.r
    tw, th = (952 - 24) / 2, 170
    e = f.eq
    tiles = [("Average Move", sig(f.ret), tone(st, f.ret), "equal-weighted"),
             ("Equities Up / Flat / Down", f"{f.up} / {f.flat} / {f.down}", None, None),
             ("Best Performer", e[0].sym if e else "–", None, sig(e[0].ret) if e else None),
             ("Interbank Rate", f"{r.rate['end']:.2f}%" if r.rate else "n/a", None,
              f"range {r.rate['low']:.2f}–{r.rate['high']:.2f}%" if r.rate else None)]
    for i, (lab, val, col, sub) in enumerate(tiles):
        pg.tile(64 + (i % 2) * (tw + 24), y + 20 + (i // 2) * (th + 24), tw, th, lab, val, col, sub, size=34)
    yy = y + 20 + 2 * (th + 24) + 40
    for s in r.narrative[1:4]:
        pg.t(68, yy, "•", 17, st["band_ink2"], "bold")
        yy = pg.wrap(96, yy, s, 17, 920, st["ink"]) + 16
    return pg


def slide_index(f):
    pg, y = _slide(f, 3, "Average Move", f.t_index())
    st, r = pg.st, f.r
    chart_index(pg, f, 110, y + 30, 820, 850 - (y + 30))
    b, w = r.index_stats["best"], r.index_stats["worst"]
    tw = (952 - 24) / 2
    if b:
        pg.tile(64, 900, tw, 150, "Best Day", sig(b[1]), tone(st, b[1]), f"{b[0]:%A %d %B}")
    if w:
        pg.tile(64 + tw + 24, 900, tw, 150, "Worst Day", sig(w[1]), tone(st, w[1]), f"{w[0]:%A %d %B}")
    return pg


def slide_movers(f):
    e = f.eq
    lead = e[0] if e and abs(e[0].ret) >= abs(e[-1].ret) else e[-1]
    verb = "rose" if lead.ret > 0 else "fell"
    pg, y = _slide(f, 4, "Top Movers", f"{lead.sym} {verb} {abs(lead.ret):.2f}% to ETB {lead.end:,.2f}, "
                                       f"the {f.p.noun}'s biggest move")
    st = pg.st
    top = y + 60
    pg.t(64, top - 16, f"Change in the {f.p.noun.title()}", 13, st["ink2"])
    pg.t(1016, top - 16, f"{f.r.days[-1].day} {f.r.days[-1]:%b} Close (ETB)", 13, st["ink2"], ha="right")
    rh = min(82, (1100 - top) / max(1, len(e)))
    ranked(pg, [(s.sym, s.ret, f"{s.end:,.2f}") for s in e], 64, top, rh, 500, 200, 1016)
    news = [s for s in e if s.new and s.debut and s.debut["first_trade"]]
    if news:
        s = news[0]
        pg.t(64, 1130, f"{s.sym} is counted from its first trade on {s.debut['first_trade'].day} "
             f"{s.debut['first_trade']:%b} (ETB {s.debut['price']:,.0f}).", 14, st["ink2"])
    return pg


def slide_board(f):
    pg, y = _slide(f, 5, "Price Board", f"Where each equity started and ended the {f.p.noun}")
    st, ax = pg.st, pg.ax
    top = y + 50
    b = f.base
    pg.t(64, top, "Equity", 13, st["ink2"])
    pg.t(400, top, f"{b.day} {b:%b} → {f.r.days[-1].day} {f.r.days[-1]:%b} (ETB)", 13, st["ink2"], ha="right")
    pg.t(450, top, "Closing Range", 13, st["ink2"])
    rh = min(90, (1080 - top) / max(1, len(f.eq)))
    for i, s in enumerate(f.eq):
        yy = top + 16 + i * rh
        if i % 2 == 0:
            ax.add_patch(FancyBboxPatch((44, yy + 3), 992, rh - 6, boxstyle="round,pad=0,rounding_size=14",
                                        color=st["row"], lw=0, zorder=0.5))
        cy = yy + rh / 2 - 6
        pg.t(64, cy, s.sym, 19, st["ink"], "bold", va="center")
        pg.t(400, cy - 12, f"{s.end:,.2f}", 18, st["ink"], "bold", ha="right", va="center")
        pg.t(400, cy + 16, f"from {s.start:,.2f}  {sig(s.ret)}", 12.5, tone(st, s.ret), ha="right", va="center")
        range_row(pg, s, cy, 470, 1000, small=10.5)
    range_legend(pg, 470, top + 16 + len(f.eq) * rh + 30)
    return pg


def slide_gov(f):
    pg, y = _slide(f, 6, "Rates & T-Bills", f.t_gov()[0].upper() + f.t_gov()[1:])
    st, r = pg.st, f.r
    yy = y + 30
    if r.rate:
        rt = r.rate
        pg.t(64, yy, f"Interbank Rate ({rt['sym']})  ·  {rt['start']:.2f}% → {rt['end']:.2f}%", 17, st["ink"], "bold")
        chart_line(pg, rt["series"], 110, yy + 20, 820, 330, lambda v, _: f"{v:.0f}%", step=True)
        yy += 420
    pg.t(64, yy, "Treasury Bills", 17, st["ink"], "bold")
    end = r.days[-1]
    for i, tb in enumerate(r.tbills[:6]):
        cy = yy + 50 + i * 54
        left = (tb["maturity"] - end).days if tb["maturity"] else None
        pg.t(64, cy, tb["sym"], 16, st["ink"], "bold")
        pg.t(470, cy, f"{tb['tenor']}-day" if tb["tenor"] else "", 15, st["ink2"])
        pg.t(640, cy, f"matures {tb['maturity']:%d %b %Y}" if tb["maturity"] else "", 15, st["ink2"])
        pg.t(1016, cy, "matured" if left is not None and left < 0 else f"{left} days left" if left is not None else "",
             15, st["ink"], ha="right")
    if not r.tbills:
        pg.t(64, yy + 50, "None on the ticker in this period.", 15, st["ink2"])
    return pg


def slide_end(f, logo):
    pg, _ = _slide(f, 7)
    st, ax = pg.st, pg.ax
    D.rosette(ax, 540, 520, 420, st["g_band"], rings=40, m=22, alpha=0.18)
    pg.logo(540, 300, 70, logo)
    pg.t(540, 500, "Read the Full Report", 44, st["ink"], "bold", ha="center")
    pg.t(540, 560, "10 pages: every equity, breadth, risk, rates and T-bills", 18, st["ink2"], ha="center")
    pg.t(540, 600, "PDF on our Telegram channel", 18, st["ink2"], ha="center")
    pg.qr(D.TELEGRAM_URL, 540 - 180 - 20, 680, 180, "Telegram")
    pg.qr(D.LINKEDIN_URL, 540 + 20, 680, 180, "LinkedIn")
    pg.wrap(64, 1020, "Produced automatically from the public ESX ticker for information only. Not investment "
            "advice; past performance does not indicate future results.", 13, 952, st["ink2"])
    return pg


def build_carousel(f, folder, pdf_path, logo):
    os.makedirs(folder, exist_ok=True)
    makers = [lambda: slide_cover(f, logo), lambda: slide_glance(f), lambda: slide_index(f),
              lambda: slide_movers(f), lambda: slide_board(f), lambda: slide_gov(f), lambda: slide_end(f, logo)]
    pngs = []
    with PdfPages(pdf_path, metadata={"Title": f"ESX {f.p.title} Report – {f.p.label}", "Author": "BirrN",
                                      "CreationDate": None}) as pdf:
        for i, make in enumerate(makers, 1):
            pg = make()
            pdf.savefig(pg.fig, dpi=150, facecolor=pg.st["bg"])
            path = os.path.join(folder, f"{i:02d}.png")
            R.save_png(pg.fig, path)  # also closes the figure
            pngs.append(path)
    return pngs


# ---- captions -------------------------------------------------------------------------------------------
def captions(r):
    f = Facts(r)
    e = f.eq
    head = [f"📘 ESX {f.p.title} Report · {f.p.label}", "",
            f"📈 Average move of listed equities: {sig(f.ret)}",
            f"🟢 {f.up} up · ⚪ {f.flat} flat · 🔴 {f.down} down"]
    if e and e[0].ret > 0.005:
        head.append(f"🏆 Best: {e[0].sym} +{e[0].ret:.2f}%")
    if e and e[-1].ret < -0.005:
        head.append(f"📉 Worst: {e[-1].sym} {e[-1].ret:.2f}%")
    if r.rate:
        head.append(f"🏦 Interbank rate: {r.rate['start']:.2f}% → {r.rate['end']:.2f}%")
    full = "\n".join(head + ["", "📄 Full 10-page report (PDF) below.", "",
                             "Informational only, not investment advice.", TAGS])
    short = "\n".join(head + ["", f"📄 Full report: {R.LINK}", TAGS])
    return full, short


# ---- build / due / publish ---------------------------------------------------------------------------
def paths(p, out):
    """(print PDF, carousel PDF, slides folder)"""
    base = os.path.join(out, FOLDERS[p.kind], p.key)
    return base + ".pdf", base + "-carousel.pdf", base + "-slides"


class Built:
    def __init__(self, r, pdf, carousel, slides, full, short):
        self.r, self.pdf, self.carousel, self.slides, self.full, self.short = r, pdf, carousel, slides, full, short


def build(snaps, p, out, today):
    r = A.compute(snaps, p)
    if not r.equities:
        raise ValueError("no listed equity prices in this period")
    f = Facts(r)
    pdf, carousel, folder = paths(p, out)
    logo = R.load_logo()
    build_print(f, pdf, logo, today)
    slides = build_carousel(f, folder, carousel, logo)
    full, short = captions(r)
    print(f"Saved {pdf}\n      {carousel}\n      {folder}/ ({len(slides)} slides)")
    return Built(r, pdf, carousel, slides, full, short)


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


def do_publish(p, b):
    """Telegram: the slides as an album, then the print PDF. LinkedIn: the carousel PDF as a
    document post (shown as swipeable slides). X: the cover slide."""
    import publish
    key = f"report:{p.key}"
    publish.bump_attempts(key)
    return publish.publish(key, b.slides[0], b.full, publish.targets_from_env("REPORT_TARGETS"),
                           document=b.pdf, title=f"ESX {p.title} Market Report – {p.label}",
                           caption_x=b.short, images=b.slides, li_document=b.carousel)


def main():
    ap = argparse.ArgumentParser(description="Build (and optionally post) ESX periodic market reports.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--period", help="2026-11 | 2026-Q4 | 2026-H1 | 2026")
    g.add_argument("--due", action="store_true", help="build the report that is due today, if any")
    g.add_argument("--list-due", action="store_true", help="only show what --due would do")
    ap.add_argument("--publish", action="store_true", help="post the report (see REPORT_TARGETS)")
    ap.add_argument("--force", action="store_true", help="with --period --publish: post again even if done")
    ap.add_argument("--today", help="YYYY-MM-DD, pretend today is this day (testing)")
    ap.add_argument("--csv", default=PRICES_CSV)
    ap.add_argument("--out", default=REPORTS_DIR)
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
        built = build(snaps, p, a.out, today)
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
        do_publish(p, built)
    except Exception as e:  # noqa: BLE001
        import esx_bot
        sys.exit(f"❌ Couldn't post the {p.label} report: {esx_bot.redact(e)}")


if __name__ == "__main__":
    main()
