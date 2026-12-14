"""
design.py - the BirrN "midnight" look for the posted images: theme colours, Inter typeface,
guilloche ornaments, page helpers and QR codes. Used by recap.py (daily close / week in review).

Images are 1080 x 1350 px (4:5), which suits both Telegram and LinkedIn.
Colours were checked with the dataviz palette validator on the navy ground: the up/down pair
(teal / coral) passes the colour-blind checks; ▲/▼ always accompanies the colour as well.
"""
import os

import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402
from matplotlib.patches import Circle, FancyBboxPatch, Rectangle  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
PW, PH = 1080, 1350

# Links printed as QR codes in the footer. Change here if a handle changes.
TELEGRAM_URL = "https://t.me/BirrN_Official"
LINKEDIN_URL = "https://www.linkedin.com/company/birrn"

THEME = dict(
    bg="#0e1f3d", band="#0a1730", band_ink="#ffffff", band_ink2="#9fb3da", g_band="#4f78c4",
    g_body="#6f93d6", g_body_a=0.07, ink="#f2f5fb", ink2="#9fb0cf", rule="#22355a",
    up="#17a98f", down="#f2694a", flat="#7f8fae", up_t="#123a3d", down_t="#3a2430",
    flat_t="#1b2d50", ref="#6f82a8", row="#12264a", tile="#12264a",
)

# White pages for the printable A4 report (navy cover). Up/down pair validated on white.
LIGHT = dict(
    bg="#ffffff", band="#0e1f3d", band_ink="#ffffff", band_ink2="#9fb3da", g_band="#4f78c4",
    g_body="#204888", g_body_a=0.07, ink="#14213d", ink2="#5d6880", rule="#e3e8f2",
    up="#008a17", down="#ec4647", flat="#8b93a5", up_t="#e6f4e8", down_t="#fde9e9",
    flat_t="#eef0f4", ref="#8b93a5", row="#f5f7fb", tile="#f3f6fb", accent="#204888",
)
THEME.setdefault("accent", THEME["band_ink2"])


# ---- typeface ---------------------------------------------------------------------------------------
def _fonts():
    """Inter (bundled in assets/fonts, SIL Open Font Licence), DejaVu Sans as fallback (▲ ▼ etc.)."""
    d = os.path.join(ROOT, "assets", "fonts")
    found = False
    for f in ("Inter-Regular.ttf", "Inter-SemiBold.ttf", "Inter-Bold.ttf"):
        p = os.path.join(d, f)
        if os.path.exists(p):
            font_manager.fontManager.addfont(p)
            found = True
    plt.rcParams["font.family"] = ["Inter", "DejaVu Sans"] if found else ["DejaVu Sans"]
    plt.rcParams["pdf.fonttype"] = 42  # embed real TrueType text in PDFs (selectable, small)


_fonts()


# ---- guilloche ----------------------------------------------------------------------------------------
def braid(ax, x0, x1, yc, amp, color, n=22, periods=7, lw=0.7, alpha=0.55, z=1):
    """Interlaced rope band: phase-shifted composite sines (banknote border style)."""
    x = np.linspace(x0, x1, 2200)
    t = (x - x0) / (x1 - x0) * 2 * np.pi * periods
    for k in range(n):
        ph = 2 * np.pi * k / n
        y = yc + amp * (0.68 * np.sin(t + ph) + 0.32 * np.sin(3 * t - 2 * ph))
        ax.plot(x, y, color=color, lw=lw, alpha=alpha, zorder=z, solid_capstyle="round", rasterized=True)


def rosette(ax, cx, cy, R0, color, rings=26, m=18, lw=0.6, alpha=0.5, z=1):
    """Concentric modulated rings whose phases rotate: the classic guilloche rosette."""
    th = np.linspace(0, 2 * np.pi, 1800)
    lines = []
    for k in range(rings):
        s = k / (rings - 1)
        r = R0 * (0.30 + 0.70 * s) + R0 * 0.045 * np.sin(m * th + s * 2 * np.pi) \
            + R0 * 0.02 * np.sin((m * 3 + 1) * th - s * 3 * np.pi)
        lines += ax.plot(cx + r * np.cos(th), cy + r * np.sin(th), color=color, lw=lw, alpha=alpha, zorder=z,
                         rasterized=True)
    return lines


def lattice(ax, x0, x1, y0, y1, color, alpha=0.42, lw=0.6, z=1):
    """Two interwoven braids filling a band: a diamond lattice."""
    h = y1 - y0
    braid(ax, x0, x1, y0 + h * 0.5, h * 0.48, color, n=30, periods=5, lw=lw, alpha=alpha, z=z)
    x = np.linspace(x0, x1, 2200)
    t = (x - x0) / (x1 - x0) * 2 * np.pi * 9
    for k in range(18):
        ph = 2 * np.pi * k / 18
        ax.plot(x, y0 + h * 0.5 + h * 0.46 * np.sin(t - ph) * np.cos(t / 9 + ph / 3), color=color,
                lw=lw * 0.8, alpha=alpha * 0.7, zorder=z, rasterized=True)


