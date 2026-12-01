"""Latest prices for Ask Uri ("what's QQQ at?"): Yahoo Finance's free chart data, one symbol at a time, cached for a
minute. Information only: no bot trades on these numbers."""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}?range=1d&interval=5m"
TTL_S = 60

INDEXES = {"^GSPC": "S&P 500", "^IXIC": "Nasdaq Composite", "^NDX": "Nasdaq-100", "^DJI": "Dow", "^RUT": "Russell 2000"}


@dataclass
class Price:
    symbol: str
    price: float
    prev: float | None          # the previous session's close
    at: datetime                # when the price is from, New York time
    name: str | None = None     # e.g. "S&P 500" for an index

    @property
    def label(self) -> str:
        return self.name or self.symbol

    @property
    def is_index(self) -> bool:
        return self.symbol.startswith("^")


def parse(symbol: str, raw: str) -> Price | None:
    res = (json.loads(raw).get("chart") or {}).get("result") or []
    if not res:
        return None
    m = res[0].get("meta") or {}
    px, t = m.get("regularMarketPrice"), m.get("regularMarketTime")
    if px is None or t is None or float(px) <= 0:
        return None
    prev = m.get("chartPreviousClose") or m.get("previousClose")
    return Price(symbol, float(px), float(prev) if prev else None, datetime.fromtimestamp(int(t), NY), INDEXES.get(symbol))


def _get(symbol: str) -> str:
    req = urllib.request.Request(URL.format(urllib.parse.quote(symbol)), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=8) as r:
        return r.read().decode("utf-8", "replace")


_cache: dict[str, tuple[float, Price | None]] = {}


def price(symbol: str, load=None, clock=time.monotonic) -> Price | None:
    """The latest price, or None if Yahoo doesn't know the symbol or can't be reached. load: for tests."""
    hit = _cache.get(symbol)
    if load is None and hit and clock() - hit[0] < TTL_S:
        return hit[1]
    try:
        p = parse(symbol, (load or _get)(symbol))
    except Exception:  # noqa: BLE001 - an unknown symbol or a network error reads as "no price"
        p = None
    if load is None:
        _cache[symbol] = (clock(), p)
    return p
