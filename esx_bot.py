#!/usr/bin/env python3
"""
esx_bot.py - fetch listed-security prices from the Ethiopian Securities Exchange (esx.et).

How it works (reverse-engineered from the homepage ticker, Sep 2026):
  1. GET https://esx.et/ and pull a short-lived WordPress nonce out of the inline ticker script.
  2. POST action=esx_get_ticker&nonce=<nonce> to https://esx.et/wp-admin/admin-ajax.php
  3. Response: {"success": true, "data": [{"symbol","price","change"(%),"arrow","class"}, ...]}
No login or cookies are needed. Nonces expire (typically 12-24h), so we refresh on a 403.

Usage:
  python esx_bot.py                      # print current prices
  python esx_bot.py --symbols AWAB WGBX  # only these symbols
  python esx_bot.py --csv prices.csv     # also append a timestamped snapshot to a CSV
  python esx_bot.py --json               # machine-readable output
  python esx_bot.py --watch 30 --csv prices.csv   # poll every 30 minutes
  python esx_bot.py --post               # emoji post text, next template in the rotation
  python esx_bot.py --post --template 2  # emoji post text using a specific template
  python esx_bot.py --send               # build the post AND send it to Telegram
  python esx_bot.py --send linkedin      # ...to LinkedIn
  python esx_bot.py --send x             # ...to X (Twitter), in a compact 280-character format
  python esx_bot.py --send all           # ...to every platform whose token is set

Requires: pip install -r requirements.txt
"""
import argparse
import csv
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import requests

BASE = "https://esx.et"
AJAX = f"{BASE}/wp-admin/admin-ajax.php"
# Set ESX_USER_AGENT (e.g. in the workflow) to test whether esx.et treats the default agent differently.
HEADERS = {"User-Agent": os.environ.get("ESX_USER_AGENT") or "esx-personal-price-bot/0.1 (personal use)"}

# ---------------------------------------------------------------------------
# >>> API KEY / BOT TOKEN GOES HERE <<<
# Do NOT paste the token into this file. It is read from environment variables:
#   TELEGRAM_BOT_TOKEN  - the token @BotFather gives you, e.g. 123456789:AAH...
#   TELEGRAM_CHAT_ID    - where to post: a channel like @my_esx_channel, or a numeric chat id
# On GitHub Actions these come from the repository's Secrets (see README.md).
# On your own computer:  export TELEGRAM_BOT_TOKEN="..."  (PowerShell: $env:TELEGRAM_BOT_TOKEN="...")
# ---------------------------------------------------------------------------
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

# >>> LINKEDIN ACCESS TOKEN GOES HERE (also via environment / GitHub Secrets) <<<
#   LINKEDIN_ACCESS_TOKEN - from LinkedIn's OAuth token generator (scopes: openid profile w_member_social).
#                           EXPIRES AFTER 60 DAYS - generate a new one and update the secret.
#   LINKEDIN_AUTHOR_URN   - optional. Leave unset to post as yourself (looked up automatically).
#                           Set to urn:li:organization:<id> only if LinkedIn approves you for page posting.
LINKEDIN_ACCESS_TOKEN = os.environ.get("LINKEDIN_ACCESS_TOKEN")
LINKEDIN_AUTHOR_URN = os.environ.get("LINKEDIN_AUTHOR_URN")
LINKEDIN_VERSION = os.environ.get("LINKEDIN_VERSION", "202606")  # LinkedIn API version, YYYYMM

# >>> X (TWITTER) KEYS GO HERE (also via environment / GitHub Secrets) <<<
# All four come from your app in the X Developer Console ("Keys and tokens"). They don't expire.
# Set the app's permissions to "Read and write" BEFORE generating the access token + secret.
X_API_KEY = os.environ.get("X_API_KEY")                      # a.k.a. Consumer Key
X_API_SECRET = os.environ.get("X_API_SECRET")                # a.k.a. Consumer Secret
X_ACCESS_TOKEN = os.environ.get("X_ACCESS_TOKEN")
X_ACCESS_TOKEN_SECRET = os.environ.get("X_ACCESS_TOKEN_SECRET")
# 280 for standard accounts. With X Premium you can set this higher (e.g. 4000) to avoid splitting.
X_MAX_CHARS = int(os.environ.get("X_MAX_CHARS") or 280)

# The nonce sits in the same inline script as the action name; match either ordering.
NONCE_PATTERNS = [
    re.compile(r"esx_get_ticker[\s\S]{0,800}?nonce['\"]?\s*[:=]\s*['\"]([a-f0-9]+)['\"]", re.I),
    re.compile(r"nonce['\"]?\s*[:=]\s*['\"]([a-f0-9]+)['\"][\s\S]{0,800}?esx_get_ticker", re.I),
]


