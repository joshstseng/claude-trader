"""Ask Uri, stage 1: plain-language questions by DM or @mention, answered for free from Uri's own data when the message
matches something Uri knows. Anything else would go to Claude (not switched on yet: no API key), so for now Uri says it
can only handle the basics.

parse(text) -> what was asked; answer(asked, ctx) -> a Reply (text, plus any command for Uri to run, a confirmation to
ask for, or the journal to attach). Uri speaks to the owner professionally and says "sir" only in conversational moments (greetings, thanks), never in help or data replies.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

BOTS = {"swing": "Gambi", "gambi": "Gambi", "bumi": "Bumi", "orbi": "Orbi", "orb": "Orbi", "uri": "Uri"}
TRADING = ("swing", "bumi")
ALIAS = {"gambi": "swing"}
AKA = {"swing": "Gambi (AKA Swing)"}       # how Uri names him: "Gambi (AKA Swing) is flat..."


def full(b: str) -> str:
    return AKA.get(b) or BOTS.get(b, b.capitalize())


def bold(b: str) -> str:
    return "**Gambi** (AKA Swing)" if b == "swing" else f"**{BOTS.get(b, b.capitalize())}**"
       # Gambi is Swing's Discord name (2026-12-03); the bot id and strategy stay "swing"
RETIRED_TEXT = ("**Orbi** is retired. He was the first bot in the fleet (opening-range breakouts on paper), and he's "
                "no longer running or trading. His past trades are still in the database.")
ORBI_TEXT = ("**Orbi** is retired (since Dec 1, 2026). He's no longer running or trading.\n"
             "• **What he did:** the fleet's first bot. He bought US stocks breaking out of their opening range, on paper.\n"
             "• **Why he retired:** his baseline backtest lost money after costs (about -0.04R a trade).\n"
             "• **Now:** no Railway service, his code is removed (kept in git history), and his Discord account stays "
             "in the server, offline.\n"
             "• His past trades are still in the database.")

GREETING = r"\b(hi|hello|hey|heya|howdy|hiya|yo|sup|whats\s*up|what'?s\s*up|wassup|greetings|good\s+(morning|afternoon|evening|day)|morning|evening)\b"
THANKS = r"\b(thanks|thank\s*you|thx|ty|cheers|appreciate\s+it|much\s+obliged)\b"
INTENTS = [  # order matters only for the reply's layout
    ("help", r"\b(help|what\s+can\s+you\s+do|commands|what\s+do\s+you\s+know)\b"),
    ("today", r"\b(how\s+(are|r)\s+(my\s+bots|the\s+bots|we|things|you\s+guys)\s+doing|how'?s\s+(it\s+going|it\s+goin|the\s+day|today|everything)|"
              r"how\s+are\s+we\s+doing|summary|recap|what'?s\s+(going\s+on|happening|new|the\s+latest)|catch\s+me\s+up|update\s+me|today|"
              r"scoop|rundown|run\s+down|sit\s*rep|brief\s+me|fill\s+me\s+in|the\s+latest)\b"),
    ("week", r"\b((this|the)\s+week|week\s+so\s+far|so\s+far\s+this\s+week|weekly\s+(run\s*down|summary|recap)|week'?s\s+(run\s*down|summary|recap))\b"),
    ("status", r"\b(status|everything\s+(ok(ay)?|alright|all\s+right|fine|good)|all\s+good|health|anyone\s+down|"
               r"(are\s+)?the\s+bots\s+(running|ok(ay)?|alright|all\s+right|fine|good|alive|up)|(ok(ay)?|alright|all\s+right|fine)\s+with\s+the\s+bots)\b"),
    ("pnl", r"(\bp\s*&\s*l\b|\bpnl\b|\bprofit|\bhow\s+much\s+(did|have)\s+we\s+(made|make|lost|lose)|\bmoney\s+(today|this\s+week)|\bearn)"),
    ("trades", r"\b(recent\s+trades|last\s+trades?|latest\s+trades?|trade\s+history|what\s+trades)\b"),
    ("journal", r"\b(journal|spreadsheet|export|csv)\b"),
    ("weekly", r"\b(weekly(?!\s+(run\s*down|summary|recap))|go[\s-]?live|scorecard|progress|gate)\b"),
    ("bumi_why", r"\b(why\s+(is|isn'?t|hasn'?t|has|did|didn'?t)?\s*(n'?t)?\s*bumi\b.*\b(trad|buy)|bumi'?s?\s+plan|plan\s+for\s+bumi)"),
    ("errors", r"\b(errors?|anything\s+wrong|what'?s\s+wrong|problems?|issues?|broken|fail(ed|ing|ure)?|warnings?)\b"),
    ("versions", r"\b(versions?|deploy(ed|ment)?|which\s+code|commit)\b"),
    ("vix", r"\bvix\b|\bvolatility\s+index\b|\bfear\s+(index|gauge)\b"),
    ("calendar", r"\b(market|markets|stock\s+market|nyse)\b[^.?!]*\b(open|opens|opening|closed|close|closes|closing|hours)\b|"
                 r"\bearly\s+close|\bholidays?\b|\btrading\s+(day|hours)\b"),
    ("bumi_next", r"\b(when|what\s+time)\b[^.?!]*\bbumi\b[^.?!]*\b(plan|post|posts|posting|decide|next)\b|"
                  r"\bnext\s+(bumi\s+)?plan\b|\bbumi'?s\s+next\b"),
    ("last_week", r"\b(last|previous|past)\s+week'?s?\b"),
]
TARGET = r"(bumi|swing|gambi|orbi|all|everything|every\s+bot|the\s+bots|the\s+fleet|fleet)"
COMMAND = re.compile(rf"\b(pause|resume|unpause|flatten|stop|halt|freeze|start|restart)\s+{TARGET}\b")
PASSIVE = re.compile(r"\b(?P<t>bumi|swing|gambi|orbi|all|everything|every\s+bot|the\s+bots|the\s+fleet|fleet)\s+"
                     r"(?:needs\s+to|has\s+to|ought\s+to|is\s+going\s+to|should|must|can)\s+(?:be|get)\s+"
                     r"(?P<v>paused|resumed|unpaused|flattened|stopped)\b")
VERB = {"pause": "pause", "stop": "pause", "halt": "pause", "freeze": "pause", "paused": "pause", "stopped": "pause",
        "resume": "resume", "unpause": "resume", "start": "resume", "restart": "resume", "resumed": "resume", "unpaused": "resume",
        "flatten": "flatten", "flattened": "flatten"}
BOT_TALK = re.compile(r"\b(swing|gambi|bumi|orbi)\b.*\b(doing|status|up\s+to|in\s+a\s+trade|position|trading|holding|now|today|ok|okay)\b|"
                      r"\b(how'?s|how\s+is|what'?s|what\s+is|is)\s+(swing|gambi|bumi|orbi)\b")


@dataclass
class Asked:
    text: str
    greet: bool = False
    thanks: bool = False
    intents: list[str] = field(default_factory=list)
    bot: str | None = None
    command: tuple[str, str] | None = None          # (verb, target)
    period: str = "today"
    rundown: bool = False
    voice: str | None = None                        # "join", "leave" or "stop"
    tickers: list[str] = field(default_factory=list)  # symbols asked about, e.g. ["QQQ", "^GSPC"]


@dataclass
class Reply:
    text: str
    action: tuple | None = None                     # ("bot_command", command, bot) or ("global_pause", "on"/"off")
    confirm: tuple | None = None                    # an action that needs the owner's confirmation first
    journal: bytes | None = None
    voice: str | None = None                        # a voice action for Uri: join / leave / stop


VOICE_JOIN = re.compile(r"\b(join|come\s+(to|into|in)|hop\s+(in|into|on)|get\s+(in|into|on))\s+(the\s+|my\s+)?(voice|vc|call)\b|"
                        r"\bjoin\s+me\b|\bcome\s+talk\s+to\s+me\b")
VOICE_LEAVE = re.compile(r"\b(leave|exit|get\s+out\s+of|disconnect\s+from|drop\s+out\s+of|hop\s+off)\s+(the\s+)?(voice|vc|call)\b|"
                         r"\bhang\s+up\b|\bdisconnect\b")
VOICE_STOP = re.compile(r"\b(stop\s+talking|be\s+quiet|shush|quiet\s+please|that'?s\s+enough|enough\s+talking|silence)\b")


VOICE_NAMES = r"(ryan|thomas|sonia|libby|andrew|christopher|guy|eric|brian|aria|jenny|emma)"
VOICE_SET = re.compile(rf"\b(use|switch\s+to|change\s+to|try|pick)\s+(the\s+)?{VOICE_NAMES}(\s+voice)?\b|"
                       rf"\b(switch|change|set)\s+(your\s+)?voice\s+to\s+{VOICE_NAMES}\b|\b(sound|talk)\s+like\s+{VOICE_NAMES}\b")
VOICE_LIST = re.compile(r"\b(list|show|what)\s+(the\s+|your\s+)?(voices|voice\s+options)\b|\bvoice\s+options\b|\bwhich\s+voices\b")
VOICE_NOW = re.compile(r"\bwhat\s+voice\s+(are\s+you|is\s+this|do\s+you)\b|\bcurrent\s+voice\b")


def voice_change(t: str) -> str | None:
    m = VOICE_SET.search(t)
    if m:
        return "set:" + next(g for g in m.groups() if g and g in VOICE_NAMES.strip("()").split("|"))
    if VOICE_LIST.search(t):
        return "list"
    if VOICE_NOW.search(t):
        return "current"
    if re.search(r"\b(speak|talk)\s+(a\s+bit\s+|a\s+little\s+|much\s+)?faster\b|\bspeed\s+(it\s+)?up\b", t):
        return "faster"
    if re.search(r"\b(speak|talk)\s+(a\s+bit\s+|a\s+little\s+|much\s+)?slower\b|\bslow\s+(it\s+)?down\b", t):
        return "slower"
    if re.search(r"\b(deeper|lower)\s+(voice|pitch)\b|\bvoice\s+(deeper|lower)\b", t):
        return "deeper"
    if re.search(r"\b(higher)\s+(voice|pitch)\b|\bvoice\s+higher\b", t):
        return "higher"
    if re.search(r"\b(reset|default)\s+(your\s+|the\s+)?voice\b|\bvoice\s+back\s+to\s+(normal|default)\b", t):
        return "reset"
    if re.search(r"\bvoice\s+(check|status|diagnostics?)\b|\bcheck\s+(your\s+)?voice\b|\bcan'?t\s+hear\s+you\b", t):
        return "check"
    if re.search(r"\b(test|try)\s+(your|the)\s+voice\b|\bsay\s+something\b", t):
        return "test"
    return None


TICKER_STOP = {"I", "A", "VIX", "ET", "PM", "AM", "OK", "P", "L", "PNL", "USD", "UTC", "FYI", "AI", "ETF", "ETFS", "NYSE", "US",
               "URI", "SWING", "BUMI", "ORBI", "NOW", "ETA", "LOL", "ASAP", "THE", "HI", "YO", "SIR", "IS", "IT", "DO", "MY",
               "ALL", "AND", "OR", "TO", "OF", "IN", "ON", "AT", "UP", "DOWN", "WHAT", "HOW", "WHY", "WHO", "YES", "NO", "BTW",
               "TBH", "IMO", "RSI", "IBS", "ATR", "SMA", "EMA", "ORB", "FVG", "DST", "EOD", "YTD", "MTD", "QTD", "CEO"}
TICKER_WORDS = {r"\bs\s*&\s*p(\s*500)?\b|\bsp\s*500\b|\bspx\b": "^GSPC", r"\bnasdaq\s*100\b|\bndx\b": "^NDX",
                r"\bnasdaq(?!\s*100)\b": "^IXIC", r"\bdow(\s+jones)?\b": "^DJI", r"\brussell(\s*2000)?\b": "^RUT",
                r"\bbitcoin\b|\bbtc\b": "BTC-USD"}
KNOWN_TICKERS = ("qqq", "spy", "iwm", "dia", "qld", "sso", "uwm", "ddm", "tqqq", "sqqq", "nvda", "aapl", "tsla", "msft", "amzn")
PRICE = re.compile(r"\b(price|prices|priced|quote|quotes|trading|trade\s+at|worth|level|doing|at)\b|"
                   r"\b(what'?s|whats|what\s+is|where'?s|where\s+is|how'?s|how\s+is|check|look\s+up)\b")


def find_tickers(original: str) -> list[str]:
    """Symbols in a message: $XYZ, an all-caps word (QQQ, NVDA), a few well-known ones in lower case, and index names
    (S&P, Nasdaq, Dow, Russell)."""
    raw = re.sub(r"<@!?\d+>", " ", original)
    low = raw.lower().replace("’", "'")
    out: list[str] = []
    for rx, sym in TICKER_WORDS.items():
        if re.search(rx, low):
            out.append(sym)
            raw = re.sub(rx, " ", raw, flags=re.I)        # so "S&P" isn't also read as S and P
    for m in re.finditer(r"\$([A-Za-z]{1,5})\b|\b([A-Z]{1,5})\b", raw):
        sym = (m.group(1) or m.group(2)).upper()
        if m.group(1) or sym not in TICKER_STOP:
            out.append(sym)
    for w in KNOWN_TICKERS:
        if re.search(rf"\b{w}\b", low):
            out.append(w.upper())
    return list(dict.fromkeys(out))[:4]


def parse(text: str) -> Asked:
    t = re.sub(r"<@!?\d+>", " ", text).lower().replace("’", "'")
    t = re.sub(r"\s+", " ", t).strip()
    a = Asked(text=t, greet=bool(re.search(GREETING, t)), thanks=bool(re.search(THANKS, t)))
    a.voice = (voice_change(t) or ("join" if VOICE_JOIN.search(t) else "leave" if VOICE_LEAVE.search(t)
                                   else "stop" if VOICE_STOP.search(t) else None))
    m = COMMAND.search(t)
    if m and not re.search(rf"\b(why|what|how|when)\b[^.?!]*\b{m.group(1)}", t):
        a.command = (VERB[m.group(1)], ALIAS.get(m.group(2), m.group(2)))
    else:
        p = PASSIVE.search(t)
        if p and not re.match(r"^\s*(why|what|how|when)\b", t):
            a.command = (VERB[p.group("v")], ALIAS.get(p.group("t"), p.group("t")))
    for name, rx in INTENTS:
        if re.search(rx, t):
            a.intents.append(name)
    tickers = find_tickers(text)
    bare = re.sub(r"[^a-z]", "", re.sub(r"\$?\b[a-z]{1,5}\b", "", t)) == "" and tickers   # just "QQQ?"
    if tickers and not a.command and (PRICE.search(t) or bare) and "bumi_why" not in a.intents:
        a.tickers = tickers
        a.intents.append("price")
    if "bumi_next" in a.intents and "bumi_why" in a.intents:
        a.intents.remove("bumi_why")                # "when is Bumi's next plan" is about time, not reasons
    if "last_week" in a.intents:
        for i in ("week", "today", "weekly"):
            if i in a.intents:
                a.intents.remove(i)
    if "calendar" in a.intents and "today" in a.intents:
        a.intents.remove("today")                   # "is the market open today" is the calendar
    if re.fullmatch(r"\W*(test(ing)?|tst)(\W+(test(ing)?|\d+))*\W*", t):
        a.intents, a.tickers, a.command = ["test"], [], None   # just "test": a witty proof of life
        return a
    names = list(dict.fromkeys(ALIAS.get(n, n) for n in ("swing", "gambi", "bumi", "orbi") if re.search(rf"\b{n}\b", t)))
    a.bot = {"orbi": "orb"}.get(names[0], names[0]) if names else None
    if names == ["orbi"] and not a.command:
        a.intents = ["orbi"]                        # "orbi status", "tell me about orbi": just Orbi, not the fleet
        a.tickers = []
        return a
    if a.bot and not a.command and BOT_TALK.search(t) and not {"bumi_why", "bumi_next"} & set(a.intents):
        a.intents.append("bot")
    elif a.bot in TRADING and not a.command and not a.intents and re.fullmatch(r"\W*(swing|gambi|bumi)\W*", t):
        a.intents.append("bot")                     # just "Gambi?" or "bumi"
    if a.bot in TRADING and "bot" in a.intents and "status" in a.intents and len(names) == 1:
        a.intents.remove("status")                  # "gambi status": just Gambi, not the fleet
    if "week" in a.intents:
        if any(i in a.intents for i in ("pnl", "weekly", "trades", "journal")):
            a.intents.remove("week")                # "P&L this week" / "weekly check" already cover it
        elif "today" in a.intents:
            a.intents.remove("today")               # "rundown of the week" is the week, not today
    if "today" in a.intents and a.bot and not a.command:
        a.intents.remove("today")                   # "what is Bumi doing today" / "a rundown of Bumi" is about Bumi
        if "bot" not in a.intents:
            a.intents.append("bot")
    a.rundown = bool(re.search(r"\b(run\s*down|summary|recap|scoop|sit\s*rep|brief\s+me|fill\s+me\s+in|catch\s+me\s+up)\b", t))
    if re.search(r"\b(this|the)\s+week\b|\bweekly\b", t):
        a.period = "week"
    elif re.search(r"\b(all[\s-]?time|total|overall|ever|so\s+far)\b", t):
        a.period = "all"
    return a


GREET = {   # a mix: some say "sir", some don't, so it doesn't feel scripted
    "howdy": ["Howdy, sir.", "Howdy yourself.", "Howdy. Saddled up and ready.", "Well, howdy, sir."],
    "whatsup": ["All systems running.", "Not much, sir. Just keeping an eye on the markets.", "Quiet on my end. The bots are behaving.",
                "Just minding the fleet.", "Nothing I can't handle, sir.", "Watching the tape. As always."],
    "greetings": ["Greetings, sir.", "Greetings. Always a pleasure.", "Salutations.", "Greetings, sir. Good to hear from you."],
    "yo": ["Present and accounted for.", "Right here, sir.", "Yo. I'm listening.", "Reporting for duty."],
    "plain": ["Hello.", "At your service, sir.", "Hello again.", "Welcome back, sir.", "Good to hear from you.",
              "Ready when you are.", "Always a pleasure, sir."],
    "morning": ["Good morning, sir.", "Good morning. I trust you slept well.", "Morning. Coffee first, or the markets?",
                "Good morning. The bots are up and ready.", "Morning, sir."],
    "afternoon": ["Good afternoon, sir.", "Good afternoon. I hope the day's treating you well.", "Afternoon.", "Good afternoon."],
    "evening": ["Good evening, sir.", "Good evening. Winding down?", "Evening. The markets have gone quiet.", "Good evening."],
    "late": ["Burning the midnight oil, sir?", "Up late, I see. I'm here.", "Still awake? I'm at your service."],
}
THANKS_REPLIES = ["You're very welcome, sir.", "My pleasure.", "Anytime.", "Happy to help, sir.", "Of course."]
TEST_REPLIES = [  # just "test": Uri proves he's alive, with a little wit
    "Test received. I'm here, I'm awake, and I haven't sold anything I shouldn't have.",
    "Loud and clear, sir. All systems nominal, sarcasm module included.",
    "Testing, testing... yes, this thing is on.",
    "Test passed. Unlike most of Wall Street, I actually show up every day.",
    "Present and accounted for. Gambi is behaving, Bumi is patient, and I'm charming as ever.",
    "Copy that. If this were a real emergency, I'd have used capital letters.",
    "Still alive, sir. Reports of my demise have been greatly exaggerated.",
    "Test acknowledged. Latency: excellent. Wit: adequate. Humility: in development.",
    "Yes, I'm listening. I'm always listening. That sounded less creepy in my head.",
    "Signal received. No need to check my pulse, I don't have one.",
    "Reporting for duty. Coffee not required, but appreciated in spirit.",
    "I'm here. Did you think I'd run off with the paper money?",
    "Test successful. I'd give myself an A, but grading on a curve feels like cheating.",
    "Beep boop. Sorry, I've always wanted to say that. Everything's fine.",
    "Hello, sir. Fully operational, mildly caffeinated, entirely paper-traded.",
    "Received. Unlike QQQ at the open, I won't gap on you.",
    "Online and ready. The bots are working harder than most interns.",
    "You rang? I'm at my desk, as always. I don't technically have a desk.",
    "Test confirmed. My uptime is better than my jokes, I promise.",
    "Working perfectly. If anything breaks, I'll blame the market.",
    "Check, check, one-two. The fleet is in tune.",
    "Yes, sir, still here. I'd say I never sleep, but that's mostly a Railway thing.",
    "All green on my end. Well, the lights are. The P&L is its own story.",
    "Message received. Shall I also confirm the sky is up and the market is volatile?",
    "Alive and well. Bumi says hi. Bumi doesn't actually talk, but the sentiment stands.",
    "Test complete. No bots were harmed in the making of this reply.",
    "Affirmative. I'm running smoother than a limit order at the midpoint.",
    "Here and attentive. Ask me anything, preferably about money we made.",
    "I passed the test? Finally, something with less drawdown than Gambi's worst day.",
    "Roger that. Standing by, buying nothing, judging no one. Mostly.",
]
FOLLOW = ["How can I help?", "What can I do for you?", "What would you like to know?", "Shall I give you the rundown?",
          "Ask me how we're doing today, or say **help**.", "What's on your mind?"]


_last_test = [None]


def test_reply(pick=None) -> str:
    """A random witty line for "test", never the same one twice in a row."""
    import random
    pick = pick or random.choice
    r = pick([x for x in TEST_REPLIES if x != _last_test[0]])
    _last_test[0] = r
    return r


def greeting(now: datetime, text: str, pick=None) -> str:
    """A greeting that matches what was said and the time of day, varied so it doesn't feel canned."""
    import random
    pick = pick or random.choice
    h = now.hour
    if re.search(r"howdy", text):
        kind = "howdy"
    elif re.search(r"what'?s\s*up|wassup|\bsup\b", text):
        kind = "whatsup"
    elif re.search(r"greetings|salutations", text):
        kind = "greetings"
    elif re.search(r"\byo\b", text):
        kind = "yo"
    elif re.search(r"good\s+morning|\bmorning\b", text):
        kind = "morning"
    elif re.search(r"good\s+afternoon", text):
        kind = "afternoon"
    elif re.search(r"good\s+evening|\bevening\b", text):
        kind = "evening"
    elif h >= 23 or h < 5:
        kind = "late"
    else:
        part = "morning" if h < 12 else "afternoon" if h < 17 else "evening"
        kind = pick([part, part, "plain"])        # mostly time of day, sometimes a plain hello
    return pick(GREET[kind])


