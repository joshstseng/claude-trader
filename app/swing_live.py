"""Swing v1.1's intraday routine, a separate bot from Bumi. app/swing_run.py runs it.

    from 9:00 AM ET   read prior sessions and save today's context
    during the day    process each completed 5-minute bar once, then trade toward Swing v1.1's wanted position
    3:58:45 PM ET     flat, whatever the signal says
    after the close   compare paper fills with the v1.1 and v1 models

SWING_MODE=paper is the only value that can send orders. Anything else is shadow. One order is in flight at a time, and
client order ids make a retried send harmless. Exits still run while paused; new entries do not.

Safety nets (config "risk"; none triggered in the 2016-Oct 2026 backtest, so normal trades are unchanged):
    emergency stop     a resting GTC stop at a 2.5% account loss, placed with every position, cancelled before each exit
    daily loss limit   realized + open P&L at -3% of the base: flat and done for the day
    position cap       never more than 2x the base; a bigger position is closed and the day halted
    backup close-out   3:59:30 PM: anything still open is closed; after the close, a held position pings you
    disconnect rule    no live bars (the feed fails, or answers but stops sending bars for 10 minutes): @mention alert with a
                       Close-now button; a trade is closed automatically 3 minutes later; no entries until bars return;
                       3 outages = done for the day
"""

from __future__ import annotations

import json
import logging
import math
import os
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app import paths
from app.settings import _read_json
from app.strategies.swing import BARS, CHECKS, Machine, context

log = logging.getLogger(__name__)
NY = ZoneInfo("America/New_York")
PREPARE_AT = dtime(9, 0)
GRACE_S = 3
MISSING_BAR_WAIT_S = 45
SUMMARY_AT = dtime(16, 5)
STATE_FILE = paths.bot_dir("swing") / "data" / "swing_state.json"


def mode() -> str:
    return "paper" if (os.environ.get("SWING_MODE") or "").strip().lower() == "paper" else "shadow"


def load_settings() -> dict:
    return _read_json(paths.STRATEGY_CONFIG_DIR / "swing.json")


class State:
    """Swing's saved days and ledger. Written atomically, so a crash can't leave half a file."""

    def __init__(self, path: Path = STATE_FILE):
        self.path = Path(path)
        self.doc = json.loads(self.path.read_text()) if self.path.exists() else {"days": {}}
        self.doc.setdefault("ledger", {"open": None, "closed": [], "fills": []})
        self.doc.setdefault("seq", 0)

    @property
    def ledger(self) -> dict:
        return self.doc["ledger"]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.doc, indent=1))
        os.replace(tmp, self.path)

    def day(self, d: str) -> dict | None:
        return self.doc["days"].get(d)


class AlpacaSwing:
    """Swing's own paper account."""

    def __init__(self, symbol: str):
        from alpaca.trading.client import TradingClient
        from app import settings
        settings.load_env()
        a = settings.alpaca_settings()                 # refuses anything but paper
        self.t = TradingClient(a.api_key, a.secret_key, paper=True)
        self.symbol = symbol

    def equity(self) -> float:
        return float(self.t.get_account().equity)

    def position(self) -> tuple[int, float | None]:
        """Signed shares (shorts are negative) and the current price."""
        for p in self.t.get_all_positions():
            if p.symbol == self.symbol:
                q = abs(int(float(p.qty)))
                short = "short" in str(getattr(p.side, "value", p.side)).lower()
                return (-q if short else q), float(p.current_price) if p.current_price else None
        return 0, None

    def order(self, client_id: str) -> dict | None:
        from alpaca.common.exceptions import APIError
        try:
            o = self.t.get_order_by_client_id(client_id)
        except APIError:
            return None
        return {"status": getattr(o.status, "value", str(o.status)), "filled_qty": int(float(o.filled_qty or 0)),
                "filled_price": float(o.filled_avg_price) if o.filled_avg_price else None}

    def submit(self, side: str, qty: int, client_id: str) -> str:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest
        o = self.t.submit_order(MarketOrderRequest(symbol=self.symbol, qty=qty, time_in_force=TimeInForce.DAY,
                                                   side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
                                                   client_order_id=client_id))
        return getattr(o.status, "value", str(o.status))

    def close_all(self) -> None:
        self.t.close_all_positions(cancel_orders=True)

    def place_stop(self, side: str, qty: int, price: float, client_id: str) -> str:
        """The resting emergency stop. GTC, so it still protects if the bot is down past the close."""
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import StopOrderRequest
        o = self.t.submit_order(StopOrderRequest(symbol=self.symbol, qty=qty, time_in_force=TimeInForce.GTC, stop_price=round(price, 2),
                                                 side=OrderSide.BUY if side == "buy" else OrderSide.SELL, client_order_id=client_id))
        return getattr(o.status, "value", str(o.status))

    def cancel(self, client_id: str, wait_s: float = 3.0) -> str:
        """Cancel an order and wait briefly until Alpaca confirms. Returns its final status (canceled, filled, ...)."""
        import time
        from alpaca.common.exceptions import APIError
        try:
            o = self.t.get_order_by_client_id(client_id)
        except APIError:
            return "missing"
        done = ("canceled", "filled", "expired", "rejected", "replaced")
        status = getattr(o.status, "value", str(o.status))
        if status in done:
            return status
        try:
            self.t.cancel_order_by_id(o.id)
        except APIError:
            pass                                           # already on its way out; the status check below decides
        end = time.monotonic() + wait_s
        while time.monotonic() < end:
            status = getattr(self.t.get_order_by_client_id(client_id).status, "value", "")
            if status in done:
                return status
            time.sleep(.2)
        return status


