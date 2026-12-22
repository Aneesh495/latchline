"""Mutation controls against real two-job traces from the check harness."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPLAY = Path(__file__).with_name("replay_pair.py")
TRACE_DIR = Path(sys.argv.pop(1))


class PairReplayTests(unittest.TestCase):
    def invoke(self, mode, document=None):
        if document is None:
            return subprocess.run([sys.executable, str(REPLAY), mode, str(TRACE_DIR / f"{mode}.json")],
                                  text=True, capture_output=True, timeout=10)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "altered.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            return subprocess.run([sys.executable, str(REPLAY), mode, str(path)],
                                  text=True, capture_output=True, timeout=10)

    def read(self, mode):
        return json.loads((TRACE_DIR / f"{mode}.json").read_text(encoding="utf-8"))

    def assert_rejected(self, mode, document):
        result = self.invoke(mode, document)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Trace rejected:", result.stderr)
        self.assertNotIn("Verified", result.stdout)

    def test_fault_names_the_unrelated_job(self):
        result = self.invoke("PairCrossExpiry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("non-target records changed:", result.stdout)
        self.assertIn("JobIsolation", result.stdout)

    def test_witness_has_both_terminal_outcomes(self):
        result = self.invoke("PairMixedWitness")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("exhausted@2", result.stdout)
        self.assertIn("(acknowledged)", result.stdout)
        self.assertIn("NoMixedOutcome", result.stdout)

    def test_rejects_witness_with_forged_other_job(self):
        mode = "PairMixedWitness"
        document = self.read(mode)
        trace = document["counterexample"]
        final = trace["action"][-1][2][1]
        other, = (j for j in final["jobs"] if j != final["lastJob"])
        for field, value in [("epoch", 1), ("published", 1), ("acked", True)]:
            with self.subTest(field=field):
                forged = deepcopy(document)
                change = forged["counterexample"]
                for snapshot in [change["action"][-1][2], change["state"][-1]]:
                    snapshot[1]["jobs"][other][field] = value
                self.assert_rejected(mode, forged)

    def test_rejects_disabled_or_noninteger_ack_token(self):
        mode = "PairMixedWitness"
        document = self.read(mode)
        for token in (0, 2, True):
            with self.subTest(token=token):
                forged = deepcopy(document)
                forged["counterexample"]["action"][-1][1]["context"]["token"] = token
                self.assert_rejected(mode, forged)

    def test_rejects_missing_terminal_step_and_wrong_profile(self):
        mode = "PairCrossExpiry"
        document = self.read(mode)
        self.assert_rejected("PairMixedWitness", document)
        document["counterexample"]["action"].pop()
        document["counterexample"]["state"].pop()
        self.assert_rejected(mode, document)

    def test_rejects_action_state_disagreement(self):
        mode = "PairMixedWitness"
        document = self.read(mode)
        t = document["counterexample"]
        t["action"][0][1]["context"]["j"] = "index" if t["action"][0][1]["context"]["j"] == "ingest" else "ingest"
        self.assert_rejected(mode, document)


if __name__ == "__main__":
    unittest.main()