# Fallback (used only if the two patterns above find nothing): any nonce-looking value, wherever it
# lives - inline script, data-nonce="..." attribute, JSON-escaped (\"nonce\":\"...\") - each one is
# then TESTED against the ticker endpoint, so a wrong guess costs one request, not a wrong post.
NONCE_ANY_RE = re.compile(
    r"""[\\]?['"]?([\w-]*nonce[\w-]*)[\\]?['"]?\s*[:=]\s*[\\]?['"]([A-Za-z0-9]{6,20})[\\]?['"]""",
    re.I,
)
SCRIPT_SRC_RE = re.compile(r"""<script[^>]+src=["']([^"']+)["']""", re.I)
MAX_NONCE_TRIES = 8   # at most this many candidate nonces are tested against the endpoint
MAX_SCRIPTS = 10      # at most this many of esx.et's own script files are downloaded and searched
DEBUG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "debug")


def _nonce_candidates(text):
    """Nonce-looking values in text, de-duplicated, those near the word 'ticker' first."""
    anchors = [m.start() for m in re.finditer(r"ticker", text, re.I)]
    found = []
    for m in NONCE_ANY_RE.finditer(text):
        near = any(abs(m.start() - a) < 1500 for a in anchors)
        found.append((not near, m.start(), m.group(2)))
    found.sort()
    out = []
    for _, _, val in found:
        if val not in out:
            out.append(val)
    return out


def _same_site_scripts(html):
    """esx.et's own <script src=...> files (ticker-looking ones first), skipping jQuery/WP core."""
    host = urlparse(BASE).netloc
    urls = []
    for src in SCRIPT_SRC_RE.findall(html):
        u = urljoin(BASE + "/", src.replace("&#038;", "&").replace("&amp;", "&"))
        if urlparse(u).netloc == host and not re.search(r"jquery|wp-includes|emoji", u, re.I) and u not in urls:
            urls.append(u)
    urls.sort(key=lambda u: not re.search(r"ticker|esx", u, re.I))
    return urls


def _debug_homepage(r):
    """Say (in the log) and save (debug/homepage-bot.html) what the bot actually received."""
    text = r.text
    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    print(f"[debug] GET {r.url} -> HTTP {r.status_code}, {len(text)} chars, "
          f"content-type={r.headers.get('content-type')}, server={r.headers.get('server')}", file=sys.stderr)
    print(f"[debug] page title: {title.group(1).strip()[:120] if title else '(none)'}", file=sys.stderr)
    for word in ("esx_get_ticker", "nonce", "ticker"):
        hits = list(re.finditer(word, text, re.I))
        print(f"[debug] '{word}' appears {len(hits)} time(s) in the homepage", file=sys.stderr)
        for m in hits[:3]:
            snippet = text[max(0, m.start() - 80): m.end() + 120].replace("\n", " ")
            print(f"[debug]   ...{snippet}...", file=sys.stderr)
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        with open(os.path.join(DEBUG_DIR, "homepage-bot.html"), "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        print(f"[debug] couldn't save the homepage: {e}", file=sys.stderr)


class ESXError(Exception):
    pass


class ESXUnreachable(ESXError):
    """esx.et refused or timed out on every try. Raised before anything is posted."""


# Waits (seconds) between tries when esx.et refuses the connection, times out or is overloaded.
RETRY_WAITS = (15, 30, 60)
RETRY_STATUS = {429, 500, 502, 503, 504, 520, 521, 522, 523, 524}


class ESXClient:
    def __init__(self, timeout=20):
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        self.timeout = timeout
        self._nonce = None

    def _request(self, method, url, **kw):
        """One request to esx.et, retried after 15, 30 and 60 seconds if the site refuses the
        connection, times out or is overloaded. Other answers (e.g. 403) are returned as they are."""
        last = None
        for i in range(len(RETRY_WAITS) + 1):
            try:
                r = self.s.request(method, url, timeout=self.timeout, **kw)
                if r.status_code not in RETRY_STATUS:
                    return r
                last = f"HTTP {r.status_code}"
            except (requests.ConnectionError, requests.Timeout) as e:
                last = type(e).__name__
            if i < len(RETRY_WAITS):
                print(f"esx.et not reachable ({last}), trying again in {RETRY_WAITS[i]}s...", file=sys.stderr)
                time.sleep(RETRY_WAITS[i])
        raise ESXUnreachable(f"esx.et could not be reached after {len(RETRY_WAITS) + 1} tries ({last}).")

    def _try_nonce(self, nonce):
        """True if the ticker endpoint accepts this nonce (used only by the fallback search)."""
        try:
            r = self._request("POST", AJAX, data={"action": "esx_get_ticker", "nonce": nonce})
            return r.status_code == 200 and bool(json.loads(r.text.strip()).get("success"))
        except (ValueError, requests.RequestException):
            return False

    def _refresh_nonce(self):
        r = self._request("GET", BASE + "/")
        r.raise_for_status()
        for pat in NONCE_PATTERNS:  # fast path: the layout this bot was written for
            m = pat.search(r.text)
            if m:
                self._nonce = m.group(1)
                return

        # Fallback: the inline ticker script isn't where it used to be. Collect nonce-looking values
        # from the homepage, then from esx.et's own script files, and keep the first one the
        # endpoint actually accepts.
        print("Ticker nonce not in the usual place - searching the homepage and its scripts...", file=sys.stderr)
        tried = set()

        def first_working(text):
            for nonce in _nonce_candidates(text):
                if nonce in tried or len(tried) >= MAX_NONCE_TRIES:
                    continue
                tried.add(nonce)
                if self._try_nonce(nonce):
                    return nonce
            return None

        nonce = first_working(r.text)
        if nonce is None:
            for url in _same_site_scripts(r.text)[:MAX_SCRIPTS]:
                try:
                    js = self._request("GET", url)
                except requests.RequestException:
                    continue
                if js.status_code == 200:
                    nonce = first_working(js.text)
                    if nonce:
                        print(f"Found a working nonce in {url}", file=sys.stderr)
                        break
        if nonce:
            self._nonce = nonce
            return

        _debug_homepage(r)
        raise ESXError("Couldn't find a working ticker nonce on the homepage or its scripts - the site "
                       "layout may have changed (see the [debug] lines above / debug/homepage-bot.html).")

    def get_prices(self):
        """Return a list of dicts: {symbol, price (float), change_pct (float)}."""
        for attempt in range(2):
            if self._nonce is None:
                self._refresh_nonce()
            r = self._request("POST", AJAX, data={"action": "esx_get_ticker", "nonce": self._nonce})
            if r.status_code == 403 and attempt == 0:
                self._nonce = None  # expired nonce - fetch a fresh one and retry once
                continue
            r.raise_for_status()
            try:
                payload = json.loads(r.text.strip())  # response has leading blank lines
            except ValueError:
                raise ESXError(f"ESX ticker didn't return JSON (HTTP {r.status_code}, {len(r.text)} chars).")
            if not isinstance(payload, dict) or not payload.get("success"):
                raise ESXError(f"ESX returned an error: {str(payload.get('data') if isinstance(payload, dict) else payload)[:200]}")
            return parse_ticker(payload.get("data"))
        raise ESXError("Request rejected even with a fresh nonce.")


def _number(value):
    """'1,302.32' / '1302.32' / 1302.32 / '+0.5%' -> float."""
    return float(str(value).replace(",", "").replace("%", "").strip())


SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}$")


