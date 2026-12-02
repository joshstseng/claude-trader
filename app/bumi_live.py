"""Bumi's multi-day routine (Step 4). app/bumi_run.py runs it.

    after the close   decide: read final bars and VIX, save tomorrow's plan and orders. Never sends anything
    about 9:00 AM ET  send: market-on-open orders, paper mode only, once per plan
    after the open    confirm: check fills and report anything that doesn't match

Idle cash sits in a T-bill ETF (config "cash", BIL), as the research assumed: after the trading orders, Bumi parks
what's left (minus a small buffer) in BIL, selling some at the same open to pay for buys. It rebalances BIL only on days
it trades, or when BIL drifts more than rebalance_pct of the account. BIL stays out of the trade ledger: no cards, no
trade counts. Selling BIL and buying at the same open needs a margin account (Alpaca's paper accounts are), since
a cash account can't spend a sale's proceeds before the order fills.

BUMI_MODE=paper is the only value that can send orders. Anything else is shadow. The plan is saved to disk, so a
restart neither loses it nor sends it twice, and client order ids make a repeated send harmless at Alpaca too.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass
from datetime import date, datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

from app import paths
from app.research.data import D
from app.settings import _read_json
from app.strategies import bumi

NY = ZoneInfo("America/New_York")
AFTER_CLOSE_MIN = 30          # final bars: Alpaca's free plan can't read the last 15 minutes
SEND_AT = dtime(9, 0)
LAST_SEND = dtime(9, 27)
CONFIRM_AFTER = dtime(9, 35)
CONFIRM_BY = dtime(10, 0)         # stop waiting for backup market orders and report what's missing
ENDED = {"expired", "canceled", "rejected", "done_for_day"}   # an order that will fill no more
CASH_BUFFER = 0.005            # sizes buys slightly under target, so a gap up can't overspend the account
STATE_FILE = paths.bot_dir("bumi") / "data" / "bumi_state.json"


ORDERS = ("paper", "live")          # the modes that send orders
LIVE_CONFIRM = "real-money"


def mode() -> str:
    """paper, live or shadow. Live needs three settings to agree, so one wrong value can't trade real money:
    BUMI_MODE=live, ALPACA_PAPER=false and BUMI_LIVE_CONFIRM=real-money. A partial live setup refuses to start."""
    m = (os.environ.get("BUMI_MODE") or "").strip().lower()
    if m == "live":
        from app.settings import SettingsError
        if (os.environ.get("ALPACA_PAPER") or "").strip().lower() != "false" or \
                (os.environ.get("BUMI_LIVE_CONFIRM") or "").strip() != LIVE_CONFIRM:
            raise SettingsError(f"BUMI_MODE=live also needs ALPACA_PAPER=false and BUMI_LIVE_CONFIRM={LIVE_CONFIRM}. "
                                "Bumi did not start.")
        return "live"
    return "paper" if m == "paper" else "shadow"


def size_fraction() -> float:
    """BUMI_SIZE_FRACTION: trade as if the account were this share of its size (0.25 to start live). Default 1."""
    raw = (os.environ.get("BUMI_SIZE_FRACTION") or "1").strip()
    try:
        f = float(raw)
    except ValueError:
        f = -1.0
    if not 0 < f <= 1:
        from app.settings import SettingsError
        raise SettingsError(f"BUMI_SIZE_FRACTION must be above 0 and at most 1, got {raw!r}")
    return f


def load_settings() -> dict:
    return _read_json(paths.STRATEGY_CONFIG_DIR / "bumi.json")


@dataclass
class Order:
    sym: str
    side: str
    qty: int
    why: str
    client_id: str
    status: str = "planned"


class State:
    """Bumi's saved plans. Written atomically, so a crash can't leave half a file."""

    def __init__(self, path: Path = STATE_FILE):
        self.path = Path(path)
        self.doc = json.loads(self.path.read_text()) if self.path.exists() else {"core": 0.0, "virtual": {}, "days": {}}
        self.doc.setdefault("ledger", {"open": {}, "closed": [], "fills": [], "warned": []})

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


class AlpacaBumi:
    """Bumi's own account: paper, or live only when mode() is "live"."""

    def __init__(self, live: bool = False):
        from alpaca.trading.client import TradingClient
        from app import settings
        settings.load_env()
        a = settings.alpaca_settings(allow_live=live)  # refuses a live account unless Bumi is in confirmed live mode
        self.t = TradingClient(a.api_key, a.secret_key, paper=a.paper)

    def equity(self) -> float:
        return float(self.t.get_account().equity)

    def positions(self) -> dict[str, int]:
        return {p.symbol: int(float(p.qty)) for p in self.t.get_all_positions()}

    def order(self, client_id: str) -> dict | None:
        from alpaca.common.exceptions import APIError
        try:
            o = self.t.get_order_by_client_id(client_id)
        except APIError:
            return None
        return {"status": getattr(o.status, "value", str(o.status)), "filled_qty": int(float(o.filled_qty or 0)),
                "filled_price": float(o.filled_avg_price) if o.filled_avg_price else None}

    def position_details(self) -> dict[str, dict]:
        return {p.symbol: {"qty": int(float(p.qty)), "price": float(p.current_price) if p.current_price else None}
                for p in self.t.get_all_positions()}

    def last_sell(self, sym: str, since: str) -> dict | None:
        """The newest filled sell of `sym` on or after the day `since` (a flatten, or a close made in Alpaca)."""
        from alpaca.trading.enums import OrderSide, QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest
        after = datetime.combine(date.fromisoformat(since), dtime(0), tzinfo=NY)
        for o in self.t.get_orders(GetOrdersRequest(status=QueryOrderStatus.CLOSED, symbols=[sym], side=OrderSide.SELL,
                                                    after=after, limit=10)):
            if o.filled_avg_price and float(o.filled_qty or 0) > 0:
                return {"price": float(o.filled_avg_price), "qty": int(float(o.filled_qty)),
                        "day": o.filled_at.astimezone(NY).date().isoformat()}
        return None

    def close_all(self) -> None:
        self.t.close_all_positions(cancel_orders=True)

    def submit_opg(self, sym: str, side: str, qty: int, client_id: str) -> str:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest
        o = self.t.submit_order(MarketOrderRequest(symbol=sym, qty=qty, time_in_force=TimeInForce.OPG,
                                                   side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
                                                   client_order_id=client_id))
        return getattr(o.status, "value", str(o.status))

    def submit_market(self, sym: str, side: str, qty: int, client_id: str) -> str:
        """The backup: a plain market order for the day, when the opening-auction order didn't fill."""
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest
        o = self.t.submit_order(MarketOrderRequest(symbol=sym, qty=qty, time_in_force=TimeInForce.DAY,
                                                   side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
                                                   client_order_id=client_id))
        return getattr(o.status, "value", str(o.status))


