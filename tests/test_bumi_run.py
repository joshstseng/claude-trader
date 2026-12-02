import asyncio
import tempfile
import unittest
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app import bumi_live as L, bumi_run as R
from app.market import Session
from tests.test_bumi import series
from tests.test_bumi_live import Broker

NY = ZoneInfo("America/New_York")
S = L.load_settings()
FRI, MON = date(2026, 11, 20), date(2026, 11, 23)


class Cal:
    def session(self, d):
        return Session(d, dtime(9, 30), dtime(16, 0)) if d.weekday() < 5 else None


def at(d, h, m=0):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=NY)


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = L.State(Path(self.tmp.name) / "s.json")
        self.posts, self.reports, self.fetches, self.pause = [], [], [], False
        self.fresh, self.fail = True, False
        self.broker = Broker()

    def fetch(self, day, now):
        self.fetches.append(day)
        if self.fail:
            raise ValueError("no bars")
        n = 400
        b = series(n=n, seed=3)
        out = [type(x)(datetime.combine(day - timedelta(days=n - 1 - i), dtime(0), tzinfo=NY), x.o, x.h, x.l, x.c) for i, x in enumerate(b)]
        return {u: out for u in S["universe"]}, [15.0] * n, self.fresh, {"QQQ": 500.0, "QLD": 100.0}, "note"

    def routine(self, mode="paper"):
        async def post(where, text, ping):
            self.posts.append((where, text, ping))
        return R.Routine(S, self.state, Cal(), self.broker, self.fetch, post,
                         lambda d, t: self.reports.append((d, t)), lambda: self.pause, mode)

    def tick(self, r, now):
        asyncio.run(r.tick(now))


class Schedule(Harness):
    def test_latest_done(self):
        c = Cal()
        self.assertEqual(R.latest_done(c, at(FRI, 16, 29)), date(2026, 11, 19))
        self.assertEqual(R.latest_done(c, at(FRI, 16, 30)), FRI)
        self.assertEqual(R.latest_done(c, at(date(2026, 11, 21), 12)), FRI)
        self.assertEqual(R.latest_done(c, at(MON, 9, 5)), FRI)

    def test_weekend_start_catches_up_once(self):
        r = self.routine()
        for m in (0, 1):
            self.tick(r, at(date(2026, 11, 21), 12, m))
        self.assertEqual(self.fetches, [FRI])
        self.assertEqual(sum(p[0] == "setups" for p in self.posts), 1)

    def test_waits_for_fresh_vix_then_decides_without_buys(self):
        self.fresh = False
        r = self.routine()
        self.tick(r, at(FRI, 16, 30))
        self.assertIsNone(self.state.day(FRI.isoformat()))
        self.tick(r, at(FRI, 19, 0))
        self.assertFalse(self.state.day(FRI.isoformat())["plan"]["vix_fresh"])

    def test_no_data_means_no_plan_and_one_ping(self):
        self.fail = True
        r = self.routine()
        self.tick(r, at(FRI, 19, 0))
        self.tick(r, at(FRI, 19, 10))
        self.assertIsNone(self.state.day(FRI.isoformat()))
        self.assertEqual([p[2] for p in self.posts], [True])

    def test_report_in_before_decision(self):
        r = self.routine()
        self.tick(r, at(FRI, 16, 15))
        self.assertEqual([d for d, _ in self.reports], [FRI.isoformat()])
        self.assertEqual(self.fetches, [date(2026, 11, 19)])


class Orders(Harness):
    def seed(self, mode="paper"):
        plan = {"as_of": FRI.isoformat(), "vix": 25.0, "vix_fresh": True, "calm": False, "targets": {"QLD": .25}, "cash": .75,
                "rows": [{"sym": u, "etf": e, "action": "buy" if u == "QQQ" else "none", "why": "dip", "stop": None, "since": None}
                         for u, e in S["universe"].items()]}
        L.decide(plan, S, self.state, {"QLD": 100.0}, mode, self.broker if mode == "paper" else None)

    def test_sends_in_window_then_confirms(self):
        self.seed()
        r = self.routine()
        self.tick(r, at(MON, 8, 59))
        self.assertEqual(self.broker.sent, [])
        self.tick(r, at(MON, 9, 0))
        self.tick(r, at(MON, 9, 1))
        self.assertEqual(len(self.broker.sent), 1)
        self.tick(r, at(MON, 9, 35))
        self.tick(r, at(MON, 9, 36))
        self.assertEqual(sum("filled" in p[1] for p in self.posts), 1)

    def test_expired_opening_order_is_covered_by_a_market_order(self):
        self.seed()
        self.broker.expire, self.broker.market_fills = True, False
        r = self.routine()
        self.tick(r, at(MON, 9, 5))
        self.tick(r, at(MON, 9, 35))
        self.assertEqual(len(self.broker.market), 1)
        self.assertFalse(any("need a look" in p[1] for p in self.posts))
        self.broker.orders[self.broker.market[0][3]] = {"status": "filled", "filled_qty": self.broker.market[0][2], "filled_price": 101.0}
        self.tick(r, at(MON, 9, 36))
        self.tick(r, at(MON, 9, 37))
        done = [p for p in self.posts if "filled" in p[1] and "✅" in p[1]]
        self.assertEqual(len(done), 1)
        self.assertIn("backup market order", done[0][1])

    def test_unfilled_backup_is_reported_at_ten(self):
        self.seed()
        self.broker.expire, self.broker.market_fills = True, False
        r = self.routine()
        self.tick(r, at(MON, 9, 5))
        self.tick(r, at(MON, 9, 35))
        self.tick(r, at(MON, 9, 59))
        self.assertFalse(any("need a look" in p[1] for p in self.posts))
        self.tick(r, at(MON, 10, 0))
        self.assertEqual(sum("need a look" in p[1] for p in self.posts), 1)

    def test_paused_bot_sends_no_backup(self):
        self.seed()
        self.broker.expire = True
        r = self.routine()
        self.tick(r, at(MON, 9, 5))
        self.pause = True
        self.tick(r, at(MON, 9, 35))
        self.assertFalse(hasattr(self.broker, "market"))
        self.assertEqual(sum("need a look" in p[1] for p in self.posts), 1)

    def test_global_pause_blocks_send(self):
        self.seed()
        self.pause = True
        r = self.routine()
        self.tick(r, at(MON, 9, 5))
        self.tick(r, at(MON, 9, 6))
        self.assertEqual(self.broker.sent, [])
        self.assertEqual(sum("paused" in p[1] for p in self.posts), 1)

    def test_flatten_cancels_unsent_plan(self):
        self.seed()
        self.broker.close_all = lambda: self.broker.held.clear()
        self.broker.held = {"QQQ": 10}
        self.assertIn("closing 1", L.flatten(self.state, "paper", self.broker))
        self.tick(self.routine(), at(MON, 9, 5))
        self.assertEqual(self.broker.sent, [])
        self.assertEqual(self.broker.held, {})

    def test_shadow_routine_never_orders(self):
        self.seed("shadow")
        self.tick(self.routine("shadow"), at(MON, 9, 5))
        self.assertEqual(self.broker.sent, [])


