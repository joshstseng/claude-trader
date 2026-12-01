"""Ask Uri: free answers from Uri's own data (app/ask.py), Uri's context, and error capture (app/errorlog.py)."""
import json
import logging
import tempfile
import unittest
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app import ask, errorlog, head, tradelog, vix
from app.market import Session

NY = ZoneInfo("America/New_York")


class Parse(unittest.TestCase):
    def test_greetings_and_combined_questions(self):
        for g in ("hi", "Hello Uri", "hey", "howdy", "greetings Uri", "whatsup", "what's up", "yo", "good morning"):
            self.assertTrue(ask.parse(g).greet, g)
        a = ask.parse("Hi, how are we doing today")
        self.assertTrue(a.greet); self.assertEqual(a.intents, ["today"])
        self.assertEqual(ask.parse("How are my bots doing today?").intents, ["today"])

    def test_bot_questions(self):
        for q in ("What is Bumi doing now?", "how's swing", "is Swing in a trade?", "bumi status"):
            a = ask.parse(q)
            self.assertIn("bot", a.intents, q)
        self.assertEqual(ask.parse("What is Bumi doing today?").intents, ["bot"])
        self.assertIn("bumi_why", ask.parse("why isn't bumi trading").intents)

    def test_commands_and_non_commands(self):
        self.assertEqual(ask.parse("pause bumi").command, ("pause", "bumi"))
        self.assertEqual(ask.parse("<@123> can you resume all please").command, ("resume", "all"))
        self.assertEqual(ask.parse("flatten everything").command, ("flatten", "everything"))
        self.assertIsNone(ask.parse("why is bumi paused?").command)
        self.assertIsNone(ask.parse("what does flatten do").command)

    def test_loose_phrasing(self):
        self.assertEqual(ask.parse("Hello my boy, please pause Bumi right now").command, ("pause", "bumi"))
        self.assertEqual(ask.parse("Bumi needs to be paused").command, ("pause", "bumi"))
        self.assertEqual(ask.parse("stop bumi").command, ("pause", "bumi"))
        self.assertEqual(ask.parse("the bots should be resumed").command, ("resume", "the bots"))
        self.assertEqual(ask.parse("start bumi again").command, ("resume", "bumi"))
        self.assertIsNone(ask.parse("why did you stop bumi?").command)
        self.assertIsNone(ask.parse("when should bumi be paused?").command)
        self.assertIn("status", ask.parse("is everything alright with the bots?").intents)
        self.assertIn("today", ask.parse("give me the scoop").intents)
        self.assertIn("today", ask.parse("sitrep").intents)

    def test_rundown(self):
        for q in ("give me the rundown of today", "what's the rundown", "run down please"):
            self.assertEqual(ask.parse(q).intents, ["today"], q)
        a = ask.parse("give me a run down of bumi today")
        self.assertEqual((a.intents, a.bot, a.rundown), (["bot"], "bumi", True))
        a = ask.parse("rundown of swing")
        self.assertEqual((a.intents, a.bot), (["bot"], "swing"))

    def test_week_questions(self):
        for q in ("how's this week going so far", "rundown of the week", "how are we doing this week", "give me the weekly rundown"):
            self.assertEqual(ask.parse(q).intents, ["week"], q)
        self.assertEqual(ask.parse("pnl this week").intents, ["pnl"])
        self.assertEqual(ask.parse("weekly check").intents, ["weekly"])

    def test_periods_and_others(self):
        self.assertEqual(ask.parse("pnl this week").period, "week")
        self.assertEqual(ask.parse("how much have we made all time").period, "all")
        self.assertEqual(ask.parse("any errors?").intents, ["errors"])
        self.assertIn("journal", ask.parse("send me the journal").intents)
        self.assertEqual(ask.parse("asdf qwerty").intents, [])


