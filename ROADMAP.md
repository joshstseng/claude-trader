# claude-trader Roadmap

**Goal:** a fleet of trading bots that trade by themselves, safely, first on paper and then with real money.

**How:** a Python app (`app/`) on Railway. Each bot is its own Railway service with its own Discord bot and its own
Alpaca account; all of them share one Postgres database.

| Bot | What it does | Status |
|---|---|---|
| **Swing v1.1** | QQQ intraday noise-band breakout, long or short, checked every 30 minutes, flat by the close, 15-minute FVG exit | Paper since 2026-11-22 |
| **Bumi** | Defensive dip buys in 2x index ETFs, plus a 50% QQQ core while the market is calm; idle cash in T-bills (BIL). Holds for days | Paper since 2026-11-20 |
| **Uri** | The head bot: watchdog, daily summary, weekly check, emergency controls, and answers questions in Discord | Live |

The bots trade autonomously by their rules. The only human (or Uri) decisions are emergency stops: pause, resume or
flatten one bot or all of them. Claude builds and tunes the app; it never places orders.

---

## Overview

```
DONE                                 NOW                                    NEXT                 LATER
Steps 1a–2b                     ──►  Step 3            Step 4          ──►  Step 5          ──►  Step 5b
Orbi (first bot), backtests,         Ask Uri           Hands-off            Real money:          Uri as money
the fleet: Uri, shared DB,           (questions in     on paper             Bumi first,          manager (when
Swing and Bumi on paper              Discord)          (Swing + Bumi)       tiny size            Swing goes live
                                                                                                 on futures)
```

| Step | Name | Status |
|---|---|---|
| 1a–2 | Orbi: alerts, paper orders, backtests | ✅ Done · Orbi retired 2026-12-01 (no edge after costs) |
| 2b | Bot fleet: shared database, Uri, one service per bot | ✅ Done · Swing and Bumi trade on it |
| 3 | Ask Uri: plain-language questions in Discord | ✅ Free answers, commands, error capture and voice are live · Claude fallback optional, not planned |
| 4 | Hands-off on paper (Swing + Bumi) | 🟨 Running since Nov 20–22 · gate below |
| 5 | Hands-off with real money | ⬜ Bumi first, after Step 4's gate |
| 5b | Uri as the money manager | ⬜ When Swing goes live on futures |

Status key: ⬜ Not started · 🟨 In progress · ✅ Done

---

## Rules that apply to every step

- **Paper only is enforced in code** until Step 5. A bot refuses to start against a live account unless every live
  switch is set on purpose (Bumi: `BUMI_MODE=live`, `ALPACA_PAPER=false` and `BUMI_LIVE_CONFIRM=real-money`).
- **Every bot is safe on its own.** Swing keeps a resting emergency stop at Alpaca, a daily loss limit, a position cap, a
  backup close-out before the bell, and closes itself if its data feed drops or freezes. Bumi checks its stops after
  the close and alerts on a bad day or a deep drawdown. Neither needs Uri to stay safe.
- **Emergency stops only.** You (or Uri, on your command) can pause, resume or flatten Swing, Bumi or all bots. Nothing
  else needs a human in the loop.
- **Keys stay in `.env` or Railway Variables**, never in chat or commits.
- **Nothing moves to the next step until its gate is passed.**

---

## Done: Steps 1a–2b (Orbi and the fleet)

Orbi, the ORB bot (opening-range breakouts in US stocks), was the first bot. It built the foundations the fleet still
uses: Railway hosting, Discord channels and cards, the paper account guard, repeatable backtests posted to `#backtests`,
the shared Postgres database, and Uri. Its baseline backtest lost money after costs (−0.038R a trade), so it was
**retired on 2026-12-01**: its Railway service and its code are gone (git history keeps the code); its Discord bot
stays in the server, offline; its trades stay in the database.

Plans, for the record: [step 1a](plans/step-1a-orb-alerts.md) · [step 1b](plans/step-1b-paper-orders.md) ·
[1b.9 live trades](plans/step-1b9-live-trades.md) · [step 2 backtest](plans/step-2-orb-backtest.md) ·
[step 2b fleet](plans/step-2b-bot-fleet.md)

**Research since, shelved (no edge after costs):** Brix / Break and Retest, the wheel, VWAP/EMA scalps, Asia-session
forex and gold, Swing on forex. Reports in `plans/`. The one robust edge found is Swing's Nasdaq breakout during US hours.

