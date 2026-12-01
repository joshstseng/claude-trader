"""The shared database: backtest runs keep a snapshot of their settings and the code version."""
import json
import tempfile
import unittest
from pathlib import Path

from app import tradelog


class TradeLogTest(unittest.TestCase):
    def setUp(self):
        self.dbdir = tempfile.TemporaryDirectory()
        self.log = tradelog.TradeLog(Path(self.dbdir.name) / "t.db")

    def tearDown(self):
        self.log.close()
        self.dbdir.cleanup()

    def test_run_stores_settings_snapshot_and_tags(self):
        run_id = self.log.start_run("snap", "backtest", {"strategy": {"id": "snap", "stop_atr": 3.0}},
                                    label="baseline", date_from="2016-01-04", date_to="2026-10-30")
        self.log.finish_run(run_id)
        run = self.log.run(run_id)
        self.assertEqual((run["strategy"], run["source"], run["label"]), ("snap", "backtest", "baseline"))
        self.assertEqual(json.loads(run["settings_json"])["strategy"]["stop_atr"], 3.0)
        self.assertEqual([r["id"] for r in self.log.runs(strategy="snap")], [run_id])

    def test_bad_source_rejected(self):
        with self.assertRaises(ValueError):
            self.log.start_run("snap", "paper-ish", {})


if __name__ == "__main__":
    unittest.main()
