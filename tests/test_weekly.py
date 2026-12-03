"""Uri's weekly paper-vs-model check: Swing's and Bumi's daily records, and when and what Uri posts."""
import json
import tempfile
import unittest
from datetime import date, datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

from app import head, tradelog, weekly
from app.market import Session

NY = ZoneInfo("America/New_York")


def sw(day, paper=10.0, model=8.0, pt=1, mt=1, slips=(0.3,), flat=True, halt=None, off=None):
    return {"day": day, "mode": "paper", "paper_pnl": paper, "paper_trades": pt, "model_pnl": model, "model_trades": mt,
            "v1_pnl": 5.0, "v1_trades": 1, "fills": [{"slip_bp": x} for x in slips], "flat_after_close": flat,
            "halt_why": halt, "skips": 0, "outages": 0, "off": off}


def bu(day, fills=(), vix=26.0):
    return {"day": day, "mode": "paper", "plan_orders": 0, "vix": vix, "calm": False,
            "fills": [{"sym": "QLD", "side": "buy", "qty": 10, "price": 100.05, "open": 100.0, "slip_bp": s} for s in fills],
            "filled_all": True if fills else None}


class Text(unittest.TestCase):
    def test_on_track_week(self):
        days = [f"2026-11-{d}" for d in (30,)] + [f"2026-12-0{d}" for d in range(1, 5)]
        text, details = weekly.weekly_text(date(2026, 11, 30), date(2026, 12, 4), [sw(d) for d in days], [sw(d) for d in days],
                                           [bu(d) for d in days], [bu(d) for d in days], 5)
        self.assertTrue(text.startswith("📈 **Weekly check · Nov 30 – Dec 4**"))
        self.assertIn("**Gambi** (AKA Swing) · ✅ on track", text)
        self.assertIn("5 trades (model 5) · paper **+$50** vs model +$40 · fills 0.3 bp worse than the model", text)
        self.assertIn("Go-live: week 1 of 6 · 5 of 30 trades", text)
        self.assertIn("**Bumi** · ⏳ waiting for its rules", text)
        self.assertIn("plans made 5 of 5 days", text)
        self.assertEqual([b for b, _ in details], ["Gambi", "Bumi"])

    def test_flags(self):
        week = [sw("2026-12-01", slips=(2.5, 2.0), flat=False, halt="daily loss limit hit"), sw("2026-12-02", pt=3, mt=1)]
        head_, detail, flags = weekly.swing_section(week, week)
        self.assertIn("⚠️ needs a look", head_)
        self.assertTrue(any("worse than the model" in f for f in flags))
        self.assertTrue(any("not flat" in f for f in flags))
        self.assertTrue(any("safety net" in f for f in flags))
        bh, _, bflags = weekly.bumi_section([bu("2026-12-01", fills=(15.0,))], [bu("2026-12-01", fills=(15.0,))], 2)
        self.assertIn("⚠️ needs a look", bh)
        self.assertTrue(any("official open" in f for f in bflags) and any("1 of 2" in f for f in bflags))

    def test_bumi_counts_trades_toward_the_gate(self):
        # gate (2026-12-01): 2 real paper trades, or paper through Dec 31, so live in January at the earliest
        one = [bu("2026-12-01", fills=(1.0,)), bu("2026-12-09")]
        h, _, _ = weekly.bumi_section(one[1:], one, 2)
        self.assertIn("Go-live: 1 of 2 trades, or paper through Dec 31 · fills 1.0 bp worse than the open", h)
        two = [bu("2026-12-01", fills=(1.0,)), bu("2026-12-08", fills=(2.0,)), bu("2026-12-09")]
        h, _, _ = weekly.bumi_section(two[1:], two, 2)
        self.assertIn("Go-live: 2 of 2 trades, or paper through Dec 31 · ✅ gate met, live in January at the earliest", h)
        quiet = [bu("2026-12-30"), bu("2026-12-31")]
        h, _, _ = weekly.bumi_section(quiet, quiet, 2)
        self.assertIn("Go-live: 0 of 2 trades, or paper through Dec 31 · ✅ gate met, live in January at the earliest", h)
        h, _, _ = weekly.bumi_section([bu("2027-01-04")], quiet + [bu("2027-01-04")], 1)
        self.assertTrue(h.split("\n")[2].endswith("✅ gate met"))