---

## Step 3: Ask Uri (plain-language questions in Discord)

**What:** talk to Uri by DM, @mention or in `#uri`, by text or voice. No trade filter (dropped 2026-11-28).

**Stages:**
1. **Free answers** ✅ How the bots are doing today or this week, last week, status, P&L, recent trades, the journal,
   the weekly check, why Bumi isn't trading and when its next plan posts, errors, versions, the VIX, prices (QQQ,
   S&P, Nasdaq…), the market calendar (open tomorrow? next early close or holiday?). Commands with confirmation: pause,
   resume or flatten Swing, Bumi or all. Voice: Uri reads replies aloud in a voice channel.
2. **Error capture** ✅ Each bot saves its recent warnings and errors to the shared database, so Uri can answer "any
   errors?" with the real text.
3. **Claude fallback** (optional, not planned; 2026-12-02) Questions Uri can't answer for free would go to Claude.
   Only worth building if you keep asking Uri things it can't answer; a question that comes up often is better as a
   free rule-based answer. Needs an Anthropic API key in Railway.
4. **Later, maybe: hand off to Claude Code** for a fix, which still gets tested and deployed through Claude Code.

**Guardrails:** read-only except the emergency commands, which always ask you to confirm first; only you can ask; keys
are never sent to Claude.

---

## Step 4: Hands-off on paper (Swing + Bumi)

**What:** both bots trade by themselves on paper while Uri watches. Discord is a feed of what happened.

**In place:** each bot's safety nets, Uri's watchdog and deploy check, the daily summary, the weekly paper-vs-model check
(Fridays, 5 PM ET), `/journal` exports, per-bot and fleet-wide pause / resume / flatten.

**Still to build:**
- **Fleet-wide daily loss limit:** one combined limit that pauses both bots when it's hit
- **Bumi clean start:** a command that resets Bumi's records so the live account starts fresh
- **Live-switch rehearsal:** a checklist and dry run of exactly how Bumi flips to live, and how to undo it (margin
  account for same-open T-bill sales, leveraged-ETF permission; see plans/bumi-live.md)
- **Backups:** confirm Railway's database backups, or have Uri save a weekly journal export

**Gate (proposed):**
- **Bumi (set 2026-12-01):** at least 2 real paper trades, or paper trading through November and December 2026,
  whichever comes first, so it could go live in **January 2027**. Its fills stay close to the model in the weekly
  check, with no runaway bugs and no manual fixes
- **Swing:** its weekly check stays close to the model, and its safety nets have each been seen working (or tested)
- Uri's weekly check shows the go-live progress

---

## Step 5: Hands-off with real money

**What:** the live account with small size, a hard daily loss limit and a kill switch. Size grows only while live
matches paper and the backtest.

**Bumi + Swing live setup (chosen 2026-11-25):** two accounts sized off one total. Bumi on an Alpaca account with about
75% of the money; Swing v1.1 on MNQ futures at a futures broker with about 25% as margin, sized off the full total.
**Bumi goes live first**, at about 25% of its size. Swing follows once a funded futures account (about $100k for MNQ,
or $25k+ to run it on QQQ at Alpaca) and its risk pack (resting stop, daily loss limit, contract cap, hard flatten,
disconnect rule) are ready.

**Split plan (decided 2026-12-01):** start at **75/25**. Move later to **50/50 with Swing sized off 1.5x the total**
(about 2x total exposure at most; backtest 2020 to Oct 2026: same 20.1%/yr as 75/25, worst drop −10.9% vs −14.2%;
`app/research/swing/x96_split_v11.py`). Move in steps (75/25 → 60/40 → 50/50) and only when:
1. Swing has 3–6 months live on real futures
2. its live results match the backtest: average result per trade, win rate, slippage near 1 tick a side, drawdown
   within the backtest's worst
3. it has been through a choppy or falling stretch, and its safety nets have each worked
4. its daily results still don't move with Bumi's (backtest correlation −0.11)