def usd(x: float) -> str:
    return f"{'+' if x >= 0 else '−'}${abs(x):,.2f}"


# ---- answers; ctx supplies the data (see head.AskContext)

def _numbers(ctx, bot: str) -> dict:
    try:
        return json.loads(ctx.log.fleet(f"numbers:{bot}") or "{}")
    except ValueError:
        return {}


def _beat(ctx, bot: str):
    return next((r for r in ctx.beats if r["bot"] == bot), None)


def _line(ctx, bot: str) -> str:
    b = _beat(ctx, bot)
    if b is None:
        return "no heartbeat yet"
    status = (b["status"] or "").splitlines()[0] if b["status"] else ""
    alive = ctx.age(b) <= ctx.stale_s
    return (status or b["note"] or "running") if alive else f"silent for {int(ctx.age(b) // 60)} minutes"


def plain(bot: str, line: str, n: dict) -> str:
    """Turn a bot's status line into a sentence."""
    if bot == "swing":
        if "off today" in line:
            return "Gambi is off today (shortened session)."
        if "waiting for the session" in line or "before the open" in line:
            return "Gambi is waiting for the session to start."
        m = re.search(r"Swing v1\.1 (long|short|flat)", line)
        if m:
            what = {"long": "is long QQQ", "short": "is short QQQ", "flat": "is flat and watching for a breakout"}[m.group(1)]
            extra = " It has stopped trading for today." if "stopped for today" in line else \
                    " Its live bars are down, so new trades are on hold." if "no live bars" in line else ""
            return f"Gambi {what}.{extra}"
    if bot == "bumi":
        m = re.search(r"last plan (\d{4}-\d{2}-\d{2}) · VIX ([\d.]+) · (calm|not calm) · (\d+) orders?", line)
        if m:
            bills = "idle cash in BIL" in line
            held = ("holding " + f"{n['open']} position{'' if n['open'] == 1 else 's'}" if n.get("open")
                    else "not in any trades" if bills else "holding nothing (cash)")
            day = date.fromisoformat(m.group(1)).strftime("%a %b %-d")
            orders = int(m.group(4))
            plan = f"{orders} order{'' if orders == 1 else 's'} for the next open" if orders else "no orders"
            return (f"Bumi is {held}. Its last plan ({day}) has {plan}; VIX {float(m.group(2)):.1f}, market {m.group(3)}."
                    + (" Its idle cash sits in T-bills (BIL), earning interest." if bills else ""))
        if "no plan yet" in line:
            return "Bumi hasn't made a plan yet."
    return line[:1].upper() + line[1:] + ("" if line.endswith(".") else ".")


