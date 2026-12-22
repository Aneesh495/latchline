"""Real process exits bracket the SQLite authority transaction."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from replay_pair_restart import initial, durable
from scenario import run
from sqlite_store import Authority, run_persisted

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
from sqlite_store import Authority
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

    def kill(self, point):
        code = """
import json, os, sys
from sqlite_store import Authority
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
