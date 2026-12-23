"""Capture plan binding distinguishes legal histories from complete planned histories."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from latchline.history import verify
from latchline.replay_pair_restart import durable, initial
from test_history import history, CLAIM, COMMIT, EXPIRE

ROOT = Path(__file__).resolve().parent
PLAN = {"version": 1, "batches": [[CLAIM], [COMMIT], [EXPIRE]]}


class PlanHistoryTests(unittest.TestCase):
    def test_correct_plan_including_touching_boundaries(self):
        doc = history([CLAIM, COMMIT, EXPIRE], [(0, 1), (1, 2), (2, 3)])
        self.assertEqual(verify(doc, plan=PLAN), (0, 1, 2))
        self.assertEqual(verify(history([]), plan={"version": 1, "batches": []}), ())

    def test_legal_history_omits_rejected_operation(self):
        doc = history([CLAIM, COMMIT])
        self.assertEqual(verify(doc), (0, 1))
        with self.assertRaisesRegex(ValueError, "plan command coverage"):
            verify(doc, plan=PLAN)

    def test_legal_history_can_use_wrong_plan_or_order(self):
        doc = history([CLAIM, COMMIT, EXPIRE], [(0, 10)] * 3)
        merged_plan = {"version": 1, "batches": [[CLAIM, COMMIT, EXPIRE]]}
        self.assertEqual(verify(doc, plan=merged_plan), (0, 1, 2))
        wrong = deepcopy(merged_plan)
        wrong["batches"][0][-1] = {**EXPIRE, "job": "ingest"}
        with self.assertRaisesRegex(ValueError, "plan command coverage"):
            verify(doc, plan=wrong)
        doc["operations"].reverse()
        self.assertEqual(verify(doc), (2, 1, 0))
        with self.assertRaisesRegex(ValueError, "plan command coverage"):
            verify(doc, plan=merged_plan)

    def test_legal_overlap_violates_plan_barrier(self):
        doc = history([CLAIM, COMMIT, EXPIRE], [(0, 4), (1, 2), (5, 6)])
        self.assertEqual(verify(doc), (0, 1, 2))
        with self.assertRaisesRegex(ValueError, "plan batch barrier"):
            verify(doc, plan=PLAN)

    def test_equal_clock_samples_do_not_erase_explicit_batch_order(self):
        doc = history([CLAIM, COMMIT], [(1, 1), (1, 1)])
        doc["operations"].reverse()
        self.assertEqual(verify(doc), (1, 0))
        reverse_plan = {"version": 1, "batches": [[COMMIT], [CLAIM]]}
        with self.assertRaisesRegex(ValueError, "no legal serial order"):
            verify(doc, plan=reverse_plan)

    def test_capture_plan_requires_fresh_initial_state(self):
        doc = history([CLAIM])
        empty = {"version": 1, "operations": [], "initial": doc["final"], "final": doc["final"]}
        self.assertNotEqual(empty["initial"], durable(initial()))
        self.assertEqual(verify(empty), ())
        with self.assertRaisesRegex(ValueError, "fresh initial state"):
            verify(empty, plan={"version": 1, "batches": []})

    def test_invalid_plan_and_cli_failure_before_trace(self):
        doc = history([CLAIM, COMMIT, EXPIRE])
        for bad in ({"version": True, "batches": []}, {"version": 1, "batches": [[]]},
                    {"version": 1, "batches": [[{"action": "crash"}]]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                verify(doc, plan=bad)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trace = root / "trace.json"
            captured, plan = root / "history.json", root / "plan.json"
            captured.write_text(json.dumps(doc))
            plan.write_text(json.dumps(PLAN, indent=2))
            env = dict(os.environ, PYTHONPATH=str(ROOT))
            cmd = [sys.executable, "-m", "latchline.history", str(captured), "--plan", str(plan)]
            valid = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True)
            self.assertEqual(valid.returncode, 0, valid.stderr)
            proof = json.loads(valid.stdout)
            digest = hashlib.sha256(json.dumps(PLAN, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            self.assertEqual(proof["plan_verification"], {"sha256": digest, "batch_sizes": [1, 1, 1], "operations": 3})
            # Explicit JSON null is not equivalent to an absent --plan.
            plan.write_text("null")
            invalid = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True)
            self.assertEqual(invalid.returncode, 2)
            self.assertFalse(invalid.stdout)
            plan.write_text(json.dumps({"version": 1, "batches": [[CLAIM]]}))
            env = dict(os.environ, PYTHONPATH=str(ROOT))
            result = subprocess.run([sys.executable, "-m", "latchline.history", str(captured),
                                     "--plan", str(plan), "--tlc-jar", str(root / "missing.jar"),
                                     "--trace-output", str(trace)], cwd=root, env=env,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("plan command coverage", result.stderr)
            self.assertFalse(result.stdout)
            self.assertFalse(trace.exists())


if __name__ == "__main__":
    unittest.main()
