import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from app import bumi_live as L
from app.research.data import D

NY = ZoneInfo("America/New_York")
S = L.load_settings()


class Broker:
    def __init__(self, held=None, equity=50000.0):
        self.held, self.eq, self.sent, self.orders = dict(held or {}), equity, [], {}

    def equity(self):
        return self.eq

    def positions(self):
        return dict(self.held)

    def order(self, cid):
        return self.orders.get(cid)

    expire = False      # True: the opening-auction order expires unfilled, as Alpaca paper did on 2026-12-02
    market_fills = True

    def submit_opg(self, sym, side, qty, cid):
        self.sent.append((sym, side, qty, cid))
        self.orders[cid] = ({"status": "expired", "filled_qty": 0, "filled_price": None} if self.expire
                            else {"status": "filled", "filled_qty": qty, "filled_price": 100.0})
        return "accepted"

    def submit_market(self, sym, side, qty, cid):
        self.market = getattr(self, "market", []) + [(sym, side, qty, cid)]
        self.orders[cid] = ({"status": "filled", "filled_qty": qty, "filled_price": 101.0} if self.market_fills
                            else {"status": "accepted", "filled_qty": 0, "filled_price": None})
        return "accepted"


def plan(day="2026-11-20", actions=None, targets=None):
    actions = actions or {}
    rows = [{"sym": u, "etf": e, "action": actions.get(u, "none"), "why": "dip", "stop": None, "since": None}
            for u, e in S["universe"].items()]
    return {"as_of": day, "vix": 25.0, "vix_fresh": True, "calm": False, "rows": rows, "targets": targets or {}, "cash": 1.0}


PX = {"QLD": 100.0, "SSO": 100.0, "UWM": 50.0, "DDM": 80.0, "QQQ": 500.0}
AT_9 = datetime(2026, 11, 23, 9, 5, tzinfo=NY)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "state.json"
        self.state = L.State(self.file)


class Orders(Base):
    def test_mode_is_shadow_unless_exactly_paper(self):
        for v, want in ((None, "shadow"), ("", "shadow"), ("shadow", "shadow"), (" PAPER ", "paper")):
            env = {} if v is None else {"BUMI_MODE": v}
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(L.mode(), want)

    def test_buy_size_and_sells_first(self):
        p = plan(actions={"QQQ": "buy", "SPY": "sell"}, targets={"QLD": .25})
        o, n = L.build_orders(p, S, 50000, {"SSO": 40}, PX, 0.0)
        self.assertEqual([(x.sym, x.side, x.qty) for x in o], [("SSO", "sell", 40), ("QLD", "buy", 124)])
        self.assertEqual(n, [])

    def test_core_trades_only_when_weight_changes(self):
        p = plan(targets={"QQQ": .5})
        self.assertEqual(L.build_orders(p, S, 50000, {"QQQ": 49}, PX, .5)[0], [])
        o = L.build_orders(p, S, 50000, {}, PX, 0.0)[0]
        self.assertEqual((o[0].sym, o[0].side, o[0].qty), ("QQQ", "buy", 49))
        o = L.build_orders(plan(), S, 50000, {"QQQ": 49}, PX, .5)[0]
        self.assertEqual((o[0].sym, o[0].side, o[0].qty), ("QQQ", "sell", 49))

    def test_never_sells_what_it_does_not_hold(self):
        o, n = L.build_orders(plan(actions={"QQQ": "sell"}), S, 50000, {}, PX, 0.0)
        self.assertEqual(o, [])
        self.assertIn("nothing is held", n[0])

    def test_missing_price_skips_order(self):
        o, n = L.build_orders(plan(actions={"QQQ": "buy"}), S, 50000, {}, {}, 0.0)
        self.assertEqual(o, [])
        self.assertIn("no price", n[0])


