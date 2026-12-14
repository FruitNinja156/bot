"""
analytics.py - descriptive market statistics for a month, quarter, half-year or year,
computed from the saved ticker history (data/prices.csv). Used by reports.py.

Everything here is descriptive (what happened), never a forecast or a recommendation.

Definitions (also printed in the report's methodology page):
  close            last ticker snapshot of a trading day
  trading day      a day with data whose close differs from the previous day's close
  period return    last close in the period vs the last close BEFORE the period
                   (or the first close in the period, for data that starts inside it)
  average move     BirrN's own equal-weighted measure (ESX publishes no index): each day, the average close-to-close return of
                   all listed equities, chained from 100. (No share counts are published on the
                   ticker, so a market-cap weighting isn't possible.)
  new listings     enter the average and all statistics from their FIRST TRADED price (the first
                   close that differs from the listing reference price). The move from the
                   reference price to the first trade is reported separately as the "debut".
  volatility       standard deviation of daily returns x sqrt(250), in %
  max drawdown     largest fall from a running peak of closes, in %
"""
import math
import re
import statistics
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, timedelta

from market import RATES, by_day, is_equity, kind, tbill_info, trading_closes

DAYS_PER_YEAR = 250
MIN_OBS_VOL = 5     # daily returns needed before volatility is shown
MIN_OBS_CORR = 10   # common daily returns needed for a correlation
MIN_MOVES_CORR = 5  # days with a price change needed to be in the correlation matrix


# ---- periods --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Period:
    kind: str      # month | quarter | half | year
    start: date
    end: date
    key: str       # 2026-11 | 2026-Q4 | 2026-H2 | 2026
    label: str     # "November 2026" | "Q4 2026" | "H2 2026" | "2026"
    noun: str      # "month" | "quarter" | "half-year" | "year"

    @property
    def title(self):
        return {"month": "Monthly", "quarter": "Quarterly", "half": "Mid-year" if self.key.endswith("H1")
                else "Half-year", "year": "Annual"}[self.kind]


def _month_end(y, m):
    return (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))


def month(y, m):
    return Period("month", date(y, m, 1), _month_end(y, m), f"{y}-{m:02d}", f"{date(y, m, 1):%B %Y}", "month")


def quarter(y, q):
    return Period("quarter", date(y, 3 * q - 2, 1), _month_end(y, 3 * q), f"{y}-Q{q}", f"Q{q} {y}", "quarter")


def half(y, h):
    return Period("half", date(y, 6 * h - 5, 1), _month_end(y, 6 * h), f"{y}-H{h}", f"H{h} {y}", "half-year")


def year(y):
    return Period("year", date(y, 1, 1), date(y, 12, 31), f"{y}", f"{y}", "year")


PERIOD_RE = re.compile(r"^(\d{4})(?:-(?:(\d{1,2})|Q([1-4])|H([12])))?$")


def parse_period(spec):
    """'2026-11', '2026-Q4', '2026-H2' or '2026' -> Period. Raises ValueError otherwise."""
    m = PERIOD_RE.match((spec or "").strip().upper())
    if not m:
        raise ValueError(f"Unknown period {spec!r}: use 2026-11, 2026-Q4, 2026-H2 or 2026.")
    y, mo, q, h = m.groups()
    y = int(y)
    if mo:
        if not 1 <= int(mo) <= 12:
            raise ValueError(f"Bad month in {spec!r}.")
        return month(y, int(mo))
    if q:
        return quarter(y, int(q))
    if h:
        return half(y, int(h))
    return year(y)


