"""Step 2b.4: the head bot. It watches the fleet, it doesn't trade.

    python -m app run   with BOT_ROLE=head   (on Railway: its own service, same code)

What it does:
    watchdog        every minute, reads each bot's heartbeat in the shared database; a bot silent for
                    3+ minutes during market hours gets you an @mention in #system (and "back" when it returns)
    fleet summary   the only post in #daily-summary: after the close, once every bot has handed in its
                    report (or by 5:00 PM ET), one line per bot, with each bot's full summary in a thread
    /status [bot]   all (default): every bot alive?, paused?, today's numbers, money at risk;
                    a bot's name (e.g. Swing, Uri): that bot's own status
    /pause-all      sets the shared global pause (every bot reads it before an alert or an order)
    /resume-all     lifts it (a bot's own /pause stays as it was)
    /flatten-all    global pause + a "flatten" command in the shared database; each bot closes its own
    /pause-bumi, /resume-bumi, /flatten-bumi   Bumi-only controls through the same commands table
    /pause-gambi, /resume-gambi, /flatten-gambi   the same for Gambi (Swing's Discord name; the -swing names work too)
    /journal        every bot's paper trades and fills as two CSV files (app/journal.py)
                    account with its own keys and answers; the head reports who did what
    #live-trades    while no bot has a trade open, one light "no live trades" message (a new line each
                    time); deleted within seconds of a trade starting, back when it ends
    #closed-trades  after the daily summary, an "unping" command: each bot takes the @mention off its own
                    closed-trade cards for that day (Discord lets a bot edit only its own messages)

The head has no broker keys, and trading never waits on it: if it's down, every bot carries on
(trades stay protected at Alpaca and are still sold at 3:55). The bots watch its heartbeat in turn.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import logging
import os
import random
import signal
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone

from app import market, settings, tradelog

log = logging.getLogger(__name__)
NY = market.NY
HEAD = "head"
STALE_S = 180                 # a trading bot silent this long during market hours -> @mention
HEAD_SILENT_S = 300           # the trading bots' view of the head
RECENT_DAYS = 3               # bots with no heartbeat for longer are treated as retired (not watched)
WATCH_FROM = dtime(9, 0)      # the watchdog's window: 9:00 AM ET to 20 minutes after the close
WATCH_AFTER_CLOSE_MIN = 20
SUMMARY_FROM = dtime(16, 15)  # the fleet summary posts once every bot has handed in its report...
SUMMARY_DEADLINE = dtime(17, 0)   # ...or at 5:00 PM ET, naming any bot that didn't
FLATTEN_WAIT_S = 60
DAY_FMT = "%a %b %d"
RETIRED = {"orb": "Orbi"}               # retired bots: Uri ignores their old heartbeat and version (no "down" alerts)
OWN_LEDGER_BOTS = ("bumi", "swing")     # bots that keep their own trade ledger and publish numbers:<bot>
OVERNIGHT_BOTS = ("bumi",)              # of those, the ones that are meant to hold past the close


# ------------------------------------------------------------------------ settings

@dataclass(frozen=True)
class HeadSettings:
    bot_token: str
    guild_id: int
    owner_id: int
    channel_system: int
    channel_daily_summary: int
    channel_live_trades: int | None = None    # optional: the "no live trades" message
    channel_uri: int | None = None            # optional: #uri, where Uri answers the owner without an @mention


def head_settings() -> HeadSettings:
    """The head's own Discord bot (DISCORD_BOT_TOKEN_HEAD), never a trading bot's token: two apps logged in
    as the same Discord bot would wipe each other's slash commands."""
    token = settings._require("DISCORD_BOT_TOKEN_HEAD")
    if token == (os.environ.get("DISCORD_BOT_TOKEN") or "").strip():
        raise settings.SettingsError("DISCORD_BOT_TOKEN_HEAD is the same as DISCORD_BOT_TOKEN. "
                                     "The head bot needs its own Discord bot.")
    return HeadSettings(bot_token=token, guild_id=settings._require_int("DISCORD_GUILD_ID"),
                        owner_id=settings._require_int("DISCORD_OWNER_ID"),
                        channel_system=settings._require_int("DISCORD_CHANNEL_SYSTEM"),
                        channel_daily_summary=settings._require_int("DISCORD_CHANNEL_DAILY_SUMMARY"),
                        channel_live_trades=(settings._require_int("DISCORD_CHANNEL_LIVE_TRADES")
                                             if os.environ.get("DISCORD_CHANNEL_LIVE_TRADES", "").strip() else None),
                        channel_uri=(settings._require_int("DISCORD_CHANNEL_URI")
                                     if os.environ.get("DISCORD_CHANNEL_URI", "").strip() else None))


# ------------------------------------------------------------------------ helpers

NAMES: dict[str, str] = {}      # bot id -> its Discord name (from the heartbeats), e.g. swing -> Swing v1.1
INSTANCE = (os.environ.get("RAILWAY_DEPLOYMENT_ID") or f"pid{os.getpid()}")[:12]


DISPLAY = {"swing": "Gambi (AKA Swing)"}    # Swing's Discord name since 2026-12-03 ("Gambi" or "Swing" both work); the strategy is still Swing v1.1


def bot_name(bot_id: str) -> str:
    return DISPLAY.get(bot_id) or NAMES.get(bot_id) or ("Head bot" if bot_id == HEAD else f"{bot_id.upper()} bot")


def active_beats(trade_log) -> list:
    """Every bot's heartbeat except retired bots'."""
    return [r for r in trade_log.heartbeats() if r["bot"] not in RETIRED]


def learn_names(beats) -> None:
    for r in beats:
        try:
            if r["name"]:
                NAMES[r["bot"]] = r["name"]
        except (KeyError, IndexError):
            pass


def find_bot(beats, query: str) -> str | None:
    """'Swing', 'swing', 'SWING bot', 'Uri', 'head' -> the bot id; 'all' -> 'all'; None if unknown."""
    q = (query or "all").strip().lower()
    if q in ("all", "fleet", "*"):
        return "all"
    q = {"gambi": "swing", "gambi bot": "swing", "gambi (aka swing)": "swing"}.get(q, q)
    for r in beats:
        names = {r["bot"].lower(), bot_name(r["bot"]).lower()}
        try:
            if r["name"]:
                names.add(r["name"].lower())
        except (KeyError, IndexError):
            pass
        if q in names:
            return r["bot"]
    return None


def bot_status_text(trade_log: tradelog.TradeLog, bot: str, now: datetime) -> str:
    """/status <trading bot>: alive?, its own status (as it last reported it), today's numbers."""
    day = now.astimezone(NY).strftime("%Y-%m-%d")
    b = next((r for r in active_beats(trade_log) if r["bot"] == bot), None)
    if b is None:
        return f"**{bot_name(bot)}**: no heartbeat yet."
    a = age_s(b, now)
    lines = [f"**{bot_name(bot)}** " + (f"🟢 {b['note'] or 'running'}" if a <= STALE_S else "🔴 **silent**")
             + f" · heard {_ago(a)}"]
    status = b["status"] if "status" in b.keys() else None
    if status:
        lines.append(f"-# its own status, as of {_when(b['at']).astimezone(NY):%-I:%M %p} ET:")
        lines.append(status)
    else:
        lines.append("-# (its own status shows here after its next restart)")
    n = bot_numbers(trade_log, bot, day)
    lines.append(f"Today: {n['orders']} orders · closed {_usd(n['day_pnl'])} · open {n['open']} "
                 f"(at risk ${n['at_risk']:,.2f}) · all-time {_usd(n['all_time'])}")
    return "\n".join(lines)[:1990]


