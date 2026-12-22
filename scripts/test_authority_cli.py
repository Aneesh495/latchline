"""Exercise the operational interface across independent processes."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "authority_cli.py"


class AuthorityCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "authority #1?.db"

    def args(self, *args):
        return [sys.executable, str(CLI), str(self.path), *args]

    def call(self, *args, code=0):
        p = subprocess.run(self.args(*args), capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode, code, p.stderr)
        if code < 2:
            self.assertEqual(p.stderr, "")
            return json.loads(p.stdout)
        self.assertEqual(p.stdout, "")
        return p.stderr

    def test_no_implicit_creation_or_reinitialization(self):
        self.call("status", code=2)
        self.call("claim", "index", "worker-a", code=2)
        self.assertFalse(self.path.exists())
        self.path.touch()
        self.call("status", code=2)
        self.assertEqual(self.path.stat().st_size, 0)
        self.call("init", code=2)
        self.path.unlink()
        initial = self.call("init")
        self.assertEqual(initial["state"], self.call("status")["state"])
        self.call("init", code=2)
        self.assertEqual(initial["state"], self.call("status")["state"])

    def test_independent_command_receipts(self):
        self.call("init")
        claim = self.call("claim", "index", "worker-a")
        self.assertEqual(claim["result"], "applied")
        self.assertEqual(claim["state"]["jobs"]["index"]["epoch"], 1)
        rejected = self.call("commit", "index", "worker-b", "1", code=1)
        self.assertEqual(rejected["result"], "rejected")
        self.assertEqual(rejected["state"], claim["state"])
        self.call("expire", "index")
        self.call("claim", "index", "worker-b")
        stale = self.call("commit", "index", "worker-a", "1", code=1)
        self.assertEqual(stale["result"], "rejected")
        self.call("cancel", "ingest", code=1)
        published = self.call("commit", "index", "worker-b", "2")
        self.assertEqual(published["state"]["jobs"]["index"]["published"], 2)
        ack = self.call("ack", "index", "worker-b", "2")
        self.assertEqual(ack, self.call("ack", "index", "worker-b", "2"))
        self.assertTrue(ack["state"]["jobs"]["index"]["acked"])
        self.assertEqual(ack["state"], self.call("status")["state"])

    def test_malformed_and_corrupt_inputs_do_not_mutate(self):
        self.call("init")
        before = self.call("status")
        self.call("commit", "index", "worker-a", "0", code=2)
        self.call("claim", "unknown", "worker-a", code=2)
        self.assertEqual(before, self.call("status"))
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE authority SET state='not json'")
        self.call("claim", "index", "worker-a", code=2)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT state FROM authority").fetchone()[0], "not json")

    def test_racing_claims_return_distinct_receipts(self):
        self.call("init")
        children = [subprocess.Popen(self.args("claim", "index", worker),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    for worker in ("worker-a", "worker-b")]
        outcomes = []
        try:
            for child in children:
                out, err = child.communicate(timeout=15)
                self.assertEqual(err, "")
                outcomes.append((child.returncode, json.loads(out)))
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                    child.communicate()
        outcomes.sort(key=lambda outcome: outcome[0])
        self.assertEqual([code for code, _ in outcomes], [0, 1])
        self.assertEqual([receipt["result"] for _, receipt in outcomes], ["applied", "rejected"])
        self.assertEqual(outcomes[0][1]["state"], outcomes[1][1]["state"])
        self.assertEqual(outcomes[0][1]["state"], self.call("status")["state"])


if __name__ == "__main__":
    unittest.main()
