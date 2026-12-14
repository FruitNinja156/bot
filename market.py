"""
market.py - shared, read-only access to the saved ESX price history (data/prices.csv).

Used by recap.py (daily/weekly images), analytics.py and reports.py (monthly ... yearly PDFs).
Nothing here talks to the network or posts anything.
"""
import csv
import os
import re
from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

EAT = ZoneInfo("Africa/Addis_Ababa")

# Where generated data lives: price history, state files, images and reports. On GitHub this is a
# checkout of the PRIVATE data repository (set by the workflow); locally it defaults to this folder.
DATA_DIR = os.environ.get("BIRRN_DATA_DIR") or os.path.dirname(os.path.abspath(__file__))


def data_path(*parts):
    return os.path.join(DATA_DIR, *parts)


PRICES_CSV = data_path("data", "prices.csv")
REPORTS_DIR = data_path("reports")

# Interest rates shown on the ESX ticker (not share prices).
RATES = {"IBMM": "interbank rate"}

# Treasury bills, e.g. TBL91D270311 = 91-day bill maturing 2027-03-11.
TBILL_RE = re.compile(r"^TBL(\d+)D(\d{2})(\d{2})(\d{2})$")

# Optional display names for the PDF reports, e.g. "TELE": "Ethio Telecom".
# Left empty on purpose: only add names you have confirmed against ESX's own listing.
NAMES = {}


def kind(sym):
    """'rate', 'tbill' or 'equity'."""
    if sym in RATES:
        return "rate"
    if TBILL_RE.match(sym):
        return "tbill"
    return "equity"


def is_equity(sym):
    return kind(sym) == "equity"


def tbill_info(sym):
    """(tenor_days, maturity_date) for a T-bill symbol, or None."""
    m = TBILL_RE.match(sym)
    if not m:
        return None
    days, yy, mm, dd = m.groups()
    try:
        return int(days), date(2000 + int(yy), int(mm), int(dd))
    except ValueError:
        return None


def label(sym):
    name = NAMES.get(sym)
    return f"{sym} ({name})" if name else sym


def load_history(path):
    """{snapshot_time (EAT): {symbol: (price, change_pct)}} in time order.
    Malformed rows are skipped instead of stopping the whole recap/report."""
    snaps = defaultdict(dict)
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                t = datetime.fromisoformat(row["fetched_at_utc"]).astimezone(EAT)
                price, chg = float(row["price_etb"]), float(row["change_pct"])
            except (KeyError, TypeError, ValueError):
                continue
            if price <= 0 or not row.get("symbol"):
                continue
            snaps[t][row["symbol"]] = (price, chg)
    return dict(sorted(snaps.items()))


def by_day(snaps):
    """{date: [(time, {symbol: (price, change_pct)}), ...]} in time order."""
    days = defaultdict(list)
    for t, data in snaps.items():
        days[t.date()].append((t, data))
    return dict(sorted(days.items()))


def closes(days):
    """Last snapshot of each day: {date: {symbol: (price, change_pct)}}."""
    return {d: s[-1][1] for d, s in days.items()}


def trading_closes(days):
    """Like closes(), but leaves out days whose close is identical (every price AND every
    reported change) to the previous day's close: a holiday or a day the exchange didn't
    update. Such days are not counted as trading days anywhere in the analytics."""
    out, prev = {}, None
    for d, data in closes(days).items():
        if data != prev:
            out[d] = data
        prev = data
    return out


def is_trading_day(days, day):
    return day in trading_closes(days)