# ---- values -------------------------------------------------------------------------------------------
def is_up(v):
    return v > 0.004


def is_down(v):
    return v < -0.004


def tone(v, tint=False):
    k = "up" if is_up(v) else "down" if is_down(v) else "flat"
    return THEME[k + ("_t" if tint else "")]


def signed(v):
    """'▲ 0.06%', '▼ 6.98%', '0.00%' - direction is shown by the arrow, not only the colour."""
    return ("▲ " if is_up(v) else "▼ " if is_down(v) else "") + ("0.00%" if abs(v) < 0.005 else f"{abs(v):.2f}%")


# ---- page ---------------------------------------------------------------------------------------------
def page():
    """A 1080x1350 figure with one full-page axes in pixel units, y growing downward."""
    fig = plt.figure(figsize=(PW / 100, PH / 100), dpi=100, facecolor=THEME["bg"])
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, PW)
    ax.set_ylim(PH, 0)
    ax.axis("off")
    return fig, ax


def px_axes(fig, x, y, w, h):
    a = fig.add_axes([x / PW, 1 - (y + h) / PH, w / PW, h / PH])
    a.patch.set_alpha(0)
    return a


def text(ax, x, y, s, size, color=None, weight="normal", ha="left", va="baseline", **kw):
    return ax.text(x, y, s, fontsize=size, color=color or THEME["ink"], weight=weight, ha=ha, va=va, **kw)


def header(fig, ax, title, subtitle, logo):
    t = THEME
    ax.add_patch(Rectangle((0, 0), PW, 300, color=t["band"], zorder=0))
    lattice(ax, -20, PW + 20, 228, 292, t["g_band"])
    rosette(ax, 960, 120, 175, t["g_band"], alpha=0.30)
    ax.add_patch(Circle((960, 118), 78, color="white", zorder=3))
    if logo is not None:
        la = px_axes(fig, 905, 50, 110, 134)
        la.imshow(logo)
        la.axis("off")
    text(ax, 64, 118, title, 40, t["band_ink"], "bold", zorder=4)
    text(ax, 64, 172, subtitle, 15.5, t["band_ink2"], zorder=4)


def watermark(ax):
    """One fine rosette, cropped at the right edge of the headline zone, never behind data."""
    clip = Rectangle((0, 305), PW, 175, transform=ax.transData)
    for ln in rosette(ax, 1080, 410, 240, THEME["g_body"], rings=34, m=16, alpha=THEME["g_body_a"] * 2.2, z=0):
        ln.set_clip_path(clip)


def qr(fig, ax, url, x, y, size, label):
    """A scannable QR code (dark on a white tile, as scanners expect) with a caption under it."""
    import segno
    m = np.array([[0 if c else 1 for c in row] for row in segno.make(url, error="m").matrix])
    ax.add_patch(FancyBboxPatch((x, y), size, size, boxstyle="round,pad=0,rounding_size=12",
                                color="white", lw=0, zorder=2))
    pad = size * 0.08
    qa = px_axes(fig, x + pad, y + pad, size - 2 * pad, size - 2 * pad)
    qa.imshow(m, cmap="gray", vmin=0, vmax=1, interpolation="nearest")
    qa.axis("off")
    text(ax, x + size / 2, y + size + 24, label, 13, THEME["ink2"], ha="center")


def footer(fig, ax, y=1150):
    """Guilloche rope, brand + source on the left, Telegram and LinkedIn QR codes on the right."""
    t = THEME
    braid(ax, -10, PW + 10, y, 11, t["g_body"], n=14, periods=24, lw=0.6, alpha=0.38)
    text(ax, 64, y + 82, "BirrN", 26, t["ink"], "bold")
    text(ax, 64, y + 122, "ESX market data, every trading day", 14, t["ink2"])
    text(ax, 64, y + 170, "Source: ESX ticker  ·  Not investment advice", 12.5, t["ink2"])
    s = 118
    qr(fig, ax, LINKEDIN_URL, PW - 64 - s, y + 30, s, "LinkedIn")
    qr(fig, ax, TELEGRAM_URL, PW - 64 - 2 * s - 34, y + 30, s, "Telegram")


def spark(fig, r, x, y, w, h):
    """Tiny price line in ETB with the reference close dashed."""
    a = px_axes(fig, x, y, w, h)
    c = tone(r["chg"])
    a.plot(r["x"], r["path"], color=c, lw=2.2, solid_capstyle="round", solid_joinstyle="round", zorder=3)
    a.fill_between(r["x"], r["path"], min(r["path"]), color=c, alpha=0.12, lw=0)
    a.axhline(r["prev"], color=THEME["ref"], lw=1, ls=(0, (4, 3)), zorder=1)
    a.scatter([r["x"][-1]], [r["path"][-1]], s=40, color=c, edgecolor=THEME["bg"], linewidth=2, zorder=4)
    lo, hi = min(min(r["path"]), r["prev"]), max(max(r["path"]), r["prev"])
    span = (hi - lo) or r["close"] * 0.01
    a.set_ylim(lo - span * 0.2, hi + span * 0.2)
    if len(r["x"]) == 1:
        a.set_xlim(r["x"][0] - 1, r["x"][0] + 1)
    a.axis("off")
    return a