class Routine(Base):
    def paper(self, b=None):
        b = b or Broker()
        L.decide(plan(actions={"QQQ": "buy"}, targets={"QLD": .25}), S, self.state, PX, "paper", b)
        return b

    def test_decide_never_sends(self):
        self.assertEqual(self.paper().sent, [])

    def test_shadow_never_touches_broker(self):
        b = mock.Mock()
        L.decide(plan(actions={"QQQ": "buy"}, targets={"QLD": .25}), S, self.state, PX, "shadow", b)
        L.send("2026-11-20", AT_9, self.state, "shadow", b)
        self.assertEqual(b.mock_calls, [])
        self.assertEqual(self.state.doc["virtual"], {"QLD": 124})

    def test_a_shadow_plan_is_never_sent_after_switching_to_paper(self):
        L.decide(plan(actions={"QQQ": "buy"}, targets={"QLD": .25}), S, self.state, PX, "shadow")
        b = Broker()
        L.send("2026-11-20", AT_9, self.state, "paper", b)
        self.assertEqual(b.sent, [])

    def test_sends_once_even_after_restart(self):
        b = self.paper()
        L.send("2026-11-20", AT_9, self.state, "paper", b)
        L.send("2026-11-20", AT_9, L.State(self.file), "paper", b)
        self.assertEqual(len(b.sent), 1)
        self.assertEqual(b.sent[0][3], "bumi-20261120-QLD-buy")

    def test_crash_mid_send_does_not_duplicate(self):
        b = self.paper()
        b.orders["bumi-20261120-QLD-buy"] = {"status": "accepted", "filled_qty": 0, "filled_price": None}
        L.send("2026-11-20", AT_9, self.state, "paper", b)
        self.assertEqual(b.sent, [])

    def test_outside_window_sends_nothing(self):
        b = self.paper()
        for h, m in ((8, 59), (9, 28), (15, 0)):
            L.send("2026-11-20", datetime(2026, 11, 23, h, m, tzinfo=NY), self.state, "paper", b)
        self.assertEqual(b.sent, [])
        self.assertFalse(self.state.day("2026-11-20")["sent"])

    def test_old_plan_is_not_sent(self):
        b = self.paper()
        self.assertIn("no plan", L.send("2026-11-23", AT_9, self.state, "paper", b)[0])
        self.assertEqual(b.sent, [])

    def test_decide_twice_keeps_first_plan(self):
        b = self.paper()
        again = L.decide(plan(), S, self.state, PX, "paper", b)
        self.assertEqual(len(again["orders"]), 1)

    def test_confirm_reports_partial(self):
        b = self.paper()
        L.send("2026-11-20", AT_9, self.state, "paper", b)
        self.assertEqual(L.confirm("2026-11-20", self.state, b), [])
        b.orders["bumi-20261120-QLD-buy"] = {"status": "partially_filled", "filled_qty": 3, "filled_price": 100.0}
        self.assertIn("3/124", L.confirm("2026-11-20", self.state, b)[0])


class CoreRepair(unittest.TestCase):
    """2026-12-02: the core buy expired, but Bumi had already marked the core as 50%, so the next plan skipped it."""
    def orders(self, held, old_core, target):
        return L.build_orders(plan(targets={"QQQ": target} if target else {}), S, 50000.0, held, PX, old_core)

    def test_missing_core_is_bought_again(self):
        o, notes = self.orders({}, .5, .5)
        self.assertEqual([(x.sym, x.side) for x in o], [("QQQ", "buy")])
        self.assertIn("repair", o[0].why)
        self.assertTrue(any("didn't fill" in n for n in notes))

    def test_core_held_is_left_alone(self):
        want = L.build_orders(plan(targets={"QQQ": .5}), S, 50000.0, {}, PX, 0.0)[0][0].qty
        self.assertEqual(self.orders({"QQQ": want}, .5, .5)[0], [])
        self.assertEqual(self.orders({"QQQ": want - 3}, .5, .5)[0], [])     # small drift is not a repair

    def test_core_left_over_at_zero_is_sold(self):
        o, _ = self.orders({"QQQ": 40}, 0.0, 0.0)
        self.assertEqual([(x.sym, x.side, x.qty) for x in o], [("QQQ", "sell", 40)])
        self.assertEqual(self.orders({}, 0.0, 0.0)[0], [])