def matrix(rows: list[tuple[datetime, float, float, float, float]]):
    """(time, o, h, l, c) rows into N x 78 arrays of full regular sessions, using the backtest's session filter."""
    if not rows:
        return pd.DatetimeIndex([]), *(np.empty((0, BARS)) for _ in range(4))
    x = pd.DataFrame(rows, columns=["t", "o", "h", "l", "c"])
    t = pd.to_datetime(x.t, utc=True).dt.tz_convert(NY)
    x["d"] = t.dt.tz_localize(None).dt.normalize()
    x["k"] = (t.dt.hour * 60 + t.dt.minute - 570) // 5
    x = x[(x.k >= 0) & (x.k < BARS)]
    n, last = x.groupby("d").k.count(), x.groupby("d").k.max()
    days = pd.DatetimeIndex(sorted(n[(n >= 70) & (last >= BARS - 1)].index))
    x = x[x.d.isin(days)]
    pos = pd.Series(np.arange(len(days)), index=days)
    A = {c: np.full((len(days), BARS), np.nan) for c in "ohlc"}
    for c in "ohlc":
        A[c][x.d.map(pos).to_numpy(), x.k.to_numpy()] = x[c].to_numpy()
    C = pd.DataFrame(A["c"]).ffill(axis=1).bfill(axis=1).to_numpy()
    return days, *(np.where(np.isnan(A[c]), C, A[c]) for c in "ohl"), C


def today_arrays(rows, through: int):
    """Today's bars through `through`, filling a bar with no trades from the last close."""
    O, H, L, C = (np.full(BARS, np.nan) for _ in range(4))
    for t, o, h, l, c in rows:
        x = t.astimezone(NY); k = (x.hour * 60 + x.minute - 570) // 5
        if 0 <= k <= through:
            O[k], H[k], L[k], C[k] = o, h, l, c
    if np.isnan(C[:through + 1]).all():
        return None
    filled = pd.Series(C[:through + 1]).ffill().bfill().to_numpy()
    C[:through + 1] = filled
    for a in (O, H, L):
        a[:through + 1] = np.where(np.isnan(a[:through + 1]), filled, a[:through + 1])
    return O, H, L, C