def cash_symbol(s: dict) -> str | None:
    return ((s.get("cash") or {}).get("symbol") or "").upper() or None


def cash_order(s: dict, stamp: str, equity: float, held: dict[str, int], closes: dict[str, float],
               orders: list[Order]) -> tuple[Order | None, str | None]:
    """Pure: the T-bill order that parks the cash left after `orders` (or frees cash for them). Returns (order, note)."""
    sym = cash_symbol(s)
    if not sym:
        return None, None
    px = closes.get(sym)
    if not px or px <= 0:
        return None, f"{sym}: no price, idle cash stays as cash today"
    after = dict(held)
    for o in orders:
        after[o.sym] = after.get(o.sym, 0) + (o.qty if o.side == "buy" else -o.qty)
    value = 0.0
    for u, q in after.items():
        if u == sym or q <= 0:
            continue
        if not closes.get(u):
            return None, f"{sym}: no price for {u}, idle cash stays as cash today"
        value += q * closes[u]
    want = max(0, math.floor((equity * (1 - CASH_BUFFER) - value) / px))
    d = want - held.get(sym, 0)
    if d == 0:
        return None, None
    band = float((s.get("cash") or {}).get("rebalance_pct", 0.02))
    if not orders and abs(d) * px < band * equity:
        return None, None                              # a small drift on a quiet day: leave it
    side = "buy" if d > 0 else "sell"
    why = "T-bills: park idle cash" if side == "buy" else "T-bills: free cash for today's buys" if any(
        o.side == "buy" for o in orders) else "T-bills: rebalance"
    return Order(sym, side, abs(d), why, f"bumi-{stamp}-{sym}-{side}"), None


