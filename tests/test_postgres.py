"""Step 2b.3: the shared Postgres trade log. Runs only when TRADELOG_TEST_PG_URL points at a
throwaway Postgres (e.g. a local Docker one); never at the live database."""

import os
import shutil
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path

from app import tradelog

URL = os.environ.get("TRADELOG_TEST_PG_URL")


@unittest.skipUnless(URL, "set TRADELOG_TEST_PG_URL to a throwaway Postgres")
class PostgresTest(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.schema = "m_" + uuid.uuid4().hex[:12]
        with psycopg.connect(URL, autocommit=True) as c:
            c.execute(f"CREATE SCHEMA {self.schema}")
        self.pg = tradelog.TradeLog(url=URL, schema=self.schema)
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        import psycopg
        self.pg.close()
        with psycopg.connect(URL, autocommit=True) as c:
            c.execute(f"DROP SCHEMA {self.schema} CASCADE")
        self.tmp.cleanup()

    def test_fleet_tables(self):
        self.pg.beat("orb", "running")
        self.pg.beat("orb", "still running")
        rows = self.pg.heartbeats()
        self.assertEqual([(r["bot"], r["note"]) for r in rows], [("orb", "still running")])
        self.assertFalse(self.pg.global_pause())
        self.pg.set_fleet("global_pause", "on")
        self.assertTrue(self.pg.global_pause())


if __name__ == "__main__":
    unittest.main()