def last_done_bar(now: datetime, session) -> int:
    return min(int(((now - session.at(session.open)).total_seconds() - GRACE_S) // 300) - 1, BARS - 1)


def numbers(state: State) -> dict:
    """Realized results for Uri's fleet summary."""
    led, days = state.ledger, {}

    def day(d):
        return days.setdefault(d, {"orders": 0, "filled": 0, "closed": 0, "wins": 0, "day_pnl": 0.0})
    for f in led["fills"]:
        x = day(f["day"])
        x["orders"] += 1
        x["filled"] += 1
    for t in led["closed"]:
        x = day(t["day"])
        x["closed"] += 1
        x["wins"] += t["pnl"] > 0
        x["day_pnl"] = round(x["day_pnl"] + t["pnl"], 2)
    return {"days": days, "all_time": round(sum(t["pnl"] for t in led["closed"]), 2), "all_trades": len(led["closed"]),
            "open": 1 if led["open"] else 0, "at_risk": 0.0}


def _usd(x: float) -> str:
    return f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


def _t12(hms: str) -> str:
    """'14:05:12' (ET) -> '2:05 PM'."""
    h, m = int(hms[:2]), int(hms[3:5])
    return f"{(h - 1) % 12 + 1}:{m:02d} {'AM' if h < 12 else 'PM'}"


def _held(a: str, b: str) -> str:
    mins = max(0, (int(b[:2]) * 60 + int(b[3:5])) - (int(a[:2]) * 60 + int(a[3:5])))
    return f"{mins // 60}h {mins % 60}m" if mins >= 60 else f"{mins}m"


def exit_levels(rec: dict | None) -> dict:
    """The levels that would end the open trade: the band at the next 30-minute check and the 15-minute FVG."""
    m = (rec or {}).get("v11")
    if not m or not m.get("side"):
        return {}
    side, done = m["side"], (rec or {}).get("done_bar", -1)
    nxt = min((c for c in CHECKS if c > done), default=None)
    out = {"fvg": m["lo"] if side > 0 else m["hi"]}
    if nxt is not None:
        out["band"] = (m["up"] if side > 0 else m["down"])[nxt]
        t = (9 * 60 + 30) + (nxt + 1) * 5
        out["check"] = f"{(t // 60 - 1) % 12 + 1}:{t % 60:02d} {'AM' if t < 720 else 'PM'}"
    return out


def live_text(lot: dict, sym: str, px: float | None, rec: dict | None = None,
              now: datetime | None = None) -> tuple[str, str, int]:
    """(title, body, color) for the live card: P&L in the title, then the facts and what would end the trade."""
    side, entry = lot["side"], lot["entry"]
    name = "LONG" if side > 0 else "SHORT"
    if px is None:
        title, pnl = f"⚪ {sym} {name} · price unavailable", 0.0
    else:
        pnl = side * (px - entry) * lot["qty"]
        title = f"{'🟢' if pnl >= 0 else '🔴'} {sym} {name} · {_usd(pnl)} ({side * (px / entry - 1) * 100:+.2f}%)"
    lines = [f"**{lot['qty']:,} sh** · in **${entry:,.2f}** at {_t12(lot['time'])}"
             + (f" · now **${px:,.2f}**" if px is not None else "")]
    lv, block = exit_levels(rec), []
    ref = px if px is not None else entry

    def away(level):
        return f"{abs(ref - level) / ref * 100:.2f}% away"
    if lv.get("band") is not None:
        block.append(f"Band exit  ${lv['band']:,.2f}  ({away(lv['band'])}, {lv['check']} check)")
    if lv.get("fvg") is not None:
        block.append(f"FVG exit   ${lv['fvg']:,.2f}  ({away(lv['fvg'])}, 15m close)")
    block.append("Flat by    3:58 PM")
    lines.append("```\n" + "\n".join(block) + "\n```")
    when = (now or datetime.now(NY)).astimezone(NY)
    lines.append(f"-# Entry: {lot['why']} · updated {when:%-I:%M %p} ET")
    return title, "\n".join(lines), 0x2ECC71 if pnl >= 0 else 0xE74C3C


def live_ping(lot: dict, sym: str, owner_id: int) -> str:
    """The @mention line on a new live card. It stays fixed while the embed's P&L refreshes."""
    return f"<@{owner_id}> 🟢 **{sym} {'LONG' if lot['side'] > 0 else 'SHORT'}** · new trade"


def closed_message(t: dict, sym: str, owner_id: int) -> tuple[str, str, int]:
    """(message with the @mention and headline, embed body, color), the closed-trade card."""
    icon = "✅" if t["pnl"] > 0 else "❌" if t["pnl"] < 0 else "➖"
    name = "LONG" if t["side"] > 0 else "SHORT"
    pct = t["side"] * (t["exit"] / t["entry"] - 1) * 100
    head = f"<@{owner_id}> {icon} **{sym} {name}** · **{_usd(t['pnl'])}** ({pct:+.2f}%)"
    body = (f"**{t['qty']:,} sh** · **${t['entry']:,.2f}** → **${t['exit']:,.2f}**\n"
            f"{_t12(t['time_in'])} → {_t12(t['time_out'])} ET · held {_held(t['time_in'], t['time_out'])}\n"
            f"-# Exit: {t['why']}")
    return head, body, 0x2ECC71 if t["pnl"] > 0 else 0xE74C3C if t["pnl"] < 0 else 0x95A5A6


MORNING_LINES = {
    "wild": ("Market's looking wild today. Smaller size, same discipline.",
             "Big swings out here. I'm sizing down and waiting for the real move.",
             "Choppy seas this morning. Show me a clean break and we ride."),
    "gap_up": ("Bulls showed up early. Hold {up} and maybe we catch the run.",
               "Gapped up and feeling frisky. {up} is the level to clear.",
               "Green open, eyes on {up}. Let's see if it has legs."),
    "gap_down": ("Bears came in swinging. Lose {down} and I'm short.",
                 "Rough open. {down} decides if this gets ugly.",
                 "Red out of the gate, eyes on {down}. Let's see who blinks."),
    "steady": ("Watching {up} and {down} closely. Here's the rundown:",
               "Quiet open. I'm not moving until {up} or {down} breaks.",
               "Patience mode. Give me {up} or {down} and we go."),
}


MORNING_TITLES = ("Strategy today for {d}", "The Gambi rundown · {d}", "Swing strategy rundown · {d}",
                  "Gambi's game plan · {d}", "Today's Swing setup · {d}", "Gambi's read on {d}")


def morning_text(key: str, sym: str, first_open: float, m: dict, prev: float, reference_usd: float) -> str:
    """Swing's short card after the first bar. Levels are the 10:00 check's; it changes no trading decision."""
    day = date.fromisoformat(key)
    up, down, weight = m["up"][5], m["down"][5], m["weight"]
    gap = first_open / prev - 1
    mood = "wild" if weight < .6 else "gap_up" if gap >= .005 else "gap_down" if gap <= -.005 else "steady"
    options = MORNING_LINES[mood]
    line = options[day.toordinal() % len(options)].format(up=f"${up:,.2f}", down=f"${down:,.2f}")
    qty = math.floor(weight * reference_usd / first_open)
    title = MORNING_TITLES[day.toordinal() % len(MORNING_TITLES)].format(d=f"{day:%a %b} {day.day}")
    return (f"🎯 **{title}**\n*{line}*\n\n📈 {sym} long above **${up:,.2f}**\n"
            f"📉 {sym} short below **${down:,.2f}**\n📦 Size: **{qty:,} shares** (about ${qty * first_open:,.0f}, {weight:.2f}x)\n"
            "-# Levels are for the 10:00 AM ET check and shift through the day. Between them, I stay flat.")


class Routine:
    """One tick of Swing's day. Everything external is passed in, so tests run it on a fake clock and broker."""

    def __init__(self, s, state, calendar, broker, history, today, post, report, paused, run_mode, publish=None, alert=None):
        self.s, self.state, self.cal, self.broker, self.history, self.today = s, state, calendar, broker, history, today
        self.publish = publish                            # publish(day, dict): the daily record Uri's weekly check reads
        self.alert = alert                                # alert(text, close_button, day): an @mention, optionally with Close now
        self.post, self.report, self.paused, self.mode = post, report, paused, run_mode
        self.sym = s["symbol"]
        self.flat_at = dtime.fromisoformat(s["flat_at"])
        self.ref = float(s["sizing"]["reference_usd"])
        self.cost = float(s["costs"]["model_bp_per_side"])
        self.sessions: dict[date, object] = {}
        self.retry_at: datetime | None = None
        self.warned: set[str] = set()
        self.risk = s.get("risk") or {}
        self.backup_at = dtime.fromisoformat(self.risk.get("backup_flat_at", "15:59:30"))
        self.broker_down_since: datetime | None = None

    def session(self, d: date):
        if d not in self.sessions:
            self.sessions[d] = self.cal.session(d)
        return self.sessions[d]

    def warn_once(self, key: str, text: str, ping: bool = True) -> None:
        if key not in self.warned:
            self.warned.add(key)
            self.post("system", text, ping)

    def tick(self, now: datetime) -> None:
        t = now.astimezone(NY)
        session = self.session(t.date())
        if not session or t.time() < PREPARE_AT:
            return
        key = t.date().isoformat()
        rec = self.state.day(key)
        if rec is None:
            rec = self.prepare(key, t, session)
            if rec is None:
                return
        if t < session.at(session.open):
            return
        if not rec.get("skip"):
            self.advance(rec, key, t, session)
        if self.mode == "paper":
            self.trade(rec, key, t, session)
        if t.time() >= SUMMARY_AT and not rec.get("summary"):
            self.finish(rec, key, t)

    def prepare(self, key: str, t: datetime, session) -> dict | None:
        if session.early_close or session.open != dtime(9, 30):
            rec = {"skip": "shortened session", "pending": None, "summary": False}
            self.state.doc["days"][key] = rec
            self.state.save()
            self.post("system", f"⏭️ **Gambi is off today** ({key}): shortened sessions were not part of the Swing strategy's backtest.", False)
            return rec
        if self.retry_at and t < self.retry_at:
            return None
        try:
            days, O, H, L, C = self.history(t.date())
            keep = days < pd.Timestamp(t.date())
            ctx = context(O[keep], H[keep], L[keep], C[keep], self.s["sizing"]["daily_vol_target"], self.s["sizing"]["max_exposure"])
        except Exception as e:  # noqa: BLE001 - no context means no trades, and it keeps retrying
            log.exception("couldn't prepare %s", key)
            self.retry_at = t + timedelta(seconds=60)
            if t >= session.at(session.open):
                self.warn_once(f"{key}:context", f"⚠️ **Gambi has no Swing setup for {key}** ({type(e).__name__}). No new trades until it can read history.")
            return None
        self.retry_at = None
        rec = {"context": ctx, "v11": None, "v1": None, "pending": None, "halted": False, "missed": -1, "summary": False}
        self.state.doc["days"][key] = rec
        self.state.save()
        return rec

    def advance(self, rec: dict, key: str, t: datetime, session) -> None:
        k = last_done_bar(t, session)
        nxt = rec["v11"]["next_bar"] if rec["v11"] else 0
        if k < nxt:
            return
        try:
            rows = self.today(t.date())
        except Exception as e:  # noqa: BLE001
            log.warning("today's bars failed: %s", e)
            self.start_outage(rec, key, t, "aren't loading", f"Gambi can't reach the live data feed ({type(e).__name__})")
            return
        ks = [(x.astimezone(NY).hour * 60 + x.astimezone(NY).minute - 570) // 5 for x, *_ in rows]
        have, newest = k in ks, max(ks, default=-1)
        if not have:
            if t < session.at(session.open) + timedelta(seconds=(k + 1) * 300 + MISSING_BAR_WAIT_S):
                return
            if newest < k - 1:                            # 2+ bars missing: frozen, even though the feed answers
                self.start_outage(rec, key, t, "stopped loading", f"No new 5-minute {self.sym} bar for {(k - newest) * 5} minutes, "
                                  "though the data feed is still answering")
                return
        if rec.get("blind_since"):
            self.end_outage(rec, key)
        got = today_arrays(rows, k)
        if got is None:
            return
        O, H, L, C = got
        if rec["v11"] is None:
            rec["v11"] = Machine.start(rec["context"], float(O[0]), True, self.cost).to_dict()
            rec["v1"] = Machine.start(rec["context"], float(O[0]), False, self.cost).to_dict()
        a, b = Machine(**rec["v11"]), Machine(**rec["v1"])
        for bar in range(a.next_bar, k + 1):
            a.step(bar, O, H, L, C)
            b.step(bar, O, H, L, C)
        rec["v11"], rec["v1"], rec["last_close"], rec["done_bar"] = a.to_dict(), b.to_dict(), float(C[k]), k
        send_morning = not rec.get("morning") and t < session.at(dtime(10, 0))
        rec["morning"] = rec.get("morning") or send_morning   # saved first, so a restart can't post it twice
        self.state.save()
        if send_morning:
            try:
                self.post("setups", morning_text(key, self.sym, float(O[0]), rec["v11"], rec["context"]["prev"], self.ref), False)
            except Exception:  # noqa: BLE001 - a card must never get in the way of trading
                log.warning("couldn't post Swing's morning card", exc_info=True)

    def day_rows(self, key: str):
        """That day's bars only (fetching a past day returns every day since)."""
        d = date.fromisoformat(key)
        return [x for x in self.today(d) if x[0].astimezone(NY).date() == d]

    def morning_preview(self, key: str) -> str:
        """Post a finished day's morning card on request. It reads saved levels only and never touches trading."""
        rec = self.state.day(key)
        if not rec or not rec.get("v11"):
            return f"no levels saved for {key}"
        got = today_arrays(self.day_rows(key), 0)
        if got is None:
            return f"no opening bar for {key}"
        text = morning_text(key, self.sym, float(got[0][0]), rec["v11"], rec["context"]["prev"], self.ref)
        self.post("setups", f"{text}\n-# Preview of this morning's card", False)
        return "posted the morning card preview"

    def target(self, rec: dict, t: datetime, session) -> int:
        if rec.get("skip") or rec.get("halted") or rec.get("blind_exit") or not rec.get("v11") or t.time() >= self.flat_at:
            return 0
        return int(rec["v11"]["side"])

    def trade(self, rec: dict, key: str, t: datetime, session) -> None:
        if rec.get("pending") and t >= session.at(self.backup_at) and not rec.get("backup_done"):
            try:                                          # a stuck exit order must not block the backup close-out
                pos, _ = self.broker.position()
            except Exception:  # noqa: BLE001
                pos = 0
            if self.backup_close(rec, key, t, session, pos):
                return
        if rec.get("pending"):
            self.poll(rec, key, t)
            if rec.get("pending"):
                return
        if self.check_stop(rec, key, t):
            return
        try:
            pos, px = self.broker.position()
        except Exception:  # noqa: BLE001
            log.warning("couldn't read the position", exc_info=True)
            if self.broker_down_since is None:
                self.broker_down_since = t
            elif (t - self.broker_down_since).total_seconds() >= self.risk.get("broker_warn_after_s", 60):
                self.warn_once(f"{key}:broker", "⚠️ **Gambi can't reach Alpaca.** It keeps retrying; the resting emergency stop "
                               "protects any open position meanwhile.")
            return
        if self.broker_down_since is not None:
            self.broker_down_since = None
            if f"{key}:broker" in self.warned:
                self.warned.discard(f"{key}:broker")
                self.post("system", "✅ **Gambi:** Alpaca is reachable again.", False)
        cap = self.max_shares(rec, px)
        if cap is not None and abs(pos) > cap:
            self.halt(rec, key, f"position of {abs(pos)} sh is over the {cap} sh cap")
            rec["closed_by"] = "position cap"
            self.state.ledger["stop"] = None
            self.state.save()
            self.broker.close_all()
            return
        self.reconcile(pos, px, rec, key, t)
        if pos == 0 and self.state.ledger.get("stop"):
            self.clear_stop(rec, key, t)                  # never leave a stop behind with nothing to protect
        self.check_daily_loss(rec, key, px)
        if self.backup_close(rec, key, t, session, pos):
            return
        blind = self.blind_for(rec, t)
        mine = bool(rec.get("close_now")) and blind is not None
        if pos and blind is not None and (mine or blind >= self.risk.get("blind_after_s", 180)) and not rec.get("blind_exit"):
            rec["blind_exit"], rec["closed_by_you"] = True, mine
            rec["missed"] = (rec.get("v11") or {}).get("signal_bar", -1)   # don't re-enter the same signal when data returns
            self.state.save()
            self.post("system", f"🛑 **Gambi:** closing the {self.sym} position now: " + ("you pressed **Close now**." if mine else
                      f"still no live bars after {int(blind // 60)} minutes.") + " New trades resume when bars are back.", False)
        want = self.target(rec, t, session)
        if pos and (want == 0 or (pos > 0) != (want > 0)):
            why = (rec.get("v11") or {}).get("why") or "flat"
            if t.time() >= self.flat_at:
                why = "flat by the close"
            elif rec.get("halted"):
                why = rec.get("halt_why") or "flatten"
            elif rec.get("blind_exit"):
                why = "data outage (closed by you)" if rec.get("closed_by_you") else "data outage"
            if not self.clear_stop(rec, key, t):
                return                                    # the stop must be gone (or filled) before the exit order
            self.send(rec, key, t, "sell" if pos > 0 else "buy", abs(pos), "exit", why)
        elif pos:
            self.ensure_stop(rec, key, t, pos)
        elif not pos and want and t < session.at(self.flat_at) and not rec.get("blind_since"):
            m = rec["v11"]
            if m["signal_bar"] == rec.get("missed"):
                return
            if self.paused():
                rec["missed"] = m["signal_bar"]
                self.state.save()
                rec["skips"] = rec.get("skips", 0) + 1
                self.post("system", "⏸️ Gambi is paused, so he skipped a new entry.", False)
                return
            if rec.get("done_bar", -1) - m["signal_bar"] > 1:
                rec["missed"] = m["signal_bar"]
                self.state.save()
                rec["skips"] = rec.get("skips", 0) + 1
                self.post("system", "⏭️ Gambi skipped an entry because the Swing signal was more than one bar old.", True)
                return
            qty = math.floor(m["weight"] * self.ref / rec["last_close"])
            if cap is not None:
                qty = min(qty, cap)
            if qty >= 1:
                self.send(rec, key, t, "buy" if want > 0 else "sell", qty, "entry", m["why"])

    def send(self, rec: dict, key: str, t: datetime, side: str, qty: int, kind: str, why: str) -> None:
        self.state.doc["seq"] += 1
        cid = f"swing-{key.replace('-', '')}-{self.state.doc['seq']:04d}"
        rec["pending"] = {"id": cid, "side": side, "qty": qty, "kind": kind, "why": why, "at": t.isoformat()}
        self.state.save()                   # saved first, so a crash can't send the same decision under a new id
        try:
            self.broker.submit(side, qty, cid)
        except Exception as e:  # noqa: BLE001
            log.exception("order failed")
            try:
                have = self.broker.order(cid)
            except Exception:  # noqa: BLE001
                return                       # unknown: keep it pending and check again next tick
            if not have:
                rec["pending"] = None
                self.state.save()
                self.warn_once(f"{key}:order:{cid}", f"⚠️ **Gambi's order failed:** {side} {qty} {self.sym} ({type(e).__name__}). It will retry if still wanted.")

    def poll(self, rec: dict, key: str, t: datetime) -> None:
        p = rec["pending"]
        try:
            o = self.broker.order(p["id"])
        except Exception:  # noqa: BLE001
            log.warning("order check failed", exc_info=True)
            return
        age = (t - datetime.fromisoformat(p["at"])).total_seconds()
        if o is None:
            if age >= 30:
                rec["pending"] = None
                self.state.save()
                self.warn_once(f"{key}:missing:{p['id']}", f"⚠️ **Gambi:** order {p['id']} was not found at Alpaca.")
            return
        if o["status"] == "filled" or o["status"] in ("canceled", "expired", "rejected", "done_for_day"):
            if o["filled_qty"] and o["filled_price"]:
                self.book(p["side"], o["filled_qty"], o["filled_price"], key, t, p["why"])
            if o["status"] != "filled":
                self.post("system", f"⚠️ **Gambi's order {o['status']}:** {p['side']} {p['qty']} {self.sym}, filled {o['filled_qty']}.", True)
            rec["pending"] = None
            self.state.save()
        elif age >= 120:
            self.warn_once(f"{key}:slow:{p['id']}", f"⚠️ **Gambi:** {p['side']} {p['qty']} {self.sym} is still {o['status']} after 2 minutes.")

    def book(self, side: str, qty: int, price: float, key: str, t: datetime, why: str) -> None:
        led = self.state.ledger
        now = t.astimezone(NY).strftime("%H:%M:%S")
        led["fills"].append({"day": key, "time": now, "side": side, "qty": qty, "price": price})
        sign = 1 if side == "buy" else -1
        lot = led["open"]
        if lot is None:
            led["open"] = {"side": sign, "qty": qty, "entry": price, "time": now, "day": key, "why": why, "card": None}
            return
        if lot["side"] == sign:
            lot["entry"] = (lot["entry"] * lot["qty"] + price * qty) / (lot["qty"] + qty)
            lot["qty"] += qty
            return
        q = min(qty, lot["qty"])
        led["closed"].append({"day": key, "side": lot["side"], "qty": q, "entry": lot["entry"], "exit": price,
                              "pnl": round(lot["side"] * (price - lot["entry"]) * q, 2), "time_in": lot["time"], "time_out": now,
                              "why": why, "card_posted": False, "live_card": lot.get("card") if q == lot["qty"] else None})
        lot["qty"] -= q
        if lot["qty"] <= 0:
            led["open"] = None

    # ---- safety nets (config "risk")

    def halt(self, rec: dict, key: str, why: str) -> None:
        """Stop trading for the rest of the day. target() then wants flat, so any position is exited."""
        if rec.get("halted"):
            return
        rec["halted"], rec["halt_why"] = True, why
        self.state.save()
        self.post("system", f"🛑 **Gambi stopped for today:** {why}. Any open position is being closed.", True)

    def max_shares(self, rec: dict, px: float | None) -> int | None:
        price = px or rec.get("last_close")
        return math.floor(self.risk.get("max_exposure_cap", 2.0) * self.ref / price) if price else None

    def check_daily_loss(self, rec: dict, key: str, px: float | None) -> None:
        limit = self.risk.get("daily_loss_pct")
        if not limit or rec.get("halted"):
            return
        day = sum(x["pnl"] for x in self.state.ledger["closed"] if x["day"] == key)
        lot = self.state.ledger["open"]
        if lot and px:
            day += lot["side"] * (px - lot["entry"]) * lot["qty"]
        if day <= -limit * self.ref:
            self.halt(rec, key, f"daily loss limit hit ({_usd(day)}, limit {_usd(-limit * self.ref)})")

    def backup_close(self, rec: dict, key: str, t: datetime, session, pos: int) -> bool:
        """3:59:30 PM: anything still open is closed outright. After the close, a held position pings you."""
        if not pos:
            return False
        if t >= session.at(session.close) + timedelta(seconds=60):
            self.warn_once(f"{key}:overnight", f"⚠️ **Gambi is still holding {abs(pos)} {self.sym} after the close.** "
                           "It will exit at the next open. Check its Alpaca account.")
            return False
        if t >= session.at(self.backup_at) and not rec.get("backup_done"):
            rec["backup_done"], rec["closed_by"], rec["pending"] = True, "backup close-out", None
            self.state.ledger["stop"] = None              # close_all cancels it at Alpaca
            self.state.save()
            self.broker.close_all()
            self.post("system", f"🛟 **Gambi:** {abs(pos)} {self.sym} was still open at {self.backup_at:%-I:%M:%S %p}, "
                      "so it closed everything.", True)
            return True
        return False

    def start_outage(self, rec: dict, key: str, t: datetime, verb: str, detail: str) -> None:
        """A new data outage: count it, then one @mention saying what's wrong and what Swing will do."""
        if rec.get("blind_since"):
            return
        self.note_outage(rec, key, t)
        lot, st = self.state.ledger["open"], self.state.ledger.get("stop")
        mins = int(self.risk.get("blind_after_s", 180)) // 60
        text = f"🛑 **Gambi: live price bars {verb}.** {detail}."
        if lot and self.mode == "paper":
            text += (f"\n**In a trade:** {'long' if lot['side'] > 0 else 'short'} {lot['qty']} {self.sym} · **closing automatically in "
                     f"{mins} minutes** unless bars come back.\nNo new trades until bars return."
                     + (f" The emergency stop at ${st['price']:,.2f} is still in place." if st else ""))
        else:
            text += "\nNot in a trade, so there's nothing to close. No new trades until bars return."
        button = bool(lot) and self.mode == "paper"
        try:
            if self.alert is not None:
                self.alert(text, button, key)
            else:
                self.post("system", text, True)
        except Exception:  # noqa: BLE001 - the alert must never stop the safety net itself
            log.warning("couldn't post the outage alert", exc_info=True)

    def end_outage(self, rec: dict, key: str) -> None:
        rec["blind_since"], rec["blind_exit"], rec["close_now"] = None, False, False
        self.state.save()
        self.post("system", "✅ **Gambi:** bars are loading again. New trades resume at the next signal.", False)

    def request_close(self, key: str) -> str:
        """The Close now button: exit at once instead of waiting out the outage timer."""
        rec = self.state.day(key)
        if not rec or not rec.get("blind_since"):
            return "Bars are loading again, so Gambi is managing his trade normally. Nothing to do."
        if not self.state.ledger["open"]:
            return "Gambi isn't in a trade anymore, so there's nothing to close."
        rec["close_now"] = True
        self.state.save()
        return "Closing now. Gambi will confirm in #system."

    def note_outage(self, rec: dict, key: str, t: datetime) -> None:
        if rec.get("blind_since"):
            return
        rec["blind_since"], rec["outages"] = t.isoformat(), rec.get("outages", 0) + 1
        self.state.save()
        if rec["outages"] >= self.risk.get("max_outages", 3):
            self.halt(rec, key, f"{rec['outages']} live-data outages today")

    def blind_for(self, rec: dict, t: datetime) -> float | None:
        since = rec.get("blind_since")
        return (t - datetime.fromisoformat(since)).total_seconds() if since else None

    def check_stop(self, rec: dict, key: str, t: datetime) -> bool:
        """Book the emergency stop if Alpaca filled it. True when it fired."""
        st = self.state.ledger.get("stop")
        if not st:
            return False
        try:
            o = self.broker.order(st["id"])
        except Exception:  # noqa: BLE001
            return False
        if not o or o["status"] != "filled" or not o["filled_qty"]:
            return False
        self.book(st["side"], o["filled_qty"], o["filled_price"], key, t, "emergency stop")
        self.state.ledger["stop"] = None
        self.state.save()
        self.halt(rec, key, f"emergency stop filled at ${o['filled_price']:,.2f}")
        return True

    def clear_stop(self, rec: dict, key: str, t: datetime) -> bool:
        """Cancel the emergency stop before an exit. True when it's gone; False to retry next tick."""
        st = self.state.ledger.get("stop")
        if not st:
            return True
        try:
            status = self.broker.cancel(st["id"])
        except Exception:  # noqa: BLE001
            log.warning("couldn't cancel the emergency stop", exc_info=True)
            return False
        if status == "filled":
            self.check_stop(rec, key, t)
            return False
        if status in ("canceled", "expired", "rejected", "missing", "replaced"):
            self.state.ledger["stop"] = None
            self.state.save()
            return True
        return False

    def ensure_stop(self, rec: dict, key: str, t: datetime, pos: int) -> None:
        """Every position has one resting emergency stop for its full size, at a 2.5% loss of the base."""
        pct, lot = self.risk.get("emergency_stop_account_pct"), self.state.ledger["open"]
        if not pct or not lot or (lot["side"] > 0) != (pos > 0):
            return
        st, qty = self.state.ledger.get("stop"), abs(pos)
        if st and st["qty"] == qty:
            return
        if st and not self.clear_stop(rec, key, t):
            return
        price = round(lot["entry"] - lot["side"] * pct * self.ref / qty, 2)
        if price <= 0:
            return
        self.state.doc["seq"] += 1
        cid = f"swing-{key.replace('-', '')}-{self.state.doc['seq']:04d}-stop"
        side = "sell" if lot["side"] > 0 else "buy"
        self.state.ledger["stop"] = {"id": cid, "side": side, "qty": qty, "price": price}
        self.state.save()                                 # saved first, so a crash can't place a second stop
        try:
            self.broker.place_stop(side, qty, price, cid)
        except Exception as e:  # noqa: BLE001
            log.exception("emergency stop failed")
            try:
                have = self.broker.order(cid)
            except Exception:  # noqa: BLE001
                return
            if not have:
                self.state.ledger["stop"] = None
                self.state.save()
                self.warn_once(f"{key}:stopfail", f"⚠️ **Gambi couldn't place his emergency stop** ({type(e).__name__}). "
                               "It will keep trying.")

    def reconcile(self, pos: int, px: float | None, rec: dict, key: str, t: datetime) -> None:
        lot = self.state.ledger["open"]
        have = lot["side"] * lot["qty"] if lot else 0
        if pos == have:
            return
        if pos == 0 and lot:
            price = px or rec.get("last_close") or lot["entry"]
            by = rec.pop("closed_by", None)
            self.book("sell" if lot["side"] > 0 else "buy", lot["qty"], price, key, t,
                      f"{by} (estimated price)" if by else "closed outside the bot (estimated price)")
            self.state.save()
            if not by:
                self.post("system", f"⚠️ **Gambi:** the {self.sym} position was closed outside the bot. P&L uses an estimated price.", True)
        else:
            self.warn_once(f"{key}:mismatch:{pos}:{have}", f"⚠️ **Gambi position mismatch:** Alpaca shows {pos}, its records show {have}.")

    def finish(self, rec: dict, key: str, t: datetime) -> None:
        if rec.get("skip"):
            try:                                          # Uri's daily summary waits for every bot's report, even on a day off
                self.report(key, f"⏭️ **Gambi · {key}** · off today ({rec['skip']}), no trades by design.")
            except Exception:  # noqa: BLE001
                log.warning("couldn't hand in the day-off report", exc_info=True)
            rec["summary"] = True
            self.state.save()
            if self.publish is not None:
                try:
                    self.publish(key, {"day": key, "mode": self.mode, "off": rec["skip"], "paper_pnl": 0.0, "paper_trades": 0,
                                       "model_pnl": 0.0, "model_trades": 0, "v1_pnl": 0.0, "v1_trades": 0, "fills": [],
                                       "flat_after_close": None, "halt_why": None, "skips": 0, "outages": 0})
                except Exception:  # noqa: BLE001
                    log.warning("couldn't publish the daily record", exc_info=True)
            return
        if rec.get("v11") and rec["v11"]["next_bar"] < BARS and t.time() < dtime(16, 20):
            return
        day = [x for x in self.state.ledger["closed"] if x["day"] == key]
        paper = sum(x["pnl"] for x in day)
        m11, m1 = rec.get("v11") or {"pnl": 0, "trades": 0}, rec.get("v1") or {"pnl": 0, "trades": 0}
        text = (f"📊 **Gambi · Swing v1.1 · {key}**\nPaper: **{_usd(paper)}** · {len(day)} closed trade{'' if len(day) == 1 else 's'} · {self.mode} mode\n"
                f"Model v1.1: {_usd(m11['pnl'] * self.ref)} ({m11['trades']} trades)\nModel v1 baseline: {_usd(m1['pnl'] * self.ref)} ({m1['trades']} trades)"
                + (f"\n🛑 Stopped early: {rec['halt_why']}" if rec.get("halt_why") else ""))
        try:
            self.report(key, text)
            self.post("system", text, False)
            rec["summary"] = True
            self.state.save()
        except Exception:  # noqa: BLE001
            log.warning("couldn't post the daily summary", exc_info=True)
        if self.publish is not None:
            try:
                self.publish(key, self.daily_record(rec, key, paper, len(day), m11, m1))
            except Exception:  # noqa: BLE001 - the weekly check must never get in the way of trading
                log.warning("couldn't publish the daily record", exc_info=True)

    def daily_record(self, rec: dict, key: str, paper: float, closed: int, m11: dict, m1: dict) -> dict:
        """Paper vs model for Uri's weekly check. Each fill is compared with the open of the 5-minute bar it filled in,
        which is the price the model assumes (a decision on bar b fills at bar b+1's open)."""
        fills, O = [], None
        try:
            got = today_arrays(self.day_rows(key), BARS - 1)
            O = got[0] if got else None
        except Exception:  # noqa: BLE001
            log.warning("no bars for the fill check", exc_info=True)
        for f in (x for x in self.state.ledger["fills"] if x["day"] == key):
            k = (int(f["time"][:2]) * 60 + int(f["time"][3:5]) - 570) // 5
            ref = float(O[k]) if O is not None and 0 <= k < BARS else None
            slip = ((f["price"] - ref) / ref * 1e4 * (1 if f["side"] == "buy" else -1)) if ref else None
            fills.append({**f, "model_px": ref, "slip_bp": round(slip, 2) if slip is not None else None})
        flat = None
        if self.mode == "paper":
            try:
                flat = self.broker.position()[0] == 0
            except Exception:  # noqa: BLE001
                pass
        trades = [{k: t[k] for k in ("side", "qty", "entry", "exit", "pnl", "time_in", "time_out", "why")}
                  for t in self.state.ledger["closed"] if t["day"] == key]
        return {"day": key, "mode": self.mode, "symbol": self.sym, "trades": trades, "paper_pnl": round(paper, 2), "paper_trades": closed,
                "model_pnl": round(m11["pnl"] * self.ref, 2), "model_trades": m11["trades"],
                "v1_pnl": round(m1["pnl"] * self.ref, 2), "v1_trades": m1["trades"], "fills": fills,
                "flat_after_close": flat, "halt_why": rec.get("halt_why"), "skips": rec.get("skips", 0),
                "outages": rec.get("outages", 0), "off": rec.get("skip")}

    def backfill(self, have: set[str]) -> int:
        """Publish daily records for finished days that don't have one yet (e.g. before the journal existed)."""
        if self.publish is None:
            return 0
        n = 0
        for key, rec in sorted(self.state.doc["days"].items()):
            if key in have or not rec.get("summary") or rec.get("skip"):
                continue
            day = [x for x in self.state.ledger["closed"] if x["day"] == key]
            m11, m1 = rec.get("v11") or {"pnl": 0, "trades": 0}, rec.get("v1") or {"pnl": 0, "trades": 0}
            self.publish(key, self.daily_record(rec, key, sum(x["pnl"] for x in day), len(day), m11, m1))
            n += 1
        return n

    def flatten(self, today: str) -> str:
        """The kill switch: stop today's trading, cancel orders and close Swing's own account."""
        rec = self.state.day(today)
        if rec is not None:
            rec["halted"] = True
            rec["halt_why"] = rec.get("halt_why") or "flatten"
            rec["pending"] = None
            rec["closed_by"] = "flatten"
        self.state.ledger["stop"] = None                  # close_all cancels it at Alpaca
        self.state.save()
        if self.mode != "paper":
            return "shadow mode, nothing to close"
        pos, _ = self.broker.position()
        self.broker.close_all()
        return f"closing {abs(pos)} {self.sym}" if pos else "nothing was open"

    def bot_command(self, command: str, today: str) -> tuple[str | None, str]:
        """Uri's Swing-only controls (pause / resume / flatten Swing). Returns (what to post or None, the ack).
        Swing's own pause sits beside the global one: no new entries, while an open trade keeps its stop and exits."""
        if command == "pause:swing":
            self.state.doc["paused"] = True
            self.state.save()
            return ("⏸️ **Gambi (AKA Swing) paused** by Uri: no new entries. An open trade keeps its stop and exits as normal. "
                    "Bumi is unaffected."), "paused"
        if command == "resume:swing":
            self.state.doc["paused"] = False
            self.state.save()
            rec = self.state.day(today)
            later = rec is not None and rec.get("halted")
            return ("▶️ **Gambi (AKA Swing) resumed** by Uri" + (f". It's stopped for the rest of today ({rec.get('halt_why')}), "
                                                    "so it trades again next session." if later else ".")), \
                   "resumed" + (", trading again next session" if later else "")
        if command == "flatten:swing":
            self.state.doc["paused"] = True
            result = self.flatten(today)
            return (f"🛑 **Gambi (AKA Swing) flattened** by Uri: {result}. He is paused until you resume it. Bumi is unaffected.",
                    f"flattened: {result}")
        return None, f"unknown command {command!r}, ignored"

    def status_text(self, today: str) -> str:
        if self.state.doc.get("paused"):
            return f"{self.mode} mode · ⏸️ paused (resume Gambi to trade again)"
        rec = self.state.day(today)
        if not rec:
            return f"{self.mode} mode · waiting for the session"
        if rec.get("skip"):
            return f"{self.mode} mode · off today ({rec['skip']})"
        m = rec.get("v11")
        side = {1: "long", -1: "short", 0: "flat"}[m["side"]] if m else "before the open"
        extra = f" · stopped for today ({rec['halt_why']})" if rec.get("halt_why") else " · no live bars" if rec.get("blind_since") else ""
        return f"{self.mode} mode · Swing v1.1 {side} · bar {m['next_bar'] if m else 0}/{BARS}{extra}"