class Cal:
    def session(self, d):
        return Session(d, dtime(9, 30), dtime(16, 0)) if d.weekday() < 5 and d != date(2026, 11, 26) else None


class Due(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.log = tradelog.TradeLog(Path(t.name) / "t.db"); self.addCleanup(self.log.close)
        for d in ("2026-12-01", "2026-12-04"):
            self.log.set_fleet(f"daily:swing:{d}", json.dumps(sw(d)))
            self.log.set_fleet(f"daily:bumi:{d}", json.dumps(bu(d)))

    def at(self, d, h, m=0):
        return datetime(d.year, d.month, d.day, h, m, tzinfo=NY)

    def test_only_on_the_weeks_last_market_day_after_five(self):
        self.assertIsNone(head.weekly_plan(self.log, Cal(), self.at(date(2026, 12, 3), 17, 30)))   # Thursday
        self.assertIsNone(head.weekly_plan(self.log, Cal(), self.at(date(2026, 12, 4), 16, 30)))   # Friday, too early
        text, details, key = head.weekly_plan(self.log, Cal(), self.at(date(2026, 12, 4), 17, 1))
        self.assertEqual(key, "2026-12-04")
        self.assertIn("Dec 4", text)
        self.assertIn("2 trades (model 2)", text)                   # Tue and Fri records only
        self.log.set_fleet("weekly:2026-12-04", "posted")
        self.assertIsNone(head.weekly_plan(self.log, Cal(), self.at(date(2026, 12, 4), 17, 2)))

    def test_holiday_week_posts_on_the_last_open_day(self):
        self.log.set_fleet("daily:swing:2026-11-25", json.dumps(sw("2026-11-25")))
        cal = Cal()
        self.assertIsNotNone(head.weekly_plan(self.log, cal, self.at(date(2026, 11, 27), 17, 1)))  # Friday open, Thursday shut

    def test_bumi_days_before_its_first_record_dont_count(self):
        log = self.log
        for k, _ in log.fleet_prefix("daily:bumi:"):
            log.set_fleet(k, None)
        log.db.execute("DELETE FROM fleet_settings WHERE key LIKE 'daily:bumi:%'"); log.db.commit()
        log.set_fleet("daily:bumi:2026-12-04", json.dumps(bu("2026-12-04")))      # records start Friday
        text, _, _ = head.weekly_plan(log, Cal(), self.at(date(2026, 12, 4), 17, 1))
        self.assertIn("plans made 1 of 1 days", text)
        self.assertNotIn("needs a look", text.split("**Bumi**")[1])

    def test_prefix_lookup(self):
        self.assertEqual([k for k, _ in self.log.fleet_prefix("daily:swing:")], ["daily:swing:2026-12-01", "daily:swing:2026-12-04"])


if __name__ == "__main__":
    unittest.main()


class BumiTBills(unittest.TestCase):
    def test_t_bill_fills_are_not_rebalances(self):
        from app import weekly
        rec = {"day": "2026-12-02", "plan_orders": 0, "cash_orders": 1, "vix": 21.0, "calm": False, "fills": [],
               "cash_fills": [{"sym": "BIL", "side": "buy", "qty": 543, "price": 91.5, "open": 91.49, "slip_bp": 1.1}]}
        head, detail, flags = weekly.bumi_section([rec], [rec], 1)
        self.assertIn("Go-live: 0 of", head)
        self.assertIn("idle cash in T-bills (BIL), 1 T-bill fill", head)
        self.assertEqual(flags, [])
