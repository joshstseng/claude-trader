"""The daily VIX close for Bumi: Cboe's public history file first, Yahoo as the backup. Only a value dated the
expected session counts as fresh; anything else is reported as stale so Bumi makes no new buys."""

from __future__ import annotations

import csv
import io
import json
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
CBOE_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?range=2y&interval=1d"
LOW, HIGH = 5.0, 200.0


@dataclass
class VixData:
    series: dict[date, float]
    source: str | None
    fresh: bool
    note: str


def _get(url: str, timeout: float = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _clean(rows: dict[date, float]) -> dict[date, float]:
    return {d: v for d, v in rows.items() if LOW <= v <= HIGH}


def parse_cboe(text: str) -> dict[date, float]:
    out = {}
    for r in csv.DictReader(io.StringIO(text)):
        try:
            out[datetime.strptime(r["DATE"].strip(), "%m/%d/%Y").date()] = float(r["CLOSE"])
        except (KeyError, ValueError, AttributeError):
            continue
    return _clean(out)


def parse_yahoo(raw: str, today_final: date | None = None) -> dict[date, float]:
    r = json.loads(raw)["chart"]["result"][0]
    out = {}
    for t, c in zip(r.get("timestamp") or [], r["indicators"]["quote"][0].get("close") or []):
        if c is not None:
            out[datetime.fromtimestamp(t, NY).date()] = float(c)
    return _clean(out)


def fetch(expect: date, cboe=None, yahoo=None) -> VixData:
    """The VIX history, fresh if its last value is dated `expect`. cboe/yahoo: loaders, replaceable in tests."""
    cboe = cboe or (lambda: parse_cboe(_get(CBOE_URL).decode("utf-8", "replace")))
    yahoo = yahoo or (lambda: parse_yahoo(_get(YAHOO_URL).decode("utf-8", "replace")))
    best: dict[date, float] = {}
    best_src, notes = None, []
    for name, load in (("cboe", cboe), ("yahoo", yahoo)):
        try:
            s = load()
        except Exception as e:
            notes.append(f"{name} failed: {type(e).__name__}")
            continue
        if not s:
            notes.append(f"{name} returned nothing")
            continue
        last = max(s)
        if last == expect:
            merged = {**best, **s}
            return VixData(merged, name, True, f"{name}: {s[last]:.2f} on {last}")
        notes.append(f"{name} is stale (last {last})")
        if not best or last > max(best):
            best, best_src = s, name
    return VixData(best, best_src, False, "; ".join(notes))


# --- The VIX right now, for Ask Uri ("what's VIX now"). Bumi never uses this: it trades on the daily close above. ---

QUOTE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?range=1d&interval=5m"
QUOTE_TTL_S = 60


@dataclass
class Quote:
    price: float
    prev: float | None          # the previous session's close
    high: float | None
    low: float | None
    at: datetime                # when the price is from, New York time
    source: str                 # "yahoo" (live) or "cboe" (last close only)


def parse_quote(raw: str) -> Quote | None:
    m = json.loads(raw)["chart"]["result"][0]["meta"]
    px, t = m.get("regularMarketPrice"), m.get("regularMarketTime")
    if px is None or t is None or not LOW <= float(px) <= HIGH:
        return None
    f = lambda k: float(m[k]) if m.get(k) is not None else None  # noqa: E731
    return Quote(float(px), f("chartPreviousClose") or f("previousClose"), f("regularMarketDayHigh"),
                 f("regularMarketDayLow"), datetime.fromtimestamp(int(t), NY), "yahoo")


def close_quote(series: dict[date, float]) -> Quote | None:
    """The last daily close as a quote, when the live price can't be had."""
    if not series:
        return None
    days = sorted(series)
    last = days[-1]
    return Quote(series[last], series[days[-2]] if len(days) > 1 else None, None, None,
                 datetime(last.year, last.month, last.day, 16, 15, tzinfo=NY), "cboe")


_cache: tuple[float, Quote] | None = None


def quote(live=None, cboe=None, clock=None) -> Quote | None:
    """The latest VIX: Yahoo's live price, else Cboe's last close. Cached for a minute. live/cboe/clock: for tests."""
    global _cache
    import time
    clock = clock or time.monotonic
    if live is None and cboe is None and _cache and clock() - _cache[0] < QUOTE_TTL_S:
        return _cache[1]
    live = live or (lambda: parse_quote(_get(QUOTE_URL, timeout=8).decode("utf-8", "replace")))
    cboe = cboe or (lambda: close_quote(parse_cboe(_get(CBOE_URL, timeout=8).decode("utf-8", "replace"))))
    q = None
    for load in (live, cboe):
        try:
            q = load()
        except Exception:  # noqa: BLE001 - try the next source
            q = None
        if q:
            break
    if q:
        _cache = (clock(), q)
    return q
