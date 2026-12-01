"""Storage is per bot: each bot (swing, bumi, head) has its own folder; local scripts use the storage root."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app import paths

REPO = Path(__file__).resolve().parent.parent


def layout(storage: str, strategy: str | None) -> dict:
    """The paths a fresh process would use (paths are fixed when the app starts)."""
    env = {k: v for k, v in os.environ.items() if k not in ("STRATEGY", "TRADER_STORAGE")}
    env["TRADER_STORAGE"] = storage
    if strategy is not None:
        env["STRATEGY"] = strategy
    code = ("import json; from app import paths, strategies; "
            "from app.tradelog import DEFAULT_DB; from app.backtest import common; "
            "print(json.dumps({'data': str(paths.DATA_DIR), 'runs': str(paths.RUNS_DIR), 'logs': str(paths.LOGS_DIR), "
            "'tradelog': str(DEFAULT_DB), 'shared': str(paths.SHARED_DATA_DIR), 'backtests': str(common.DB), "
            "'tag': strategies.tag()}))")
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


class BotStorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = str(Path(self.tmp.name).resolve())

    def tearDown(self):
        self.tmp.cleanup()

    def test_local_scripts_use_the_storage_root(self):
        L = layout(self.s, None)
        self.assertEqual(L["tradelog"], f"{self.s}/data/tradelog.db")
        self.assertEqual((L["runs"], L["logs"]), (f"{self.s}/runs", f"{self.s}/logs"))
        self.assertEqual(L["tag"], "LOCAL")

    def test_each_bot_has_its_own_folder(self):
        for bot in ("swing", "bumi"):
            L = layout(self.s, bot)
            self.assertEqual(L["data"], f"{self.s}/bots/{bot}/data")
            self.assertEqual((L["runs"], L["logs"]), (f"{self.s}/bots/{bot}/runs", f"{self.s}/bots/{bot}/logs"))
            self.assertEqual(L["tag"], bot.upper())

    def test_market_data_and_backtests_are_shared(self):
        a, b = layout(self.s, "swing"), layout(self.s, "bumi")
        for k in ("shared", "backtests"):
            self.assertEqual(a[k], b[k])
        self.assertEqual(a["backtests"], f"{self.s}/data/backtests.db")

    def test_bot_dir(self):
        self.assertEqual(paths.bot_dir("local"), paths.STORAGE_DIR)
        self.assertEqual(paths.bot_dir("swing"), paths.STORAGE_DIR / "bots" / "swing")


if __name__ == "__main__":
    unittest.main()
