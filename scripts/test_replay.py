"""Exercise the CLI using real TLC exports and modified copies."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from latchline.replay import step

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

    def test_retry_budget_has_a_distinct_terminal_state(self):
        for mode, expected in (("MissingExhaustion", "ready"),
                               ("ExhaustionWitness", "exhausted")):
            with self.subTest(mode=mode):
                doc = json.loads((TRACES / f"{mode}.json").read_text(encoding="utf-8"))
                run = self.run_trace(mode, doc)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertIn(f"Expire(): {expected} epoch=3 owner=no-worker", run.stdout)
                state = doc["counterexample"]["state"][-1][1]
                self.assertEqual(state["published"], 0)
                self.assertEqual(state["replay"], ["no-worker", 0])

    def test_expired_last_attempt_cannot_be_claimed_or_completed(self):
        mode = "ExhaustionWitness"
        doc = json.loads((TRACES / f"{mode}.json").read_text(encoding="utf-8"))
        state = doc["counterexample"]["state"][-1][1]
        for worker, epochs in state["issued"].items():
            with self.subTest(worker=worker, action="Claim"):
                with self.assertRaisesRegex(ValueError, "not enabled"):
                    step(state, {"name": "Claim", "context": {"w": worker}}, mode)
            for token in epochs:
                for action in ("Commit", "AckRetry"):
                    with self.subTest(worker=worker, token=token, action=action):
                        with self.assertRaisesRegex(ValueError, "not enabled"):
                            step(state, {"name": action,
                                         "context": {"w": worker, "token": token}}, mode)

    def test_cancelled_attempt_cannot_be_reopened_or_acknowledged(self):
        doc = json.loads((TRACES / "CancelWitness.json").read_text(encoding="utf-8"))
        run = self.run_trace("CancelWitness", doc)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Cancel(): cancelled epoch=1 owner=no-worker", run.stdout)
        state = doc["counterexample"]["state"][-1][1]
        self.assertEqual(state["published"], 0)
        self.assertEqual(state["replay"], ["no-worker", 0])
        forbidden = [
            {"name": "Claim", "context": {"w": "worker-b"}},
            {"name": "Expire"},
            {"name": "Cancel"},
            *({"name": name, "context": {"w": "worker-a", "token": 1}}
              for name in ("Commit", "AckRetry", "LateCommit")),
        ]
        for action in forbidden:
            with self.subTest(action=action):
                with self.assertRaisesRegex(ValueError, "not enabled"):
                    step(state, action, "CancelFenced")

    def test_completion_before_cancellation_is_not_revoked(self):
        doc = json.loads((TRACES / "CancelWitness.json").read_text(encoding="utf-8"))
        leased = doc["counterexample"]["state"][1][1]
        won = step(leased, {"name": "Commit", "context": {"w": "worker-a", "token": 1}},
                   "CancelFenced")
        self.assertEqual(won["published"], 1)
        with self.assertRaisesRegex(ValueError, "not enabled"):
            step(won, {"name": "Cancel"}, "CancelFenced")

    def test_late_finish_mutant_needs_exact_previously_issued_token(self):
        mode = "CancelLateFinish"
        doc = json.loads((TRACES / f"{mode}.json").read_text(encoding="utf-8"))
        run = self.run_trace(mode, doc)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("LateCommit(worker-a, 1): published", run.stdout)
        self.assertIn("final transition violates CancellationTerminal", run.stdout)
        for context in ({"w": "worker-a", "token": 2},
                        {"w": "worker-b", "token": 1},
                        {"w": "worker-a", "token": True}):
            with self.subTest(context=context):
                tampered = json.loads(json.dumps(doc))
                tampered["counterexample"]["action"][-1][1]["context"] = context
                self.assertEqual(self.run_trace(mode, tampered).returncode, 2)
        tampered = json.loads(json.dumps(doc))
        trace = tampered["counterexample"]
        trace["action"][-1][2][1]["published"] = 0
        trace["state"][-1][1]["published"] = 0
        self.assertEqual(self.run_trace(mode, tampered).returncode, 2)
        self.assertEqual(self.run_trace("CancelWitness", doc).returncode, 2)

    def test_wrong_profile_does_not_pass(self):
        doc = json.loads((TRACES / "LooseReplay.json").read_text(encoding="utf-8"))
        run = self.run_trace("ReplayWitness", doc)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn("not enabled", run.stderr)


if __name__ == "__main__":
    unittest.main()