if __name__ == "__main__":
    unittest.main()


class DailyRecord(Harness):
    def test_record_has_the_plan_and_checks_fills_against_the_open(self):
        got = []
        r = self.routine(); r.publish = lambda d, x: got.append((d, x)); r.opens = lambda d, syms: {"QLD": 100.0}
        self.state.doc["days"]["2026-11-19"] = {"mode": "paper", "sent": True, "confirmed": True, "orders": [
            {"sym": "QLD", "side": "buy", "qty": 10, "filled_qty": 10, "filled_price": 100.05, "client_id": "x", "why": "dip"}]}
        self.tick(r, at(FRI, 16, 30))
        d, x = got[-1]
        self.assertEqual(d, FRI.isoformat())
        self.assertEqual(x["fills"][0]["slip_bp"], 5.0)
        self.assertTrue(x["filled_all"])
        self.assertIn("plan_orders", x)
        self.state.ledger["closed"].append({"sym": "QLD", "qty": 10, "entry": 95.0, "exit": 100.0, "pnl": 50.0, "day_in": "2026-11-10",
                                            "day_out": FRI.isoformat(), "kind": "dip", "why": "stop"})
        self.assertEqual(r.daily_record(FRI, self.state.day(FRI.isoformat()))["trades"][0]["pnl"], 50.0)

    def test_no_fills_means_an_empty_list(self):
        got = []
        r = self.routine(); r.publish = lambda d, x: got.append(x)
        self.tick(r, at(FRI, 16, 30))
        self.assertEqual(got[-1]["fills"], [])



class TBills(Harness):
    def test_plan_text_shows_t_bills_apart_from_trades(self):
        rec = {"plan": {"as_of": "2026-12-01", "vix": 19.5, "vix_fresh": True, "calm": True, "rows": []}, "mode": "paper",
               "notes": [], "closes": {"BIL": 91.5},
               "orders": [{"sym": "BIL", "side": "sell", "qty": 272, "why": "T-bills: free cash for today's buys"},
                          {"sym": "QQQ", "side": "buy", "qty": 49, "why": "core to 50%"}]}
        text = R.plan_text(rec, {"BIL": 543}, S)
        self.assertIn("• **BUY 49 QQQ** at the open · core to 50%", text)
        self.assertIn("💵 Sell 272 BIL (~$24,888) at the open · free cash for today's buys · idle cash earns T-bill interest", text)
        self.assertIn("Holding: 543 BIL (T-bills)", text)
        only_cash = {**rec, "orders": rec["orders"][:1]}
        self.assertIn("No trades.", R.plan_text(only_cash, {}, S))

    def test_daily_record_keeps_t_bills_out_of_trade_counts(self):
        got = []
        r = self.routine(); r.publish = lambda d, x: got.append(x); r.opens = lambda d, syms: {"QLD": 100.0, "BIL": 91.5}
        self.state.doc["days"]["2026-11-19"] = {"mode": "paper", "sent": True, "confirmed": True, "orders": [
            {"sym": "QLD", "side": "buy", "qty": 10, "filled_qty": 10, "filled_price": 100.05, "client_id": "x", "why": "dip"},
            {"sym": "BIL", "side": "buy", "qty": 400, "filled_qty": 400, "filled_price": 91.5, "client_id": "y", "why": "T-bills"}]}
        self.tick(r, at(FRI, 16, 30))
        x = got[-1]
        self.assertEqual([f["sym"] for f in x["fills"]], ["QLD"])          # the weekly check's rebalances and slippage
        self.assertEqual([f["sym"] for f in x["cash_fills"]], ["BIL"])
        rec = self.state.day(FRI.isoformat())
        self.assertEqual(x["plan_orders"], sum(1 for o in rec["orders"] if o["sym"] != "BIL"))

    def test_status_mentions_t_bills(self):
        r = self.routine()
        self.tick(r, at(FRI, 16, 30))
        self.assertIn("idle cash in BIL (T-bills)", r.status_text())
