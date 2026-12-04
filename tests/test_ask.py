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
        self.assertIn("**Gambi** (AKA Swing) is long QQQ. Today: 2 closed trades, +$140.00. 1 position open.", r.text)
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
        self.assertIn("**Gambi** (AKA Swing): 1 error, 0 warnings in the last 24 hours.", r.text)
        self.assertIn("order failed (APIError: boom)", r.text)

    def test_bot_rundown_adds_its_trades(self):
        rec = {"day": "2026-11-30", "symbol": "QQQ", "model_pnl": 3.0, "fills": [],
               "trades": [{"side": 1, "qty": 52, "entry": 610.0, "exit": 611.0, "pnl": 52.0, "time_in": "10:30:00", "time_out": "11:00:00", "why": "back inside the band"}]}
        r = ask.answer(ask.parse("give me a rundown of swing"), Ctx(records={"swing": [rec]}))
        self.assertIn("**Gambi** (AKA Swing) is long QQQ.", r.text)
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
        self.assertIn("• **Gambi** (AKA Swing): 2 closed trades, 1 won, **+$40.00** (model +$25.00).", r.text)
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
        self.assertTrue(r.journal); self.assertIn("**Gambi**", r.text)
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
            self.assertIn("**Gambi** (AKA Swing) is flat and watching for a breakout.", r.text)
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
        for q in ("how's Orbi doing", "what is orbi doing now", "is orbi trading", "orbi status", "tell me about orbi",
                  "Orbi?", "what happened to orbi", "orbi's P&L this week", "any errors from orbi", "who is orbi"):
            self.assertEqual(ask.answer(ask.parse(q), Ctx()).text, ask.ORBI_TEXT, q)
        self.assertTrue(ask.answer(ask.parse("hey uri, orbi status"), Ctx()).text.endswith(ask.ORBI_TEXT))
        for q in ("pause orbi", "flatten orbi"):
            self.assertIn("Orbi** is retired", ask.answer(ask.parse(q), Ctx()).text)
        self.assertNotIn("Orbi", ask.answer(ask.parse("status"), Ctx()).text)


class Gambi(unittest.TestCase):
    """Swing's Discord name is Gambi (2026-12-03): Uri says Gambi and understands both names."""
    def test_both_names_mean_the_same_bot(self):
        for q in ("pause gambi", "pause swing"):
            self.assertEqual(ask.parse(q).command, ("pause", "swing"), q)
        self.assertEqual(ask.parse("gambi needs to be flattened").command, ("flatten", "swing"))
        for q in ("how's gambi doing", "gambi status", "what is swing doing"):
            a = ask.parse(q)
            self.assertEqual((a.bot, "bot" in a.intents), ("swing", True), q)
        self.assertEqual(ask.parse("how are gambi and swing doing").bot, "swing")

    def test_one_bot_status_is_just_that_bot(self):
        for q in ("gambi status", "swing status", "Gambi?", "how's swing doing"):
            r = ask.answer(ask.parse(q), Ctx()).text
            self.assertTrue(r.startswith("**Gambi** (AKA Swing)"), (q, r))
            self.assertNotIn("Bumi", r, q)

    def test_uri_says_gambi(self):
        r = ask.answer(ask.parse("flatten gambi"), Ctx())
        self.assertIn("**flatten Gambi** (AKA Swing)", r.text)
        self.assertEqual(r.confirm, ("bot_command", "flatten:swing", "swing"))
        self.assertIn("Gambi is Swing", ask.HELP)