### Step 5b: Uri as the money manager (build when Swing goes live on futures; remind the user then)
Added to Uri, not a new bot:
1. **Rebalance advisor:** at each month end, post how much to move between the Alpaca and futures accounts to restore 75/25; alert early if Swing's margin runs low or the split drifts more than about 10 points. **You move the money yourself;** Uri then confirms both accounts see it.
2. **Broker and API health:** check both brokers' APIs, market data and account status during market hours; alert on outages, stuck orders, position mismatches or a quiet bot.
3. **Money view:** combined P&L daily, weekly and monthly; each bot's drawdown vs its backtest worst; a weekly "still matching the backtest?" report.
4. **Combined risk:** a fleet-wide daily loss limit that pauses both bots.

---

## Decisions log

| Date | Decision |
|---|---|
| 2026-11-17 | Vendored `day-trader-skill` into this repo; skills also installed to `~/.claude/skills/` (Uri still uses its NYSE calendar) |
| 2026-11-17 | Python app runs the bots on a schedule; Claude is not in the loop that places orders |
| 2026-11-17 | Broker: **Alpaca** (paper first) · Notifications: **Discord** · Hosting: **Railway** (not the Mac) |
| 2026-11-17 | First strategy is the **ORB bot** (Orbi). Everything is tagged with a strategy id so more bots can be added |
| 2026-11-17 | Backtests are repeatable and compared; every run keeps its settings and code version |
| 2026-11-18 | **Bot fleet** (Step 2b): one bot per strategy, each with its own Discord bot and Alpaca paper account, plus a head bot and a shared Postgres database. Every trading bot stays safe on its own |
| 2026-11-18 | Live trade cards in `#live-trades`, closed trades in `#closed-trades` with an @mention until the daily summary |
| 2026-11-19 | **Head bot (Uri):** same code with `BOT_ROLE=head`, its own Discord bot, no broker keys. Watchdog, the only poster in `#daily-summary`, `/status`, `/pause-all`, `/resume-all`, `/flatten-all` |
| 2026-11-20 | Mr. S / Break and Retest (Brix, `bar`) researched on NQ; **shelved** (about break-even after costs) |
| 2026-11-20 | **Bumi** (Defensive dips + 50% QQQ core) starts on Alpaca paper |
| 2026-11-22 | **Swing v1.1** (QQQ noise-band breakout + 15m FVG exit) starts on its own Alpaca paper account |
| 2026-11-24 | Scalp (VWAP/EMA pullbacks), Asia forex/gold and the wheel: **no edge after costs**, shelved |
| 2026-11-25 | **Bumi + Swing live plan:** Bumi on Alpaca (~75%), Swing v1.1 on MNQ futures (~25% margin, sized off the total), monthly rebalance. **Step 5b** adds rebalance advice, broker health, combined P&L and a fleet loss limit to Uri when Swing goes live on futures |
| 2026-11-25 | Paper-phase safety: Swing's safety nets, Bumi's live switch (off) and alert-only breakers, the weekly paper-vs-model check, `/journal` |
| 2026-11-26 | Uri's deploy check; Swing's frozen-feed alert with a Close-now button and automatic close |
| 2026-11-28 | **No Claude trade filter.** Bots trade autonomously by their rules; only emergency stops involve you or Uri. Step 3 becomes **Ask Uri** |
| 2026-11-30 | Ask Uri live: free answers by DM, @mention and `#uri`, commands with confirmation, error capture, voice |
| 2026-12-01 | **Bumi's idle cash goes into T-bills (BIL)**, as its backtest assumed (worth about 1–2 points a year). Live needs a margin account so same-open BIL sales can pay for buys |
| 2026-12-01 | **Split:** start live at 75/25 (Bumi / Swing v1.1); later 50/50 with Swing sized off 1.5x the total, once Swing's live futures results pass the checks in Step 5 |
| 2026-12-01 | **Bumi's go-live gate:** 2 real paper trades, or paper through Nov–Dec 2026, whichever comes first; earliest live is January 2027 |
| 2026-12-01 | **Orbi retired:** Railway service removed, code removed (in git history), Discord bot kept offline, trades kept in the database. Swing gets its own pause / resume / flatten like Bumi |
| 2026-12-02 | **Claude fallback for Ask Uri is optional**, not planned: the bots trade by fixed rules and Uri's free answers cover what's asked; AI stays in building and research (Claude Code), out of the trading loop |
| 2026-12-02 | **Bumi fills:** an opening-auction order that expires unfilled gets a backup market order at 9:35; the core is re-bought (or sold) when the account is clearly off its target |

---

> **Not financial advice.** Most traders lose money. Paper first, small size, and the gates exist for a reason.
