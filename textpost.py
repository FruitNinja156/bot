"""
textpost.py - the hourly text posts (pre-opening, market open, updates, close), "movers first":

    ⏱️ ESX Market Update
    Mon 14 Dec 2026 · 11:08 AM EAT

    Moving today · 5
    🟢 ABAYB  1,390.00  ▲ 6.73%
    🟢 TELE  410.00  ▲ 1.82%
    ...
    Unchanged · 3
    WGBX 1,070.00  ·  GDAB 1,060.00  ·  SIDAX 1,300.00

    🔄 6 price changes since the 10:00 AM update

    🏦 Interbank rate: 14.00%
    🏛️ T-bills: 5 listed · no changes

    BirrN · ESX ticker · Not investment advice

Equities only in the lists; no index (ESX doesn't publish one). Telegram gets HTML (bold
headings), LinkedIn the same text without tags. Everything is descriptive, never advice.
"""
import html
import re

from market import EAT, kind

HEADERS = {  # icon, title, subtitle, heading for the stocks that moved
    "preopen": ("🌅", "ESX Pre-Opening", "Prices from the last close", "Moved in the last session"),
    "opening": ("🔔", "ESX Market Open", "First prices of the session", "Moving today"),
    "hourly": ("⏱️", "ESX Market Update", None, "Moving today"),
    "closing": ("🏁", "ESX Market Close", "Final prices of the day", "Moved today"),
}


def clock(dt):
    """'11:00 AM'"""
    local = dt.astimezone(EAT)
    return f"{local:%I}".lstrip("0") + f":{local:%M %p}"


def price_key(rows):
    """What counts as 'something changed': equity prices and the interbank rate - not T-bills,
    and not ESX's percentage field (which resets at the open without any trade)."""
    return {r["symbol"]: r["price"] for r in rows if kind(r["symbol"]) in ("equity", "rate")}


def _moved(v):
    return abs(v) >= 0.005


def _pct(v):
    return f"{'▲' if v > 0 else '▼'} {abs(v):.2f}%" if _moved(v) else "0.00%"


def build(rows, now, session, csv_path=None, last=None):
    """Return (telegram_html, plain_text). last = {"prices": {...}, "label": "10:00 AM", "date": "YYYY-MM-DD"}
    describes the previous post, for the 'since the ... update' line. csv_path is unused (kept for
    compatibility)."""
    local = now.astimezone(EAT)
    icon, title, sub, moved_head = HEADERS.get(session or "hourly", HEADERS["hourly"])
    eq = [r for r in rows if kind(r["symbol"]) == "equity"]
    movers = sorted([r for r in eq if _moved(r["change_pct"])], key=lambda r: -r["change_pct"])
    still = [r for r in eq if not _moved(r["change_pct"])]

    L = [f"<b>{icon} {title}</b>",
         f"{local:%a %d %b %Y} · {clock(now)} EAT" + (f" · {sub}" if sub else ""), ""]

    same_day = bool(last and last.get("date") == local.date().isoformat() and last.get("prices"))
    changed = []
    if same_day:
        before = last["prices"]
        changed = [r["symbol"] for r in eq if r["symbol"] in before and abs(before[r["symbol"]] - r["price"]) > 1e-9]
        label = last.get("label") or "previous"
        since = "the last close" if label == "last close" else label

    if session in ("opening", "hourly") and same_day and not changed:
        # Quiet hour: say so up front, then a compact snapshot of where prices stand.
        u = sum(r["change_pct"] > 0 for r in movers)
        L += [f"⏸️ <b>Quiet hour: no price changes since {since}</b>", "",
              f"<b>Today so far:</b> ▲ {u} up · {len(still)} flat · ▼ {len(movers) - u} down",
              "<b>Prices (ETB)</b>",
              "  ·  ".join(f"{r['symbol']} {r['price']:,.2f}" for r in movers + still), ""]
        _tail(L, rows)
        return _render(L)

    if movers:
        L.append(f"<b>{moved_head} · {len(movers)}</b>")
        L += [f"{'🟢' if r['change_pct'] > 0 else '🔴'} <b>{r['symbol']}</b>  {r['price']:,.2f}  {_pct(r['change_pct'])}"
              for r in movers]
        L.append("")
    if still:
        L.append(f"<b>{'Unchanged' if movers else 'No price changes'} · {len(still)}</b>")
        L.append("  ·  ".join(f"{r['symbol']} {r['price']:,.2f}" for r in still))
        L.append("")

    # what changed since the previous post (same day, not for the pre-opening post)
    if session != "preopen" and same_day:
        since = since if since == "the last close" else f"the {since} update"
        if not changed:
            L.append(f"🔄 No price changes since {since}")
        elif len(changed) <= 3:
            L.append(f"🔄 Since {since}: {', '.join(changed)} moved")
        else:
            L.append(f"🔄 {len(changed)} price changes since {since}")
        L.append("")

    _tail(L, rows)
    return _render(L)


def _tail(L, rows):
    """Interbank rate, T-bill summary and the source line - the same on every post."""
    for r in rows:
        if kind(r["symbol"]) == "rate":
            L.append(f"🏦 Interbank rate: {r['price']:.2f}%")
    tbills = [r for r in rows if kind(r["symbol"]) == "tbill"]
    if tbills:
        n = sum(_moved(r["change_pct"]) for r in tbills)
        L.append(f"🏛️ T-bills: {len(tbills)} listed · " + (f"{n} with a price change" if n else "no changes"))
    L += ["", "<i>BirrN · ESX ticker · Not investment advice</i>"]


def _render(L):
    tg = "\n".join(html.escape(x, quote=False).replace("&lt;b&gt;", "<b>").replace("&lt;/b&gt;", "</b>")
                   .replace("&lt;i&gt;", "<i>").replace("&lt;/i&gt;", "</i>") for x in L).strip()
    plain = "\n".join(re.sub(r"</?[bi]>", "", x) for x in L).strip()
    return tg, plain