def parse_ticker(data):
    """Validate the ticker rows. Bad rows are dropped (and reported); if nothing usable is left,
    raise instead of posting an empty or garbled update."""
    rows, dropped = [], []
    for row in data if isinstance(data, list) else []:
        try:
            sym = str(row["symbol"]).strip().upper()
            price = _number(row["price"])
            change = _number(row.get("change") or 0)
        except (KeyError, TypeError, ValueError, AttributeError):
            dropped.append(str(row)[:80])
            continue
        if not SYMBOL_RE.match(sym) or not (price > 0) or abs(change) > 100:
            dropped.append(str(row)[:80])
            continue
        rows.append({"symbol": sym, "price": price, "change_pct": change})
    if dropped:
        print(f"Ignored {len(dropped)} malformed ticker row(s): {dropped[:3]}", file=sys.stderr)
    if not rows:
        raise ESXError("The ESX ticker returned no usable prices - nothing posted.")
    return rows


def print_table(rows, fetched_at):
    print(f"ESX prices  -  {fetched_at.astimezone().strftime('%Y-%m-%d %H:%M %Z')}")
    print(f"{'Symbol':<8}{'Price (ETB)':>14}{'Change':>10}")
    print("-" * 32)
    for r in rows:
        arrow = "▲" if r["change_pct"] > 0 else "▼" if r["change_pct"] < 0 else " "
        print(f"{r['symbol']:<8}{r['price']:>14,.2f}{arrow:>3}{r['change_pct']:>+6.2f}%")


# ---------------------------------------------------------------------------
# Post formatting
# ---------------------------------------------------------------------------

# Optional display names, shown as "AWAB (Awash Bank)". Empty = tickers only (current choice).
# To add one later: "AWAB": "Awash Bank",
NAMES = {}

# Symbols that are interest rates, not share prices. They get their own line ("🏦 IBMM ... 13.00%")
# and are left out of the gainers/decliners lists, the counts and the top gainer/loser.
RATES = {
    "IBMM": "interbank rate",
}

UP, DOWN, FLAT = "🟢", "🔴", "⚪"

# Each template gets: {date}, {body}, {ups}, {downs}, {flats}, {top_line}.
# The bot cycles through these in order, one per post, then starts over.
# Add, remove or edit freely; just keep {body} somewhere in each one.
TEMPLATES = [
    "📊 ESX Market Update | {date}\n\n{body}\n\n{top_line}\n🟢 {ups} up · 🔴 {downs} down · ⚪ {flats} flat",

    "🇪🇹 Ethiopian Securities Exchange\n🗓️ {date}\n\n{body}\n\n{top_line}",

    "💹 Today on the ESX ({date})\n\n{body}\n\nAdvancers: {ups} | Decliners: {downs} | Unchanged: {flats}",

    "🔔 ESX Price Check\n\n{body}\n\n{top_line}\n📅 {date}",

    "📈📉 How ESX stocks are moving | {date}\n\n{body}\n\n{top_line}",
]