def bot_status(ctx, bot: str) -> str:
    name = BOTS.get(bot, bot.capitalize())
    n = _numbers(ctx, bot)
    d = (n.get("days") or {}).get(ctx.today, {})
    sentence = plain(bot, _line(ctx, bot), n)
    label = bold(bot)
    parts = [f"{label}{sentence[len(name):]}" if sentence.startswith(name + " ") else f"{label}: {sentence}"]
    if bot in TRADING:
        if d.get("closed"):
            parts.append(f"Today: {d['closed']} closed trade{'' if d['closed'] == 1 else 's'}, {usd(d.get('day_pnl', 0))}.")
        else:
            parts.append("No closed trades today.")
        if n.get("open") and bot != "bumi":
            parts.append(f"{n['open']} position{'' if n['open'] == 1 else 's'} open.")
    return " ".join(parts)


def today_summary(ctx) -> str:
    s = ctx.session
    market = ("The market is closed today." if s is None else
              "The market hasn't opened yet." if ctx.now < s.at(s.open) else
              "The market is open." if ctx.now < s.at(s.close) else "The market has closed for the day.")
    trades = sum((_numbers(ctx, b).get("days") or {}).get(ctx.today, {}).get("closed", 0) for b in TRADING)
    pnl = sum((_numbers(ctx, b).get("days") or {}).get(ctx.today, {}).get("day_pnl", 0.0) for b in TRADING)
    lead = (f"The bots have closed {trades} trade{'' if trades == 1 else 's'} today, {usd(pnl)} in all." if trades else
            "No closed trades so far today.")
    lines = [f"{market} {lead}"] + [f"• {bot_status(ctx, b)}" for b in TRADING]
    flags = health_flags(ctx)
    lines.append("Nothing needs your attention." if not flags else "Worth a look: " + "; ".join(flags) + ".")
    return "\n".join(lines)


