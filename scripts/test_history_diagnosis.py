"""Failed searches expose a maximum matching prefix, not a success proof."""
from copy import deepcopy
from itertools import permutations
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

from latchline.history import diagnose, serial_order
from latchline.replay_pair import GuardRejected
from latchline.replay_pair_restart import durable, step
from latchline.scenario import MODE, command
from test_history import history, CLAIM, COMMIT, CANCEL, EXPIRE


def exhaustive_prefix(document):
    """Independent oracle for tiny histories, including alternative prefixes."""
    rows = document["operations"]
    best = ()
    for order in permutations(range(len(rows))):
        current = {**document["initial"], "online": True, "interruptedPair": False}
        done = []
        for i in order:
            row = rows[i]
            if any(j not in done and other["end_ns"] < row["start_ns"]
                   for j, other in enumerate(rows)):
                break
            try:
                current = step(current, command({**row["command"], "expect": "applied"}), MODE)
            except GuardRejected:
                result = "rejected"
            else:
                result = "applied"
            if row["receipt"] != {"version": 1, "result": result, "state": durable(current)}:
                break
            done.append(i)
        if len(done) > len(best):
            best = tuple(done)
    return best


class DiagnosisTests(unittest.TestCase):
    def test_precedence_and_receipt_mismatch(self):
        doc = history([CLAIM, COMMIT], [(2, 3), (0, 1)])
        saved = deepcopy(doc)
        report = diagnose(doc)
        self.assertEqual(report["longest_matching_prefix"], [])
        self.assertEqual(report["kind"], "no-legal-serial-order")
        blocked, mismatch = report["remaining"]
        self.assertEqual(blocked["operation_index"], 0)
        self.assertEqual(blocked["blocked_by"], [1])
        self.assertEqual(mismatch["operation_index"], 1)
        self.assertEqual(mismatch["expected_receipt"]["result"], "rejected")
        self.assertEqual(mismatch["observed_receipt"]["result"], "applied")
        self.assertEqual(mismatch["guard_reason"], "phase")
        self.assertEqual(doc, saved)

    def test_complete_receipts_wrong_final_distinct_from_receipt_failure(self):
        doc = history([CLAIM, COMMIT])
        doc["final"] = doc["initial"]
        report = diagnose(doc)
        self.assertEqual(report["longest_matching_prefix"], [0, 1])
        self.assertEqual(report["remaining"], [])
        self.assertFalse(report["final_matches"])
        self.assertEqual(report["prefix_state"], doc["operations"][1]["receipt"]["state"])
        self.assertEqual(report["observed_final"], doc["final"])

    def test_empty_and_valid_history(self):
        doc = history([])
        self.assertIsNone(diagnose(doc))
        doc = history([CLAIM, COMMIT])
        self.assertIsNone(diagnose(doc))

    def test_longest_prefix_is_not_first_dead_end(self):
        doc = history([CLAIM, CLAIM, CLAIM, CLAIM, CANCEL], [(0, 1)]*5)
        rows = doc["operations"]
        doc["operations"] = [rows[0], rows[4], rows[1], rows[2], rows[3]]
        doc["final"] = doc["initial"]
        # Choosing cancel immediately after claim matches its receipt but
        # strands three earlier rejected claims. Exhaustive search must
        # find the complete observation-compatible order instead.
        report = diagnose(doc)
        self.assertEqual(report["longest_matching_prefix"], [0, 2, 3, 4, 1])
        self.assertFalse(report["final_matches"])
        self.assertEqual(report["remaining"], [])

    def test_longest_prefix_matches_independent_oracle(self):
        rng = random.Random(862)
        samples = 0
        for _ in range(70):
            doc = history([rng.choice([CLAIM, COMMIT, EXPIRE, CANCEL]) for _ in range(5)],
                          [(rng.randrange(3), rng.randrange(3, 6)) for _ in range(5)])
            rng.shuffle(doc["operations"])
            chosen = rng.choice(doc["operations"])
            chosen["receipt"]["result"] = ("applied" if chosen["receipt"]["result"] == "rejected"
                                          else "rejected")
            if serial_order(doc) is not None:
                continue
            report = diagnose(doc)
            oracle = exhaustive_prefix(doc)
            self.assertEqual(len(report["longest_matching_prefix"]), len(oracle))
            self.assertEqual(report["operation_count"], 5)
            self.assertGreaterEqual(report["explored_nodes"], 1)
            self.assertEqual(len(report["remaining"]), 5-len(oracle))
            samples += 1
        self.assertGreater(samples, 50)

    def test_cli_diagnostics_only_on_serial_failure(self):
        doc = history([CLAIM, COMMIT])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"history.json"
            def call(*args):
                return subprocess.run([sys.executable, "-m", "latchline.history", str(path), *args],
                                      capture_output=True, text=True,
                                      cwd=Path(__file__).resolve().parent)
            path.write_text(json.dumps(doc))
            result = call("--diagnose")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {"version": 1, "serial_order": [0, 1]})
            doc["final"] = doc["initial"]
            path.write_text(json.dumps(doc))
            bad = call("--diagnose")
            self.assertEqual(bad.returncode, 2)
            self.assertEqual(json.loads(bad.stdout), diagnose(doc))
            self.assertNotIn("serial_order", json.loads(bad.stdout))
            self.assertEqual(call().stdout, "")
            # A malformed document is not a proven impossible serial history.
            doc["extra"] = True
            path.write_text(json.dumps(doc))
            malformed = call("--diagnose")
            self.assertEqual(malformed.returncode, 2)
            self.assertEqual(malformed.stdout, "")

    def test_explicit_plan_barrier_is_explained_even_when_clocks_tie(self):
        doc = history([CLAIM, COMMIT], [(0, 0), (0, 0)])
        doc["operations"].reverse()
        plan = {"version": 1, "batches": [[COMMIT], [CLAIM]]}
        self.assertIsNone(diagnose(doc))
        report = diagnose(doc, plan=plan)
        self.assertEqual(report["longest_matching_prefix"], [])
        self.assertEqual(report["remaining"][1]["blocked_by"], [0])


if __name__ == "__main__":
    unittest.main()