# Time zone for the date/time shown in posts. ESX trades on Addis Ababa time (EAT, UTC+3).
POST_TZ = ZoneInfo("Africa/Addis_Ababa")
POST_TZ_LABEL = "EAT"

# Kept with the other generated data (the private data repo on GitHub; see market.DATA_DIR).
STATE_FILE = os.path.join(os.environ.get("BIRRN_DATA_DIR") or os.path.dirname(os.path.abspath(__file__)),
                          ".esx_post_state.json")


def _status(pct):
    return UP if pct > 0 else DOWN if pct < 0 else FLAT


def format_security(r):
    name = NAMES.get(r["symbol"])
    label = f"{r['symbol']} ({name})" if name else r["symbol"]
    pct = r["change_pct"]
    move = "0.00%" if pct == 0 else f"{'▲' if pct > 0 else '▼'} {pct:+.2f}%"
    return f"{_status(pct)} {label}\n     ETB {r['price']:,.2f}  {move}"


SECTIONS = [  # (heading, which securities go under it)
    ("📈 GAINERS", lambda pct: pct > 0),
    ("➖ UNCHANGED", lambda pct: pct == 0),
    ("📉 DECLINERS", lambda pct: pct < 0),
]


def _stocks(rows):
    return [r for r in rows if r["symbol"] not in RATES]


def _body(rows):
    """Grouped list: gainers, unchanged, decliners (empty groups left out), then rate lines."""
    ordered = sorted(_stocks(rows), key=lambda r: -r["change_pct"])
    blocks = []
    for heading, belongs in SECTIONS:
        group = [r for r in ordered if belongs(r["change_pct"])]
        if group:
            blocks.append(heading + "\n\n" + "\n\n".join(format_security(r) for r in group))
    for r in rows:
        if r["symbol"] in RATES:
            blocks.append(f"🏦 {r['symbol']} ({RATES[r['symbol']]}): {r['price']:.2f}%")
    return "\n\n".join(blocks)


def _top_line(rows):
    rows = _stocks(rows)
    movers = [r for r in rows if r["change_pct"] != 0]
    if not movers:
        return "😴 No price changes today."
    best = max(rows, key=lambda r: r["change_pct"])
    worst = min(rows, key=lambda r: r["change_pct"])
    parts = []
    if best["change_pct"] > 0:
        parts.append(f"🚀 Top gainer: {best['symbol']} {best['change_pct']:+.2f}%")
    if worst["change_pct"] < 0:
        parts.append(f"⚠️ Top loser: {worst['symbol']} {worst['change_pct']:+.2f}%")
    return "\n".join(parts)


def _load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_json_atomic(path, data):
    """Write JSON via a temporary file, so a crash mid-write can't leave a half-written file."""
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _save_state(state):
    try:
        write_json_atomic(STATE_FILE, state)
    except OSError:
        pass  # rotation/dedupe just won't persist; posting still works


def _next_template_index():
    """Read the rotation position, advance it, and save it for next time."""
    state = _load_state()
    idx = state.get("next", 0) % len(TEMPLATES)
    state["next"] = (idx + 1) % len(TEMPLATES)
    _save_state(state)
    return idx


def _snapshot(rows):
    return sorted([r["symbol"], r["price"], r["change_pct"]] for r in rows)


def prices_unchanged_since_last_post(rows):
    return _load_state().get("last_posted") == _snapshot(rows)


def remember_posted(rows):
    state = _load_state()
    state["last_posted"] = _snapshot(rows)
    _save_state(state)


def find_new_listings(rows):
    """Securities the bot has never seen before. The very first time this runs, it just records
    what's listed now (so existing companies aren't announced as new) and returns nothing."""
    known = _load_state().get("known_symbols")
    if known is None:
        remember_symbols(rows)
        return []
    return [r for r in rows if r["symbol"] not in set(known)]


def remember_symbols(rows):
    """Add these tickers to the known list. Tickers are never removed, so one that briefly
    drops off the ESX ticker isn't announced again when it comes back."""
    state = _load_state()
    state["known_symbols"] = sorted(set(state.get("known_symbols") or []) | {r["symbol"] for r in rows})
    _save_state(state)


def _post_datetime(dt):
    """e.g. 'Thu 24 Sep 2026 · 12:00 PM EAT'"""
    local = dt.astimezone(POST_TZ)
    hour = local.strftime("%I").lstrip("0")
    return f"{local:%a %d %b %Y} · {hour}:{local:%M %p} {POST_TZ_LABEL}"