class Backup(Base):
    """Alpaca paper expired both market-on-open orders on 2026-12-02: a plain market order covers what's missing."""
    def sent(self, **kw):
        b = Broker()
        for k, v in kw.items():
            setattr(b, k, v)
        L.decide(plan(actions={"QQQ": "buy"}, targets={"QLD": .25}), S, self.state, PX, "paper", b)
        L.send("2026-11-20", AT_9, self.state, "paper", b)
        return b

    def test_expired_opening_order_gets_a_market_order_and_books_it(self):
        b = self.sent(expire=True)
        self.assertEqual(L.confirm("2026-11-20", self.state, b, "2026-11-23", S, backup=True, final=False), [])
        self.assertEqual(b.market, [("QLD", "buy", 124, "bumi-20261120-QLD-buy-mkt")])
        rec = self.state.day("2026-11-20")
        self.assertTrue(rec["confirmed"])
        self.assertEqual((rec["orders"][0]["filled_qty"], rec["orders"][0]["filled_price"]), (124, 101.0))
        self.assertEqual(self.state.ledger["open"]["QLD"]["qty"], 124)

    def test_waits_for_a_working_backup_then_books_once(self):
        b = self.sent(expire=True, market_fills=False)
        self.assertEqual(L.confirm("2026-11-20", self.state, b, "2026-11-23", S, backup=True, final=False), [])
        self.assertFalse(self.state.day("2026-11-20")["confirmed"])
        self.assertEqual(L.confirm("2026-11-20", self.state, b, "2026-11-23", S, backup=True, final=False), [])
        self.assertEqual(len(b.market), 1)                 # never a second backup
        b.orders["bumi-20261120-QLD-buy-mkt"] = {"status": "filled", "filled_qty": 124, "filled_price": 102.0}
        self.assertEqual(L.confirm("2026-11-20", self.state, b, "2026-11-23", S, backup=True, final=False), [])
        self.assertEqual(len(self.state.ledger["fills"]), 1)

    def test_partial_opening_fill_tops_up_the_rest(self):
        b = self.sent()
        b.orders["bumi-20261120-QLD-buy"] = {"status": "expired", "filled_qty": 24, "filled_price": 100.0}
        self.assertEqual(L.confirm("2026-11-20", self.state, b, "2026-11-23", S, backup=True), [])
        self.assertEqual(b.market[0][2], 100)
        o = self.state.day("2026-11-20")["orders"][0]
        self.assertAlmostEqual(o["filled_price"], (24 * 100 + 100 * 101) / 124)

    def test_no_backup_when_paused_or_by_default(self):
        b = self.sent(expire=True)
        p = L.confirm("2026-11-20", self.state, b, "2026-11-23", S, backup=False)
        self.assertEqual(p, ["QLD buy: expired, 0/124 filled"])
        self.assertFalse(hasattr(b, "market"))
        self.assertEqual(self.state.ledger["fills"], [])

    def test_cutoff_reports_a_backup_still_working(self):
        b = self.sent(expire=True, market_fills=False)
        p = L.confirm("2026-11-20", self.state, b, "2026-11-23", S, backup=True, final=True)
        self.assertIn("backup market order accepted, 0/124", p[0])
        self.assertTrue(self.state.day("2026-11-20")["confirmed"])


class Align(unittest.TestCase):
    def bars(self, days):
        return [D(datetime(d.year, d.month, d.day, tzinfo=NY), 1, 1, 1, 1) for d in days]

    def test_requires_final_bar(self):
        a, b = date(2026, 11, 19), date(2026, 11, 20)
        with self.assertRaises(ValueError):
            L.align({"A": self.bars([a])}, {a: 20.0}, b, True)
        _, v, ok = L.align({"A": self.bars([a, b])}, {a: 21.0}, b, True)
        self.assertEqual((v, ok), ([21.0, 21.0], False))


