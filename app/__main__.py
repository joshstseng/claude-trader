"""claude-trader commands.

    python -m app run             live: run the bot this service is for. BOT_ROLE=head runs Uri;
                                  otherwise STRATEGY=swing or STRATEGY=bumi.
    python -m app backtest --strategy snap --from 2016-01-01 --to 2026-10-31 --label baseline
                                  a research backtest (bar, mrs or snap), posted to #backtests by Uri
    python -m app snap-plan       Snap (backtest only): what it would do at the next open

Orbi (the ORB bot) was retired on 2026-12-01; its code is in git history.
"""

from __future__ import annotations

import argparse
import logging
import os
from datetime import date

from app import logs, paths, settings

BOTS = ("swing", "bumi")


def single_instance():
    """Refuse to start a second copy (two copies would place every order twice).
    The lock is released automatically when the process exits, even after a crash."""
    import fcntl
    paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
    f = open(paths.DATA_DIR / "app.lock", "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.seek(0)
        print(f"Another copy of the app is already running (pid {f.read().strip() or '?'}). Not starting.")
        raise SystemExit(1)
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f   # keep it open for the life of the process


def cmd_run(a) -> int:
    if paths.IS_HEAD:
        from app import head
        return head.run()
    sid = (os.environ.get("STRATEGY") or "").strip().lower()
    if sid not in BOTS:
        print(f"STRATEGY must be one of {', '.join(BOTS)} (or set BOT_ROLE=head for Uri); got {sid or 'nothing'!r}. Not starting.")
        return 2
    lock = single_instance()  # noqa: F841 - held until exit
    if sid == "bumi":                                    # Bumi holds for days (app/bumi_run.py)
        from app import bumi_run
        return bumi_run.run()
    from app import swing_run                            # Swing v1.1, intraday (app/swing_run.py)
    return swing_run.run()


def cmd_backtest(a) -> int:
    """The research runners (bar: Break and Retest; mrs: the scratched mean reversion; snap): same run numbering and
    reports; Uri posts them."""
    import importlib
    bt = importlib.import_module(f"app.backtest.{a.strategy}")
    logs.setup()
    res = bt.run(date.fromisoformat(a.start), date.fromisoformat(a.end), label=a.label, overrides=a.set or [],
                 progress=lambda m: logging.getLogger("app").info("[backtest] %s", m))
    m = res.headline
    print(f"\nRun #{res.run_id} ({res.label}): {m.get('sessions', m.get('days'))} sessions, {m['trades']} trades"
          + (f", {m['avg_r']:+.3f}R a trade after costs, total ${m['total_usd']:+,.0f}" if m["trades"] else ""))
    print(f"Report: {res.report_path}")
    if not a.no_post:
        print("Posted to #backtests (by Uri)." if bt.post(res.run_id) else
              "Not posted (set DISCORD_CHANNEL_BACKTESTS in .env to post runs to Discord).")
    return 0


def cmd_snap_plan(a) -> int:
    """Prints Snap's plan for the next open. Reads data only; places no orders."""
    import json as _json
    from app.research import data
    from app.strategies import snap
    s = _json.loads((paths.STRATEGY_CONFIG_DIR / "snap.json").read_text())
    bars = {sym: data.daily(sym, end=date.today(), refresh=True) for sym in s["universe"]}
    print(f"Snap plan for the next open (final bars through {max(b[-1].t.date() for b in bars.values())}):")
    for x in snap.plan_next(bars, s):
        if x["action"] == "buy":
            print(f"  BUY  {x['sym']:4} ~{x['shares']} sh at the open ({x['why']}; stop {x['stop_distance']} below the fill)")
        elif x["action"] == "sell":
            print(f"  SELL {x['sym']:4} {x['shares']:.0f} sh at the open ({x['why']}; held since {x['since']})")
        elif x["action"] == "hold":
            print(f"  HOLD {x['sym']:4} {x['shares']:.0f} sh since {x['since']} · entry {x['entry']:.2f} · stop {x['stop']:.2f}")
        else:
            print(f"  —    {x['sym']:4} nothing to do")
    return 0


def main(argv=None) -> int:
    settings.load_env()
    p = argparse.ArgumentParser(prog="python -m app")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("run", help="live: run this service's bot (BOT_ROLE=head for Uri, else STRATEGY=swing|bumi)")
    bt = sub.add_parser("backtest", help="run a research backtest (bar, mrs or snap) and write its report")
    bt.add_argument("--strategy", required=True, choices=["bar", "mrs", "snap"])
    bt.add_argument("--from", dest="start", required=True, help="YYYY-MM-DD")
    bt.add_argument("--to", dest="end", required=True, help="YYYY-MM-DD")
    bt.add_argument("--label", required=True, help='a name for the run, e.g. "baseline"')
    bt.add_argument("--set", action="append", metavar="KEY=VALUE", help="change a setting for this run only (repeatable)")
    bt.add_argument("--no-post", action="store_true", help="don't post the summary to #backtests")
    sub.add_parser("snap-plan", help="Snap (backtest only): what it would do at the next open, from today's final bars")
    a = p.parse_args(argv)
    if a.cmd == "run":
        return cmd_run(a)
    if a.cmd == "backtest":
        return cmd_backtest(a)
    if a.cmd == "snap-plan":
        return cmd_snap_plan(a)
    p.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
