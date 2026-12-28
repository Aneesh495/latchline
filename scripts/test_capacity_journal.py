"""Native replay is the authority for a reopened, contended SQLite journal."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from latchline import capacity_journal as journal
from latchline import capacity_schedule as native


class CapacityJournal(unittest.TestCase):
    def test_two_writers_reopen_and_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "journal.db"
            journal.init(db)
            commands = [{"action": "claim", "job": job, "worker": "worker-a"}
                        for job in ("ingest", "index")]
            with ThreadPoolExecutor(max_workers=2) as pool:
                rows = list(pool.map(lambda cmd: journal.append(db, JAR, cmd), commands))
            self.assertEqual(sorted(x["step"] for x in rows), [1, 2])
            self.assertEqual([x["reason"] for x in sorted(rows, key=lambda x: x["step"])],
                             [None, "worker-capacity"])
            first = journal.verify(db, JAR)
            self.assertEqual(first["commands"], 2)
            self.assertEqual(first["receipt"]["steps"], sorted(rows, key=lambda x: x["step"]))
            before = db.read_bytes()
            with self.assertRaises(ValueError):
                journal.append(db, JAR, {"action": "invalid"})
            self.assertEqual(db.read_bytes(), before)
            with self.assertRaises(ValueError):
                journal.init(db)
            self.assertEqual(journal.verify(db, JAR), first)
            with patch.object(native, "run", side_effect=ValueError("simulated native failure")):
                with self.assertRaisesRegex(ValueError, "simulated native failure"):
                    journal.append(db, JAR, {"action": "crash"})
            self.assertEqual(journal.verify(db, JAR), first)
            with sqlite3.connect(db) as conn:
                corrupted = first["receipt"]
                corrupted["steps"][0]["reason"] = "guard-rejected"
                conn.execute("UPDATE capacity_journal SET receipt=?", (json.dumps(corrupted),))
            snapshot = db.read_bytes()
            with self.assertRaisesRegex(ValueError, "native replay prefix"):
                journal.verify(db, JAR)
            with self.assertRaisesRegex(ValueError, "native replay prefix"):
                journal.append(db, JAR, {"action": "crash"})
            self.assertEqual(db.read_bytes(), snapshot)

    def test_wrong_artifact_and_unrelated_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "journal.db"
            jar = root / "wrong.jar"
            jar.write_bytes(b"not TLC")
            journal.init(db)
            with patch.object(native, "run") as native_run:
                with self.assertRaisesRegex(ValueError, "pinned TLC"):
                    journal.append(db, jar, {"action": "crash"})
                native_run.assert_not_called()
            self.assertEqual(journal.verify(db, JAR)["commands"], 0)
            with sqlite3.connect(db) as conn:
                conn.execute("UPDATE capacity_journal SET schedule=?",
                             (json.dumps({"version": True, "steps": []}),))
            with self.assertRaisesRegex(ValueError, "invalid journal schedule"):
                journal.verify(db, JAR)
            other = root / "other.db"
            with sqlite3.connect(other) as conn:
                conn.execute("CREATE TABLE unrelated (x INTEGER)")
            with self.assertRaises(ValueError):
                journal.init(other)
            with sqlite3.connect(other) as conn:
                self.assertEqual(conn.execute("SELECT name FROM sqlite_master").fetchall(),
                                 [("unrelated",)])


if __name__ == "__main__":
    JAR = Path(sys.argv.pop(1))
    unittest.main()