class Prices(unittest.TestCase):
    def test_parse_finds_symbols_only_when_a_price_is_asked(self):
        for q, want in (("what's QQQ at?", ["QQQ"]), ("how's the S&P doing", ["^GSPC"]), ("QQQ?", ["QQQ"]),
                        ("price of nvda and SPY", ["SPY", "NVDA"]), ("where's the nasdaq", ["^IXIC"]), ("what's $PLTR at", ["PLTR"]),
                        ("how is the dow today", ["^DJI"])):
            a = ask.parse(q)
            self.assertIn("price", a.intents, q)
            self.assertEqual(sorted(a.tickers), sorted(want), q)
        for q in ("how's Swing doing", "what's the VIX", "is the market open tomorrow", "OK thanks", "why didn't bumi buy QQQ",
                  "what's the P&L today", "pause Bumi", "any errors?"):
            self.assertNotIn("price", ask.parse(q).intents, q)

    def test_answer(self):
        from app import quotes
        at = datetime(2026, 12, 1, 13, 49, tzinfo=NY)
        book = {"QQQ": quotes.Price("QQQ", 668.33, 658.15, at), "^GSPC": quotes.Price("^GSPC", 7405.46, 7344.73, at, "S&P 500")}
        c = Ctx(now=datetime(2026, 12, 1, 14, 0, tzinfo=NY))
        c.price = book.get
        text = ask.answer(ask.parse("what's QQQ and the S&P at?"), c).text
        self.assertIn("**QQQ** $668.33, up $10.18 (+1.55%) from the last close, as of 1:49 PM ET.", text)
        self.assertIn("**S&P 500** 7,405.46, up 60.73 (+0.83%)", text)
        self.assertIn("From Yahoo Finance", text)
        self.assertIn("I couldn't find a price for **ZZZQ**.", ask.price_text(c, ["ZZZQ"]))
        c.now = datetime(2026, 12, 5, 11, 0, tzinfo=NY)
        self.assertIn("at Tuesday's close.", ask.price_text(c, ["QQQ"]))

    def test_quotes_parse(self):
        from app import quotes
        raw = json.dumps({"chart": {"result": [{"meta": {"regularMarketPrice": 668.33, "regularMarketTime": 1796144146, "chartPreviousClose": 658.15}}]}})
        p = quotes.price("QQQ", load=lambda s: raw)
        self.assertEqual((p.symbol, p.price, p.prev, p.label), ("QQQ", 668.33, 658.15, "QQQ"))
        self.assertIsNone(quotes.price("ZZZQ", load=lambda s: json.dumps({"chart": {"result": None}})))
        self.assertEqual(quotes.price("^DJI", load=lambda s: raw).label, "Dow")


class Calendar(unittest.TestCase):
    def say(self, q, now):
        a = ask.parse(q)
        self.assertIn("calendar", a.intents, q)
        return ask.answer(a, Ctx(now=now)).text

    def test_today_tomorrow_and_named_days(self):
        tue = datetime(2026, 12, 1, 13, 0, tzinfo=NY)
        self.assertEqual(self.say("is the market open?", tue), "Yes, the market is open right now. It closes at 4:00 PM ET, in 3h 0m.")
        self.assertEqual(self.say("is the market open tomorrow?", tue), "Yes, the market is open tomorrow (Wed Dec 2), 9:30 AM to 4:00 PM ET.")
        self.assertIn("No, the market is closed Sat Dec 5: it's the weekend. It opens again Mon Dec 7 at 9:30 AM ET.",
                      self.say("is the market open saturday", tue))
        self.assertIn("The market opens today at 9:30 AM ET, in 1h 30m", self.say("when does the market open", datetime(2026, 12, 1, 8, 0, tzinfo=NY)))
        self.assertIn("The market has closed for today (at 4:00 PM ET). It opens again Wed Dec 2",
                      self.say("is the market open", datetime(2026, 12, 1, 17, 0, tzinfo=NY)))

    def test_holidays_and_early_closes(self):
        eve = datetime(2026, 12, 24, 10, 0, tzinfo=NY)
        self.assertIn("No, the market is closed tomorrow (Fri Dec 25): it's Christmas Day. It opens again Mon Dec 28",
                      self.say("is the market open tomorrow", eve).replace("tomorrow: ", "tomorrow (Fri Dec 25): "))
        self.assertIn("It's an early close (Christmas Eve).", self.say("is the market open today", eve))
        self.assertEqual(self.say("when's the next early close?", datetime(2026, 12, 1, 13, 0, tzinfo=NY)),
                         "The next early close is **Thu Dec 24** (Christmas Eve): the market closes at 1:00 PM ET.")
        self.assertEqual(self.say("next market holiday?", datetime(2026, 12, 1, 13, 0, tzinfo=NY)),
                         "The next market holiday is **Fri Dec 25**, Christmas Day.")