# Session labels: the first line of each post, so readers know what kind of update it is.
# (full label, short label for X)
SESSIONS = {
    "preopen": ("🌅 PRE-OPENING · Last close, before trading starts", "🌅 PRE-OPENING"),
    "opening": ("🔔 OPENING · First prices of the day", "🔔 OPENING"),
    "hourly": ("⏱️ HOURLY UPDATE", "⏱️ HOURLY"),
    "closing": ("🏁 CLOSING · Final prices for the day", "🏁 CLOSING"),
}


def build_post(rows, fetched_at, template_index=None, session=None):
    """Return the post text. Uses the next template in rotation unless one is given.
    session (preopen/opening/hourly/closing) adds a label as the first line."""
    if template_index is None:
        template_index = _next_template_index()
    stocks = _stocks(rows)
    post = TEMPLATES[template_index % len(TEMPLATES)].format(
        date=_post_datetime(fetched_at),
        body=_body(rows),
        ups=sum(r["change_pct"] > 0 for r in stocks),
        downs=sum(r["change_pct"] < 0 for r in stocks),
        flats=sum(r["change_pct"] == 0 for r in stocks),
        top_line=_top_line(rows),
    ).strip()
    if session:
        return SESSIONS[session][0] + "\n\n" + post
    return post


# New-listing announcement: sent as its own message, before the regular update, the first time
# a ticker appears. Edit the wording freely. Fields: {symbol} {price} {move} {date}
LISTING_TEMPLATE = (
    "🆕 NEW LISTING ON ESX\n\n"
    "🎉 {symbol} has joined the Ethiopian Securities Exchange!\n\n"
    "💰 First price: ETB {price}{move}\n"
    "📅 {date}\n\n"
    "Welcome to the market! 🇪🇹"
)
LISTING_TEMPLATE_X = "🆕 NEW LISTING ON ESX: {symbol} has joined! 🎉 First price ETB {price}{move} · {date}"


def build_listing_posts(new_rows, fetched_at):
    """One announcement per new security: {"full": [texts], "x": [texts]}."""
    full, x = [], []
    for r in new_rows:
        pct = r["change_pct"]
        fields = dict(symbol=r["symbol"], price=f"{r['price']:,.2f}", date=_post_datetime(fetched_at),
                      move="" if pct == 0 else f"  {'▲' if pct > 0 else '▼'} {pct:+.2f}%")
        full.append(LISTING_TEMPLATE.format(**fields))
        x.append(LISTING_TEMPLATE_X.format(**fields))
    return {"full": full, "x": x}


# Short rotating headers for X, where every character counts. {date} is filled in.
X_HEADERS = [
    "📊 ESX Update · {date}",
    "🇪🇹 ESX Prices · {date}",
    "💹 Today on the ESX · {date}",
    "🔔 ESX Price Check · {date}",
    "📈📉 ESX Movers · {date}",
]


def x_length(text):
    """Approximate X's weighted count: basic Latin/punctuation = 1, emoji and most others = 2.
    Errs on the high side so posts are never rejected for length."""
    n = 0
    for ch in text:
        c = ord(ch)
        light = c <= 0x10FF or 0x2000 <= c <= 0x200D or 0x2010 <= c <= 0x201F or 0x2032 <= c <= 0x2037
        n += 1 if light else 2
    return n


def build_x_posts(rows, fetched_at, template_index, session=None):
    """Compact version for X. Returns a list of posts, split into (1/2), (2/2)... if too long."""
    ordered = sorted(rows, key=lambda r: -r["change_pct"])
    lines = []
    for r in ordered:
        pct = r["change_pct"]
        pct_txt = "0%" if pct == 0 else f"{pct:+.2f}%"
        lines.append(f"{_status(pct)} {r['symbol']} {r['price']:,.2f} {pct_txt}")
    header = X_HEADERS[template_index % len(X_HEADERS)].format(date=_post_datetime(fetched_at))
    if session:
        header = SESSIONS[session][1] + " · " + header

    # Pack lines into as few posts as possible (reserving room for a " (1/2)" marker).
    posts, current = [], []
    for line in lines:
        candidate = "\n".join([header + " (9/9)", ""] + current + [line])
        if current and x_length(candidate) > X_MAX_CHARS:
            posts.append(current)
            current = []
        current.append(line)
    posts.append(current)

    if len(posts) == 1:
        return ["\n".join([header, ""] + posts[0])]
    return ["\n".join([f"{header} ({i}/{len(posts)})", ""] + chunk) for i, chunk in enumerate(posts, 1)]


def redact(text):
    """Remove every configured secret from a message before it is printed or raised.
    (requests puts the full URL - which for Telegram contains the bot token - in its errors.)"""
    text = str(text)
    for secret in (TELEGRAM_BOT_TOKEN, LINKEDIN_ACCESS_TOKEN, X_API_KEY, X_API_SECRET,
                   X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET):
        if secret and len(secret) >= 6:
            text = text.replace(secret, "***")
    return re.sub(r"/bot\d+:[\w-]+", "/bot***", text)