def head_status_text(trade_log: tradelog.TradeLog, now: datetime, session, started: datetime | None) -> str:
    """/status <the head>: what the head itself is doing."""
    day = now.astimezone(NY).strftime("%Y-%m-%d")
    bots = fleet_bots(trade_log, now)
    lines = [f"🧭 **{bot_name(HEAD)}** (head bot) 🟢 watching"
             + (f" · online since {started.astimezone(NY):%a %-I:%M %p} ET" if started else "")]
    lines.append("Watching: " + (", ".join(bot_name(b) for b in bots) or "no bots yet")
                 + f" · watchdog {'**on** now' if watching(now, session) else 'off now'} "
                 "(9:00 AM ET to 20 min after the close, market days)")
    lines.append("Global pause: " + ("⏸️ **on** (`/resume-all`)" if trade_log.global_pause() else "off"))
    if session is None:
        lines.append("Market closed today: no daily summary.")
    elif trade_log.fleet(f"head_summary:{day}") or trade_log.fleet("head_summary_day") == day:
        lines.append("Today's summary: ✅ posted")
    else:
        got = {r["bot"] for r in trade_log.reports(day)}
        waiting = [bot_name(b) for b in bots if b not in got]
        lines.append("Today's summary: after 4:15 PM ET, once every bot reports (5:00 PM at the latest)"
                     + (f" · waiting for {', '.join(waiting)}" if waiting and got else ""))
    lines.append(f"-# deploy {INSTANCE} · code {tradelog.code_version() or 'unknown'}")
    return "\n".join(lines)[:1990]


def _when(iso: str) -> datetime:
    t = datetime.fromisoformat(iso)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def age_s(row, now: datetime) -> float:
    return (now - _when(row["at"])).total_seconds()


def _ago(seconds: float) -> str:
    s = int(max(seconds, 0))
    if s < 90:
        return f"{s}s ago"
    if s < 90 * 60:
        return f"{round(s / 60)} min ago"
    return f"{s / 3600:.1f} h ago"


def _usd(x: float) -> str:
    return f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


def watching(now: datetime, session: market.Session | None) -> bool:
    """Inside the watchdog's window: a market day, 9:00 AM ET to 20 minutes after the close."""
    if session is None:
        return False
    t = now.astimezone(NY)
    return session.at(WATCH_FROM) <= t <= session.at(session.close) + timedelta(minutes=WATCH_AFTER_CLOSE_MIN)


def in_market_hours(now: datetime, session: market.Session | None) -> bool:
    if session is None:
        return False
    t = now.astimezone(NY)
    return session.at(session.open) <= t <= session.at(session.close)


class Watchdog:
    """Remembers who's down so each outage pings once, and says so when the bot is back.

    The head watches every bot but itself (`exclude`); a trading bot watches only the head (`only`)."""

    def __init__(self, *, stale_s: int = STALE_S, only: set[str] | None = None, exclude: set[str] | None = None,
                 down_text=None, back_text=None):
        self.stale_s, self.only, self.exclude = stale_s, only, exclude or set()
        self.down: dict[str, datetime] = {}
        self.down_text = down_text or (lambda bot, age: f"🚨 **{bot_name(bot)} is silent**: no heartbeat since "
                                       f"{_ago(age)}. Check it on Railway. Its open trades stay protected at "
                                       f"Alpaca (stop and target), but it can't sell at 3:55 while it's down.")
        self.back_text = back_text or (lambda bot, gap: f"✅ **{bot_name(bot)} is back** (silent ~{max(1, round(gap / 60))} min).")

    def watched(self, beats, now: datetime) -> list:
        out = []
        for r in beats:
            if r["bot"] in self.exclude or (self.only is not None and r["bot"] not in self.only):
                continue
            if age_s(r, now) > RECENT_DAYS * 86400:
                continue                                  # retired: no heartbeat in days
            out.append(r)
        return out

    def check(self, beats, now: datetime, window: bool) -> list[tuple[str, bool]]:
        """[(message, ping)] to post. Alarms only inside the window; "back" messages any time."""
        msgs = []
        for r in self.watched(beats, now):
            bot, age = r["bot"], age_s(r, now)
            if age > self.stale_s and window and bot not in self.down:
                self.down[bot] = _when(r["at"])
                msgs.append((self.down_text(bot, age), True))
            elif age <= self.stale_s and bot in self.down:
                gap = (_when(r["at"]) - self.down.pop(bot)).total_seconds()
                msgs.append((self.back_text(bot, gap), False))
        return msgs


def head_watchdog() -> Watchdog:
    """For a trading bot: is the head alive? (Only matters during market hours.)"""
    return Watchdog(stale_s=HEAD_SILENT_S, only={HEAD},
                    down_text=lambda bot, age: f"⚠️ **Head bot is silent** (last heard {_ago(age)}). Trading "
                    "carries on as normal; the watchdog, `/pause-all` and `/flatten-all` are offline until it's back. "
                    "This bot's own `/pause` and `/flatten` still work.",
                    back_text=lambda bot, gap: "✅ **Head bot is back.**")


# ------------------------------------------------------------------------ fleet numbers

def fleet_bots(trade_log: tradelog.TradeLog, now: datetime, day: str | None = None) -> list[str]:
    """Every trading bot with a heartbeat in the last few days (day: kept for callers; unused)."""
    bots = {r["bot"] for r in active_beats(trade_log) if r["bot"] != HEAD and age_s(r, now) <= RECENT_DAYS * 86400}
    return sorted(bots - set(RETIRED))


def own_ledger(trade_log: tradelog.TradeLog, bot: str) -> dict:
    try:
        return json.loads(trade_log.fleet(f"numbers:{bot}") or "{}")
    except ValueError:
        return {}


def own_ledger_numbers(trade_log: tradelog.TradeLog, bot: str, day: str) -> dict:
    x, d = own_ledger(trade_log, bot), {}
    d = (x.get("days") or {}).get(day) or {}
    return {"bot": bot, "signals": 0, "alerts": 0, "orders": d.get("orders", 0), "filled": d.get("filled", 0),
            "closed": d.get("closed", 0), "wins": d.get("wins", 0), "day_pnl": d.get("day_pnl", 0.0),
            "all_time": x.get("all_time", 0.0), "all_trades": x.get("all_trades", 0), "open": x.get("open", 0),
            "at_risk": x.get("at_risk", 0.0), "swing": bot in OVERNIGHT_BOTS}


def bot_numbers(trade_log: tradelog.TradeLog, bot: str, day: str) -> dict:
    """A bot's numbers for `day`, from the numbers:<bot> it publishes (every trading bot keeps its own ledger)."""
    return own_ledger_numbers(trade_log, bot, day)


def chunks(text: str, limit: int = 1900) -> list[str]:
    """Split a long report into Discord-sized messages, on line breaks."""
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) + 1 > limit and cur:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out


VERSION_GRACE_S = 600         # a bot still on older code this long after a newer commit first ran -> ping


def versions(trade_log: tradelog.TradeLog) -> dict[str, dict]:
    out = {}
    for key, value in trade_log.fleet_prefix("version:"):
        if key.split(":", 1)[1] in RETIRED:
            continue
        try:
            out[key.split(":", 1)[1]] = json.loads(value)
        except ValueError:
            continue
    return out


