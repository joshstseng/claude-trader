"""Ask Uri, stage 2: every bot keeps its recent warnings and errors in the shared database (fleet key errors:<bot>), so
Uri can answer "any errors?" with the real text. Railway's own logs aren't visible to Uri.

Installed by app.logs.setup() when the shared database is configured (never in tests, which run with DATABASE_URL empty).
Writes are batched (at most every FLUSH_S) and keep the newest KEEP entries. Secret values from the environment are
masked before anything is saved. A failure here never raises into the bot.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from datetime import datetime, timezone

KEEP = 50
FLUSH_S = 15
MAX_LEN = 400


def _secrets() -> list[str]:
    return [v for k, v in os.environ.items()
            if v and len(v) >= 12 and any(w in k.upper() for w in ("KEY", "SECRET", "TOKEN", "PASSWORD", "DATABASE_URL"))]


def mask(text: str, secrets: list[str]) -> str:
    for s in secrets:
        text = text.replace(s, "•••")
    return text


class DbErrorHandler(logging.Handler):
    def __init__(self, bot: str, writer=None):
        super().__init__(level=logging.WARNING)
        self.bot = bot
        self.items: deque = deque(maxlen=KEEP)
        self.dirty = False
        self._mu = threading.Lock()                # not "lock": logging.Handler already uses self.lock around emit()
        self.secrets = _secrets()
        self._writer = writer                      # tests pass a fake; live uses the shared database
        self._loaded = False
        self._thread = threading.Thread(target=self._loop, daemon=True, name="errorlog")
        self._thread.start()

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith("app.errorlog"):
            return
        try:
            msg = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                e = record.exc_info[1]
                msg += f" ({type(e).__name__}: {e})"
            item = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "level": record.levelname,
                    "where": record.name, "msg": mask(msg, self.secrets)[:MAX_LEN]}
            with self._mu:
                self.items.append(item)
                self.dirty = True
        except Exception:  # noqa: BLE001 - logging must never break the bot
            pass

    def _db(self):
        if self._writer is None:
            from app import tradelog
            self._writer = tradelog.TradeLog()
        return self._writer

    def flush_now(self) -> None:
        try:
            db = self._db()
            if not self._loaded:                    # keep entries from before a restart
                old = json.loads(db.fleet(f"errors:{self.bot}") or "[]")
                with self._mu:
                    merged = deque(old, maxlen=KEEP)
                    merged.extend(self.items)
                    self.items = merged
                self._loaded = True
            with self._mu:
                if not self.dirty:
                    return
                data, self.dirty = json.dumps(list(self.items)), False
            db.set_fleet(f"errors:{self.bot}", data)
        except Exception:  # noqa: BLE001 - try again next time, silently
            pass

    def _loop(self) -> None:
        while True:
            time.sleep(FLUSH_S)
            self.flush_now()


def install(bot: str) -> DbErrorHandler | None:
    root = logging.getLogger()
    if any(isinstance(h, DbErrorHandler) for h in root.handlers):
        return None
    h = DbErrorHandler(bot)
    root.addHandler(h)
    return h


def recent(trade_log, bot: str) -> list[dict]:
    try:
        return json.loads(trade_log.fleet(f"errors:{bot}") or "[]")
    except ValueError:
        return []
