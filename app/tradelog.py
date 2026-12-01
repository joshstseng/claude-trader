"""The shared database (Postgres on Railway, SQLite locally and in tests): heartbeats, fleet settings and commands, bot
reports, and backtest runs (each with a snapshot of its settings and the git commit, so any two runs can be compared).

Orbi (the ORB bot, retired 2026-12-01) also wrote signals, alerts, responses, outcomes, orders and order_events. Those
tables stay in the schema so its history is kept; nothing writes to them any more.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app import paths

DEFAULT_DB = paths.DATA_DIR / "tradelog.db"
SOURCES = ("live", "replay", "backtest")
SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY,
    strategy      TEXT NOT NULL,
    source        TEXT NOT NULL CHECK (source IN ('live', 'replay', 'backtest')),
    label         TEXT,
    date_from     TEXT,
    date_to       TEXT,
    settings_json TEXT NOT NULL,       -- strategy settings + risk rules in effect
    code_version  TEXT,                -- git commit (+ "-dirty" for uncommitted changes)
    started_at    TEXT NOT NULL,
    finished_at   TEXT
);

CREATE TABLE IF NOT EXISTS signals (
    id               INTEGER PRIMARY KEY,
    run_id           INTEGER NOT NULL REFERENCES runs(id),
    strategy         TEXT NOT NULL,
    source           TEXT NOT NULL,
    date             TEXT NOT NULL,     -- session date, New York
    symbol           TEXT NOT NULL,
    status           TEXT NOT NULL,     -- pass / blocked / refused / error
    reason           TEXT,
    trigger_time     TEXT,              -- e.g. "10:15" (bar close, New York)
    trigger_price    REAL,
    or_high          REAL,
    or_low           REAL,
    volume_x         REAL,
    entry            REAL,
    stop             REAL,
    target           REAL,
    target_r         REAL,
    risk_per_share   REAL,
    qty              INTEGER,
    max_loss         REAL,
    risk_verdict     TEXT,              -- PASS / BLOCK
    risk_reasons     TEXT,              -- JSON list
    tm_p_target      REAL,
    tm_p_stop        REAL,
    tm_p_neither     REAL,
    tm_avg_r         REAL,
    tm_verdict       TEXT,
    folder           TEXT,              -- runs/<date>/<strategy>/<TICKER>/ (live and replay)
    created_at       TEXT NOT NULL,
    UNIQUE (run_id, date, symbol)       -- an ORB fires at most once per stock per day
);
CREATE INDEX IF NOT EXISTS signals_by_day ON signals (strategy, source, date);

CREATE TABLE IF NOT EXISTS alerts (
    id           INTEGER PRIMARY KEY,
    signal_id    INTEGER NOT NULL UNIQUE REFERENCES signals(id),
    sent         INTEGER NOT NULL,      -- 1 = posted to Discord, 0 = held back
    held_reason  TEXT,                  -- e.g. "daily alert cap (5)", "risk BLOCK"
    channel_id   TEXT,
    message_id   TEXT,
    at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS responses (
    id         INTEGER PRIMARY KEY,
    signal_id  INTEGER NOT NULL REFERENCES signals(id),
    action     TEXT NOT NULL CHECK (action IN ('took', 'skip')),
    user_id    TEXT,
    at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id               INTEGER PRIMARY KEY,
    signal_id        INTEGER NOT NULL REFERENCES signals(id),
    client_order_id  TEXT NOT NULL UNIQUE,  -- orb-<date>-<signal id>: a retry can never double-order
    broker_order_id  TEXT,
    symbol           TEXT NOT NULL,
    qty              INTEGER NOT NULL,
    limit_price      REAL,
    stop             REAL,
    target           REAL,
    status           TEXT NOT NULL,         -- submitted / filled / partially_filled / cancelled / rejected / closed
    submitted_at     TEXT NOT NULL,
    filled_qty       INTEGER,
    filled_price     REAL,
    filled_at        TEXT,
    exit_reason      TEXT,                  -- stop / target / flat (1b.5)
    exit_price       REAL,
    exited_at        TEXT,
    pnl_usd          REAL,
    note             TEXT
);

CREATE TABLE IF NOT EXISTS heartbeats (
    bot      TEXT PRIMARY KEY,            -- e.g. orb: one row per bot, updated every minute (2b.3)
    at       TEXT NOT NULL,
    note     TEXT
);

CREATE TABLE IF NOT EXISTS fleet_settings (
    key         TEXT PRIMARY KEY,         -- e.g. global_pause (set by the head bot, read by every bot)
    value       TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS fleet_commands (
    id          INTEGER PRIMARY KEY,
    command     TEXT NOT NULL,            -- e.g. flatten (posted by the head bot, carried out by every bot) (2b.4)
    created_at  TEXT NOT NULL,
    created_by  TEXT,
    note        TEXT
);

CREATE TABLE IF NOT EXISTS fleet_command_acks (
    command_id  INTEGER NOT NULL,
    bot         TEXT NOT NULL,            -- the bot that carried it out
    at          TEXT NOT NULL,
    result      TEXT,
    PRIMARY KEY (command_id, bot)
);

CREATE TABLE IF NOT EXISTS daily_reports (
    bot   TEXT NOT NULL,                  -- each bot's full after-close summary; the head bot posts them (2b.4)
    day   TEXT NOT NULL,
    text  TEXT NOT NULL,
    at    TEXT NOT NULL,
    PRIMARY KEY (bot, day)
);

CREATE TABLE IF NOT EXISTS trade_events (
    id               INTEGER PRIMARY KEY,
    client_order_id  TEXT NOT NULL,
    at               TEXT NOT NULL,
    kind             TEXT NOT NULL,          -- stop_moved / target_moved / breakeven / closed_manually / cancelled
    old_value        REAL,
    new_value        REAL,
    note             TEXT
);

CREATE TABLE IF NOT EXISTS outcomes (
    signal_id    INTEGER PRIMARY KEY REFERENCES signals(id),
    result       TEXT NOT NULL CHECK (result IN ('target', 'stop', 'flat', 'no_data')),
    exit_price   REAL,
    exit_time    TEXT,
    r_multiple   REAL,
    pnl_usd      REAL,
    method       TEXT NOT NULL,         -- how it was worked out, e.g. "5m bars, stop first on ties"
    resolved_at  TEXT NOT NULL
);
"""

