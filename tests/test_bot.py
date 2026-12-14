"""Offline tests: nothing here contacts esx.et or posts anywhere.  Run:  python -m pytest -q"""
import csv
import os
import sys
from datetime import date, datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import analytics as A  # noqa: E402
import esx_bot as bot  # noqa: E402
import market  # noqa: E402
import publish  # noqa: E402


# ---- helpers ------------------------------------------------------------------------------------
def write_history(path, days):
    """days = [(date, {symbol: (price, change)})]: one 12:45 UTC (3:45 PM EAT) snapshot per day."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["fetched_at_utc", "symbol", "price_etb", "change_pct"])
        for d, data in days:
            ts = datetime(d.year, d.month, d.day, 12, 45, tzinfo=timezone.utc).isoformat(timespec="seconds")
            for s, (p, c) in data.items():
                w.writerow([ts, s, p, c])


def weekdays(start, n):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


@pytest.fixture
def history(tmp_path):
    """Oct 30 2026 + all of November: AAA rises 1/day, BBB falls, NEWX lists 10 Nov at 500 then
    trades at 1500 on 12 Nov, IBMM rate, one T-bill."""
    days = []
    for i, d in enumerate([date(2026, 10, 30)] + weekdays(date(2026, 11, 2), 21)):
        data = {"AAA": (100 + i, 1.0), "BBB": (200 - i, -0.5), "IBMM": (13 + (i % 3), 0.0),
                "TBL91D270311": (1000.0, 0.0)}
        if d >= date(2026, 11, 10):
            data["NEWX"] = (500.0 if d < date(2026, 11, 12) else 1500.0 + (d.day - 12), 0.0)
        days.append((d, data))
    path = tmp_path / "prices.csv"
    write_history(path, days)
    return str(path)


# ---- esx_bot ------------------------------------------------------------------------------------
def test_parse_ticker_accepts_commas_and_drops_bad_rows(capsys):
    rows = bot.parse_ticker([
        {"symbol": "AWAB", "price": "2,273.34", "change": "-0.19"},
        {"symbol": "TELE", "price": 402.67, "change": None},
        {"symbol": "BAD", "price": "n/a"},
        {"symbol": "ZERO", "price": 0},
        {"price": 5},
    ])
    assert rows == [{"symbol": "AWAB", "price": 2273.34, "change_pct": -0.19},
                    {"symbol": "TELE", "price": 402.67, "change_pct": 0.0}]
    assert "Ignored 3" in capsys.readouterr().err


@pytest.mark.parametrize("data", [[], None, "oops", [{"symbol": "X"}]])
def test_parse_ticker_refuses_to_post_nothing(data):
    with pytest.raises(bot.ESXError):
        bot.parse_ticker(data)


def test_redact_hides_tokens(monkeypatch):
    monkeypatch.setattr(bot, "TELEGRAM_BOT_TOKEN", "123456:ABCdef_secret")
    msg = "HTTPSConnectionPool: Max retries exceeded with url: /bot123456:ABCdef_secret/sendPhoto"
    assert "secret" not in bot.redact(msg)
    assert "secret" not in bot.redact("url: /bot999999:Other-Token_x/sendMessage")


def test_platform_failure_is_a_post_error_not_a_fetch_error(monkeypatch):
    def boom(_):
        raise bot.ESXError("token expired")
    monkeypatch.setitem(bot.PLATFORMS, "telegram", (boom, lambda: True))
    with pytest.raises(bot.PostError):
        bot.send_everywhere({"full": "x", "x": ["x"]}, ["telegram"])


# ---- market -------------------------------------------------------------------------------------
def test_kinds_and_tbill_decoding():
    assert market.kind("IBMM") == "rate"
    assert market.kind("TBL364D261224") == "tbill"
    assert market.kind("TELE") == "equity"
    assert market.tbill_info("TBL91D270311") == (91, date(2027, 3, 11))


def test_identical_day_is_not_a_trading_day(tmp_path):
    d1, d2, d3 = date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9)
    same = {"AAA": (10.0, 1.0)}
    path = tmp_path / "p.csv"
    write_history(path, [(d1, same), (d2, same), (d3, {"AAA": (11.0, 10.0)})])
    tc = market.trading_closes(market.by_day(market.load_history(path)))
    assert list(tc) == [d1, d3]


# ---- analytics ----------------------------------------------------------------------------------
def test_periods():
    assert A.parse_period("2026-11").start == date(2026, 11, 1)
    assert A.parse_period("2026-q4").end == date(2026, 12, 31)
    assert A.parse_period("2027-H1").title == "Mid-year"
    assert A.parse_period("2026").kind == "year"
    for bad in ("2026-13", "26-1", "2026-Q5", "x; rm -rf /"):
        with pytest.raises(ValueError):
            A.parse_period(bad)
    assert A.last_completed("month", date(2027, 1, 4)).key == "2026-12"
    assert A.last_completed("quarter", date(2027, 1, 4)).key == "2026-Q4"
    assert A.last_completed("half", date(2027, 7, 1)).key == "2027-H1"


def test_max_drawdown():
    assert A.max_drawdown([100, 120, 90, 130]) == pytest.approx(-25.0)
    assert A.max_drawdown([1, 2, 3]) == 0


def test_compute_month(history):
    r = A.compute(market.load_history(history), A.parse_period("2026-11"))
    assert len(r.days) == 21 and r.base_day == date(2026, 10, 30)
    by = {s.sym: s for s in r.equities}
    assert set(by) == {"AAA", "BBB", "NEWX"}           # rates and T-bills are not equities
    assert by["AAA"].ret == pytest.approx((121 / 100 - 1) * 100)
    assert by["BBB"].ret < 0 and by["BBB"].max_dd < 0
    # new listing: measured from its first trade (1500), the 500 -> 1500 debut is reported apart
    assert by["NEWX"].start == 1500.0 and by["NEWX"].new
    assert by["NEWX"].debut["ret"] == pytest.approx(200.0)
    assert r.index_stats["ret"] < 50                     # the debut jump is NOT in the index
    assert r.new_listings == ["NEWX"] and r.tbills[0]["tenor"] == 91
    assert r.rate["sym"] == "IBMM"
    assert any("NEWX joined the ticker" in s for s in r.narrative)
    assert not any("buy" in s.lower() or "sell" in s.lower() for s in r.narrative)


# ---- publish ------------------------------------------------------------------------------------
def test_fit_x_respects_limit():
    cap = "📘 Title line\n\n" + "\n".join(f"🟢 line number {i} with some words" for i in range(20)) + "\n#ESX #BirrN"
    out = publish.fit_x(cap, 280)
    assert bot.x_length(out) <= 280 and out.startswith("📘 Title line") and out.endswith("#BirrN")


def test_publish_never_repeats_a_platform(tmp_path, monkeypatch):
    monkeypatch.setattr(publish, "STATE_FILE", str(tmp_path / "published.json"))
    monkeypatch.setattr(bot, "TELEGRAM_BOT_TOKEN", "1:x")
    monkeypatch.setattr(bot, "TELEGRAM_CHAT_ID", "@c")
    img = tmp_path / "a.png"
    img.write_bytes(b"png")
    sent = []
    monkeypatch.setattr(publish, "telegram_photo", lambda p, c: sent.append("tg"))

    def li_fail(*a):
        raise bot.ESXError("LinkedIn down")
    monkeypatch.setattr(publish, "linkedin_image", li_fail)
    with pytest.raises(publish.PublishError):
        publish.publish("daily:2026-12-11", str(img), "cap", ["telegram", "linkedin"])
    assert sent == ["tg"] and not publish.is_complete("daily:2026-12-11")
    monkeypatch.setattr(publish, "linkedin_image", lambda *a: sent.append("li"))
    publish.publish("daily:2026-12-11", str(img), "cap", ["telegram", "linkedin"])  # retry
    assert sent == ["tg", "li"] and publish.is_complete("daily:2026-12-11")


# ---- recaps & reports (slower: they draw) ------------------------------------------------------
def test_recap_skips_posting_on_holiday(history, tmp_path, monkeypatch):
    import recap
    snaps = market.load_history(history)
    # add a holiday: Dec 1 identical to Nov 30
    last = list(snaps)[-1]
    snaps[last + timedelta(days=1)] = snaps[last]
    posted = []
    monkeypatch.setattr(recap, "_publish", lambda key, built: posted.append(key) or True)
    assert recap.auto(snaps, (last + timedelta(days=1)).date(), str(tmp_path), True)
    assert posted == []
    assert recap.auto(snaps, last.date(), str(tmp_path), True)  # Mon 30 Nov: a real trading day
    assert posted == ["daily:2026-11-30"]


def test_report_builds_print_pdf_and_carousel(history, tmp_path):
    import reports
    b = reports.build(market.load_history(history), A.parse_period("2026-11"), str(tmp_path), date(2026, 12, 1))
    assert len(b.slides) == reports.N_SLIDES and all(os.path.getsize(p) > 20_000 for p in b.slides)
    for pdf, pages in ((b.pdf, 10), (b.carousel, reports.N_SLIDES)):
        with open(pdf, "rb") as f:
            data = f.read()
        assert data.startswith(b"%PDF")
        assert data.count(b"/Type /Page") - data.count(b"/Type /Pages") == pages
    assert "ESX Monthly Report" in b.full and "not investment advice" in b.full
    assert bot.x_length(publish.fit_x(b.short)) <= 280
    assert not list(tmp_path.rglob("*.txt"))


def test_telegram_album_request(tmp_path, monkeypatch):
    monkeypatch.setattr(bot, "TELEGRAM_BOT_TOKEN", "1:t")
    monkeypatch.setattr(bot, "TELEGRAM_CHAT_ID", "@c")
    imgs = []
    for i in range(3):
        p = tmp_path / f"{i}.png"
        p.write_bytes(b"png")
        imgs.append(str(p))
    seen = {}

    def post(url, data=None, files=None, timeout=None):
        seen.update(url=url, data=data, files=sorted(files))
        return FakeResp(200, {"ok": True, "result": []})
    monkeypatch.setattr(bot.requests, "post", post)
    publish.telegram_album(imgs, "caption")
    import json as _j
    media = _j.loads(seen["data"]["media"])
    assert seen["url"].endswith("/sendMediaGroup") and seen["files"] == ["p0", "p1", "p2"]
    assert media[0]["caption"] == "caption" and "caption" not in media[1]


def test_due_logic(history, tmp_path, monkeypatch):
    import reports
    monkeypatch.setattr(publish, "STATE_FILE", str(tmp_path / "published.json"))
    snaps = market.load_history(history)
    assert reports.find_due(snaps, date(2026, 12, 1)).key == "2026-11"
    assert reports.find_due(snaps, date(2026, 12, 20)) is None  # outside the 10-day window
    publish.set_fields("report:2026-11", complete=True)
    assert reports.find_due(snaps, date(2026, 12, 1)) is None   # never twice


# ---- platform request shapes (fake HTTP, nothing is sent) ---------------------------------------
class FakeResp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body or {}, headers or {}
        self.text = str(self._body)
        self.ok = status < 400

    def json(self):
        return self._body

    def raise_for_status(self):
        if not self.ok:
            raise bot.requests.HTTPError(str(self.status_code))


def test_platform_requests(tmp_path, monkeypatch):
    monkeypatch.setattr(publish, "STATE_FILE", str(tmp_path / "published.json"))
    monkeypatch.setattr(publish.time, "sleep", lambda s: None)
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)
    for k, v in dict(TELEGRAM_BOT_TOKEN="1:t", TELEGRAM_CHAT_ID="@c", LINKEDIN_ACCESS_TOKEN="li",
                     X_API_KEY="a", X_API_SECRET="b", X_ACCESS_TOKEN="c", X_ACCESS_TOKEN_SECRET="d").items():
        monkeypatch.setattr(bot, k, v)
    png, pdf = tmp_path / "c.png", tmp_path / "r.pdf"
    png.write_bytes(b"\x89PNG")
    pdf.write_bytes(b"%PDF")
    calls = []
    tg_attempts = {"n": 0}

    def post(url, **kw):
        calls.append(("POST", url.split("?")[0].replace("/bot1:t/", "/bot/"), kw))
        if "telegram" in url:
            tg_attempts["n"] += 1
            if tg_attempts["n"] == 1:  # first call is rate-limited, then succeeds
                return FakeResp(429, {"ok": False, "parameters": {"retry_after": 1}})
            return FakeResp(200, {"ok": True, "result": {}})
        if "initializeUpload" in url:
            k = "image" if "/images" in url else "document"
            return FakeResp(200, {"value": {"uploadUrl": "https://upload.example/x", k: f"urn:li:{k}:1"}})
        if url.endswith("/rest/posts"):
            return FakeResp(201)
        if url.endswith("/2/media/upload"):
            return FakeResp(200, {"data": {"id": "777"}})
        if url.endswith("/2/tweets"):
            return FakeResp(201, {"data": {"id": "1"}})
        raise AssertionError(url)

    def get(url, **kw):
        if "userinfo" in url:
            return FakeResp(200, {"sub": "abc"})
        return FakeResp(200, {"status": "AVAILABLE"})

    monkeypatch.setattr(bot.requests, "post", post)
    monkeypatch.setattr(bot.requests, "get", get)
    monkeypatch.setattr(bot.requests, "put", lambda url, **kw: FakeResp(201))
    monkeypatch.setattr(bot, "x_auth", lambda: None)

    publish.publish("report:2026-11", str(png), "Long caption", ["telegram", "linkedin", "x"],
                    document=str(pdf), title="ESX Monthly Market Report", caption_x="short")
    urls = [u for _, u, _ in calls]
    assert urls.count("https://api.telegram.org/bot/sendPhoto") == 2      # 429 then success
    assert "https://api.telegram.org/bot/sendDocument" in urls
    li_post = next(kw for _, u, kw in calls if u.endswith("/rest/posts"))["json"]
    assert li_post["author"] == "urn:li:person:abc"
    assert li_post["content"]["media"] == {"id": "urn:li:document:1", "title": "ESX Monthly Market Report"}
    tweet = next(kw for _, u, kw in calls if u.endswith("/2/tweets"))["json"]
    assert tweet == {"text": "short", "media": {"media_ids": ["777"]}}
    assert publish.is_complete("report:2026-11")


def test_daily_and_weekly_images(history, tmp_path):
    import recap
    snaps = market.load_history(history)
    png, cap = recap.daily(snaps, date(2026, 11, 30), str(tmp_path))
    assert os.path.getsize(png) > 50_000
    assert cap.startswith("📊 ESX Daily Close") and "T-Bills: 1 Listed" in cap
    assert "TBL" not in cap.split("T-Bills")[0]          # T-bills are not counted as equities
    png, cap = recap.weekly(snaps, date(2026, 11, 27), str(tmp_path))
    assert cap.startswith("📅 ESX Week in Review") and os.path.getsize(png) > 50_000
    assert not list(tmp_path.rglob("*.txt"))                # no caption files any more


def test_data_dir_is_configurable(tmp_path):
    import subprocess
    code = ("import market, esx_bot, publish, sys;"
            "print(market.PRICES_CSV); print(esx_bot.STATE_FILE); print(publish.STATE_FILE)")
    env = dict(os.environ, BIRRN_DATA_DIR=str(tmp_path))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))).stdout.split()
    assert all(p.startswith(str(tmp_path)) for p in out) and len(out) == 3


# ---- hourly text posts ----------------------------------------------------------------------------
def test_text_post_layout(history):
    import textpost
    now = datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)  # 11:00 AM EAT
    rows = [{"symbol": "AAA", "price": 121.0, "change_pct": 0.83}, {"symbol": "BBB", "price": 179.0, "change_pct": -0.5},
            {"symbol": "CCC", "price": 50.0, "change_pct": 0.0},
            {"symbol": "IBMM", "price": 14.0, "change_pct": 0.0}, {"symbol": "TBL91D270311", "price": 1000.0, "change_pct": 0}]
    last = {"prices": {"AAA": 120.0, "BBB": 179.0, "CCC": 50.0}, "label": "10:00 AM", "date": "2026-11-30"}
    tg, plain = textpost.build(rows, now, "hourly", history, last)
    assert tg.startswith("<b>⏱️ ESX Market Update</b>") and "Index" not in tg
    assert "<b>Moving today · 2</b>" in tg and "🟢 <b>AAA</b>  121.00  ▲ 0.83%" in tg and "🔴 <b>BBB</b>" in tg
    assert "Unchanged · 1" in plain and "CCC 50.00" in plain
    assert "🔄 Since the 10:00 AM update: AAA moved" in plain
    assert "TBL91D270311" not in tg and "T-bills: 1 listed · no changes" in plain
    assert "Interbank rate: 14.00%" in plain and "<" not in plain
    tg, _ = textpost.build(rows, now, "preopen", history, last)
    assert "Moved in the last session · 2" in tg and "🔄" not in tg


def test_post_gating_through_a_day(tmp_path, monkeypatch):
    import argparse
    monkeypatch.setattr(bot, "STATE_FILE", str(tmp_path / "state.json"))
    sent = []
    monkeypatch.setattr(bot, "send_everywhere", lambda posts, targets: sent.append(posts["full"].split("\n")[0]))

    def run(session, price, chg=0.0, hhmm=(6, 0), force=False):
        args = argparse.Namespace(session=session, send=["telegram"], skip_if_unchanged=False, post=False,
                                  template=None, csv=None, force=force)
        rows = [{"symbol": "AAA", "price": price, "change_pct": chg}, {"symbol": "IBMM", "price": 14.0, "change_pct": 0}]
        bot._regular_update(rows, datetime(2026, 12, 14, *hhmm, tzinfo=timezone.utc), args)

    run("preopen", 100, 2.0, (6, 15))
    run("preopen", 100, 2.0, (6, 30))                 # triggered again: once a day
    run("opening", 100, 0.0, (6, 35))                 # 9:35 AM: Market Open posts even with no trades
    run("opening", 101, 1.0, (6, 45))                 # 9:45 AM: same clock hour -> not again
    run("hourly", 101, 1.0, (7, 0))                   # 10 AM: posts (moved since 9:35)
    run("hourly", 101, 1.0, (8, 0))                   # 11 AM: posts even though nothing changed
    run("hourly", 101, 1.0, (8, 4))                   # retry in the same hour: not again
    run("hourly", 101, 1.0, (8, 20), force=True)      # manual test with force: posts
    run("closing", 101, 1.0, (12, 45))
    run("closing", 101, 1.0, (12, 50))                # triggered again: once a day
    assert sent == ["🌅 ESX Pre-Opening", "🔔 ESX Market Open", "⏱️ ESX Market Update", "⏱️ ESX Market Update",
                    "⏱️ ESX Market Update", "🏁 ESX Market Close"]


def test_quiet_hour_layout():
    import textpost
    now = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)  # 12:00 PM EAT
    rows = [{"symbol": "AAA", "price": 121.0, "change_pct": 0.83}, {"symbol": "CCC", "price": 50.0, "change_pct": 0.0},
            {"symbol": "IBMM", "price": 14.0, "change_pct": 0.0}]
    last = {"prices": {"AAA": 121.0, "CCC": 50.0}, "label": "11:00 AM", "date": "2026-12-14"}
    tg, plain = textpost.build(rows, now, "hourly", None, last)
    assert "⏸️ <b>Quiet hour: no price changes since 11:00 AM</b>" in tg
    assert "Today so far: ▲ 1 up · 1 flat · ▼ 0 down" in plain and "AAA 121.00  ·  CCC 50.00" in plain
    assert "Moving today" not in plain and "Interbank rate: 14.00%" in plain
    tg, _ = textpost.build(rows, now, "closing", None, last)  # the close always gets the full layout
    assert "Moved today · 1" in tg and "Quiet hour" not in tg
