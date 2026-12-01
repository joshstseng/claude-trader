"""Strategy code, one module per strategy: bumi and swing (live on paper), snap, bar and mrs (research and backtests).
Each strategy's settings are in config/strategies/<id>.json.

The running bot's id tags every log line (e.g. [SWING]).
"""

from __future__ import annotations

from app import paths

_active = {"id": paths.BOT_ID}     # bumi_run / swing_run set it too


def tag() -> str:
    """The running bot's tag, e.g. SWING."""
    return _active["id"].upper()