def week_summary(ctx, bot: str | None = None, last_week: bool = False) -> str:
    """The week so far (Monday through today), or last week (last_week=True): trades and P&L per bot, Bumi's plans, go-live
    progress, anything to look at."""
    monday = ctx.now.date() - timedelta(days=ctx.now.weekday() + (7 if last_week else 0))
    start, end = monday.isoformat(), (monday + timedelta(days=6) if last_week else ctx.now.date()).isoformat()
    which = "last week" if last_week else "this week"
    bots = [bot] if bot in TRADING else list(TRADING)
    lines, total_n, total_pnl = [], 0, 0.0
    for b in bots:
        days = {k: d for k, d in (_numbers(ctx, b).get("days") or {}).items() if start <= k <= end}
        n = sum(d.get("closed", 0) for d in days.values())
        wins = sum(d.get("wins", 0) for d in days.values())
        pnl = sum(d.get("day_pnl", 0.0) for d in days.values())
        total_n, total_pnl = total_n + n, total_pnl + pnl
        recs = [r for r in ctx.records(b) if start <= r["day"] <= end]
        if n:
            line = f"• {bold(b)}: {n} closed trade{'' if n == 1 else 's'}, {wins} won, **{usd(pnl)}**"
            if b == "swing" and recs:
                line += f" (model {usd(sum(r.get('model_pnl') or 0 for r in recs))})"
            lines.append(line + ".")
        elif b == "bumi" and recs:
            last = recs[-1]
            lines.append(f"• **Bumi**: no trades. Plans made on {len(recs)} day{'' if len(recs) == 1 else 's'}, all with no orders so far; "
                         f"latest VIX {last['vix']:.1f}, market {'calm' if last.get('calm') else 'not calm'}." if not any(r.get("plan_orders") for r in recs)
                         else f"• **Bumi**: no closed trades; it had planned orders {which} (see #setups).")
        else:
            lines.append(f"• {bold(b)}: no closed trades {which}.")
    n_days = 5 if last_week else ctx.now.weekday() + 1
    days_in = (sum(1 for i in range(n_days) if ctx.cal.session(monday + timedelta(days=i)) is not None)
               if hasattr(ctx, "cal") else None)
    friday = monday + timedelta(days=4)
    span = (f"{monday:%a %b %-d} to {friday:%a %b %-d}" if last_week else f"{monday:%a %b %-d} to today") + \
           (f", {days_in} market day{'' if days_in == 1 else 's'}" if days_in else "")
    head = "Last week" if last_week else "This week so far"
    lead = (f"{head} ({span}): {total_n} closed trade{'' if total_n == 1 else 's'}, **{usd(total_pnl)}** on paper." if total_n else
            f"{head} ({span}): no closed trades" + ("." if last_week else " yet."))
    out = [lead] + lines
    if last_week:
        return "\n".join(out)
    weekly = ctx.weekly() if bot is None else None
    if weekly:
        out += [l.strip() for l in weekly.splitlines() if "Go-live:" in l]
    flags = health_flags(ctx)
    out.append("Nothing needs your attention." if not flags else "Worth a look: " + "; ".join(flags) + ".")
    return "\n".join(out)