def is_cash(o, s: dict) -> bool:
    return (o["sym"] if isinstance(o, dict) else o.sym) == cash_symbol(s)


def build_orders(plan: dict, s: dict, equity: float, held: dict[str, int], closes: dict[str, float],
                 old_core: float) -> tuple[list[Order], list[str]]:
    """Pure: the next open's orders, sells first. Dip orders follow the plan's buy and sell actions; the core trades
    only when its target weight changes, as in the backtest, or when the account is clearly off its target (an
    earlier core order didn't fill: less than half the target held, or shares held at a 0% target)."""
    stamp, orders, notes = plan["as_of"].replace("-", ""), [], []

    def add(sym, side, qty, why):
        orders.append(Order(sym, side, qty, why, f"bumi-{stamp}-{sym}-{side}"))

    def shares(weight, sym):
        px = closes.get(sym)
        if not px or px <= 0:
            notes.append(f"{sym}: no price, order skipped")
            return None
        return math.floor(weight * equity * (1 - CASH_BUFFER) / px)

    for r in plan["rows"]:
        if r["action"] == "sell":
            q = held.get(r["etf"], 0)
            if q > 0:
                add(r["etf"], "sell", q, f"{r['sym']} stop or time exit")
            else:
                notes.append(f"{r['etf']}: plan says sell but nothing is held")
        elif r["action"] == "buy":
            if held.get(r["etf"], 0) > 0:
                notes.append(f"{r['etf']}: plan says buy but it is already held")
                continue
            q = shares(s["sizing"]["dip_weight"], r["etf"])
            if q:
                add(r["etf"], "buy", q, r["why"] or "dip")
    core = s["core"]["symbol"]
    new = plan["targets"].get(core, 0.0)
    have = held.get(core, 0)
    if abs(new - old_core) > 1e-9:
        want = 0 if new == 0 else shares(new, core)
        if want is not None:
            d = want - have
            if d:
                add(core, "buy" if d > 0 else "sell", abs(d), f"core to {new:.0%}")
    elif new == 0 and have > 0:
        add(core, "sell", have, "core to 0% (repair: still held)")
        notes.append(f"{core}: the core target is 0% but {have} shares are held, so they're sold")
    elif new > 0:
        want = shares(new, core)
        if want and have < want / 2:
            add(core, "buy", want - have, f"core to {new:.0%} (repair)")
            notes.append(f"{core}: the core should be {new:.0%} but only {have} shares are held "
                         f"(an earlier order didn't fill), so {want - have} are bought")
    orders.sort(key=lambda o: o.side != "sell")
    return orders, notes


def decide(plan: dict, s: dict, state: State, closes: dict[str, float], run_mode: str, broker=None) -> dict:
    """Save the plan and orders for the next open. Sends nothing. Running it twice for a day changes nothing."""
    day = plan["as_of"]
    if state.day(day):
        return state.day(day)
    if run_mode in ORDERS:
        equity, held = broker.equity() * size_fraction(), broker.positions()
    else:
        held = dict(state.doc["virtual"])
        equity = float(s["account"]["size_usd"])
    orders, notes = build_orders(plan, s, equity, held, closes, state.doc["core"])
    if state.doc.get("buys_paused") and any(o.side == "buy" for o in orders):
        orders = [o for o in orders if o.side != "buy"]
        notes.append(f"new buys paused ({state.doc['buys_paused']}); sells still run. Resume with /resume-bumi")
    stamp = plan["as_of"].replace("-", "")
    if not state.doc.get("buys_paused"):
        leg, note = cash_order(s, stamp, equity, held, closes, orders)
        if leg:
            orders.append(leg)
            orders.sort(key=lambda o: o.side != "sell")
        if note:
            notes.append(note)
    after = sum(q * closes.get(u, 0) for u, q in held.items())
    after += sum((o.qty if o.side == "buy" else -o.qty) * closes.get(o.sym, 0) for o in orders)
    if after > equity * 1.02:                          # the account never borrows: a plan above that is a bug
        orders = [o for o in orders if o.side != "buy"]
        notes.append(f"sanity check: the plan would hold ${after:,.0f} with ${equity:,.0f} to use, so buys were dropped")
    rec = {"plan": plan, "orders": [asdict(o) for o in orders], "notes": notes, "mode": run_mode, "sent": False,
           "confirmed": False, "closes": closes, "next_core": plan["targets"].get(s["core"]["symbol"], 0.0)}
    if run_mode not in ORDERS:                         # shadow keeps a virtual book, so its sells have shares
        for o in orders:
            q = held.get(o.sym, 0) + (o.qty if o.side == "buy" else -o.qty)
            if q > 0:
                held[o.sym] = q
            else:
                held.pop(o.sym, None)
        state.doc["virtual"] = held
        state.doc["core"] = rec["next_core"]
    state.doc["days"][day] = rec
    state.save()
    return rec