# columns added after the first version (added to existing databases on open)
MIGRATIONS = {
    "heartbeats": [("name", "TEXT"), ("status", "TEXT")],     # 2b.4: Discord name and /status text
    "orders": [("stop_order_id", "TEXT"), ("target_order_id", "TEXT"), ("entry_slippage", "REAL"),
               ("exit_slippage", "REAL"), ("live_card_channel_id", "TEXT"), ("live_card_message_id", "TEXT"),
               ("closed_card_message_id", "TEXT")],
    "outcomes": [("r_gross", "REAL"), ("cost_usd", "REAL"), ("mfe_r", "REAL"), ("mae_r", "REAL"),
                 ("bars_held", "INTEGER")],
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def code_version() -> str | None:
    """The git commit the code came from. On Railway there's no .git folder, but Railway
    passes the commit in RAILWAY_GIT_COMMIT_SHA."""
    import os
    sha = os.environ.get("RAILWAY_GIT_COMMIT_SHA")
    if sha:
        return sha[:7]
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=paths.REPO_ROOT,
                             capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=paths.REPO_ROOT,
                               capture_output=True, text=True).stdout.strip()
        return sha + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return None


def _f(x: Any) -> float | None:
    return None if x is None else float(x)


def database_url() -> str | None:
    """The shared Postgres (Step 2b.3), set on Railway as DATABASE_URL. None = local SQLite."""
    import os
    return (os.environ.get("DATABASE_URL") or "").strip() or None