def containing(kind_, d):
    if kind_ == "month":
        return month(d.year, d.month)
    if kind_ == "quarter":
        return quarter(d.year, (d.month - 1) // 3 + 1)
    if kind_ == "half":
        return half(d.year, 1 if d.month <= 6 else 2)
    return year(d.year)


def last_completed(kind_, today):
    """The most recent period of this kind that ended before `today`."""
    p = containing(kind_, today)
    return containing(kind_, p.start - timedelta(days=1))


def previous(p):
    return containing(p.kind, p.start - timedelta(days=1))


def weekdays(a, b):
    n, d = 0, a
    while d <= b:
        n += d.weekday() < 5
        d += timedelta(days=1)
    return n


# ---- maths helpers --------------------------------------------------------------------------------
def pct(a, b):
    return 0.0 if not a else (b / a - 1) * 100


def max_drawdown(values):
    peak, worst = None, 0.0
    for v in values:
        peak = v if peak is None or v > peak else peak
        worst = min(worst, pct(peak, v))
    return worst


def annual_vol(rets):
    return statistics.stdev(rets) * math.sqrt(DAYS_PER_YEAR) if len(rets) >= MIN_OBS_VOL else None


def correlation(a, b):
    if len(a) < MIN_OBS_CORR:
        return None
    try:
        return statistics.correlation(a, b)
    except statistics.StatisticsError:  # one of them never moved
        return None


# ---- results --------------------------------------------------------------------------------------
@dataclass
class SecStats:
    sym: str
    start: float
    end: float
    ret: float
    high: float
    low: float
    from_high: float
    vol: float | None
    max_dd: float
    up: int
    down: int
    flat: int
    best_day: tuple | None
    worst_day: tuple | None
    series: list = field(default_factory=list)        # [(date, close)] incl. the base day
    rets: dict = field(default_factory=dict)          # {date: daily return %}
    new: bool = False                                 # first listed during the period
    debut: dict | None = None                         # listing reference -> first trade


@dataclass
class Report:
    period: Period
    days: list                      # trading days in the period
    base_day: date | None
    data_start: date
    coverage: float                 # trading days with data / weekdays in the period
    partial: bool                   # data starts after the period starts
    equities: list                  # [SecStats], best return first
    index: list                     # [(date, level)] equal-weighted, from 100 at base
    index_stats: dict
    breadth: list                   # [(date, advancers, decliners, unchanged)]
    corr: tuple | None              # (symbols, matrix)
    sub: tuple | None               # (labels, {sym: [ret|None]}, [index ret|None])
    rate: dict | None               # IBMM summary
    tbills: list
    new_listings: list
    exits: list
    prev_index_ret: float | None
    inception: dict                 # since-data-start view
    narrative: list = field(default_factory=list)


def _closes(snaps):
    tc = trading_closes(by_day(snaps))
    return OrderedDict((d, {s: v[0] for s, v in data.items()}) for d, data in tc.items())


def _entry_days(prices):
    """{symbol: first day it counts in the statistics}. Securities on the ticker when the data
    starts count from day one; later listings from their first traded price (the first close
    that differs from the listing reference price), so the listing-day jump is not a "return"."""
    days = list(prices)
    first, entry = {}, {}
    for d in days:
        for s, px in prices[d].items():
            if s not in first:
                first[s] = (d, px)
                if d == days[0]:
                    entry[s] = d
            elif s not in entry and px != first[s][1]:
                entry[s] = d
    for s, (d, _) in first.items():
        entry.setdefault(s, d)  # never traded away from the reference price
    return first, entry


def debut(sym, prices, first, entry):
    """Listing reference price -> first traded close, for securities listed after data start."""
    d0, ref = first[sym]
    if d0 == list(prices)[0]:
        return None
    d1 = entry[sym]
    px = prices[d1][sym]
    return dict(listed=d0, ref=ref, first_trade=d1 if d1 != d0 else None, price=px, ret=pct(ref, px))


def _ew_index(prices, seq, syms, entry=None):
    """Equal-weighted index over consecutive days in seq. Returns ([(d, level)], {d: day return})."""
    entry = entry or {}
    level, out, day_rets = 100.0, [(seq[0], 100.0)], {}
    for prev, d in zip(seq, seq[1:]):
        rs = [pct(prices[prev][s], prices[d][s]) for s in syms
              if s in prices[prev] and s in prices[d] and prev >= entry.get(s, prev)]
        r = sum(rs) / len(rs) if rs else 0.0
        level *= 1 + r / 100
        out.append((d, level))
        day_rets[d] = r
    return out, day_rets


def _sec_stats(sym, prices, seq, in_days, entry):
    pts = [(d, prices[d][sym]) for d in seq if sym in prices[d] and d >= entry[sym]]
    inside = [(d, p) for d, p in pts if d in in_days]
    if not inside:
        return None
    rets = {d: pct(p0, p) for (_, p0), (d, p) in zip(pts, pts[1:])}
    r = list(rets.values())
    hi, lo, end = max(p for _, p in inside), min(p for _, p in inside), pts[-1][1]
    return SecStats(
        sym=sym, start=pts[0][1], end=end, ret=pct(pts[0][1], end), high=hi, low=lo,
        from_high=pct(hi, end), vol=annual_vol(r), max_dd=max_drawdown(p for _, p in pts),
        up=sum(x > 0 for x in r), down=sum(x < 0 for x in r), flat=sum(x == 0 for x in r),
        best_day=max(rets.items(), key=lambda kv: kv[1]) if rets else None,
        worst_day=min(rets.items(), key=lambda kv: kv[1]) if rets else None,
        series=pts, rets=rets,
    )


def _buckets(p, days):
    """Sub-periods for the heat map: ISO weeks for a month report, months otherwise."""
    groups = OrderedDict()
    for d in days:
        if p.kind == "month":
            monday = d - timedelta(days=d.weekday())
            groups.setdefault(f"Wk of {monday:%d %b}", []).append(d)
        else:
            groups.setdefault(f"{d:%b}", []).append(d)
    return groups


def compute(snaps, p):
    """All statistics for period p. Raises ValueError if there is no data in the period."""
    prices = _closes(snaps)
    all_days = list(prices)
    if not all_days:
        raise ValueError("The price history is empty.")
    in_days = [d for d in all_days if p.start <= d <= p.end]
    if not in_days:
        raise ValueError(f"No trading days with data in {p.label}.")
    before = [d for d in all_days if d < p.start]
    base = before[-1] if before else None
    seq = ([base] if base else []) + in_days

    first, entry = _entry_days(prices)
    first_seen = {s: d for s, (d, _) in first.items()}

    syms = sorted({s for d in in_days for s in prices[d]})
    eq_syms = [s for s in syms if is_equity(s)]
    stats = [st for s in eq_syms if (st := _sec_stats(s, prices, seq, set(in_days), entry))]
    stats.sort(key=lambda st: -st.ret)

    index, idx_rets = _ew_index(prices, seq, eq_syms, entry)
    ir = list(idx_rets.values())
    best = max(idx_rets.items(), key=lambda kv: kv[1]) if idx_rets else None
    worst = min(idx_rets.items(), key=lambda kv: kv[1]) if idx_rets else None
    index_stats = dict(ret=pct(index[0][1], index[-1][1]), level=index[-1][1], vol=annual_vol(ir),
                       max_dd=max_drawdown(v for _, v in index), best=best, worst=worst,
                       up=sum(x > 0 for x in ir), down=sum(x < 0 for x in ir))

    breadth = []
    for d in in_days:
        rs = [st.rets[d] for st in stats if d in st.rets]
        breadth.append((d, sum(r > 0 for r in rs), sum(r < 0 for r in rs), sum(r == 0 for r in rs)))

    # correlation of daily returns (equities that moved at all)
    corr = None
    movers = [st for st in stats if len(st.rets) >= MIN_OBS_CORR
              and sum(v != 0 for v in st.rets.values()) >= MIN_MOVES_CORR]
    if len(movers) >= 3:
        names = sorted(st.sym for st in movers)
        by = {st.sym: st.rets for st in movers}
        mat = []
        for a in names:
            row = []
            for b in names:
                common = sorted(set(by[a]) & set(by[b]))
                row.append(1.0 if a == b else correlation([by[a][d] for d in common], [by[b][d] for d in common]))
            mat.append(row)
        corr = (names, mat)

    # sub-period heat map
    groups = _buckets(p, in_days)
    sub = None
    if len(groups) >= 2:
        labels, table, idx_sub = list(groups), {}, []
        level = dict(index)
        prev_end = base
        for g, ds in groups.items():
            end = ds[-1]
            start_ref = prev_end or ds[0]
            idx_sub.append(pct(level[start_ref], level[end]) if start_ref in level else None)
            for st in stats:
                px = dict(st.series)
                a = px.get(start_ref) or next((px[d] for d in ds if d in px), None)
                b = next((px[d] for d in reversed(ds) if d in px), None)
                table.setdefault(st.sym, []).append(pct(a, b) if a and b else None)
            prev_end = end
        sub = (labels, table, idx_sub)

    # interbank rate
    rate = None
    for sym, desc in RATES.items():
        pts = [(d, prices[d][sym]) for d in in_days if sym in prices[d]]
        if pts:
            vals = [v for _, v in pts]
            start_v = prices[base][sym] if base and sym in prices[base] else vals[0]
            rate = dict(sym=sym, desc=desc, start=start_v, end=vals[-1], low=min(vals), high=max(vals),
                        avg=sum(vals) / len(vals), series=pts)
            break

    tbills = []
    for s in syms:
        if kind(s) == "tbill":
            info = tbill_info(s)
            last = next(prices[d][s] for d in reversed(in_days) if s in prices[d])
            tbills.append(dict(sym=s, tenor=info[0] if info else None, maturity=info[1] if info else None,
                               price=last, first_seen=first_seen[s]))
    tbills.sort(key=lambda t: (t["maturity"] or date.max, t["sym"]))

    new_listings = sorted(s for s in syms if first_seen[s] > all_days[0] and p.start <= first_seen[s] <= p.end)
    for st in stats:
        st.new = st.sym in new_listings
        st.debut = debut(st.sym, prices, first, entry)
    exits = sorted(s for s in (prices[base] if base else {}) if s not in prices[in_days[-1]])

    prev_ret = None
    pp = previous(p)
    pp_days = [d for d in all_days if pp.start <= d <= pp.end]
    if pp_days and len(pp_days) >= 0.5 * weekdays(pp.start, pp.end):
        pb = [d for d in all_days if d < pp.start]
        pseq = ([pb[-1]] if pb else []) + pp_days
        pidx, _ = _ew_index(prices, pseq, [s for s in eq_syms if any(s in prices[d] for d in pseq)], entry)
        prev_ret = pct(pidx[0][1], pidx[-1][1])

    upto = [d for d in all_days if d <= in_days[-1]]
    inc_syms = sorted({s for d in upto for s in prices[d] if is_equity(s)})
    inc_index, _ = _ew_index(prices, upto, inc_syms, entry)
    inc_rets = {}
    for s in inc_syms:
        pts = [prices[d][s] for d in upto if s in prices[d] and d >= entry[s]]
        if pts and s in prices[in_days[-1]]:
            inc_rets[s] = (entry[s], pts[0], pts[-1], pct(pts[0], pts[-1]))
    inception = dict(start=all_days[0], index=inc_index, ret=pct(100, inc_index[-1][1]), secs=inc_rets)

    rep = Report(
        period=p, days=in_days, base_day=base, data_start=all_days[0],
        coverage=len(in_days) / max(1, weekdays(p.start, p.end)),
        partial=all_days[0] > p.start, equities=stats, index=index, index_stats=index_stats,
        breadth=breadth, corr=corr, sub=sub, rate=rate, tbills=tbills, new_listings=new_listings,
        exits=exits, prev_index_ret=prev_ret, inception=inception,
    )
    rep.narrative = narrative(rep)
    return rep


# ---- words ------------------------------------------------------------------------------------------
def fp(v, dec=2):
    return "0.00%" if abs(v) < 0.005 else f"{v:+.{dec}f}%"


def _d(d):
    return f"{d.day} {d:%b}"


def narrative(r):
    """Plain, descriptive sentences for the executive summary (no opinions, no advice)."""
    p, ix, eq = r.period, r.index_stats, r.equities
    out = []
    if not eq:
        return [f"No listed equity prices were recorded in {p.label}."]
    move = "rose" if ix["ret"] > 0.005 else "fell" if ix["ret"] < -0.005 else "was unchanged"
    if move == "was unchanged":
        s = f"The average listed equity was unchanged in {p.label}"
    else:
        s = f"Listed equities {move} {abs(ix['ret']):.2f}% on average in {p.label}"
    s += f", over {len(r.days)} trading day{'s' * (len(r.days) != 1)}"
    if r.prev_index_ret is not None:
        s += f", after {fp(r.prev_index_ret)} in the previous {p.noun}"
    out.append(s + ".")
    up = sum(st.ret > 0.005 for st in eq)
    down = sum(st.ret < -0.005 for st in eq)
    out.append(f"{up} of {len(eq)} listed equities ended the {p.noun} higher, {down} lower and "
               f"{len(eq) - up - down} unchanged.")
    best, worst = eq[0], eq[-1]
    if best.ret > 0.005:
        out.append(f"{best.sym} was the strongest performer ({fp(best.ret)}, ETB {best.start:,.2f} → {best.end:,.2f}).")
    if worst.ret < -0.005:
        out.append(f"{worst.sym} was the weakest ({fp(worst.ret)}, ETB {worst.start:,.2f} → {worst.end:,.2f}).")
    adv_days = sum(a > d for _, a, d, _ in r.breadth)
    dec_days = sum(d > a for _, a, d, _ in r.breadth)
    out.append(f"Advancers outnumbered decliners on {adv_days} trading day{'s' * (adv_days != 1)} and "
               f"decliners outnumbered advancers on {dec_days}.")
    if ix["best"] and ix["worst"] and (ix["best"][1] > 0 or ix["worst"][1] < 0):
        out.append(f"The largest average daily gain was {fp(ix['best'][1])} on {_d(ix['best'][0])}; "
                   f"the largest average daily fall was {fp(ix['worst'][1])} on {_d(ix['worst'][0])}.")
    vols = [st for st in eq if st.vol]
    if len(vols) >= 2:
        hi, lo = max(vols, key=lambda st: st.vol), min(vols, key=lambda st: st.vol)
        out.append(f"{hi.sym} was the most volatile equity (annualised volatility {hi.vol:.1f}%), "
                   f"{lo.sym} the least ({lo.vol:.1f}%).")
    dd = min(eq, key=lambda st: st.max_dd)
    if dd.max_dd < -0.5:
        out.append(f"The deepest peak-to-trough decline was {dd.sym}'s {abs(dd.max_dd):.2f}%.")
    if r.rate:
        rt = r.rate
        out.append(f"The {rt['desc']} ({rt['sym']}) moved from {rt['start']:.2f}% to {rt['end']:.2f}%, "
                   f"averaging {rt['avg']:.2f}% (range {rt['low']:.2f}%–{rt['high']:.2f}%).")
    for st in eq:
        db = st.debut
        if st.new and db and db["first_trade"]:
            out.append(f"{st.sym} joined the ticker on {_d(db['listed'])} at a reference price of ETB {db['ref']:,.2f} "
                       f"and first traded at ETB {db['price']:,.2f} on {_d(db['first_trade'])} ({fp(db['ret'])}); "
                       f"its statistics in this report start from that first trade.")
        elif st.new and db:
            out.append(f"{st.sym} joined the ticker on {_d(db['listed'])} at ETB {db['ref']:,.2f} and has not "
                       f"traded away from that price yet.")
    others = [s for s in r.new_listings if not any(st.sym == s for st in eq)]
    if others:
        out.append("Also new on the ticker this " + p.noun + ": " + ", ".join(others) + ".")
    if r.exits:
        out.append("No longer on the ticker at the end of the " + p.noun + ": " + ", ".join(r.exits) + ".")
    return out