def telegram_call(method, data, files=None, timeout=60):
    """Call a Telegram Bot API method. Retries on rate limits (429, honouring retry_after),
    server errors and dropped connections. Errors never contain the token."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise ESXError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set to post to Telegram.")
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"
    data = {"chat_id": TELEGRAM_CHAT_ID, **data}
    desc = "no answer"
    for attempt in range(4):
        wait = 5 * (attempt + 1)
        try:
            for f in (files or {}).values():  # rewind file objects before a re-send
                if hasattr(f[1], "seek"):
                    f[1].seek(0)
            r = requests.post(url, data=data, files=files, timeout=timeout)
        except (requests.ConnectionError, requests.Timeout) as e:
            desc = redact(type(e).__name__)
        else:
            try:
                j = r.json()
            except ValueError:
                j = {"ok": False, "description": r.text[:200]}
            if j.get("ok"):
                return j.get("result")
            desc = redact(j.get("description") or f"HTTP {r.status_code}")
            if r.status_code == 429:
                wait = int((j.get("parameters") or {}).get("retry_after") or wait) + 1
            elif r.status_code < 500:
                break  # a real rejection (bad chat id, caption too long...): retrying won't help
        if attempt < 3:
            time.sleep(min(wait, 60))
    raise ESXError(f"Telegram rejected {method}: {desc}")


def send_telegram(text, html_mode=False):
    """Post text to the Telegram chat/channel configured above (HTML formatting if html_mode)."""
    data = {"text": text[:4096], "disable_web_page_preview": True}
    if html_mode:
        data["parse_mode"] = "HTML"
    telegram_call("sendMessage", data, timeout=20)


# LinkedIn post text uses "little text format": these characters must be backslash-escaped,
# otherwise the post is rejected or cut off (our posts use ( ) and | for example).
_LI_RESERVED = re.compile(r"([\\|{}@\[\]()<>#*_~])")


def _linkedin_escape(text):
    return _LI_RESERVED.sub(r"\\\1", text)


def send_linkedin(text):
    """Publish text as a LinkedIn post."""
    if not LINKEDIN_ACCESS_TOKEN:
        raise ESXError("LINKEDIN_ACCESS_TOKEN must be set to post to LinkedIn.")
    linkedin_create_post(text)


LINKEDIN_EXPIRED = ("LinkedIn token is expired or invalid - generate a new one (it lasts 60 days) "
                    "and update the LINKEDIN_ACCESS_TOKEN secret.")


def linkedin_headers(json_body=True):
    h = {"Authorization": f"Bearer {LINKEDIN_ACCESS_TOKEN}", "LinkedIn-Version": LINKEDIN_VERSION,
         "X-Restli-Protocol-Version": "2.0.0"}
    if json_body:
        h["Content-Type"] = "application/json"
    return h


def linkedin_author():
    """The URN posts are published as: LINKEDIN_AUTHOR_URN, or the token's own member."""
    if LINKEDIN_AUTHOR_URN:
        return LINKEDIN_AUTHOR_URN
    r = requests.get("https://api.linkedin.com/v2/userinfo",
                     headers={"Authorization": f"Bearer {LINKEDIN_ACCESS_TOKEN}"}, timeout=20)
    if r.status_code == 401:
        raise ESXError(LINKEDIN_EXPIRED)
    r.raise_for_status()
    return f"urn:li:person:{r.json()['sub']}"


def linkedin_create_post(text, content=None, author=None):
    """Publish a LinkedIn post; content = {"media": {...}} for an image or document post."""
    if not LINKEDIN_ACCESS_TOKEN:
        raise ESXError("LINKEDIN_ACCESS_TOKEN must be set to post to LinkedIn.")
    body = {
        "author": author or linkedin_author(),
        "commentary": _linkedin_escape(text[:3000]),  # LinkedIn's post length limit
        "visibility": "PUBLIC",
        "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [],
                         "thirdPartyDistributionChannels": []},
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    if content:
        body["content"] = content
    r = requests.post("https://api.linkedin.com/rest/posts", headers=linkedin_headers(), json=body, timeout=30)
    if r.status_code == 401:
        raise ESXError(LINKEDIN_EXPIRED)
    if r.status_code not in (200, 201):
        try:
            msg = r.json().get("message", r.text[:200])
        except ValueError:
            msg = r.text[:200]
        raise ESXError(f"LinkedIn rejected the post ({r.status_code}): {msg}")


def _x_configured():
    return all([X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET])


def x_auth():
    if not _x_configured():
        raise ESXError("X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN and X_ACCESS_TOKEN_SECRET must all be set.")
    from requests_oauthlib import OAuth1  # only needed for X
    return OAuth1(X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET)


def _x_create(auth, text, reply_to=None, media_ids=None):
    body = {"text": text}
    if reply_to:
        body["reply"] = {"in_reply_to_tweet_id": reply_to}
    if media_ids:
        body["media"] = {"media_ids": list(media_ids)}
    return requests.post("https://api.x.com/2/tweets", json=body, auth=auth, timeout=30)