class Ctx:
    """A stand-in for head.AskContext."""
    def __init__(self, now=datetime(2026, 11, 30, 10, 15, tzinfo=NY), numbers=None, beats=None, errors=None, records=None):
        self.now, self.today = now, now.date().isoformat()
        self.today_utc = now.astimezone(timezone.utc).date().isoformat()
        self.since_24h = (now.astimezone(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
        self.session = Session(now.date(), dtime(9, 30), dtime(16, 0))
        self.stale_s, self.watching, self.global_pause = 180, True, False
        self.versions, self.latest, self.behind = {"swing": {"sha": "abc1234"}, "bumi": {"sha": "abc1234"}}, "abc1234", []
        self.error_bots = ["bumi", "head", "swing"]
        self._numbers = numbers or {}
        self.beats = beats or [{"bot": "swing", "note": "running (paper)", "status": "paper mode · Swing v1.1 long · bar 9/78"},
                               {"bot": "bumi", "note": "running (paper)", "status": "paper mode · last plan 2026-11-27 · VIX 23.81 · not calm · 0 orders"}]
        self._errors, self._records = errors or {}, records or {}
        self.log = self

    def fleet(self, key):
        b = key.split(":")[1]
        return json.dumps(self._numbers[b]) if key.startswith("numbers:") and b in self._numbers else None

    def age(self, beat):
        return 30

    def errors(self, b):
        return self._errors.get(b, [])

    def records(self, b):
        return self._records.get(b, [])

    def daily_pairs(self):
        return [(f"daily:{b}:{r['day']}", json.dumps(r)) for b, rs in self._records.items() for r in rs]

    def weekly(self):
        return "📈 **Weekly check · Nov 30 – Nov 30**"


class Answers(unittest.TestCase):
    def test_hi_how_are_we_doing_is_one_message(self):
        ctx = Ctx(numbers={"swing": {"days": {"2026-11-30": {"closed": 2, "day_pnl": 140.0}}, "open": 1}})
        r = ask.answer(ask.parse("Hi, how are we doing today"), ctx)
        self.assertIn("Here's where things stand.\nThe market is open.", r.text)
        self.assertTrue(any(r.text.startswith(g) for g in ask.GREET["morning"] + ask.GREET["plain"]))
        self.assertIn("The bots have closed 2 trades today, +$140.00 in all.", r.text)
        self.assertIn("**Swing** is long QQQ. Today: 2 closed trades, +$140.00. 1 position open.", r.text)
        self.assertIn("Nothing needs your attention.", r.text)

    def test_greetings_alone(self):
        for q, kind in (("howdy", "howdy"), ("greetings Uri", "greetings"), ("whatsup", "whatsup"), ("yo uri", "yo"), ("good evening", "evening")):
            for _ in range(20):
                text = ask.answer(ask.parse(q), Ctx()).text
                self.assertTrue(any(text.startswith(g) for g in ask.GREET[kind]), (q, text))
                self.assertTrue(any(text.endswith(f) for f in ask.FOLLOW), text)
        self.assertIn(ask.answer(ask.parse("thanks!"), Ctx()).text, ask.THANKS_REPLIES)

    def test_greetings_vary_and_fit_the_time(self):
        seen = {ask.greeting(datetime(2026, 11, 30, 9, 0, tzinfo=NY), "hi") for _ in range(200)}
        self.assertGreater(len(seen), 3)
        self.assertTrue(seen <= set(ask.GREET["morning"]) | set(ask.GREET["plain"]))
        late = {ask.greeting(datetime(2026, 11, 30, 23, 30, tzinfo=NY), "hey") for _ in range(50)}
        self.assertTrue(late <= set(ask.GREET["late"]))
        self.assertNotIn("sir", ask.answer(ask.parse("help"), Ctx()).text)
        for q in ("any errors?", "versions", "why isn't bumi trading", "flatten bumi", "pnl"):
            self.assertNotIn("sir", ask.answer(ask.parse(q), Ctx(records={"bumi": [{"day": "2026-11-27", "plan_orders": 0, "vix": 23.8, "calm": False}]})).text, q)
        with_sir = sum("sir" in g for gs in ask.GREET.values() for g in gs)
        self.assertTrue(0 < with_sir < sum(len(gs) for gs in ask.GREET.values()))
        first = lambda xs: xs[0]
        self.assertEqual(ask.greeting(datetime(2026, 11, 30, 14, 0, tzinfo=NY), "hi", pick=first), "Good afternoon, sir.")

    def test_unknown_without_claude(self):
        self.assertEqual(ask.answer(ask.parse("what's the meaning of life"), Ctx()).text, ask.UNKNOWN)

    def test_bot_status_and_bumi_why(self):
        r = ask.answer(ask.parse("What is Bumi doing now?"), Ctx())
        self.assertIn("**Bumi** is holding nothing (cash). Its last plan (Fri Nov 27) has no orders; VIX 23.8, market not calm. No closed trades today.", r.text)
        ctx = Ctx(records={"bumi": [{"day": "2026-11-27", "plan_orders": 0, "vix": 23.81, "calm": False}]})
        r = ask.answer(ask.parse("why isn't bumi trading?"), ctx)
        self.assertIn("from Fri Nov 27's close, has no orders. VIX was 23.8", r.text)

    def test_pnl_periods(self):
        ctx = Ctx(numbers={"swing": {"days": {"2026-11-25": {"day_pnl": 11.07}, "2026-11-30": {"day_pnl": 20.0}}, "all_time": 31.07},
                           "bumi": {"days": {}, "all_time": 0.0}})
        self.assertIn("Paper P&L today: **+$20.00**", ask.answer(ask.parse("pnl"), ctx).text)
        self.assertIn("since paper trading began: **+$31.07**", ask.answer(ask.parse("how much have we made all time"), ctx).text)

    def test_errors(self):
        self.assertIn("No warnings or errors in the last 24 hours.", ask.answer(ask.parse("any errors?"), Ctx()).text)
        e = {"at": "2026-11-30T14:00:00+00:00", "level": "ERROR", "where": "app.swing_live", "msg": "order failed (APIError: boom)"}
        r = ask.answer(ask.parse("anything wrong?"), Ctx(errors={"swing": [e]}))
        self.assertIn("**Swing**: 1 error, 0 warnings in the last 24 hours.", r.text)
        self.assertIn("order failed (APIError: boom)", r.text)

    def test_bot_rundown_adds_its_trades(self):
        rec = {"day": "2026-11-30", "symbol": "QQQ", "model_pnl": 3.0, "fills": [],
               "trades": [{"side": 1, "qty": 52, "entry": 610.0, "exit": 611.0, "pnl": 52.0, "time_in": "10:30:00", "time_out": "11:00:00", "why": "back inside the band"}]}
        r = ask.answer(ask.parse("give me a rundown of swing"), Ctx(records={"swing": [rec]}))
        self.assertIn("**Swing** is long QQQ.", r.text)
        self.assertIn("Recent trades:", r.text); self.assertIn("**+$52.00**", r.text)
        self.assertNotIn("Recent trades", ask.answer(ask.parse("how's swing"), Ctx(records={"swing": [rec]})).text)
        self.assertIn("Please confirm: **flatten all**",
                      ask.answer(ask.parse("hey uri, flatten everything"), Ctx(now=datetime(2026, 11, 30, 14, 0, tzinfo=NY))).text)

    def test_week_summary(self):
        ctx = Ctx(numbers={"swing": {"days": {"2026-11-30": {"closed": 2, "wins": 1, "day_pnl": 40.0}, "2026-11-25": {"closed": 1, "wins": 1, "day_pnl": 11.07}}}},
                  records={"swing": [{"day": "2026-11-30", "model_pnl": 25.0}],
                           "bumi": [{"day": "2026-11-30", "plan_orders": 0, "vix": 22.4, "calm": False}]})
        r = ask.answer(ask.parse("hey, how's this week going so far?"), ctx)
        self.assertIn("Here's where things stand.\nThis week so far (Mon Nov 30 to today", r.text)
        self.assertIn("2 closed trades, **+$40.00** on paper.", r.text)
        self.assertIn("• **Swing**: 2 closed trades, 1 won, **+$40.00** (model +$25.00).", r.text)
        self.assertIn("• **Bumi**: no trades. Plans made on 1 day, all with no orders so far; latest VIX 22.4, market not calm.", r.text)

    def test_greeting_with_a_command(self):
        r = ask.answer(ask.parse("Hello my boy, please pause Bumi right now"), Ctx(now=datetime(2026, 11, 30, 14, 0, tzinfo=NY)))
        self.assertTrue(r.text in ask.GREET["afternoon"] + ask.GREET["plain"], r.text)
        self.assertEqual(r.action, ("bot_command", "pause:bumi", "bumi"))

    def test_commands(self):
        r = ask.answer(ask.parse("pause bumi"), Ctx())
        self.assertEqual(r.action, ("bot_command", "pause:bumi", "bumi"))
        r = ask.answer(ask.parse("resume all"), Ctx())
        self.assertEqual(r.action, ("global_pause", "off"))
        r = ask.answer(ask.parse("flatten bumi"), Ctx())
        self.assertEqual(r.confirm, ("bot_command", "flatten:bumi", "bumi")); self.assertIn("Please confirm:", r.text)
        self.assertEqual(ask.answer(ask.parse("flatten all"), Ctx()).confirm, ("flatten_all",))
        self.assertEqual(ask.answer(ask.parse("pause swing"), Ctx()).action, ("bot_command", "pause:swing", "swing"))
        self.assertEqual(ask.answer(ask.parse("resume swing"), Ctx()).action, ("bot_command", "resume:swing", "swing"))
        self.assertEqual(ask.answer(ask.parse("Swing needs to be paused"), Ctx()).action, ("bot_command", "pause:swing", "swing"))
        r = ask.answer(ask.parse("flatten swing"), Ctx())
        self.assertEqual(r.confirm, ("bot_command", "flatten:swing", "swing")); self.assertIn("Bumi is unaffected", r.text)
        self.assertIsNone(ask.answer(ask.parse("flatten swing"), Ctx()).action)     # never without the confirm

    def test_help_journal_weekly_versions(self):
        self.assertIn("Here's what I can answer straight away:", ask.answer(ask.parse("help"), Ctx()).text)
        rec = {"day": "2026-11-25", "symbol": "QQQ", "model_pnl": 3.0, "fills": [],
               "trades": [{"side": -1, "qty": 52, "entry": 610.5, "exit": 610.3, "pnl": 11.07, "time_in": "10:30:00", "time_out": "11:00:00", "why": "back inside the band"}]}
        r = ask.answer(ask.parse("send me the journal"), Ctx(records={"swing": [rec]}))
        self.assertTrue(r.journal); self.assertIn("**Swing**", r.text)
        self.assertIn("Weekly check", ask.answer(ask.parse("weekly"), Ctx()).text)
        self.assertIn("Every bot is on the latest deploy. Latest is `abc1234`.", ask.answer(ask.parse("versions"), Ctx()).text)


class Context(unittest.TestCase):
    def test_real_context_builds_from_the_database(self):
        with tempfile.TemporaryDirectory() as d:
            log = tradelog.TradeLog(Path(d) / "t.db")
            log.beat("swing", "running (paper)", status="paper mode · Swing v1.1 flat")
            log.set_fleet("numbers:swing", json.dumps({"days": {}, "all_time": 0, "open": 0}))

            class Cal:
                def session(self, day):
                    return Session(day, dtime(9, 30), dtime(16, 0)) if day.weekday() < 5 else None
            ctx = head.AskContext(log, Cal(), datetime.now(timezone.utc))
            r = ask.answer(ask.parse("hey, how are we doing today"), ctx)
            self.assertIn("**Swing** is flat and watching for a breakout.", r.text)
            log.close()


class ErrorLog(unittest.TestCase):
    def test_capture_mask_and_merge(self):
        class W:
            def __init__(self):
                self.kv = {"errors:swing": json.dumps([{"at": "old", "level": "ERROR", "where": "x", "msg": "before restart"}])}

            def fleet(self, k):
                return self.kv.get(k)

            def set_fleet(self, k, v):
                self.kv[k] = v
        w = W()
        h = errorlog.DbErrorHandler("swing", writer=w)
        h.secrets = ["sekrit-token-123456"]
        lg = logging.getLogger("app.test_errorlog"); lg.addHandler(h); lg.propagate = False
        lg.info("ignored")
        lg.warning("feed slow, key sekrit-token-123456")
        try:
            raise ValueError("boom")
        except ValueError:
            lg.exception("order failed")
        h.flush_now()
        items = json.loads(w.kv["errors:swing"])
        self.assertEqual([i["msg"] for i in items], ["before restart", "feed slow, key •••", "order failed (ValueError: boom)"])
        self.assertEqual(items[-1]["level"], "ERROR")
        lg.removeHandler(h)


if __name__ == "__main__":
    unittest.main()


class Vix(unittest.TestCase):
    RAW = json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": 19.75, "regularMarketTime": 1796144146,
                                                     "chartPreviousClose": 21.96, "regularMarketDayHigh": 21.41,
                                                     "regularMarketDayLow": 19.45}}]}})

    def ctx(self, q, now):
        c = Ctx(now=now)
        c.vix = lambda: q
        return c

    def test_parse(self):
        for t in ("what's VIX now", "whats the vix", "how's the fear gauge", "volatility index?", "vix"):
            self.assertEqual(ask.parse(t).intents, ["vix"], t)
        self.assertNotIn("vix", ask.parse("how are we doing today").intents)

    def test_live_quote(self):
        q = vix.parse_quote(self.RAW)
        text = ask.answer(ask.parse("what's VIX now"), self.ctx(q, q.at.replace(minute=0) + timedelta(hours=1))).text
        self.assertIn("The VIX is **19.75** as of", text)
        self.assertIn("normal. Down 2.21 (-10.1%) from the previous close of 21.96.", text)
        self.assertIn("Today's range 19.45 to 21.41.", text)
        self.assertIn("Bumi's line is 20:", text)
        self.assertNotIn("sir", text)

    def test_weekend_says_close_and_drops_range(self):
        q = vix.parse_quote(self.RAW)
        text = ask.answer(ask.parse("vix?"), self.ctx(q, q.at + timedelta(days=2))).text
        self.assertIn(f"at {q.at:%A}'s close", text)
        self.assertNotIn("range", text)

    def test_fallbacks(self):
        def boom():
            raise OSError("down")
        series = {date(2026, 11, 27): 21.0, date(2026, 11, 30): 22.5}
        q = vix.quote(live=boom, cboe=lambda: vix.close_quote(series))
        self.assertEqual((q.price, q.prev, q.source), (22.5, 21.0, "cboe"))
        self.assertIn("the live price wasn't available", ask.vix_text(self.ctx(q, datetime(2026, 12, 1, 10, tzinfo=NY))))
        self.assertIsNone(vix.quote(live=boom, cboe=boom))
        self.assertIn("couldn't get the VIX", ask.answer(ask.parse("vix"), self.ctx(None, datetime(2026, 12, 1, 10, tzinfo=NY))).text)
        self.assertIsNone(vix.parse_quote(json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": 0.0, "regularMarketTime": 1}}]}})))


class RetiredOrbi(unittest.TestCase):
    def test_orbi_is_retired(self):
        for q in ("how's Orbi doing", "what is orbi doing now", "is orbi trading"):
            self.assertEqual(ask.answer(ask.parse(q), Ctx()).text, ask.RETIRED_TEXT, q)
        for q in ("pause orbi", "flatten orbi"):
            self.assertIn("Orbi** is retired", ask.answer(ask.parse(q), Ctx()).text)
        self.assertNotIn("Orbi", ask.answer(ask.parse("status"), Ctx()).text)