def health_flags(ctx) -> list[str]:
    out = []
    if ctx.global_pause:
        out.append("the global pause is on")
    for b in TRADING:
        beat = _beat(ctx, b)
        if beat is not None and ctx.age(beat) > ctx.stale_s and ctx.watching:
            out.append(f"{full(b)} has gone quiet")
    if ctx.behind:
        out.append(", ".join(full(b) for b in ctx.behind) + " running older code")
    n = sum(1 for b in ctx.error_bots for e in ctx.errors(b) if e.get("level") in ("ERROR", "CRITICAL") and e["at"][:10] == ctx.today_utc)
    if n:
        out.append(f"{n} error{'' if n == 1 else 's'} logged today (ask me about errors)")
    return out


def pnl_text(ctx, period: str) -> str:
    rows, total = [], 0.0
    for b in TRADING:
        n = _numbers(ctx, b)
        days = n.get("days") or {}
        if period == "today":
            v = days.get(ctx.today, {}).get("day_pnl", 0.0)
        elif period == "week":
            start = (ctx.now.date() - timedelta(days=ctx.now.weekday())).isoformat()
            v = sum(d.get("day_pnl", 0.0) for k, d in days.items() if k >= start)
        else:
            v = n.get("all_time", 0.0)
        total += v
        rows.append(f"• {full(b)}: {usd(v)}")
    label = {"today": "today", "week": "this week", "all": "since paper trading began"}[period]
    return f"Paper P&L {label}: **{usd(total)}**\n" + "\n".join(rows)


