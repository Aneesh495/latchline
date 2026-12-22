"""Real process exits bracket the SQLite authority transaction."""
import json
from pathlib import Path
import subprocess
import sqlite3
import sys
import tempfile
import unittest

from latchline.replay_pair_restart import initial, durable
from latchline.scenario import run
from latchline.sqlite_store import Authority, run_persisted

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/recovered-pair.json"
CLAIM = {"action": "claim", "job": "index", "worker": "worker-b", "expect": "applied"}
COMMIT = {"action": "commit", "job": "index", "worker": "worker-b", "token": 1, "expect": "applied"}
ACK = {**COMMIT, "action": "ack"}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "authority.db"

    def test_scenario_equivalence_and_reopen(self):
        doc = json.loads(EXAMPLE.read_text())
        self.assertEqual(run_persisted(doc, self.path), run(doc))
        with Authority(self.path) as db:
            self.assertEqual(db.read(), durable(run(doc)["steps"][-1]["state"]))
        with self.assertRaises(ValueError):
            run_persisted(doc, self.path)

    def test_two_connections_serialize_updates(self):
        with Authority(self.path) as a, Authority(self.path) as b:
            a.apply(CLAIM)
            b.apply({**CLAIM, "job": "ingest", "worker": "worker-a"})
            a.apply(COMMIT)
            self.assertEqual(b.read()["jobs"]["ingest"]["phase"], "leased")
            self.assertEqual(b.read()["jobs"]["index"]["phase"], "published")

    def test_competing_processes_cannot_both_claim(self):
        with Authority(self.path):
            pass
        code = """
import json, sys
from latchline.sqlite_store import Authority
try:
    with Authority(sys.argv[1]) as db:
        db.apply(json.loads(sys.argv[2]))
except ValueError:
    sys.exit(2)
"""
        children = []
        for worker in ("worker-a", "worker-b"):
            children.append(subprocess.Popen(
                [sys.executable, "-c", code, str(self.path),
                 json.dumps({**CLAIM, "worker": worker})], cwd=ROOT / "scripts"))
        try:
            self.assertEqual(sorted(p.wait(timeout=10) for p in children), [0, 2])
        finally:
            for p in children:
                if p.poll() is None:
                    p.kill()
                    p.wait()
        with Authority(self.path) as db:
            record = db.read()["jobs"]["index"]
            self.assertEqual(record["phase"], "leased")
            self.assertEqual(record["epoch"], 1)
            self.assertIn(record["owner"], ("worker-a", "worker-b"))

    def test_wrong_expectation_rolls_back(self):
        with Authority(self.path) as db:
            with self.assertRaises(ValueError):
                db.apply({**CLAIM, "expect": "rejected"})
            self.assertEqual(db.read(), durable(initial()))
            db.apply(CLAIM)
            before = db.read()
            with self.assertRaises(ValueError):
                db.apply({**COMMIT, "token": True})
            self.assertEqual(db.read(), before)

    def test_rejected_and_retry(self):
        with Authority(self.path) as db:
            db.apply(CLAIM)
            before = db.read()
            db.apply({**COMMIT, "token": 2, "expect": "rejected"})
            self.assertEqual(db.read(), before)
            db.apply(COMMIT)
            db.apply(ACK)
            after = db.read()
            db.apply(ACK)
            self.assertEqual(db.read(), after)

    def test_missing_row_fails_closed(self):
        with Authority(self.path) as db:
            db.apply(CLAIM)
            db.connection.execute("DELETE FROM authority")
        with self.assertRaises(ValueError):
            with Authority(self.path):
                pass

    def test_invalid_records_rejected_without_repair(self):
        with Authority(self.path):
            pass
        original = durable(initial())
        def changed(last="index", **fields):
            record = durable(initial())
            record["jobs"]["index"].update(fields)
            record["lastJob"] = last
            return record
        malformed = [
            "not json", "null", "[]", '{"jobs": {}, "jobs": {}, "lastJob": "no-job"}',
            json.dumps({"jobs": original["jobs"], "lastJob": "bogus"}),
            json.dumps({"jobs": original["jobs"], "lastJob": "index"}),
            json.dumps({**original, "online": True}),
            json.dumps({"jobs": {"index": original["jobs"]["index"]}, "lastJob": "no-job"}),
            json.dumps(changed(epoch=True)), json.dumps(changed(acked=0)),
            json.dumps(changed(phase="leased", epoch=1)),
            json.dumps(changed(phase="published", epoch=1, owner="worker-b", published=2)),
            json.dumps(changed(phase="exhausted", epoch=1)),
            json.dumps(changed(phase="cancelled", epoch=1, acked=True)),
            json.dumps(changed(phase="ready", epoch=2)),
            json.dumps(changed(phase="leased", epoch=1, owner="worker-a", published=1)),
            json.dumps(changed(phase="leased", epoch=1, owner="worker-a", acked=True)),
            json.dumps(changed(phase="published", epoch=1, owner="no-worker", published=1)),
            json.dumps(changed(phase="cancelled", epoch=1, owner="worker-a")),
            json.dumps(changed(phase="exhausted", epoch=2, published=1)),
            json.dumps(changed(phase="ready", epoch=1, owner="worker-b")),
            json.dumps(changed(phase="leased", epoch=1, owner=[])),
            json.dumps(changed(phase="ready", epoch=1.0)),
            json.dumps(changed(phase="ready", epoch=1, published=False)),
            json.dumps(changed(phase="ready", epoch=1, acked=None)),
            json.dumps(changed(last="no-job", phase="ready", epoch=1)),
        ]
        for raw in malformed:
            with self.subTest(raw=raw):
                with sqlite3.connect(self.path) as db:
                    db.execute("UPDATE authority SET state=?", (raw,))
                with self.assertRaises(ValueError):
                    with Authority(self.path):
                        pass
                with sqlite3.connect(self.path) as db:
                    self.assertEqual(db.execute("SELECT state FROM authority").fetchone()[0], raw)

    def test_invalid_record_after_open_blocks_update(self):
        with Authority(self.path) as db:
            db.apply(CLAIM)
            raw = '{"jobs": {}, "lastJob": "index"}'
            with sqlite3.connect(self.path) as other:
                other.execute("UPDATE authority SET state=?", (raw,))
            with self.assertRaises(ValueError):
                db.apply(COMMIT)
            self.assertEqual(db.connection.execute("SELECT state FROM authority").fetchone()[0], raw)

    def test_noncanonical_schema_and_extra_rows_fail_closed(self):
        with Authority(self.path):
            pass
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA ignore_check_constraints=ON")
            db.execute("INSERT INTO authority VALUES (2, ?)", (json.dumps(durable(initial())),))
        with self.assertRaises(ValueError):
            with Authority(self.path):
                pass
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM authority").fetchone()[0], 2)
            db.execute("DELETE FROM authority WHERE id=2")
            db.execute("ALTER TABLE authority ADD COLUMN other TEXT")
        with self.assertRaises(ValueError):
            with Authority(self.path):
                pass

    def test_wrong_schema_version_and_unversioned_content(self):
        with Authority(self.path):
            pass
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA user_version=2")
        with self.assertRaises(ValueError):
            with Authority(self.path):
                pass
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            db.execute("PRAGMA user_version=0")
        with self.assertRaises(ValueError):
            with Authority(self.path):
                pass
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM authority").fetchone()[0], 1)

    def test_unexpected_trigger_blocks_reopening(self):
        with Authority(self.path):
            pass
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TRIGGER tamper AFTER UPDATE ON authority "
                       "BEGIN DELETE FROM authority; END")
        with self.assertRaises(ValueError):
            with Authority(self.path):
                pass

    def kill(self, point):
        code = """
import json, os, sys
from latchline.sqlite_store import Authority
with Authority(sys.argv[1]) as db:
    db.apply(json.loads(sys.argv[2]), checkpoint=lambda p: os._exit(73) if p == sys.argv[3] else None)
"""
        child = subprocess.run([sys.executable, "-c", code, str(self.path),
                                json.dumps(COMMIT), point], cwd=ROOT / "scripts")
        self.assertEqual(child.returncode, 73)

    def test_exit_before_commit_rolls_back(self):
        with Authority(self.path) as db:
            db.apply(CLAIM)
            before = db.read()
        self.kill("before_commit")
        with Authority(self.path) as db:
            self.assertEqual(db.read(), before)
            db.apply(COMMIT)

    def test_exit_after_commit_before_reply_preserves_authority(self):
        with Authority(self.path) as db:
            db.apply(CLAIM)
            db.apply({**CLAIM, "job": "ingest"})
            db.apply({"action": "cancel", "job": "ingest", "expect": "applied"})
        self.kill("after_commit")
        with Authority(self.path) as db:
            before = db.read()
            self.assertEqual(before["jobs"]["index"]["phase"], "published")
            self.assertEqual(before["jobs"]["ingest"]["phase"], "cancelled")
            db.apply({**COMMIT, "expect": "rejected"})
            self.assertEqual(db.read(), before)
            db.apply(ACK)
            self.assertTrue(db.read()["jobs"]["index"]["acked"])
            self.assertEqual(db.read()["jobs"]["ingest"], before["jobs"]["ingest"])


if __name__ == "__main__":
    unittest.main()
