"""
textpost.py - the hourly text posts (pre-opening, market open, updates, close).

Layout (Telegram, HTML):
    🏁 ESX Market Close
    Mon 14 Dec 2026 · 3:45 PM EAT · Final prices of the day

    📈 ESX Equity Index 100.65 (▼ 1.14% today)
    🟢 1 up · ⚪ 2 flat · 🔴 5 down

    🔄 Since the 2:00 PM update
    ABAYB  1,310.00 → 1,302.32 ▼

    Equity      Close   Change      <- aligned (monospace) price board, equities only
    GDAB     1,060.00  ▲ 0.06%
    ...
    🏦 Interbank rate (IBMM): 17.00%
    🏛️ T-bills: 5 listed · no price changes

The same content as plain text is used for LinkedIn. Everything is descriptive, never advice.
"""
import html
import os

from market import EAT, by_day, kind, load_history, trading_closes

HEADERS = {
    "preopen": ("🌅", "ESX Pre-Opening", "Prices from the last close"),
    "opening": ("🔔", "ESX Market Open", "First prices of the session"),
    "hourly": ("⏱️", "ESX Market Update", "Prices during trading"),
    "closing": ("🏁", "ESX Market Close", "Final prices of the day"),
}


def clock(dt):
    """'11:00 AM'"""
    local = dt.astimezone(EAT)
    return f"{local:%I}".lstrip("0") + f":{local:%M %p}"


def price_key(rows):
    """What counts as 'something changed': equity prices and the interbank rate - not T-bills,
    and not ESX's percentage field (which resets at the open without any trade)."""
    return {r["symbol"]: r["price"] for r in rows if kind(r["symbol"]) in ("equity", "rate")}


def _arrow(v):
    return "▲" if v > 0.004 else "▼" if v < -0.004 else ""


def _pct(v):
    return f"{_arrow(v)} {abs(v):.2f}%".strip() if abs(v) >= 0.005 else "0.00%"


def index_now(csv_path):
    """(level, change %, day of that level) of the ESX equal-weighted equity index, from the saved
    history (which already includes this run's prices). None if there isn't enough history."""
    if not csv_path or not os.path.exists(csv_path):
        return None
    try:
        import analytics
        tc = trading_closes(by_day(load_history(csv_path)))
        prices = {d: {s: v[0] for s, v in data.items()} for d, data in tc.items()}
        if len(prices) < 2:
            return None
        _, entry = analytics._entry_days(prices)
        syms = sorted({s for p in prices.values() for s in p if kind(s) == "equity"})
        levels = analytics._ew_index(prices, list(prices), syms, entry)[0]
        (_, l0), (d1, l1) = levels[-2], levels[-1]
        return l1, (l1 / l0 - 1) * 100, d1
    except Exception:  # noqa: BLE001 - the index line is a bonus; never block a price post
        return None


def build(rows, now, session, csv_path=None, last=None):
    """Return (telegram_html, plain_text). last = {"prices": {...}, "label": "10:00 AM", "date": "YYYY-MM-DD"}
    describes the previous post, for the 'Since the ... update' block."""
    local = now.astimezone(EAT)
    icon, title, sub = HEADERS.get(session or "hourly", HEADERS["hourly"])
    eq = sorted([r for r in rows if kind(r["symbol"]) == "equity"], key=lambda r: -r["change_pct"])
    rates = [r for r in rows if kind(r["symbol"]) == "rate"]
    tbills = [r for r in rows if kind(r["symbol"]) == "tbill"]

    H, P = [], []  # telegram (HTML) lines, plain lines

    def both(h, p=None):
        H.append(h)
        P.append(html.unescape(p if p is not None else _strip(h)))

    both(f"<b>{icon} {title}</b>", f"{icon} {title}")
    both(f"{local:%a %d %b %Y} · {clock(now)} EAT · {sub}")
    both("")

    ix = index_now(csv_path)
    if ix:
        level, chg, day = ix
        when = "today" if day == local.date() else f"on {day:%a %d %b}"
        both(f"📈 <b>ESX Equity Index {level:.2f}</b> ({_pct(chg)} {when})",
             f"📈 ESX Equity Index {level:.2f} ({_pct(chg)} {when})")
    u = sum(r["change_pct"] > 0.004 for r in eq)
    d = sum(r["change_pct"] < -0.004 for r in eq)
    both(f"🟢 {u} up · ⚪ {len(eq) - u - d} flat · 🔴 {d} down")

    # what moved since the previous post (same day only)
    if session != "preopen" and last and last.get("date") == local.date().isoformat() and last.get("prices"):
        before = last["prices"]
        moved = [(r["symbol"], before[r["symbol"]], r["price"]) for r in eq
                 if r["symbol"] in before and abs(before[r["symbol"]] - r["price"]) > 1e-9]
        new = [r["symbol"] for r in eq if r["symbol"] not in before]
        label = last.get("label") or "previous"
        head = "the last close" if label == "last close" else f"the {label} update"
        both("")
        if moved or new:
            both(f"🔄 <b>Since {head}</b>", f"🔄 Since {head}")
            for s, a, b in sorted(moved, key=lambda m: -abs(m[2] / m[1] - 1))[:6]:
                both(f"{s}  {a:,.2f} → {b:,.2f} {_arrow(b - a)}")
            if len(moved) > 6:
                both(f"…and {len(moved) - 6} more")
            for s in new:
                both(f"{s}  newly on the ticker")
        else:
            both(f"🔄 No price changes since {head}.")

    # price board
    both("")
    w = max([len(r["symbol"]) for r in eq] + [6])
    board = [f"{'Equity':<{w}} {'Close (ETB)':>11} {'Change':>8}"] + \
            [f"{r['symbol']:<{w}} {r['price']:>11,.2f} {_pct(r['change_pct']):>8}" for r in eq]
    H.append("<pre>" + html.escape("\n".join(board)) + "</pre>")
    P.extend(f"{'🟢' if r['change_pct'] > 0.004 else '🔴' if r['change_pct'] < -0.004 else '⚪'} "
             f"{r['symbol']}  ETB {r['price']:,.2f}  {_pct(r['change_pct'])}" for r in eq)

    both("")
    for r in rates:
        both(f"🏦 Interbank rate ({r['symbol']}): {r['price']:.2f}%")
    if tbills:
        moved_tb = [r for r in tbills if abs(r["change_pct"]) >= 0.005]
        both(f"🏛️ T-bills: {len(tbills)} listed · " +
             (f"{len(moved_tb)} with a price change" if moved_tb else "no price changes"))
    if eq:
        big = max(eq, key=lambda r: abs(r["change_pct"]))
        if abs(big["change_pct"]) >= 0.005:
            both(f"⚡ Biggest move: {big['symbol']} {_pct(big['change_pct'])}")
    both("")
    both("<i>BirrN · Source: ESX ticker · Not investment advice</i>",
         "BirrN · Source: ESX ticker · Not investment advice")
    return "\n".join(H).strip(), "\n".join(P).strip()


def _strip(s):
    import re
    return re.sub(r"</?(b|i|pre)>", "", s)