class BumiNextAndLastWeek(unittest.TestCase):
    def test_bumi_next_plan(self):
        a = ask.parse("when does Bumi post its next plan?")
        self.assertEqual(a.intents, ["bumi_next"])
        recs = {"bumi": [{"day": "2026-11-30", "plan_orders": 0, "vix": 21.96, "calm": False}]}
        text = ask.answer(a, Ctx(now=datetime(2026, 12, 1, 13, 0, tzinfo=NY), records=recs)).text
        self.assertEqual(text, "Bumi's next plan posts in #setups today at about 4:30 PM ET, in 3h 30m, 30 minutes after the close. "
                               "Its latest plan, from Mon Nov 30's close, had no orders.")
        self.assertIn("tomorrow at about 4:30 PM ET", ask.answer(a, Ctx(now=datetime(2026, 12, 1, 17, 0, tzinfo=NY))).text)
        self.assertIn("today at about 1:30 PM ET", ask.answer(a, Ctx(now=datetime(2026, 12, 24, 10, 0, tzinfo=NY))).text)
        self.assertIn("Mon Dec 28 at about 4:30 PM ET", ask.answer(a, Ctx(now=datetime(2026, 12, 24, 14, 0, tzinfo=NY))).text)
        self.assertEqual(ask.parse("why isn't bumi trading").intents, ["bumi_why"])       # unchanged

    def test_last_week(self):
        a = ask.parse("how did last week go?")
        self.assertEqual(a.intents, ["last_week"])
        ctx = Ctx(now=datetime(2026, 12, 1, 10, 0, tzinfo=NY),
                  numbers={"swing": {"days": {"2026-11-24": {"closed": 1, "wins": 1, "day_pnl": 11.07},
                                              "2026-11-30": {"closed": 2, "wins": 1, "day_pnl": 40.0}}}},
                  records={"swing": [{"day": "2026-11-24", "model_pnl": 9.0}],
                           "bumi": [{"day": "2026-11-24", "plan_orders": 0, "vix": 23.1, "calm": False}]})
        text = ask.answer(a, ctx).text
        self.assertIn("Last week (Mon Nov 23 to Fri Nov 27", text)
        self.assertIn("1 closed trade, **+$11.07** on paper.", text)
        self.assertIn("• **Gambi** (AKA Swing): 1 closed trade, 1 won, **+$11.07** (model +$9.00).", text)
        self.assertNotIn("40.00", text)                                           # this week's trades stay out


class BumiTBills(unittest.TestCase):
    def test_status_and_why_mention_t_bills(self):
        beats = [{"bot": "bumi", "note": "running (paper)",
                  "status": "paper mode · last plan 2026-11-30 · VIX 21.96 · not calm · 0 orders · idle cash in BIL (T-bills)"}]
        text = ask.answer(ask.parse("what is bumi doing"), Ctx(beats=beats)).text
        self.assertIn("**Bumi** is not in any trades. Its last plan (Mon Nov 30) has no orders", text)
        self.assertIn("Its idle cash sits in T-bills (BIL), earning interest.", text)
        recs = {"bumi": [{"day": "2026-11-30", "plan_orders": 0, "vix": 21.96, "calm": False}]}
        self.assertIn("idle cash sits in T-bills (BIL)", ask.answer(ask.parse("why isn't bumi trading"), Ctx(records=recs)).text)


class TestWit(unittest.TestCase):
    def test_test_gets_a_witty_line(self):
        for msg in ("test", "Test!", "testing", "testing 123", "test test", "<@123> test"):
            a = ask.parse(msg)
            self.assertEqual(a.intents, ["test"], msg)
            self.assertIn(ask.answer(a, Ctx()).text, ask.TEST_REPLIES)

    def test_not_twice_in_a_row(self):
        prev = None
        for _ in range(50):
            r = ask.test_reply()
            self.assertNotEqual(r, prev)
            prev = r

    def test_other_messages_unaffected(self):
        self.assertNotIn("test", ask.parse("test the bots status").intents)
        self.assertNotIn("test", ask.parse("backtest results").intents)
