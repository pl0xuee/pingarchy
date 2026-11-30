import os
import sqlite3
import stat
import tempfile
import unittest

import support  # noqa: F401
from backend import store as store_mod
from backend.store import MIGRATIONS, Store, open_store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_fresh_db_schema_and_permissions(self):
        s, note = open_store(self.dir)
        self.assertEqual(note, "")
        self.assertEqual(s.schema_version(), len(MIGRATIONS))
        path = os.path.join(self.dir, "state.db")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(s.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        tables = {r[0] for r in s.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in ("meta", "http_cache", "seen_events", "hidden", "snapshots", "followers", "baseline", "held", "kv_state"):
            self.assertIn(t, tables)
        s.close()

    def test_migration_framework_appends_v2(self):
        s, _ = open_store(self.dir)
        s.kv_set("keep", {"a": 1})
        s.close()

        def v2(cur):
            cur.execute("CREATE TABLE extra (x INTEGER)")
            cur.execute("INSERT INTO extra VALUES (42)")

        s2, note = open_store(self.dir, migrations=MIGRATIONS + [v2])
        self.assertEqual(note, "")
        self.assertEqual(s2.schema_version(), 2)
        self.assertEqual(s2.conn.execute("SELECT x FROM extra").fetchone()[0], 42)
        self.assertEqual(s2.kv_get("keep"), {"a": 1})
        # re-opening at v2 does not re-run v2
        s2.close()
        s3, _ = open_store(self.dir, migrations=MIGRATIONS + [v2])
        self.assertEqual(s3.conn.execute("SELECT COUNT(*) FROM extra").fetchone()[0], 1)
        s3.close()

    def test_failed_migration_rolls_back(self):
        s, _ = open_store(self.dir)

        def bad(cur):
            cur.execute("CREATE TABLE half (x INTEGER)")
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            s.migrate(MIGRATIONS + [bad])
        s.close()
        s = Store(os.path.join(self.dir, "state.db"))
        self.assertEqual(s.schema_version(), 1)
        self.assertIsNone(s.conn.execute("SELECT name FROM sqlite_master WHERE name='half'").fetchone())
        s.close()

    def test_corrupt_db_moved_aside(self):
        path = os.path.join(self.dir, "state.db")
        with open(path, "wb") as f:
            f.write(b"this is definitely not sqlite" * 100)
        s, note = open_store(self.dir)
        self.assertIn("corrupt", note)
        self.assertEqual(s.schema_version(), len(MIGRATIONS))
        self.assertTrue(any(n.startswith("state.db.corrupt-") for n in os.listdir(self.dir)))
        self.assertFalse(s.baseline_done("notifications"))  # fresh start -> silent rebaseline
        s.close()

    def test_newer_schema_moved_aside(self):
        s, _ = open_store(self.dir)
        s.meta_set("schema_version", "99")
        s.close()
        s2, note = open_store(self.dir)
        self.assertIn("newer", note)
        self.assertEqual(s2.schema_version(), len(MIGRATIONS))
        s2.close()

    def test_seen_and_hidden_and_held(self):
        s = Store(":memory:")
        s.migrate()
        s.seen_add(["a", "b"], 10)
        s.seen_add(["a"], 20)
        self.assertEqual(s.seen_get(["a", "b", "c"]), {"a": 10, "b": 10})
        s.seen_add(["a"], 30, replace=True)
        self.assertEqual(s.seen_get(["a"])["a"], 30)
        s.hide("k", 0, 5, 100)
        self.assertEqual(s.hidden_all()["k"]["updated_at"], 5)
        s.held_add("away", "x", {"item": {"kind": "mention"}}, 1)
        self.assertEqual(len(s.held_list("away")), 1)
        s.held_clear("away")
        self.assertEqual(s.held_list("away"), [])
        s.close()

    def test_runtime_garbage_raises_database_error(self):
        path = os.path.join(self.dir, "x.db")
        with open(path, "wb") as f:
            f.write(b"\x00" * 50 + b"garbage" * 300)
        with self.assertRaises(sqlite3.DatabaseError):
            Store(path)

    def test_schema_version_constant(self):
        self.assertEqual(store_mod.SCHEMA_VERSION, len(MIGRATIONS))


if __name__ == "__main__":
    unittest.main()