def send(prev_session: str, now: datetime, state: State, run_mode: str, broker=None, paused: bool = False) -> list[str]:
    """Send the previous session's orders. Only in paper mode, only inside the market-on-open window, only once."""
    rec = state.day(prev_session)
    if rec is None:
        return [f"no plan for {prev_session}, nothing sent"]
    if run_mode not in ORDERS or rec.get("mode") not in ORDERS:
        return ["shadow mode, nothing sent"]
    if rec["sent"]:
        return ["already sent"]
    if rec.get("cancelled"):
        return ["cancelled by a flatten, nothing sent"]
    if paused:
        return ["paused, nothing sent"]
    t = now.astimezone(NY).time()
    if not SEND_AT <= t <= LAST_SEND:
        return [f"outside the send window at {t:%H:%M}, nothing sent"]
    out = []
    for o in rec["orders"]:
        try:
            have = broker.order(o["client_id"])
            if have:
                o["status"] = have["status"]
            else:
                o["status"] = broker.submit_opg(o["sym"], o["side"], o["qty"], o["client_id"])
        except Exception as e:  # noqa: BLE001 - one failed order is reported and must not stop the others
            o["status"] = f"failed: {type(e).__name__}"
            out.append(f"{o['sym']} {o['side']} failed")
        state.save()
    rec["sent"] = True
    state.doc["core"] = rec["next_core"]
    state.save()
    return out


def book_fill(state: State, sym: str, side: str, qty: int, price: float, day: str, why: str, s: dict) -> dict | None:
    """Update Bumi's own ledger from a real fill. A sell returns the closed-trade record."""
    led = state.ledger
    if sym == cash_symbol(s):                          # T-bills: cash management, not a trade
        led.setdefault("cash_fills", []).append({"day": day, "sym": sym, "side": side, "qty": qty, "price": price})
        return None
    led["fills"].append({"day": day, "sym": sym, "side": side, "qty": qty, "price": price})
    lot = led["open"].get(sym)
    if side == "buy":
        if lot:
            lot["entry"] = (lot["entry"] * lot["qty"] + price * qty) / (lot["qty"] + qty)
            lot["qty"] += qty
        else:
            under = next((u for u, e in s["universe"].items() if e == sym), None)
            led["open"][sym] = {"sym": sym, "qty": qty, "entry": price, "day_in": day, "kind": "dip" if under else "core",
                                "under": under, "why": why, "card": None}
        return None
    if not lot:
        return None
    q = min(qty, lot["qty"])
    done = {"sym": sym, "qty": q, "entry": lot["entry"], "exit": price, "pnl": round((price - lot["entry"]) * q, 2),
            "day_in": lot["day_in"], "day_out": day, "kind": lot["kind"], "why": why, "card_posted": False,
            "live_card": None}
    lot["qty"] -= q
    if lot["qty"] <= 0:
        done["live_card"] = lot.get("card")
        del led["open"][sym]
    led["closed"].append(done)
    return done


def stop_for(state: State, sym: str) -> float | None:
    """The newest stop for a dip position, on its index ETF (from the latest plan)."""
    days = sorted(state.doc["days"])
    if not days:
        return None
    for r in state.doc["days"][days[-1]]["plan"]["rows"]:
        if r["etf"] == sym and r["action"] == "hold":
            return r["stop"]
    return None


