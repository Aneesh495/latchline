"""Exercise the CLI using real TLC exports and modified copies."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

TRACES = Path(sys.argv.pop(1))
SCRIPT = Path(__file__).resolve().with_name("replay.py")


class TraceCliTests(unittest.TestCase):
    def run_trace(self, mode, document):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "trace.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            return subprocess.run([sys.executable, str(SCRIPT), mode, str(path)],
                                  check=False, capture_output=True, text=True, timeout=5)

    def test_loose_replay_explains_stale_ack(self):
        doc = json.loads((TRACES / "LooseReplay.json").read_text(encoding="utf-8"))
        run = self.run_trace("LooseReplay", doc)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("published=2 ack=worker-a:1", run.stdout)
        self.assertIn("violates AckMatchesPublication", run.stdout)

    def test_mutations_do_not_pass(self):
        changes = {
            "forged token": lambda t: t["action"][-1][1]["context"].update(token=99),
            "wrong order": lambda t: t["action"].reverse(),
            "changed successor": lambda t: t["action"][-1][2][1].update(published=1),
            "changed state list": lambda t: t["state"][-1][1].update(epoch=3),
            "boolean token": lambda t: t["action"][-1][1]["context"].update(token=True),
            "truncated before failure": lambda t: (t["action"].pop(), t["state"].pop()),
        }
        for name, change in changes.items():
            with self.subTest(name=name):
                doc = json.loads((TRACES / "LooseReplay.json").read_text(encoding="utf-8"))
                change(doc["counterexample"])
                run = self.run_trace("LooseReplay", doc)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertEqual(run.stdout, "")
                self.assertIn("Trace rejected", run.stderr)

    def test_wrong_profile_does_not_pass(self):
        doc = json.loads((TRACES / "LooseReplay.json").read_text(encoding="utf-8"))
        run = self.run_trace("ReplayWitness", doc)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn("not enabled", run.stderr)


if __name__ == "__main__":
    unittest.main()