if __name__ == "__main__":
    unittest.main()


class TBills(Base):
    """Idle cash sits in BIL (T-bills), as the backtest assumed."""
    PXB = {**PX, "BIL": 91.5}

    def test_config_parks_idle_cash_in_bil(self):
        self.assertEqual(L.cash_symbol(S), "BIL")

    def test_all_cash_goes_into_bil(self):
        o, note = L.cash_order(S, "20261201", 50000, {}, self.PXB, [])
        self.assertIsNone(note)
        self.assertEqual((o.sym, o.side, o.qty, o.why), ("BIL", "buy", 543, "T-bills: park idle cash"))   # 50,000 x 0.995 / 91.5

    def test_a_buy_is_paid_for_by_selling_bil_at_the_same_open(self):
        b = Broker({"BIL": 543})
        rec = L.decide(plan(actions={"QQQ": "buy"}, targets={"QLD": .25}), S, self.state, self.PXB, "paper", b)
        got = [(o["sym"], o["side"], o["qty"]) for o in rec["orders"]]
        self.assertEqual(got, [("BIL", "sell", 135), ("QLD", "buy", 124)])        # sells first; keeps 408 = (49,750 - 12,400) / 91.5
        self.assertEqual(rec["orders"][0]["why"], "T-bills: free cash for today's buys")
        held_after = 124 * 100 + (543 - 135) * 91.5
        self.assertLessEqual(held_after, 50000 * (1 - L.CASH_BUFFER))             # never borrows

    def test_a_sell_parks_its_proceeds(self):
        b = Broker({"QLD": 124, "BIL": 407})
        rec = L.decide(plan(actions={"QQQ": "sell"}), S, self.state, self.PXB, "paper", b)
        self.assertEqual([(o["sym"], o["side"], o["qty"]) for o in rec["orders"]], [("QLD", "sell", 124), ("BIL", "buy", 136)])

    def test_small_drift_on_a_quiet_day_is_left_alone(self):
        self.assertEqual(L.cash_order(S, "x", 50000, {"BIL": 535}, self.PXB, []), (None, None))         # 8 sh ~ $730 < 2%
        o, _ = L.cash_order(S, "x", 50000, {"BIL": 500}, self.PXB, [])                                  # 43 sh ~ $3.9k > 2%
        self.assertEqual((o.side, o.qty, o.why), ("buy", 43, "T-bills: park idle cash"))

    def test_missing_prices_leave_cash_alone(self):
        self.assertEqual(L.cash_order(S, "x", 50000, {}, PX, [])[1], "BIL: no price, idle cash stays as cash today")
        o, note = L.cash_order(S, "x", 50000, {"QLD": 10}, {"BIL": 91.5}, [])
        self.assertIsNone(o)
        self.assertIn("no price for QLD", note)

    def test_paused_buys_park_nothing(self):
        self.state.doc["buys_paused"] = "test"
        rec = L.decide(plan(), S, self.state, self.PXB, "paper", Broker())
        self.assertEqual(rec["orders"], [])

    def test_bil_stays_out_of_the_trade_ledger(self):
        self.assertIsNone(L.book_fill(self.state, "BIL", "buy", 543, 91.5, "2026-12-02", "T-bills: park idle cash", S))
        self.assertIsNone(L.book_fill(self.state, "BIL", "sell", 136, 91.6, "2026-12-03", "T-bills", S))
        led = self.state.ledger
        self.assertEqual((led["open"], led["closed"], led["fills"]), ({}, [], []))
        self.assertEqual(len(led["cash_fills"]), 2)
        self.assertEqual(L.numbers(self.state)["all_trades"], 0)
        self.assertEqual(L.reconcile(self.state, Broker({"BIL": 407}), S, "2026-12-03"), [])     # not "unknown shares"

    def test_shadow_keeps_bil_in_its_virtual_book(self):
        L.decide(plan(), S, self.state, self.PXB, "shadow")
        self.assertEqual(self.state.doc["virtual"], {"BIL": 543})
