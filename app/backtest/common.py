"""Shared by the backtest runners (bar, mrs, snap) and the research reports: where runs and reports are kept, and
--set overrides."""
from __future__ import annotations

import copy
import json

from app import paths

DB = paths.SHARED_DATA_DIR / "backtests.db"
REPORTS = paths.SHARED_DATA_DIR / "backtests"


def apply_overrides(strategy_settings: dict, risk: dict, overrides: list[str]) -> tuple[dict, dict, dict]:
    """["exit.target=1R", "risk.max_trades_per_day=2", "selection.cash_limit=false"]
    -> (strategy settings, risk rules, selection options). Values are read as JSON when they can be."""
    s, r, sel = copy.deepcopy(strategy_settings), copy.deepcopy(risk), {"cash_limit": True}
    for item in overrides:
        if "=" not in item:
            raise ValueError(f"--set wants key=value, got {item!r}")
        key, raw = item.split("=", 1)
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        parts = key.strip().split(".")
        target = r if parts[0] == "risk" else sel if parts[0] == "selection" else s
        if parts[0] in ("risk", "selection"):
            parts = parts[1:]
        node = target
        for p in parts[:-1]:
            if p not in node or not isinstance(node[p], dict):
                raise ValueError(f"unknown setting {key!r}")
            node = node[p]
        if parts[-1] not in node and target is not sel:
            raise ValueError(f"unknown setting {key!r}")
        node[parts[-1]] = value
    return s, r, sel