def x_check(r, what="post"):
    """Turn an X API answer into a clear error (or return the JSON)."""
    if r.status_code == 401:
        raise ESXError("X rejected the keys (401). Re-check all four X secrets.")
    if r.status_code == 402:
        raise ESXError("X says payment required (402): add credits in the X Developer Console.")
    if r.status_code == 403:
        raise ESXError(f"X refused the {what} (403): {_x_error(r)}. If it mentions permissions, set the "
                       "app to 'Read and write' and regenerate the access token + secret.")
    if r.status_code not in (200, 201):
        raise ESXError(f"X rejected the {what} ({r.status_code}): {_x_error(r)}")
    return r.json()


def _x_error(r):
    try:
        j = r.json()
        return (j.get("detail") or j.get("title") or str(j)[:200]).rstrip(".")
    except ValueError:
        return r.text[:200]


def send_x(parts):
    """Post to X. Multiple parts are threaded; if X refuses the reply, they're posted separately."""
    auth = x_auth()
    previous_id = None
    for i, text in enumerate(parts):
        r = _x_create(auth, text, reply_to=previous_id)
        if previous_id and r.status_code == 403:
            r = _x_create(auth, text)  # thread reply refused: post it on its own instead
        if r.status_code == 401:
            raise ESXError("X rejected the keys (401). Re-check all four X secrets.")
        if r.status_code == 402:
            raise ESXError("X says payment required (402): add credits in the X Developer Console.")
        if r.status_code == 403 and i == 0:
            raise ESXError(f"X refused the post (403): {_x_error(r)}. If it mentions permissions, set the "
                           "app to 'Read and write' and regenerate the access token + secret.")
        if r.status_code not in (200, 201):
            raise ESXError(f"X rejected post {i + 1}/{len(parts)} ({r.status_code}): {_x_error(r)}")
        previous_id = r.json()["data"]["id"]


# name -> (send function taking the built posts, "is it configured?" check)
PLATFORMS = {
    "telegram": (lambda p: send_telegram(p["tg"], html_mode=True) if p.get("tg") else send_telegram(p["full"]),
                 lambda: bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)),
    "linkedin": (lambda p: send_linkedin(p["full"]), lambda: bool(LINKEDIN_ACCESS_TOKEN)),
    "x": (lambda p: send_x(p["x"]), _x_configured),
}


class PostError(ESXError):
    """Prices were fetched fine, but at least one platform refused the post."""


def resolve_targets(targets):
    """['all'] -> every configured platform; otherwise the names given."""
    if not targets or targets == ["all"]:
        targets = [name for name, (_, configured) in PLATFORMS.items() if configured()]
        if not targets:
            raise PostError("No platforms configured - set the Telegram, LinkedIn and/or X secrets.")
    return targets


def send_everywhere(posts, targets):
    """Send to each target; one platform failing doesn't stop the others."""
    targets = resolve_targets(targets)
    failures, posted = [], []
    for name in targets:
        if name not in PLATFORMS:
            failures.append(f"{name}: unknown platform (use telegram, linkedin, x or all)")
            continue
        try:
            PLATFORMS[name][0](posts)
            posted.append(name)
            print(f"✅ Posted to {name.upper() if name == 'x' else name.capitalize()}.")
        except (requests.RequestException, ESXError, ImportError) as e:
            msg = redact(e)
            print(f"❌ {name.upper() if name == 'x' else name.capitalize()} failed: {msg}", file=sys.stderr)
            failures.append(f"{name}: {msg}")
    if failures:
        err = PostError("Some posts failed -> " + " | ".join(failures))
        err.posted_somewhere = bool(posted)
        raise err


def append_csv(path, rows, fetched_at):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["fetched_at_utc", "symbol", "price_etb", "change_pct"])
        ts = fetched_at.isoformat(timespec="seconds")
        for r in rows:
            w.writerow([ts, r["symbol"], r["price"], r["change_pct"]])


def run_once(client, args):
    rows = client.get_prices()
    if args.symbols:
        wanted = {s.upper() for s in args.symbols}
        rows = [r for r in rows if r["symbol"] in wanted]
    now = datetime.now(timezone.utc)
    if args.json:
        print(json.dumps({"fetched_at": now.isoformat(), "prices": rows}, indent=2))
    if args.csv:
        append_csv(args.csv, rows, now)  # save history even if a platform fails later
    if args.json:
        return

    # 1. New listings: announced on their own, whichever job spots them first.
    listing_error = None
    new = [] if args.symbols else (find_new_listings(rows) if args.send is not None else [])
    if new:
        ann = build_listing_posts(new, now)
        for n, (full, xtext) in enumerate(zip(ann["full"], ann["x"])):
            print(f"--- NEW LISTING: {new[n]['symbol']} ---\n{full}\n")
            try:
                send_everywhere({"full": full, "x": [xtext]}, args.send or ["telegram"])
                remember_symbols([new[n]])
            except ESXError as e:
                if getattr(e, "posted_somewhere", False):
                    remember_symbols([new[n]])  # announced somewhere; don't repeat it there
                listing_error = e  # still go on to the regular update
    elif args.send is not None and not args.symbols:
        remember_symbols(rows)

    # 2. The regular update.
    try:
        _regular_update(rows, now, args)
    finally:
        if listing_error:
            raise listing_error