def numbers(state: State) -> dict:
    """Bumi's realized results for Uri's fleet summary."""
    led, days = state.ledger, {}

    def day(d):
        return days.setdefault(d, {"orders": 0, "filled": 0, "closed": 0, "wins": 0, "day_pnl": 0.0})
    for f in led["fills"]:
        x = day(f["day"])
        x["orders"] += 1
        x["filled"] += 1
    for t in led["closed"]:
        x = day(t["day_out"])
        x["closed"] += 1
        x["wins"] += t["pnl"] > 0
        x["day_pnl"] = round(x["day_pnl"] + t["pnl"], 2)
    closes = {}
    if state.doc["days"]:
        closes = state.doc["days"][sorted(state.doc["days"])[-1]].get("closes") or {}
    risk = 0.0
    for sym, lot in led["open"].items():
        stop, px, under_px = stop_for(state, sym), closes.get(sym), closes.get(lot.get("under"))
        if lot["kind"] == "dip" and stop and px and under_px:
            risk += lot["qty"] * px * 2 * max(under_px - stop, 0) / under_px   # a 2x fund moves twice its index
    return {"days": days, "all_time": round(sum(t["pnl"] for t in led["closed"]), 2), "all_trades": len(led["closed"]),
            "open": len(led["open"]), "at_risk": round(risk, 2)}


def reconcile(state: State, broker, s: dict, today: str) -> list[str]:
    """Catch positions closed outside the plan (a flatten, or by hand in Alpaca). Each mismatch is reported once."""
    held, notes = broker.positions(), []
    held.pop(cash_symbol(s), None)                     # T-bills aren't trades, so the ledger doesn't track them
    warned = state.ledger["warned"]

    def warn(key, text):
        if key not in warned:
            warned.append(key)
            notes.append(text)
    for sym, lot in list(state.ledger["open"].items()):
        have = held.get(sym, 0)
        if have < lot["qty"]:
            fill = broker.last_sell(sym, lot["day_in"])
            if fill:
                book_fill(state, sym, "sell", lot["qty"] - have, fill["price"], fill["day"], "closed outside the plan", s)
            else:
                warn(f"{today}:{sym}:missing", f"{sym}: Bumi's records show {lot['qty']}, Alpaca shows {have}")
        elif have > lot["qty"]:
            warn(f"{today}:{sym}:extra", f"{sym}: Alpaca shows {have}, Bumi's records show {lot['qty']}")
    for sym, q in held.items():
        if sym not in state.ledger["open"]:
            warn(f"{today}:{sym}:unknown", f"{sym}: {q} shares in Alpaca that Bumi didn't record")
    state.save()
    return notes


def confirm(prev_session: str, state: State, broker, fill_day: str | None = None, s: dict | None = None,
            backup: bool = False, final: bool = True) -> list[str]:
    """After the open: every order filled in full? Returns the problems (empty is clean).

    backup: an opening-auction order that ended (expired, cancelled...) with shares missing gets a plain market order
    for the rest (Alpaca's paper accounts often expire market-on-open orders unfilled; seen 2026-12-02).
    final: report what's missing now. If False and a backup is still working, nothing is booked and the record stays
    unconfirmed, so the caller checks again a minute later."""
    rec = state.day(prev_session)
    if rec is None or rec.get("mode") not in ORDERS or not rec["sent"]:
        return []
    problems, waiting = [], False
    for o in rec["orders"]:
        have = broker.order(o["client_id"])
        if not have:
            problems.append(f"{o['sym']} {o['side']}: order not found")
            continue
        o["status"], o["opg_filled"], o["opg_price"] = have["status"], have["filled_qty"], have["filled_price"]
        missing = o["qty"] - have["filled_qty"]
        if missing > 0 and have["status"] not in ENDED:
            waiting = True                             # the opening order is still working
        if missing > 0 and backup and not o.get("backup_id") and have["status"] in ENDED:
            o["backup_id"], o["backup_qty"] = o["client_id"] + "-mkt", missing
            try:
                o["backup_status"] = broker.submit_market(o["sym"], o["side"], missing, o["backup_id"])
            except Exception as e:  # noqa: BLE001 - reported below as missing shares
                o["backup_status"] = f"failed: {type(e).__name__}"
            state.save()
        qty, cost = have["filled_qty"], have["filled_qty"] * (have["filled_price"] or 0)
        b = broker.order(o["backup_id"]) if o.get("backup_id") else None
        if b:
            o["backup_status"] = b["status"]
            qty, cost = qty + b["filled_qty"], cost + b["filled_qty"] * (b["filled_price"] or 0)
            if b["status"] not in ENDED and b["status"] != "filled":
                waiting = True
        o["filled_qty"], o["filled_price"] = qty, (cost / qty if qty else None)
        if qty != o["qty"] or (have["status"] != "filled" and not b):
            label = f"{have['status']}, {have['filled_qty']}/{o['qty']} filled"
            if o.get("backup_id"):
                label += f"; backup market order {o.get('backup_status')}, {qty}/{o['qty']} filled in all"
            problems.append(f"{o['sym']} {o['side']}: {label}")
    if waiting and not final:
        state.save()
        return []
    if s is not None and not rec.get("booked"):
        for o in rec["orders"]:
            if o.get("filled_qty") and o.get("filled_price"):
                book_fill(state, o["sym"], o["side"], o["filled_qty"], o["filled_price"], fill_day or prev_session, o["why"], s)
        rec["booked"] = True
    rec["confirmed"] = True
    state.save()
    return problems