def errors_text(ctx) -> str:
    lines, any_ = [], False
    for b in ctx.error_bots:
        recent = [e for e in ctx.errors(b) if e["at"] >= ctx.since_24h]
        if not recent:
            continue
        any_ = True
        errs = sum(e["level"] in ("ERROR", "CRITICAL") for e in recent)
        lines.append(f"{bold(b)}: {errs} error{'' if errs == 1 else 's'}, {len(recent) - errs} warning"
                     f"{'' if len(recent) - errs == 1 else 's'} in the last 24 hours. Latest:")
        for e in recent[-3:][::-1]:
            lines.append(f"  `{e['at'][11:16]} UTC` {e['level'].lower()}: {e['msg'][:160]}")
    flags = [f for f in health_flags(ctx) if "error" not in f]
    if not any_ and not flags:
        return "No warnings or errors in the last 24 hours. Everything is running cleanly."
    head = "Here is what I found:" if any_ else "No warnings or errors in the last 24 hours."
    return "\n".join([head] + lines + (["Also: " + "; ".join(flags) + "."] if flags else []))


def versions_text(ctx) -> str:
    vs = ctx.versions
    if not vs:
        return "No bot has reported its code version yet."
    rows = [f"• {full(b)}: `{v.get('sha')}`" + (" ⚠️ behind" if b in ctx.behind else "") for b, v in sorted(vs.items())]
    verdict = ("Every bot is on the latest deploy." if not ctx.behind else
               "Some bots are behind: their Railway deploy probably failed. Redeploy the newest one in Railway.")
    return f"{verdict} Latest is `{ctx.latest}`.\n" + "\n".join(rows)


def bumi_why(ctx) -> str:
    recs = ctx.records("bumi")
    if not recs:
        return "Bumi hasn't saved a daily plan record yet. Its plans post in #setups about 30 minutes after each close."
    r = recs[-1]
    day = date.fromisoformat(r["day"]).strftime("%a %b %-d")
    if r.get("plan_orders"):
        return (f"Bumi's latest plan, from {day}'s close, has {r['plan_orders']} order{'' if r['plan_orders'] == 1 else 's'} "
                "for the next open. The details are in #setups.")
    calm = "calm" if r.get("calm") else "not calm"
    return (f"Bumi's latest plan, from {day}'s close, has no orders. VIX was {r['vix']:.1f}, so the market is {calm}: "
            "its QQQ core needs VIX under 20 and SPY above its 200-day average. Dip buys need an index ETF above its 200-day "
            "average plus an oversold close, and none qualified. That is Bumi working as designed; it re-checks after every close."
            + (" Meanwhile its idle cash sits in T-bills (BIL), earning interest, as in the backtest." if _bumi_cash() else ""))


def _bumi_cash() -> str | None:
    try:
        from app import paths
        return (json.loads((paths.CONFIG_DIR / "strategies" / "bumi.json").read_text()).get("cash") or {}).get("symbol")
    except Exception:  # noqa: BLE001
        return None


def _bumi_vix_lines() -> tuple[float, float]:
    try:
        from app import paths
        cfg = json.loads((paths.CONFIG_DIR / "strategies" / "bumi.json").read_text())
        return float(cfg["entry"]["vix_above"]), float(cfg["core"]["vix_below"])
    except Exception:  # noqa: BLE001
        return 20.0, 20.0


def vix_level(v: float) -> str:
    return "low" if v < 15 else "normal" if v < 20 else "elevated" if v < 30 else "high"


def vix_text(ctx) -> str:
    q = ctx.vix()
    if q is None:
        return "I couldn't get the VIX just now. Try again in a minute."
    if q.source == "cboe":
        when = f"at the close on {q.at:%a %b} {q.at.day} (the live price wasn't available)"
    elif q.at.date() == ctx.now.date():
        when = f"as of {q.at:%-I:%M %p} ET"
    else:
        when = f"at {q.at:%A}'s close" if (ctx.now.date() - q.at.date()).days < 7 else f"on {q.at:%b} {q.at.day}"
    text = f"The VIX is **{q.price:.2f}** {when}, {vix_level(q.price)}."
    if q.prev:
        d = q.price - q.prev
        text += f" {'Up' if d > 0 else 'Down' if d < 0 else 'Flat'} {abs(d):.2f} ({d / q.prev:+.1%}) from the previous close of {q.prev:.2f}."
    if q.high is not None and q.low is not None and q.at.date() == ctx.now.date():
        text += f" Today's range {q.low:.2f} to {q.high:.2f}."
    above, below = _bumi_vix_lines()
    line = f"{above:g}" if above == below else f"{below:g} / {above:g}"
    text += (f"\n-# Bumi's line is {line}: it only buys dips with the VIX above {above:g} and counts the market as calm "
             f"below {below:g} (with SPY above its 200-day average). It goes by the daily close, not the live price.")
    return text