def _regular_update(rows, now, args):
    import textpost
    state = _load_state()
    local = now.astimezone(POST_TZ)
    today = local.date().isoformat()
    this_hour = f"{today} {local:%H}"
    posted_on = state.get("posted_on") or {}
    session = args.session
    sending = args.send is not None
    guard = sending and not getattr(args, "force", False)  # --force: manual tests always post
    # Pre-opening and closing go out once a day, however often the job is triggered.
    if guard and session in ("preopen", "closing") and posted_on.get(session) == today:
        print(f"{session} post already sent today - saved, not posted.")
        return
    key = textpost.price_key(rows)
    if guard and args.skip_if_unchanged and state.get("last_prices") == key:
        print("Equity prices and the interbank rate are unchanged since the last post - saved, not posted.")
        return
    # 'Market Open' only for the first live post of the day; later ones are updates.
    if session == "opening" and posted_on.get("opening") == today:
        session = "hourly"
    # Trading-hours posts: one per clock hour (Market Open counts as its hour), changed or not.
    if guard and session in ("opening", "hourly") and posted_on.get("hour") == this_hour:
        print(f"Already posted in the {local:%I %p} hour - saved, not posted.")
        return
    if args.post or sending:
        last = None
        if state.get("last_prices"):
            last = {"prices": state["last_prices"], "label": state.get("last_label"), "date": state.get("last_date")}
        tg, plain = textpost.build(rows, now, session, getattr(args, "csv", None), last)
        idx = args.template if args.template is not None else _next_template_index()
        posts = {"tg": tg, "full": plain, "x": build_x_posts(rows, now, idx, session)}
        print(plain + "\n")
        for i, part in enumerate(posts["x"], 1):
            print(f"--- X version, post {i}/{len(posts['x'])} ({x_length(part)}/{X_MAX_CHARS} chars) ---")
            print(part + "\n")
        if sending:
            def remember():
                st = _load_state()
                st["last_prices"] = key
                st["last_label"] = "last close" if session == "preopen" else textpost.clock(now)
                st["last_date"] = today
                st.setdefault("posted_on", {})[session] = today
                if session in ("opening", "hourly"):
                    st["posted_on"]["hour"] = this_hour
                _save_state(st)
                remember_posted(rows)
            try:
                send_everywhere(posts, args.send or ["telegram"])
            except ESXError as e:
                if getattr(e, "posted_somewhere", False):
                    remember()  # at least one platform got it; don't repeat it there
                raise
            remember()
    else:
        print_table(rows, now)


def main():
    p = argparse.ArgumentParser(description="Fetch ESX (esx.et) security prices.")
    p.add_argument("--symbols", nargs="+", help="only show these symbols, e.g. AWAB WGBX")
    p.add_argument("--csv", help="append each snapshot to this CSV file")
    p.add_argument("--json", action="store_true", help="print JSON instead of a table")
    p.add_argument("--post", action="store_true",
                   help="print a ready-to-post message (rotates through TEMPLATES)")
    p.add_argument("--send", nargs="*", metavar="PLATFORM",
                   help="post the message: --send (Telegram), --send linkedin, --send x, "
                        "--send telegram x ..., or --send all (every configured platform)")
    p.add_argument("--force", action="store_true",
                   help="with --send, post even if this session/hour was already posted (manual tests)")
    p.add_argument("--skip-if-unchanged", action="store_true",
                   help="with --send, don't post if prices are identical to the last post")
    p.add_argument("--session", choices=list(SESSIONS),
                   help="label the post as pre-opening, opening, hourly or closing")
    p.add_argument("--template", type=int, metavar="N",
                   help="with --post, use template N (0-based) instead of the rotation")
    p.add_argument("--watch", type=float, metavar="MINUTES", help="repeat every N minutes (min 5)")
    args = p.parse_args()

    client = ESXClient()
    if not args.watch:
        try:
            run_once(client, args)
        except ESXUnreachable as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(3)  # exit code 3 = esx.et unreachable, nothing was posted (the workflow retries)
        except PostError as e:
            # exit code 4 = prices fetched and saved, but a platform failed. NOT retried by the
            # workflow: a retry would repeat the post on the platforms that did get it.
            print(f"Error: {redact(e)}", file=sys.stderr)
            sys.exit(4)
        except (requests.RequestException, ESXError) as e:
            sys.exit(f"Error: {redact(e)}")
        return

    interval = max(args.watch, 5) * 60  # be gentle with the exchange's server
    while True:
        try:
            run_once(client, args)
        except (requests.RequestException, ESXError) as e:
            print(f"[{datetime.now():%H:%M}] fetch failed: {redact(e)}", file=sys.stderr)
        print()
        time.sleep(interval)


if __name__ == "__main__":
    main()