def flatten(state: State, run_mode: str, broker=None) -> str:
    """The kill switch: cancel unsent plans, cancel open orders and close everything in Bumi's own account."""
    for rec in state.doc["days"].values():
        if not rec["sent"]:
            rec["cancelled"] = True
    state.doc["core"] = 0.0
    if run_mode not in ORDERS:
        state.doc["virtual"] = {}
        state.save()
        return "shadow mode, nothing to close"
    state.save()
    held = broker.positions()
    broker.close_all()
    return f"closing {len(held)} position{'' if len(held) == 1 else 's'}" if held else "nothing was open"


def align(bars_by_sym: dict[str, list[D]], vix_series: dict[date, float], expect: date,
          vix_ok: bool) -> tuple[dict[str, list[D]], list[float], bool]:
    """Bars on shared dates through `expect`, the VIX on those dates, and whether it is safe to buy on it."""
    days = set.intersection(*({b.t.date() for b in v} for v in bars_by_sym.values()))
    days = {d for d in days if d <= expect}
    if expect not in days:
        raise ValueError(f"final bars for {expect} are missing")
    out = {u: [b for b in v if b.t.date() in days] for u, v in bars_by_sym.items()}
    last, vix = 20.0, []
    for d in sorted(days):
        last = vix_series.get(d, last)
        vix.append(last)
    return out, vix, vix_ok and expect in vix_series


def track_equity(state: State, day: str, equity: float, fraction: float, s: dict) -> tuple[str, str] | None:
    """Once a day after the close: Bumi's return on the money it trades (equity change / (equity x fraction)), a running
    index and its peak. Returns (kind, text) when you should hear about it, else None.
        bad_day    a day worse than bad_day_pct (never happened since 2001)
        drawdown   down drawdown_pct from the peak (about once every 5 years in the backtest); one alert per slide,
                   re-armed at the next new peak
    Both are alerts only (the user's choice, 2026-11-26): Bumi keeps trading normally and never sells because of them."""
    r = s.get("risk") or {}
    t = state.doc.setdefault("equity_track", {"last_day": None, "last_equity": None, "index": 1.0, "peak": 1.0})
    if t["last_day"] == day or equity <= 0:
        return None
    alert = None
    if t["last_equity"]:
        ret = (equity - t["last_equity"]) / (t["last_equity"] * fraction)
        t["index"] *= 1 + ret
        if t["index"] >= t["peak"]:
            t["peak"], t["dd_alerted"] = t["index"], False
        dd = t["index"] / t["peak"] - 1
        if ret <= -r.get("bad_day_pct", .08):
            alert = ("bad_day", f"a {ret:.1%} day on the money Bumi trades (alert at -{r.get('bad_day_pct', .08):.0%})")
        elif dd <= -r.get("drawdown_pct", .15) and not t.get("dd_alerted"):
            alert = ("drawdown", f"down {-dd:.1%} from its peak (alert at -{r.get('drawdown_pct', .15):.0%})")
            t["dd_alerted"] = True
    t["last_day"], t["last_equity"] = day, equity
    state.save()
    return alert