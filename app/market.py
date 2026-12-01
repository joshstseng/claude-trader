"""The market calendar: Alpaca's, with day-trader-skill's built-in NYSE calendar (2026-2027) as the offline fallback."""

from __future__ import annotations

import importlib.util
import logging
from datetime import date, datetime, time as dtime
from functools import lru_cache
from types import ModuleType
from zoneinfo import ZoneInfo

from app import paths

log = logging.getLogger(__name__)
NY = ZoneInfo("America/New_York")
SCAN_PY = paths.SKILL_DIR / "trader-scanner" / "scan.py"


@lru_cache(maxsize=1)
def scan_module() -> ModuleType:
    """day-trader-skill's scan.py, loaded as a module so its functions can be reused (never edited)."""
    spec = importlib.util.spec_from_file_location("dts_scan", SCAN_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------- calendar

class Session:
    def __init__(self, day: date, open_: dtime, close: dtime):
        self.day, self.open, self.close = day, open_, close

    def at(self, t: dtime) -> datetime:
        return datetime.combine(self.day, t, tzinfo=NY)

    @property
    def early_close(self) -> bool:
        return self.close < dtime(16, 0)

    def __repr__(self) -> str:
        return f"Session({self.day} {self.open:%H:%M}-{self.close:%H:%M})"


class SkillCalendar:
    """The NYSE calendar built into day-trader-skill (2026-2027 holidays and early closes). Works offline."""

    def session(self, day: date) -> Session | None:
        s = scan_module().session(day)
        return Session(day, s[0], s[1]) if s else None


class AlpacaCalendar:
    """Alpaca's market calendar (live). Falls back to the skill's calendar if Alpaca can't be reached."""

    def __init__(self, trading_client):
        self.client = trading_client
        self.fallback = SkillCalendar()

    def session(self, day: date) -> Session | None:
        from alpaca.trading.requests import GetCalendarRequest
        try:
            days = self.client.get_calendar(GetCalendarRequest(start=day, end=day))
        except Exception as e:  # noqa: BLE001
            log.warning("Alpaca calendar failed (%s); using the built-in NYSE calendar", e)
            return self.fallback.session(day)
        for d in days:
            if d.date == day:
                return Session(day, d.open.time() if isinstance(d.open, datetime) else d.open,
                               d.close.time() if isinstance(d.close, datetime) else d.close)
        return None


def day_note(day: date) -> str | None:
    """The NYSE holiday or early-close name for a day (2026-2027), e.g. "Christmas Day"; None otherwise."""
    try:
        m = scan_module()
        return m.NYSE_HOLIDAYS.get(day.isoformat()) or m.NYSE_EARLY_CLOSE.get(day.isoformat())
    except Exception:  # noqa: BLE001
        return None