class TradeLog:
    """The live trade log uses the shared Postgres when DATABASE_URL is set; replays, backtests and
    tests (which pass their own file) always use SQLite."""

    def __init__(self, path: Path = DEFAULT_DB, *, url: str | None = None, schema: str | None = None):
        if url is None and path == DEFAULT_DB:
            url = database_url()
        import os
        test_pg = os.environ.get("TRADELOG_TEST_PG_URL")
        if test_pg and url is None:                     # tests only: run this log on Postgres instead,
            import hashlib                              # in a fresh schema per test file
            url, schema = test_pg, "t_" + hashlib.md5(str(path).encode()).hexdigest()[:16]
            import psycopg
            with psycopg.connect(url, autocommit=True) as c:
                c.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        if url:
            from app.db import PgConnection, pg_schema
            self.backend, self.path = "postgres", None
            self.db = PgConnection(url, schema=schema)
            self.db.executescript(pg_schema(SCHEMA))
            for table, cols in MIGRATIONS.items():
                have = self.db.columns(table)
                for name, kind in cols:
                    if name not in have:
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {kind}")
            return
        self.backend = "sqlite"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}
            for name, kind in cols:
                if name not in have:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self.db.commit()

    # ------------------------------------------------------------ fleet (2b.3)

    def beat(self, bot: str, note: str | None = None, *, name: str | None = None, status: str | None = None) -> None:
        """This bot is alive (the head bot's watchdog reads it), with its Discord name and its /status
        text when given (the head's /status <bot> shows them). The first beat also announces the code version."""
        if bot not in getattr(self, "_announced", set()):
            self._announced = getattr(self, "_announced", set()) | {bot}
            try:
                self.announce_version(bot)
            except Exception:  # noqa: BLE001 - a version note must never stop a heartbeat
                pass
        self.db.execute("INSERT INTO heartbeats (bot, at, note, name, status) VALUES (?, ?, ?, ?, ?) ON CONFLICT (bot)"
                        " DO UPDATE SET at = excluded.at, note = excluded.note,"
                        " name = COALESCE(excluded.name, heartbeats.name),"
                        " status = COALESCE(excluded.status, heartbeats.status)", (bot, _now(), note, name, status))
        self.db.commit()

    def announce_version(self, bot: str) -> None:
        """version:<bot> = the commit this process runs and since when; version_seen:<sha> = when any bot first ran
        that commit. Uri treats the most recently first-seen commit as the latest (a crash-restart on old code can't
        look newer)."""
        import json, os
        sha = code_version()
        if not sha:
            return
        msg = (os.environ.get("RAILWAY_GIT_COMMIT_MESSAGE") or "").strip().splitlines()
        self.set_fleet(f"version:{bot}", json.dumps({"sha": sha, "since": _now(), "message": msg[0][:80] if msg else ""}))
        if self.fleet(f"version_seen:{sha}") is None:
            self.set_fleet(f"version_seen:{sha}", _now())

    def heartbeats(self) -> list:
        return self.db.execute("SELECT * FROM heartbeats ORDER BY bot").fetchall()

    def set_fleet(self, key: str, value: str | None) -> None:
        self.db.execute("INSERT INTO fleet_settings (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT (key)"
                        " DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at", (key, value, _now()))
        self.db.commit()

    def fleet(self, key: str) -> str | None:
        r = self.db.execute("SELECT value FROM fleet_settings WHERE key = ?", (key,)).fetchone()
        return r["value"] if r else None

    def fleet_prefix(self, prefix: str) -> list[tuple[str, str]]:
        """Every (key, value) whose key starts with prefix, oldest key first (e.g. "daily:swing:")."""
        rows = self.db.execute("SELECT key, value FROM fleet_settings WHERE key LIKE ? ORDER BY key", (prefix + "%",)).fetchall()
        return [(r["key"], r["value"]) for r in rows]

    def global_pause(self) -> bool:
        """The head bot's pause for every bot (on top of each bot's own /pause)."""
        return (self.fleet("global_pause") or "") == "on"

    # ---------------------------------------------------------- fleet commands (2b.4)

    def add_command(self, command: str, by: str | None = None, note: str | None = None) -> int:
        """The head bot asks every bot to do something (e.g. "flatten"); each bot does it with its own keys."""
        cur = self.db.execute("INSERT INTO fleet_commands (command, created_at, created_by, note) VALUES (?, ?, ?, ?)",
                              (command, _now(), by, note))
        self.db.commit()
        return cur.lastrowid

    def pending_commands(self, bot: str, max_age_s: int = 120) -> list:
        """Commands this bot hasn't carried out yet. Only recent ones: a bot starting later never acts
        on an old command (the global pause still holds it back)."""
        since = (datetime.now(timezone.utc) - timedelta(seconds=max_age_s)).isoformat(timespec="seconds")
        return self.db.execute(
            "SELECT c.* FROM fleet_commands c LEFT JOIN fleet_command_acks a ON a.command_id = c.id AND a.bot = ?"
            " WHERE a.command_id IS NULL AND c.created_at >= ? ORDER BY c.id", (bot, since)).fetchall()

    def ack_command(self, command_id: int, bot: str, result: str | None = None) -> None:
        self.db.execute("INSERT INTO fleet_command_acks (command_id, bot, at, result) VALUES (?, ?, ?, ?)"
                        " ON CONFLICT (command_id, bot) DO NOTHING", (command_id, bot, _now(), result))
        self.db.commit()

    def command_acks(self, command_id: int) -> list:
        return self.db.execute("SELECT * FROM fleet_command_acks WHERE command_id = ? ORDER BY bot",
                               (command_id,)).fetchall()

    def save_report(self, bot: str, day: str, text: str) -> None:
        """A bot's after-close summary, for the head bot to post (a rerun replaces it)."""
        self.db.execute("INSERT INTO daily_reports (bot, day, text, at) VALUES (?, ?, ?, ?) ON CONFLICT (bot, day)"
                        " DO UPDATE SET text = excluded.text, at = excluded.at", (bot, day, text, _now()))
        self.db.commit()

    def reports(self, day: str) -> list:
        return self.db.execute("SELECT * FROM daily_reports WHERE day = ? ORDER BY bot", (day,)).fetchall()

    def close(self) -> None:
        self.db.close()

    # ------------------------------------------------------------------ runs

    def start_run(self, strategy: str, source: str, settings: dict, *, label: str | None = None,
                  date_from: str | None = None, date_to: str | None = None) -> int:
        if source not in SOURCES:
            raise ValueError(f"source must be one of {SOURCES}, got {source!r}")
        cur = self.db.execute(
            "INSERT INTO runs (strategy, source, label, date_from, date_to, settings_json,"
            " code_version, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (strategy, source, label, date_from, date_to, json.dumps(settings, sort_keys=True),
             code_version(), _now()))
        self.db.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int) -> None:
        self.db.execute("UPDATE runs SET finished_at = ? WHERE id = ?", (_now(), run_id))
        self.db.commit()

    def run(self, run_id: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()

    # --------------------------------------------------------------- signals

    def runs(self, *, strategy: str | None = None, source: str | None = None) -> list[sqlite3.Row]:
        where, args = [], []
        for col, val in (("strategy", strategy), ("source", source)):
            if val is not None:
                where.append(f"{col} = ?")
                args.append(val)
        sql = "SELECT * FROM runs" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id"
        return self.db.execute(sql, args).fetchall()

COPY_ORDER = ("runs", "signals", "alerts", "responses", "orders", "trade_events", "outcomes", "heartbeats",
              "fleet_settings")


ID_SEQUENCED = ("runs", "signals", "alerts", "responses", "orders", "trade_events")