def version_check(trade_log: tradelog.TradeLog, now: datetime, alive: list[str]) -> tuple[str | None, list[str]]:
    """(the latest commit, live bots still on older code past the grace period)."""
    vs = {b: v for b, v in versions(trade_log).items() if b in alive and v.get("sha")}
    if not vs:
        return None, []
    seen = {sha: trade_log.fleet(f"version_seen:{sha}") or "" for sha in {v["sha"] for v in vs.values()}}
    latest = max(seen, key=lambda sha: seen[sha])
    try:
        age = (now - datetime.fromisoformat(seen[latest])).total_seconds()
    except ValueError:
        return latest, []
    behind = sorted(b for b, v in vs.items() if v["sha"] != latest) if age >= VERSION_GRACE_S else []
    return latest, behind


class AskContext:
    """Everything Ask Uri's free answers read (app/ask.py). Built fresh for each message."""

    def __init__(self, trade_log: tradelog.TradeLog, calendar, now: datetime):
        from app import errorlog, weekly
        self.log, self.cal = trade_log, calendar
        self.now = now.astimezone(NY)
        self.today = self.now.date().isoformat()
        self.today_utc = now.astimezone(timezone.utc).date().isoformat()
        self.since_24h = (now.astimezone(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
        self.session = calendar.session(self.now.date())
        self.beats = active_beats(trade_log)
        self.stale_s = STALE_S
        self.watching = watching(now, self.session)
        self.global_pause = trade_log.global_pause()
        self.versions = versions(trade_log)
        alive = [r["bot"] for r in self.beats if age_s(r, now) <= STALE_S]
        self.latest, self.behind = version_check(trade_log, now, alive)
        self.error_bots = sorted({r["bot"] for r in self.beats} | {"head"})
        self._now_utc = now
        self._errors = errorlog.recent
        self._records = lambda b: weekly.records(trade_log.fleet_prefix(f"daily:{b}:"))

    def age(self, beat) -> float:
        return age_s(beat, self._now_utc)

    def errors(self, bot: str) -> list[dict]:
        return self._errors(self.log, bot)

    def records(self, bot: str) -> list[dict]:
        return self._records(bot)

    def daily_pairs(self):
        return self.log.fleet_prefix("daily:")

    def weekly(self) -> str | None:
        got = weekly_report(self.log, self.cal, self.now.date())
        return got[0] if got else None

    def vix(self):
        from app import vix
        return vix.quote()

    def price(self, symbol: str):
        from app import quotes
        return quotes.price(symbol)


CONFIRM_WORDS = re.compile(r"^\s*(yes|y|yep|confirm(ed)?|do\s+it|go\s+ahead|proceed|affirmative)\W*\s*$")
CANCEL_WORDS = re.compile(r"^\s*(no|n|nope|cancel|stop|never\s*mind|abort)\W*\s*$")
CONFIRM_S = 120


# One-off (in #uri): the owner asked Uri to nudge him about his Apex payouts on Fri Dec 4, 2026 (from 4 PM ET, every 30 minutes,
# until he presses the button). Remove after the date.
PAYOUT_DAY = date(2026, 12, 4)
PAYOUT_FROM, PAYOUT_UNTIL, PAYOUT_EVERY = dtime(18, 0), dtime(23, 30), timedelta(minutes=30)   # 3 PM PT
PAYOUT_KEY = f"payout_reminder:{PAYOUT_DAY.isoformat()}"
PAYOUT_LINES = [
    "A gentle reminder, sir: today is a good day to take your Apex payouts. Whenever you have a moment.",
    "Just a quick nudge, sir. Your Apex payouts are waiting whenever you're ready to collect them.",
    "Pardon the interruption, sir. A friendly reminder to request your Apex payouts before the weekend.",
    "Following up, sir: the Apex payouts are still on the list. Collecting what you've earned is always good practice.",
    "A courteous reminder, sir. Your Apex payouts are ready to be taken whenever it suits you.",
    "Checking in once more, sir. Once the Apex payouts are requested, the weekend is all yours.",
    "Still here, sir, and still gently reminding you about the Apex payouts. Press the button once they're done.",
    "One more nudge, sir. Your Apex payouts deserve a home in your account.",
]


def payout_slot(now: datetime) -> int | None:
    """Which 30-minute reminder is due right now (0 at 6:00 PM ET = 3 PM PT), or None outside the reminder window."""
    t = now.astimezone(NY)
    if t.date() != PAYOUT_DAY or not PAYOUT_FROM <= t.time() <= PAYOUT_UNTIL:
        return None
    start = datetime.combine(PAYOUT_DAY, PAYOUT_FROM, NY)
    return int((t - start) / PAYOUT_EVERY)


def payout_text(n: int) -> str:
    return f"💸 **Payout reminder**\n{PAYOUT_LINES[n % len(PAYOUT_LINES)]}\n-# I'll check back every 30 minutes until you press the button."


WEEKLY_AT = dtime(17, 0)        # the weekly check: after Swing's 4:05 PM record and Bumi's after-close plan


def weekly_plan(trade_log: tradelog.TradeLog, calendar, now: datetime):
    """(text, details, day) when the weekly check is due and not yet posted, else None."""
    et = now.astimezone(NY)
    today = et.date()
    s = calendar.session(today)
    if s is None or et.time() < WEEKLY_AT or trade_log.fleet(f"weekly:{today.isoformat()}"):
        return None
    year, wk, _ = today.isocalendar()
    later = [today + timedelta(days=i) for i in range(1, 7)]
    if any(d.isocalendar()[:2] == (year, wk) and calendar.session(d) is not None for d in later):
        return None                                        # not the week's last market day
    return weekly_report(trade_log, calendar, today)


def weekly_report(trade_log: tradelog.TradeLog, calendar, today: date):
    """(text, details, day) for the week so far, through today (Ask Uri shows it any time)."""
    from app import weekly
    monday = today - timedelta(days=today.weekday())
    days = [monday + timedelta(days=i) for i in range(today.weekday() + 1)]
    sessions = sum(1 for d in days if calendar.session(d) is not None)
    span = {d.isoformat() for d in days}
    sw_all = weekly.records(trade_log.fleet_prefix("daily:swing:"))
    bu_all = weekly.records(trade_log.fleet_prefix("daily:bumi:"))
    if not sw_all and not bu_all:
        return None
    first_bumi = bu_all[0]["day"] if bu_all else None              # count only days since Bumi started saving records
    bumi_sessions = sum(1 for d in days if calendar.session(d) is not None and (first_bumi is None or d.isoformat() >= first_bumi))
    text, details = weekly.weekly_text(monday, today, [r for r in sw_all if r["day"] in span], sw_all,
                                       [r for r in bu_all if r["day"] in span], bu_all, bumi_sessions)
    return text, details, today.isoformat()


def summary_days(now: datetime, calendar, back: int = 7) -> list[tuple[str, bool]]:
    """Days the fleet summary may be due: today once it's past 4:15 PM ET, and the previous market day
    (catch-up if the head was down). [(day, is_today)]"""
    et = now.astimezone(NY)
    out = []
    for i in range(1, back + 1):
        d = et.date() - timedelta(days=i)
        if calendar.session(d) is not None:
            out.append((d.isoformat(), False))
            break
    s = calendar.session(et.date())
    if s is not None and et >= s.at(SUMMARY_FROM):
        out.append((et.date().isoformat(), True))
    return out


def summary_text(nums: list[dict], day: str, paused: bool, missing: list[str] | None = None,
                 details: bool = False) -> str:
    d = datetime.strptime(day, "%Y-%m-%d")
    def count(x: int, word: str) -> str:
        return f"{x} {word}{'' if x == 1 else 's'}"

    blocks = [f"🧭 **Fleet · {d:{DAY_FMT}}**" + (" · ⏸️ global pause is **on**" if paused else "")]
    if not nums:
        blocks.append("No trading bots reported today.")
    for n in nums:
        result = (f"**{_usd(n['day_pnl'])}** · {n['closed']} closed ({n['wins']} won)" if n["closed"]
                  else "no closed trades")
        held = ((f" · {n['open']} held overnight" if n.get("swing") else f" · ⚠️ {n['open']} still open")
                if n["open"] else "")
        activity = [count(n["orders"], "order"), f"all-time {_usd(n['all_time'])}"]
        blocks.append(f"**{bot_name(n['bot'])}** · {result}{held}\n-# {' · '.join(activity)}")
    if len(nums) > 1:
        blocks.append(f"**Fleet today {_usd(sum(n['day_pnl'] for n in nums))}** · all-time "
                      f"{_usd(sum(n['all_time'] for n in nums))}")
    for bot in missing or []:
        blocks.append(f"⚠️ No summary from **{bot_name(bot)}** by 5:00 PM ET (check its logs on Railway)")
    if details:
        blocks.append("-# 🧵 Full bot summaries are in the thread")
    return "\n\n".join(blocks)


def status_text(trade_log: tradelog.TradeLog, now: datetime, session: market.Session | None) -> str:
    day = now.astimezone(NY).strftime("%Y-%m-%d")
    beats = {r["bot"]: r for r in active_beats(trade_log)}
    paused = trade_log.global_pause()
    lines = ["🧭 **Fleet**" + (" · ⏸️ **global pause on** (`/resume-all`)" if paused else " · global pause off")]
    lines.append("Market closed today." if session is None else
                 f"Market today {session.open:%-I:%M %p}–{session.close:%-I:%M %p} ET"
                 + (" (early close)" if session.early_close else ""))
    total_risk = 0.0
    vers = versions(trade_log)
    latest, _ = version_check(trade_log, now, list(vers))
    for bot in fleet_bots(trade_log, now, day):
        b = beats.get(bot)
        if b is None:
            alive = "⚪ no heartbeat yet"
        else:
            a = age_s(b, now)
            alive = (f"🟢 {b['note'] or 'running'}" if a <= STALE_S else "🔴 silent") + f" · heard {_ago(a)}"
        n = bot_numbers(trade_log, bot, day)
        total_risk += n["at_risk"]
        v = vers.get(bot, {}).get("sha")
        alive += f" · code `{v}`" + (" ⚠️ behind" if v and latest and v != latest else "") if v else ""
        lines.append(f"**{bot_name(bot)}** {alive}\n"
                     f"  today: {n['orders']} orders · "
                     f"closed {_usd(n['day_pnl'])} · open {n['open']} (at risk ${n['at_risk']:,.2f})")
    lines.append(f"**Money at risk across bots: ${total_risk:,.2f}** (loss if every open trade hit its stop)")
    return "\n".join(lines)[:1990]


def flatten_report(acks: list, expected: list[str]) -> str:
    done = {a["bot"]: a for a in acks}
    lines = ["🛑 **/flatten-all** · ⏸️ global pause **on** (`/resume-all` to allow trading again)"]
    for bot in sorted(set(expected) | set(done)):
        if bot in done:
            lines.append(f"✅ **{bot_name(bot)}**: {done[bot]['result'] or 'done'}")
        else:
            lines.append(f"⚠️ **{bot_name(bot)}**: no answer. Use its own `/flatten confirm:yes`, or check Alpaca.")
    if not expected and not done:
        lines.append("No trading bot is alive to flatten.")
    return "\n".join(lines)


# ------------------------------------------------------------------------ the Discord bot

# ------------------------------------------------------------------ #live-trades when it's quiet

IDLE_EVERY_S = 5
IDLE_LINES: dict[str, tuple[str, list[str]]] = {
    "day_off": ("🛋️", [
        "Market's closed. The bots are recharging for next week's hunt.",
        "Day off. Even the best traders sharpen the axe before swinging it.",
        "No market today. The bots are studying the tape and dreaming of breakouts.",
        "Weekend mode. Rest now, compound later.",
        "Closed for the day. The next setup is already out there, waiting.",
        "Off day. The bots are doing push-ups and reviewing their stops.",
        "No trading today. Big things start with quiet days like this.",
        "Market's asleep. The bots are polishing their entries for the next open.",
    ]),
    "premarket": ("☕", [
        "Pre-market. Coffee's brewing, charts are loading, the bots are stretching.",
        "Not open yet. The bots are lacing up for the opening bell.",
        "Early hours. Watchlists are warming up and the bots are hungry.",
        "Pre-market quiet. Every great day starts flat.",
        "Calm before the bell. The bots have their game faces on.",
        "Waiting on the open. Somewhere out there is today's best setup.",
        "Pre-market. Stops are set, rules are loaded, nerves are steel.",
        "Not open yet. The bots are reading the room before they walk in.",
    ]),
    "market": ("🔭", [
        "We're chilling, no trades right now. The bots are scouring the market for setups.",
        "No live trades. The bots are out hunting, patient and picky.",
        "Flat and focused. Waiting for a setup worth the risk.",
        "Nothing live. The best trade is sometimes the one you wait for.",
        "Scanning the market. No setup, no trade, no problem.",
        "No position, no stress. The bots have binoculars out.",
        "All quiet on the trading floor. The bots are watching every tick.",
        "Cash is a position too. The bots are waiting for their pitch.",
        "No trades right now. The bots are sniffing out the next breakout.",
        "Patience mode. The market pays the ones who wait for their spot.",
    ]),
    "closed": ("🌙", [
        "Market's closed. Every bot is flat, rested and ready for tomorrow.",
        "Done for the day. The bots are reviewing the tape and plotting tomorrow.",
        "Closing bell rang. Flat, safe and hungry for the next session.",
        "After hours. The bots are cooling down and the stops are all cleared.",
        "Day's done. Tomorrow's setups are already forming.",
        "Market's closed. The bots are counting lessons, not just dollars.",
        "Lights out on the trading floor. See you at the bell.",
        "All flat for the night. Big swings start with a good night's rest.",
    ]),
}


def idle_phase(now: datetime, session: market.Session | None) -> str:
    """day_off (weekend, holiday), premarket, market (open), closed (after the close)."""
    if session is None:
        return "day_off"
    t = now.astimezone(NY).time()
    return "premarket" if t < session.open else "market" if t < session.close else "closed"


def idle_text(phase: str, last: str | None = None, rng: random.Random | None = None) -> tuple[str, str]:
    """(message, line): a line from the phase's list, never the one shown last."""
    emoji, lines = IDLE_LINES[phase]
    line = (rng or random).choice([x for x in lines if x != last] or lines)
    return f"{emoji} **No live trades.** {line}\n-# This clears the moment a trade goes live.", line


def make_head_bot(cfg: HeadSettings, trade_log: tradelog.TradeLog, calendar):
    import discord
    from discord import app_commands

    class _HeadBot(discord.Client):
        def __init__(self):
            intents = discord.Intents.default()
            if cfg.channel_uri:                   # reading #uri without an @mention needs Message Content (Developer Portal)
                intents.message_content = True
            super().__init__(intents=intents)
            self.cfg, self.log, self.calendar = cfg, trade_log, calendar
            self.tree = app_commands.CommandTree(self)
            self.ready = asyncio.Event()
            self.watchdog = Watchdog(exclude={HEAD})
            self.started = datetime.now(timezone.utc)
            self._last_error_post = 0.0
            self._idle_msg = None          # the "no live trades" message in #live-trades
            self._pending = {}             # Ask Uri confirmations: token -> (action, expires, channel id)
            from app.voice import Voice
            self.voice = Voice(self, cfg.owner_id, store=trade_log)
            self._add_commands()

        async def setup_hook(self) -> None:
            guild = discord.Object(id=cfg.guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)

        # ---- Ask Uri (app/ask.py): DMs and @mentions from the owner

        async def on_message(self, message: discord.Message) -> None:
            if message.author.bot or self.user is None:
                return
            in_uri = cfg.channel_uri is not None and message.channel.id == cfg.channel_uri
            if not (message.guild is None or in_uri or self.user in message.mentions):
                return
            if message.author.id != cfg.owner_id:
                await message.reply("I'm sorry, I only take requests from my owner.", mention_author=False)
                return
            text = re.sub(r"<@!?\d+>", " ", message.content).strip().lower()
            pend = next(((k, v) for k, v in self._pending.items() if v[2] == message.channel.id), None)
            if pend and (CONFIRM_WORDS.match(text) or CANCEL_WORDS.match(text)):
                token, (action, expires, _) = pend
                self._pending.pop(token, None)
                if CANCEL_WORDS.match(text):
                    await message.reply("Cancelled. Nothing was changed.", mention_author=False)
                elif time.monotonic() > expires:
                    await message.reply("That confirmation expired. Ask me again if you still want it.", mention_author=False)
                else:
                    await message.reply(await self.run_action(action, str(message.author.id)), mention_author=False)
                return
            from app import ask
            try:
                ctx = await asyncio.to_thread(AskContext, self.log, self.calendar, datetime.now(timezone.utc))
                r = await asyncio.to_thread(ask.answer, ask.parse(message.content), ctx)   # some answers fetch (VIX)
            except Exception:  # noqa: BLE001
                log.exception("Ask Uri failed")
                await message.reply("My apologies, something went wrong on my end while looking that up.", mention_author=False)
                return
            text_out, view, files = r.text, None, []
            vchan = self.voice.owner_channel(self.get_guild(cfg.guild_id))
            speak = vchan is not None
            if r.voice == "join":
                ok = vchan is not None and await self.voice.join(vchan)
                text_out = (f"{text_out} Joining you in **{vchan.name}**.".strip() if ok else
                            "You'll need to be in a voice channel first." if vchan is None else
                            "I couldn't join that voice channel. I may need the Connect and Speak permissions there.")
                speak = ok
            elif r.voice == "leave":
                text_out = "Leaving the voice channel." if await self.voice.leave() else "I'm not in a voice channel."
                speak = False
            elif r.voice == "stop":
                self.voice.stop()
                text_out, speak = "Of course, sir.", False
            elif r.voice == "list":
                from app.voice import voices_text
                text_out = voices_text()
                speak = False
            elif r.voice == "current":
                from app.voice import describe
                text_out = "I'm currently speaking as " + describe(await asyncio.to_thread(self.voice.settings)) + "."
            elif r.voice == "check":
                text_out, speak = self.voice.check_text(), False
            elif r.voice == "test":
                text_out = ("Testing, sir. This is how I sound at the moment." if vchan is not None else
                            "Join a voice channel and ask me again, and I'll say something so you can hear me.")
            elif r.voice:                         # set:<name>, faster, slower, deeper, higher, reset
                from app.voice import describe
                st = await asyncio.to_thread(self.voice.change, r.voice)
                text_out = ("Voice reset to " if r.voice == "reset" else "Very good, sir. Now speaking as ") + describe(st) + "."
            if r.action:
                done = await self.run_action(r.action, str(message.author.id))
                text_out = f"{text_out} {done[len('Done. '):] if done.startswith('Done. ') and text_out else done}".strip() if text_out else done
            if r.confirm:
                token = secrets.token_hex(4)
                self._pending[token] = (r.confirm, time.monotonic() + CONFIRM_S, message.channel.id)
                view = discord.ui.View(timeout=CONFIRM_S)
                view.add_item(discord.ui.Button(label="Confirm", style=discord.ButtonStyle.danger, custom_id=f"uri:confirm:{token}"))
                view.add_item(discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, custom_id=f"uri:cancel:{token}"))
                text_out += "\n-# Press Confirm, or reply **yes** within 2 minutes."
            if r.journal:
                import io
                files = [discord.File(io.BytesIO(r.journal), filename=f"journal-{datetime.now(NY):%Y-%m-%d}.zip")]
            await message.reply(text_out[:1990], view=view, files=files, mention_author=False)
            if speak and text_out:
                asyncio.create_task(self.voice.say(vchan, text_out, notify=message.channel.send))

        async def on_voice_state_update(self, member, before, after) -> None:
            if member.id == cfg.owner_id:
                await self.voice.owner_moved(before.channel, after.channel)

        async def run_action(self, action: tuple, by: str) -> str:
            kind = action[0]
            if kind == "global_pause":
                await asyncio.to_thread(self.log.set_fleet, "global_pause", action[1])
                return ("⏸️ Done. The global pause is on: no bot places new orders until you say **resume all**. "
                        "Open trades keep their protection." if action[1] == "on" else
                        "▶️ Done. The global pause is off, and the bots are trading again.")
            if kind == "bot_command":
                return "Done. " + await self.bot_command(action[1], action[2], by)
            if kind == "flatten_all":
                return await self.flatten_all(by)
            return "I'm not sure how to do that."

        async def on_interaction(self, interaction: discord.Interaction) -> None:
            cid = (interaction.data or {}).get("custom_id", "") if interaction.type == discord.InteractionType.component else ""
            if cid == "uri:payout:done":
                return await self.payout_done(interaction)
            if not cid.startswith(("uri:confirm:", "uri:cancel:")):
                return
            if interaction.user.id != cfg.owner_id:
                await interaction.response.send_message("Only the owner can do that.", ephemeral=True)
                return
            token = cid.rsplit(":", 1)[1]
            got = self._pending.pop(token, None)
            try:
                await interaction.message.edit(view=None)
            except Exception:  # noqa: BLE001
                pass
            if got is None or cid.startswith("uri:cancel:"):
                await interaction.response.send_message("Cancelled. Nothing was changed." if got else
                                                        "That confirmation has expired.")
                return
            action, expires, _ = got
            if time.monotonic() > expires:
                await interaction.response.send_message("That confirmation expired. Ask me again if you still want it.")
                return
            await interaction.response.defer()
            await interaction.followup.send(await self.run_action(action, str(interaction.user.id)))

        async def on_ready(self) -> None:
            log.info("Discord: logged in as %s", self.user)
            self.ready.set()

        def status_for(self, query: str) -> str:
            now = datetime.now(timezone.utc)
            beats = active_beats(self.log)
            learn_names(beats)
            which = find_bot(beats, query)
            if which is None:
                known = ", ".join(["all"] + [bot_name(r["bot"]) for r in beats])
                return f"No bot called **{query}**. Try: {known}"
            if which == "all":
                return status_text(self.log, now, self.session(now))
            if which == HEAD:
                return head_status_text(self.log, now, self.session(now), self.started)
            return bot_status_text(self.log, which, now)

        def session(self, now: datetime):
            return self.calendar.session(now.astimezone(NY).date())

        async def post(self, channel_id: int, text: str, *, ping: bool = False) -> None:
            await self.ready.wait()
            ch = self.get_channel(channel_id)
            if ch is None:
                raise RuntimeError(f"channel {channel_id} not found (check the channel ids)")
            await ch.send((f"<@{cfg.owner_id}> " if ping else "") + text[:1900])

        def post_error_threadsafe(self, text: str) -> None:
            now = time.monotonic()
            if now - self._last_error_post < 60 or self.loop is None or self.is_closed():
                return
            self._last_error_post = now
            asyncio.run_coroutine_threadsafe(self.post(cfg.channel_system, f"⚠️ {text}", ping=True), self.loop)

        # ---- every minute

        async def tick(self) -> None:
            now = datetime.now(timezone.utc)
            await asyncio.to_thread(self.log.beat, HEAD, "watching", name=self.user.name if self.user else None)
            session = self.session(now)
            beats = await asyncio.to_thread(active_beats, self.log)
            learn_names(beats)
            for text, ping in self.watchdog.check(beats, now, watching(now, session)):
                await self.post(cfg.channel_system, text, ping=ping)
            await self.summary_if_due(now, session)
            try:
                await self.versions_if_due(now, beats)
            except Exception:  # noqa: BLE001
                log.warning("version check failed", exc_info=True)
            try:
                await self.payout_if_due(now)
            except Exception:  # noqa: BLE001
                log.warning("payout reminder failed", exc_info=True)
            try:
                await self.weekly_if_due(now)
            except Exception:  # noqa: BLE001 - the weekly check never gets in the way of the watchdog
                log.warning("weekly check failed", exc_info=True)

        async def payout_if_due(self, now: datetime) -> bool:
            """Post the payout reminder at 4 PM ET, then replace it with a fresh one (so it pings again) every
            30 minutes until the owner presses the green button. Remembered in the database across restarts."""
            slot = payout_slot(now)
            if slot is None:
                return False
            st = json.loads(await asyncio.to_thread(self.log.fleet, PAYOUT_KEY) or "{}")
            if st.get("from") != PAYOUT_FROM.isoformat():
                st["slot"] = -1                   # the start time moved: count again, still replacing any earlier reminder
            if st.get("done") or st.get("slot", -1) >= slot:
                return False
            await self.ready.wait()
            ch = self.get_channel(cfg.channel_uri or cfg.channel_system)
            if ch is None:
                return False
            if st.get("msg"):
                try:
                    await (await ch.fetch_message(st["msg"])).delete()
                except Exception:  # noqa: BLE001 - already gone is fine
                    pass
            view = discord.ui.View(timeout=None)
            view.add_item(discord.ui.Button(label="I've taken my payouts", emoji="✅",
                                            style=discord.ButtonStyle.success, custom_id="uri:payout:done"))
            m = await ch.send(f"<@{cfg.owner_id}> " + payout_text(slot), view=view)
            await asyncio.to_thread(self.log.set_fleet, PAYOUT_KEY, json.dumps({"slot": slot, "msg": m.id, "from": PAYOUT_FROM.isoformat()}))
            return True

        async def payout_done(self, interaction: discord.Interaction) -> None:
            if interaction.user.id != cfg.owner_id:
                await interaction.response.send_message("Only the owner can do that.", ephemeral=True)
                return
            await asyncio.to_thread(self.log.set_fleet, PAYOUT_KEY, json.dumps({"done": True}))
            await interaction.response.edit_message(
                content="✅ **Payouts taken.** Very good, sir. Well earned. Enjoy the weekend.", view=None)

        async def versions_if_due(self, now: datetime, beats) -> None:
            """Ping once when a live bot is still on older code 10 minutes after a newer commit started running,
            and once when it catches up."""
            alive = [r["bot"] for r in beats if age_s(r, now) <= STALE_S]
            latest, behind = await asyncio.to_thread(version_check, self.log, now, alive)
            warned = getattr(self, "_ver_warned", {})
            vs = await asyncio.to_thread(versions, self.log)
            for b in behind:
                if warned.get(b) != latest:
                    warned[b] = latest
                    old = vs.get(b, {}).get("sha")
                    await self.post(cfg.channel_system, f"⚠️ **{bot_name(b)} is running older code** (`{old}`) than the latest "
                                    f"deploy (`{latest}`), 10+ minutes after it went out. Its Railway deploy probably failed: "
                                    f"open {bot_name(b)}'s service in Railway → Deployments, and Redeploy the newest one.", ping=True)
            for b in [b for b in warned if b not in behind]:
                if vs.get(b, {}).get("sha") == latest:
                    await self.post(cfg.channel_system, f"✅ **{bot_name(b)}** is on the latest code now (`{latest}`).")
                warned.pop(b, None)
            self._ver_warned = warned

        async def weekly_if_due(self, now: datetime) -> bool:
            """On the week's last market day, after WEEKLY_AT, post the paper-vs-model check once."""
            plan = await asyncio.to_thread(weekly_plan, self.log, self.calendar, now)
            if plan is None:
                return False
            text, details, key = plan
            await self.post_summary(text, details, key, thread_name="weekly check")
            await asyncio.to_thread(self.log.set_fleet, f"weekly:{key}", "posted")
            return True

        async def summary_if_due(self, now: datetime, session=None) -> bool:
            """Post each due day's fleet summary once (remembered in the database)."""
            posted = False
            for day, today in summary_days(now, self.calendar):
                if await asyncio.to_thread(self.already_posted, day):
                    continue
                plan = await asyncio.to_thread(self.summary, now, day, today)
                if plan is None:
                    continue
                text, details = plan
                await self.post_summary(text, details, day)
                await asyncio.to_thread(self.log.set_fleet, f"head_summary:{day}", "posted")
                # each bot takes the @mention off its own closed-trade cards for the day
                await asyncio.to_thread(self.log.add_command, "unping", HEAD, day)
                posted = True
            return posted

        def already_posted(self, day: str) -> bool:
            return bool(self.log.fleet(f"head_summary:{day}")) or self.log.fleet("head_summary_day") == day

        def summary(self, now: datetime, day: str, today: bool):
            """(text, [(bot, report)]) when it's time to post, None while waiting for reports.
            Today: once every bot has reported, or at 5:00 PM ET. A past day (catch-up): only if reports exist."""
            reports = {r["bot"]: r["text"] for r in self.log.reports(day)}
            expected = fleet_bots(self.log, now, day)
            if today:
                deadline = now.astimezone(NY) >= datetime.combine(date.fromisoformat(day), SUMMARY_DEADLINE, tzinfo=NY)
                if not (set(expected) <= set(reports) or deadline):
                    return None
            elif not reports:
                return None
            bots = sorted(set(expected) | set(reports))
            nums = [bot_numbers(self.log, b, day) for b in bots]
            missing = [b for b in bots if b not in reports]
            details = [(b, reports[b]) for b in bots if b in reports]
            return summary_text(nums, day, self.log.global_pause(), missing, details=bool(details)), details

        async def post_summary(self, text: str, details: list[tuple[str, str]], day: str, thread_name: str = "each bot's summary") -> None:
            """The one post in #daily-summary, with each bot's full report in a thread under it."""
            await self.ready.wait()
            ch = self.get_channel(cfg.channel_daily_summary)
            if ch is None:
                raise RuntimeError(f"channel {cfg.channel_daily_summary} not found (check the channel ids)")
            msg = await ch.send(text[:1990])
            if not details:
                return
            target = ch
            try:
                target = await msg.create_thread(name=f"{date.fromisoformat(day):{DAY_FMT}} · {thread_name}",
                                                 auto_archive_duration=1440)
            except discord.HTTPException as e:
                await self.post(cfg.channel_system, "⚠️ Couldn't open the daily summary's thread (the head bot needs "
                                f"**Create Public Threads** and **Send Messages in Threads**): {str(e)[:120]}. "
                                "Posted the details in the channel instead.")
            for bot, report in details:
                for part in chunks(f"**{bot_name(bot) if bot.islower() else bot}**\n{report}"):
                    await target.send(part)

        async def run_loop(self) -> None:
            while True:
                try:
                    await self.tick()
                except Exception:  # noqa: BLE001 - keep watching
                    log.exception("head bot tick failed")
                await asyncio.sleep(60)

        # ---- #live-trades when no trade is open

        async def idle_channel(self):
            ch = self.get_channel(cfg.channel_live_trades)
            return ch if ch is not None else await self.fetch_channel(cfg.channel_live_trades)

        async def idle_check(self, now: datetime) -> str | None:
            """Keep one "no live trades" message in #live-trades while no bot has an order open; delete it
            as soon as one does. Returns what it did (posted, edited, deleted) or None."""
            if not cfg.channel_live_trades:
                return None
            if await asyncio.to_thread(self.log.fleet, "head_instance") not in (None, INSTANCE):
                return None                                    # a newer copy of the head owns the message
            busy = any([(await asyncio.to_thread(own_ledger, self.log, b)).get("open", 0) for b in OWN_LEDGER_BOTS])
            state = json.loads(await asyncio.to_thread(self.log.fleet, "head_idle") or "{}")
            ch = await self.idle_channel()
            if self._idle_msg is None and state.get("msg"):    # after a restart: pick the message back up
                try:
                    self._idle_msg = await ch.fetch_message(int(state["msg"]))
                except discord.NotFound:
                    state = {}
            if busy:
                if self._idle_msg is None and not state:
                    return None
                if self._idle_msg is not None:
                    try:
                        await self._idle_msg.delete()
                    except discord.NotFound:
                        pass
                self._idle_msg = None
                await asyncio.to_thread(self.log.set_fleet, "head_idle", None)
                return "deleted"
            phase = idle_phase(now, self.session(now))
            if self._idle_msg is not None and state.get("phase") == phase:
                return None
            text, line = idle_text(phase, state.get("line"))
            did = None
            if self._idle_msg is not None:
                try:
                    await self._idle_msg.edit(content=text)
                    did = "edited"
                except discord.NotFound:                       # someone deleted it: post a new one
                    pass
            if did is None:
                self._idle_msg, did = await ch.send(text, silent=True), "posted"
            await asyncio.to_thread(self.log.set_fleet, "head_idle",
                                    json.dumps({"msg": str(self._idle_msg.id), "phase": phase, "line": line}))
            return did

        async def idle_loop(self) -> None:
            await self.ready.wait()
            warned = False
            while True:
                try:
                    await self.idle_check(datetime.now(timezone.utc))
                except discord.Forbidden as e:
                    if not warned:
                        warned = True
                        await self.post(cfg.channel_system, "⚠️ Can't post the \"no live trades\" message: the head "
                                        "bot needs **View Channel**, **Send Messages** and **Read Message History** "
                                        f"in #live-trades ({str(e)[:100]}).")
                except Exception:  # noqa: BLE001 - keep going
                    log.warning("live-trades idle message failed", exc_info=True)
                await asyncio.sleep(IDLE_EVERY_S)

        # ---- slash commands (owner only)

        def _add_commands(self) -> None:
            tree = self.tree
            owner = app_commands.check(lambda i: i.user.id == cfg.owner_id)

            @tree.command(name="status", description="A bot's status by name (e.g. Gambi, Bumi, Uri), or all of them")
            @app_commands.describe(bot="a bot's name, or all (the default)")
            @owner
            async def status(interaction: discord.Interaction, bot: str = "all"):
                await interaction.response.defer(ephemeral=True)
                text = await asyncio.to_thread(self.status_for, bot)
                await interaction.followup.send(text, ephemeral=True)

            @status.autocomplete("bot")
            async def status_bots(interaction: discord.Interaction, current: str):
                try:
                    beats = await asyncio.to_thread(active_beats, self.log)
                except Exception:  # noqa: BLE001
                    beats = []
                learn_names(beats)
                now = datetime.now(timezone.utc)
                names = ["all"] + [bot_name(r["bot"]) for r in beats if age_s(r, now) <= RECENT_DAYS * 86400]
                return [app_commands.Choice(name=n, value=n) for n in names
                        if current.lower() in n.lower()][:25]

            @tree.command(name="pause-all", description="Pause EVERY bot: no new alerts or orders (open trades stay protected)")
            @owner
            async def pause_all(interaction: discord.Interaction):
                await asyncio.to_thread(self.log.set_fleet, "global_pause", "on")
                await interaction.response.send_message(
                    "⏸️ **Global pause on**: no bot sends alerts or places orders until `/resume-all`. "
                    "Open trades keep their stop and target and are still sold at 3:55.")

            @tree.command(name="resume-all", description="Lift the global pause (each bot's own /pause stays as it is)")
            @owner
            async def resume_all(interaction: discord.Interaction):
                await asyncio.to_thread(self.log.set_fleet, "global_pause", "off")
                await interaction.response.send_message(
                    "▶️ **Global pause off**: bots trade again (a bot paused with its own `/pause` stays paused).")

            @tree.command(name="flatten-all", description="KILL SWITCH for every bot: close everything, then pause all")
            @app_commands.describe(confirm='type "yes" to close every bot\'s positions now')
            @owner
            async def flatten_all(interaction: discord.Interaction, confirm: str):
                if confirm.strip().lower() != "yes":
                    await interaction.response.send_message(
                        "Nothing done. Type `/flatten-all confirm:yes` to close every bot's positions.", ephemeral=True)
                    return
                await interaction.response.defer()
                text = await self.flatten_all(str(interaction.user.id))
                await interaction.followup.send(text)

            @tree.command(name="journal", description="Download every paper trade and fill as spreadsheet files (CSV)")
            @app_commands.describe(bot="a bot's name (e.g. Gambi, Bumi), or all (the default)",
                                   start="first day to include, as YYYY-MM-DD (default: since paper trading began)")
            @owner
            async def journal_cmd(interaction: discord.Interaction, bot: str = "all", start: str = ""):
                import io
                from app import journal
                await interaction.response.defer(ephemeral=True)
                which = None if bot.strip().lower() in ("", "all") else bot.strip().lower()
                which = {"gambi": "swing"}.get(which, which)
                if start.strip():
                    try:
                        start_day = date.fromisoformat(start.strip()).isoformat()
                    except ValueError:
                        await interaction.followup.send("`start` should look like 2026-12-01.", ephemeral=True)
                        return
                else:
                    start_day = None
                pairs = await asyncio.to_thread(self.log.fleet_prefix, "daily:")
                data, text = journal.build(pairs, which, start_day, bots=("swing", *(b for b in OWN_LEDGER_BOTS if b != "swing")))
                text += "\n\n-# Spreadsheets attached: a trades and a fills sheet per bot. Paper only; for real money, Alpaca's statements are the official record."
                if not data:
                    await interaction.followup.send(text, ephemeral=True)
                    return
                stamp = datetime.now(NY).strftime("%Y-%m-%d")
                await interaction.followup.send(
                    text[:1990], files=[discord.File(io.BytesIO(data), filename=f"journal-{which or 'all'}-{stamp}.zip")], ephemeral=True)

            @tree.command(name="pause-bumi", description="Pause only Bumi: no new orders, positions kept (Gambi unaffected)")
            @owner
            async def pause_bumi(interaction: discord.Interaction):
                await interaction.response.defer()
                await interaction.followup.send(await self.bot_command("pause:bumi", "bumi", str(interaction.user.id)))

            @tree.command(name="resume-bumi", description="Lift Bumi's own pause and its paused new buys")
            @owner
            async def resume_bumi(interaction: discord.Interaction):
                await interaction.response.defer()
                await interaction.followup.send(await self.bot_command("resume:bumi", "bumi", str(interaction.user.id)))

            @tree.command(name="flatten-bumi", description="KILL SWITCH for Bumi only: sell everything in its account, then pause it")
            @app_commands.describe(confirm='type "yes" to sell all of Bumi\'s positions now')
            @owner
            async def flatten_bumi(interaction: discord.Interaction, confirm: str):
                if confirm.strip().lower() != "yes":
                    await interaction.response.send_message(
                        "Nothing done. Type `/flatten-bumi confirm:yes` to sell all of Bumi's positions.", ephemeral=True)
                    return
                await interaction.response.defer()
                await interaction.followup.send(await self.bot_command("flatten:bumi", "bumi", str(interaction.user.id)))

            def swing_controls(alias: str) -> None:
                """/pause-<alias>, /resume-<alias>, /flatten-<alias>: registered for both of Gambi's names (Gambi, Swing)."""
                @tree.command(name=f"pause-{alias}",
                              description="Pause only Gambi (AKA Swing): no new entries, an open trade keeps its stop (Bumi unaffected)")
                @owner
                async def pause_swing(interaction: discord.Interaction):
                    await interaction.response.defer()
                    await interaction.followup.send(await self.bot_command("pause:swing", "swing", str(interaction.user.id)))

                @tree.command(name=f"resume-{alias}", description="Lift Gambi's (AKA Swing's) own pause")
                @owner
                async def resume_swing(interaction: discord.Interaction):
                    await interaction.response.defer()
                    await interaction.followup.send(await self.bot_command("resume:swing", "swing", str(interaction.user.id)))

                @tree.command(name=f"flatten-{alias}",
                              description="KILL SWITCH for Gambi (AKA Swing) only: close its position and orders, then pause it")
                @app_commands.describe(confirm='type "yes" to close Gambi\'s position now')
                @owner
                async def flatten_swing(interaction: discord.Interaction, confirm: str):
                    if confirm.strip().lower() != "yes":
                        await interaction.response.send_message(
                            f"Nothing done. Type `/flatten-{alias} confirm:yes` to close Gambi's position.", ephemeral=True)
                        return
                    await interaction.response.defer()
                    await interaction.followup.send(await self.bot_command("flatten:swing", "swing", str(interaction.user.id)))

            for alias in ("gambi", "swing"):
                swing_controls(alias)

            @tree.error
            async def on_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
                if isinstance(error, app_commands.CheckFailure):
                    await interaction.response.send_message("Only the owner can do that.", ephemeral=True)
                else:
                    log.exception("slash command failed", exc_info=error)

        async def bot_command(self, command: str, bot: str, by: str, wait_s: float = FLATTEN_WAIT_S, poll_s: float = 2.0) -> str:
            """One bot's control (e.g. pause:bumi): queued in the shared commands table; that bot carries it out."""
            cmd = await asyncio.to_thread(self.log.add_command, command, by)
            deadline = time.monotonic() + wait_s
            while time.monotonic() < deadline:
                acks = {a["bot"]: a for a in await asyncio.to_thread(self.log.command_acks, cmd)}
                if bot in acks:
                    return f"✅ **{bot_name(bot)}**: {acks[bot]['result'] or 'done'}"
                await asyncio.sleep(poll_s)
            return (f"⚠️ **{bot_name(bot)}** didn't answer within {int(wait_s)}s. It will act on it if it's back within 2 minutes; "
                    "otherwise check its Railway logs, or close positions in its Alpaca account.")

        async def flatten_all(self, by: str, wait_s: float = FLATTEN_WAIT_S, poll_s: float = 2.0) -> str:
            await asyncio.to_thread(self.log.set_fleet, "global_pause", "on")
            cmd = await asyncio.to_thread(self.log.add_command, "flatten", by)
            now = datetime.now(timezone.utc)
            beats = await asyncio.to_thread(active_beats, self.log)
            expected = [r["bot"] for r in beats if r["bot"] != HEAD and age_s(r, now) <= STALE_S]
            deadline = time.monotonic() + wait_s
            while True:
                acks = await asyncio.to_thread(self.log.command_acks, cmd)
                if set(expected) <= {a["bot"] for a in acks} or time.monotonic() >= deadline:
                    break
                await asyncio.sleep(poll_s)
            return flatten_report(acks, expected)

    return _HeadBot()


# ------------------------------------------------------------------------ running it

async def _live(cfg: HeadSettings, trade_log: tradelog.TradeLog) -> None:
    from app.discord_util import DiscordErrorHandler
    bot = make_head_bot(cfg, trade_log, market.SkillCalendar())
    logging.getLogger().addHandler(DiscordErrorHandler(bot))
    loop = asyncio.get_running_loop()
    me = asyncio.current_task()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, me.cancel)
    async with bot:
        bot_task = asyncio.create_task(bot.start(cfg.bot_token))
        ready = asyncio.create_task(bot.ready.wait())
        await asyncio.wait({bot_task, ready}, return_when=asyncio.FIRST_COMPLETED)
        if bot_task.done():
            bot_task.result()
        now = datetime.now(timezone.utc)
        await asyncio.to_thread(trade_log.set_fleet, "head_instance", INSTANCE)   # this copy is the live one
        beats = await asyncio.to_thread(active_beats, trade_log)
        learn_names(beats)
        NAMES[HEAD] = bot.user.name if bot.user else NAMES.get(HEAD, "Head bot")
        bots = await asyncio.to_thread(fleet_bots, trade_log, now)
        await bot.post(cfg.channel_system, f"🧭 **{bot_name(HEAD)} (head bot) online** · watching: "
                       + (", ".join(bot_name(b) for b in bots) or "no bots yet")
                       + (" · ⏸️ global pause is **on**" if await asyncio.to_thread(trade_log.global_pause) else ""))
        loop_task = asyncio.create_task(bot.run_loop())
        idle_task = asyncio.create_task(bot.idle_loop())
        try:
            await bot_task
        except asyncio.CancelledError:
            log.info("Stopping")
            try:
                replaced = await asyncio.to_thread(trade_log.fleet, "head_instance") not in (None, INSTANCE)
                text = (f"-# 🔄 {bot_name(HEAD)} rebooted with the new deploy"
                        if replaced else f"🔴 **{bot_name(HEAD)} (head bot) stopped.** The trading bots carry on; "
                        "no watchdog until it's back.")
                await asyncio.wait_for(bot.post(cfg.channel_system, text), 10)
            except Exception:  # noqa: BLE001
                pass
        finally:
            loop_task.cancel()
            idle_task.cancel()


def run() -> int:
    from app import logs
    from app.__main__ import single_instance
    lock = single_instance()  # noqa: F841 - held until exit
    logs.setup()
    if not tradelog.database_url():
        raise settings.SettingsError("The head bot needs DATABASE_URL (the shared Postgres): it reads every bot from it.")
    cfg = head_settings()
    trade_log = tradelog.TradeLog()
    try:
        asyncio.run(_live(cfg, trade_log))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    log.info("Stopped")
    return 0