def pill(ax, x, y, v, w=138, h=40, size=15.5):
    ax.add_patch(FancyBboxPatch((x - w, y - h / 2), w, h, boxstyle="round,pad=0,rounding_size=20",
                                color=tone(v, tint=True), lw=0))
    text(ax, x - w / 2, y + 1, signed(v), size, tone(v), "bold", ha="center", va="center")


def save(fig, path):
    from recap import save_png  # palette-optimised PNG
    save_png(fig, path)


# ---- generic page (A4 report pages and carousel slides) ------------------------------------------------
class Page:
    """A page laid out in pixel units (y down). `fs` scales text and line sizes, so an A4 page
    (1240 x 1754 px at 150 dpi = 8.27 x 11.69 in) keeps the proportions designed at 100 dpi."""

    def __init__(self, W, H, theme, dpi=100):
        self.W, self.H, self.st, self.dpi = W, H, theme, dpi
        self.fs = 100 / dpi
        self.fig = plt.figure(figsize=(W / dpi, H / dpi), dpi=dpi, facecolor=theme["bg"])
        self.ax = self.fig.add_axes([0, 0, 1, 1])
        self.ax.set_xlim(0, W)
        self.ax.set_ylim(H, 0)
        self.ax.axis("off")

    def axes(self, x, y, w, h):
        a = self.fig.add_axes([x / self.W, 1 - (y + h) / self.H, w / self.W, h / self.H])
        a.patch.set_alpha(0)
        return a

    def t(self, x, y, s, size, color=None, weight="normal", ha="left", va="baseline", **kw):
        return self.ax.text(x, y, s, fontsize=size * self.fs, color=color or self.st["ink"], weight=weight,
                            ha=ha, va=va, **kw)

    def width(self, artist):
        self.fig.canvas.draw()
        return artist.get_window_extent().transformed(self.ax.transData.inverted())

    def wrap(self, x, y, s, size, max_w, color=None, weight="normal", leading=1.45):
        """Left-aligned text wrapped to max_w pixels; returns the y after the last line."""
        words, line, lines = s.split(), "", []
        per = size * self.fs * self.dpi / 72 * 0.52  # average glyph width in px (Inter)
        limit = max(10, int(max_w / per))
        for w in words:
            if line and len(line) + 1 + len(w) > limit:
                lines.append(line)
                line = w
            else:
                line = f"{line} {w}".strip()
        if line:
            lines.append(line)
        step = size * self.fs * self.dpi / 72 * leading
        for i, ln in enumerate(lines):
            self.t(x, y + i * step, ln, size, color, weight)
        return y + len(lines) * step

    def logo(self, cx, cy, rad, logo):
        self.ax.add_patch(Circle((cx, cy), rad, color="white", zorder=3))
        if logo is not None:
            h = rad * 1.72
            w = h * logo.shape[1] / logo.shape[0]
            la = self.axes(cx - w / 2, cy - h / 2 - rad * 0.02, w, h)
            la.imshow(logo)
            la.axis("off")

    def qr(self, url, x, y, s, label):
        import segno
        m = np.array([[0 if c else 1 for c in row] for row in segno.make(url, error="m").matrix])
        self.ax.add_patch(FancyBboxPatch((x, y), s, s, boxstyle="round,pad=0,rounding_size=10", color="white",
                                         lw=0, zorder=2))
        p = s * 0.08
        qa = self.axes(x + p, y + p, s - 2 * p, s - 2 * p)
        qa.imshow(m, cmap="gray", vmin=0, vmax=1, interpolation="nearest")
        qa.axis("off")
        self.t(x + s / 2, y + s + 22, label, 12, self.st["ink2"], ha="center")

    def qrs(self, x_right, y, s, gap=26):
        self.qr(TELEGRAM_URL, x_right - 2 * s - gap, y, s, "Telegram")
        self.qr(LINKEDIN_URL, x_right - s, y, s, "LinkedIn")

    def tile(self, x, y, w, h, label, value, col=None, sub=None, size=25):
        st = self.st
        self.ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=16", color=st["tile"],
                                         lw=0))
        self.t(x + 22, y + 38, label, 13, st["ink2"])
        self.t(x + 22, y + 88, value, size, col or st["ink"], "bold")
        if sub:
            c = st["up"] if sub.startswith("▲") else st["down"] if sub.startswith("▼") else st["ink2"]
            self.t(x + 22, y + 122, sub, 14 if c != st["ink2"] else 12, c, "bold" if c != st["ink2"] else "normal")

    def close(self):
        plt.close(self.fig)