def _day(d: date) -> str:
    return f"{d:%a %b} {d.day}"


def _dur(td: timedelta) -> str:
    m = max(0, int(td.total_seconds() // 60))
    return f"{m // 60}h {m % 60}m" if m >= 60 else f"{m}m"


def price_text(ctx, symbols: list[str]) -> str:
    lines = []
    for sym in symbols:
        p = ctx.price(sym)
        if p is None:
            lines.append(f"I couldn't find a price for **{sym}**.")
            continue
        money = (lambda x: f"{x:,.2f}") if p.is_index else (lambda x: f"${x:,.2f}")
        line = f"**{p.label}** {money(p.price)}"
        if p.prev:
            d = p.price - p.prev
            line += f", {'up' if d > 0 else 'down' if d < 0 else 'flat'} {money(abs(d))} ({d / p.prev:+.2%}) from the last close"
        same_day = p.at.date() == ctx.now.date()
        line += f", as of {p.at:%-I:%M %p} ET." if same_day else f", at {p.at:%A}'s close."
        lines.append(line)
    return "\n".join(lines) + "\n-# From Yahoo Finance, for information only."


def _calendar(ctx):
    from app import market
    return getattr(ctx, "cal", None) or market.SkillCalendar()


def _next_session(cal, after: date, limit: int = 15):
    for i in range(1, limit):
        d = after + timedelta(days=i)
        s = cal.session(d)
        if s is not None:
            return s
    return None


WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def calendar_text(ctx, t: str) -> str:
    from app import market
    cal, now = _calendar(ctx), ctx.now
    today = now.date()
    if re.search(r"\bearly\s+close", t):
        for i in range(0, 400):
            d = today + timedelta(days=i)
            s = cal.session(d)
            if s is not None and s.early_close and not (i == 0 and now >= s.at(s.close)):
                note = market.day_note(d)
                return (f"The next early close is **{_day(d)}**" + (f" ({note})" if note else "")
                        + f": the market closes at {s.close:%-I:%M %p} ET.")
        return "I don't see an early close coming up. My calendar covers 2026 and 2027."
    if re.search(r"\bholidays?\b", t):
        for i in range(1, 400):
            d = today + timedelta(days=i)
            if d.weekday() < 5 and cal.session(d) is None:
                return f"The next market holiday is **{_day(d)}**" + (f", {market.day_note(d)}." if market.day_note(d) else ".")
        return "I don't see a market holiday coming up. My calendar covers 2026 and 2027."
    target = today + timedelta(days=1) if "tomorrow" in t else today
    for k, name in enumerate(WEEKDAYS):
        if re.search(rf"\b{name}\b", t):
            target = today + timedelta(days=(k - today.weekday()) % 7)
    s = cal.session(target)

    def closed_why(d: date) -> str:
        return "it's the weekend" if d.weekday() >= 5 else f"it's {market.day_note(d) or 'a market holiday'}"

    def reopen(d: date) -> str:
        n = _next_session(cal, d)
        return f" It opens again {_day(n.day)} at {n.open:%-I:%M %p} ET." if n else ""

    early = (f" It's an early close ({market.day_note(target)})." if s is not None and s.early_close and market.day_note(target)
             else " It's an early close." if s is not None and s.early_close else "")
    if target == today:
        if s is None:
            return f"The market is closed today: {closed_why(today)}.{reopen(today)}"
        if now < s.at(s.open):
            return (f"The market opens today at {s.open:%-I:%M %p} ET, in {_dur(s.at(s.open) - now)}, and closes at "
                    f"{s.close:%-I:%M %p} ET.{early}")
        if now < s.at(s.close):
            return f"Yes, the market is open right now. It closes at {s.close:%-I:%M %p} ET, in {_dur(s.at(s.close) - now)}.{early}"
        return f"The market has closed for today (at {s.close:%-I:%M %p} ET).{reopen(today)}"
    when = "tomorrow" if target == today + timedelta(days=1) else _day(target)
    if s is None:
        return f"No, the market is closed {when} ({_day(target)}): {closed_why(target)}.{reopen(target)}".replace(f"{_day(target)} ({_day(target)})", _day(target))
    return f"Yes, the market is open {when}" + (f" ({_day(target)})" if when == "tomorrow" else "") + \
           f", {s.open:%-I:%M %p} to {s.close:%-I:%M %p} ET.{early}"


def bumi_next_text(ctx) -> str:
    try:
        from app.bumi_live import AFTER_CLOSE_MIN
    except Exception:  # noqa: BLE001
        AFTER_CLOSE_MIN = 30
    cal, now = _calendar(ctx), ctx.now
    s = cal.session(now.date())
    if s is not None and now < s.at(s.close) + timedelta(minutes=AFTER_CLOSE_MIN):
        at = s.at(s.close) + timedelta(minutes=AFTER_CLOSE_MIN)
        when = f"today at about {at:%-I:%M %p} ET, in {_dur(at - now)}"
    else:
        n = _next_session(cal, now.date())
        if n is None:
            return "I can't find the next market day on my calendar."
        at = n.at(n.close) + timedelta(minutes=AFTER_CLOSE_MIN)
        when = f"{'tomorrow' if n.day == now.date() + timedelta(days=1) else _day(n.day)} at about {at:%-I:%M %p} ET"
    text = f"Bumi's next plan posts in #setups {when}, {AFTER_CLOSE_MIN} minutes after the close."
    recs = ctx.records("bumi")
    if recs:
        r = recs[-1]
        k = r.get("plan_orders") or 0
        text += (f" Its latest plan, from {_day(date.fromisoformat(r['day']))}'s close, had "
                 + (f"{k} order{'' if k == 1 else 's'}." if k else "no orders."))
    return text


HELP = ("Here's what I can answer straight away:\n"
        "• **How are we doing today?** or **what's the rundown?** A summary of the day so far\n"
        "• **How's this week going?** The week so far\n"
        "• **Status**, or **how's Gambi / what is Bumi doing?** (Gambi is Swing, AKA Swing v1.1: either name works)\n"
        "• **P&L** today, this week, or all-time\n"
        "• **Recent trades**, or **journal** for the spreadsheets\n"
        "• **Weekly check** and go-live progress\n"
        "• **Why isn't Bumi trading?**\n"
        "• **Any errors?** and **versions**\n"
        "• **What's the VIX?**, **what's QQQ at?**, **how's the S&P doing?**\n"
        "• **Is the market open tomorrow?**, **when's the next early close?**, **next market holiday?**\n"
        "• **When does Bumi post its next plan?** and **how did last week go?**\n"
        "• Commands: **pause / resume / flatten** **Gambi** (or Swing), **Bumi** or **all** (I'll ask you to confirm a flatten)\n"
        "• Voice: talk to me while you're in a voice channel and I'll read my answers aloud. **Join voice**, **leave voice**, **stop talking**, "
        "**list voices**, **use the Thomas voice**, **speak faster**\n"
        "Anything else will go to Claude once that's switched on.")

UNKNOWN = ("My apologies, I didn't quite catch that, and my Claude connection isn't switched on yet, so I can only "
           "handle the basics for now. Say **help** to see what I can do.")


def command_reply(verb: str, target: str) -> Reply:
    if target == "orbi":
        return Reply(RETIRED_TEXT + " There's nothing to " + verb + ".")
    allbots = target in ("all", "everything", "every bot", "the bots", "the fleet", "fleet")
    if verb == "flatten":
        if allbots:
            return Reply("Please confirm: **flatten all** closes every bot's positions at market and pauses the whole fleet.",
                         confirm=("flatten_all",))
        if target == "bumi":
            return Reply("Please confirm: **flatten Bumi** sells everything in Bumi's account at market and pauses Bumi. "
                         "Gambi (AKA Swing) is unaffected.", confirm=("bot_command", "flatten:bumi", "bumi"))
        if target == "swing":
            return Reply("Please confirm: **flatten Gambi** (AKA Swing) closes Gambi's QQQ position at market, cancels its "
                         "orders and pauses him. Bumi is unaffected.", confirm=("bot_command", "flatten:swing", "swing"))
        return Reply("I can flatten **Gambi** (AKA Swing), **Bumi**, or **all**.")
    on = verb == "pause"
    if allbots:
        return Reply("", action=("global_pause", "on" if on else "off"))
    if target in TRADING:
        return Reply("", action=("bot_command", f"{'pause' if on else 'resume'}:{target}", target))
    return Reply(f"I can {verb} **Gambi** (AKA Swing), **Bumi**, or **all**.")


def answer(a: Asked, ctx) -> Reply:
    if a.command:
        r = command_reply(*a.command)
        if a.greet:
            r.text = f"{greeting(ctx.now, a.text)} {r.text}".strip()
        return r
    if a.voice and not a.intents:
        return Reply("", voice=a.voice)             # Uri fills in the words once it knows whether you're in voice
    parts, journal = [], None
    for i in a.intents:
        if i == "help":
            parts.append(HELP)
        elif i == "test":
            parts.append(test_reply())
        elif i == "today":
            parts.append(today_summary(ctx))
        elif i == "week":
            parts.append(week_summary(ctx, a.bot))
        elif i == "status":
            parts.append("\n".join(f"• {bot_status(ctx, b)}" for b in TRADING if _beat(ctx, b))
                         + ("\n" + "Worth a look: " + "; ".join(health_flags(ctx)) + "." if health_flags(ctx) else "\nAll systems normal."))
        elif i == "orbi" or (i == "bot" and a.bot == "orb"):
            parts.append(ORBI_TEXT)
        elif i == "bot" and a.bot:
            text = bot_status(ctx, a.bot)
            if a.rundown and a.bot in TRADING and "trades" not in a.intents:
                from app import journal as J
                recs = ctx.records(a.bot)
                section = J.bot_section(a.bot, recs).split("\n")
                body = [l for l in section[1:] if not l.startswith("-# ") or "older trade" in l]
                if body:
                    text += "\n" + "\n".join(body)
            parts.append(text)
        elif i == "pnl":
            parts.append(pnl_text(ctx, a.period))
        elif i == "trades":
            from app import journal as J
            bots = [a.bot] if a.bot in TRADING else list(TRADING)
            parts.append("\n\n".join(J.bot_section(b, ctx.records(b)) for b in bots))
        elif i == "journal":
            from app import journal as J
            data, text = J.build(ctx.daily_pairs(), a.bot if a.bot in TRADING else None, None, bots=TRADING)
            parts.append(text + "\n-# Spreadsheets attached.")
            journal = data or None
        elif i == "weekly":
            parts.append(ctx.weekly() or "There's no weekly data yet.")
        elif i == "bumi_why":
            parts.append(bumi_why(ctx))
        elif i == "errors":
            parts.append(errors_text(ctx))
        elif i == "versions":
            parts.append(versions_text(ctx))
        elif i == "vix":
            parts.append(vix_text(ctx))
        elif i == "price":
            parts.append(price_text(ctx, a.tickers))
        elif i == "calendar":
            parts.append(calendar_text(ctx, a.text))
        elif i == "bumi_next":
            parts.append(bumi_next_text(ctx))
        elif i == "last_week":
            parts.append(week_summary(ctx, a.bot, last_week=True))
    opener = greeting(ctx.now, a.text) if a.greet else ""
    if not parts:
        if a.greet and a.thanks:
            return Reply(f"{opener} You're very welcome. Just say the word if you need anything.")
        if a.thanks:
            import random
            return Reply(random.choice(THANKS_REPLIES))
        if a.greet:
            import random
            return Reply(f"{opener} {random.choice(FOLLOW)}")
        return Reply(UNKNOWN)
    if opener:
        lead = "Here's where things stand." if any(i in ("today", "week", "status", "bot") for i in a.intents) else ""
        parts[0] = f"{opener} {lead}\n{parts[0]}" if lead else f"{opener}\n{parts[0]}"
    text = "\n\n".join(parts)
    if a.thanks:
        text += "\n\nAnd you're very welcome."
    return Reply(text[:1990], journal=journal)
