"""Exercise the JSON scenario CLI and compare its trajectory with TLC."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from latchline.scenario import run, verify

FIXTURES = Path(sys.argv.pop())
ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/recovered-pair.json"


class ScenarioTests(unittest.TestCase):
    def example(self):
        return json.loads(EXAMPLE.read_text())

    def test_mixed_recovery(self):
        receipt = run(self.example())
        self.assertEqual(len(receipt["steps"]), 9)
        self.assertEqual([s["result"] for s in receipt["steps"]].count("rejected"), 2)
        end = receipt["steps"][-1]["state"]
        self.assertEqual(end["jobs"]["ingest"]["phase"], "cancelled")
        self.assertTrue(end["jobs"]["index"]["acked"])
        self.assertTrue(end["interruptedPair"])
        verify(self.example(), receipt)

    def test_rejected_steps_preserve_state(self):
        steps = run(self.example())["steps"]
        for i in (5, 7):
            self.assertEqual(steps[i]["state"], steps[i - 1]["state"])

    def test_wrong_expected_outcome(self):
        doc = self.example()
        doc["steps"][0]["expect"] = "rejected"
        with self.assertRaises(ValueError):
            run(doc)

    def test_malformed_not_treated_as_disabled(self):
        for step in (
            {"action": "commit", "job": "ingest", "worker": "worker-a", "token": True},
            {"action": "claim", "job": "missing", "worker": "worker-a"},
            {"action": "crash", "token": 1},
            {"action": "unknown"},
            {"action": [], "job": "ingest"},
        ):
            with self.subTest(step=step), self.assertRaises(ValueError):
                run({"version": 1, "steps": [{**step, "expect": "rejected"}]})
        for version in (True, 1.0, 2, None):
            with self.assertRaises(ValueError):
                run({"version": version, "steps": self.example()["steps"]})

    def test_tampered_receipt(self):
        doc = self.example()
        receipt = run(doc)
        for key, value in (("acked", 1), ("published", 0), ("owner", "worker-a")):
            forged = copy.deepcopy(receipt)
            forged["steps"][-1]["state"]["jobs"]["index"][key] = value
            with self.assertRaises(ValueError):
                verify(doc, forged)
        receipt["steps"].pop()
        with self.assertRaises(ValueError):
            verify(doc, receipt)

    def test_actual_tlc_witness_trajectory(self):
        witness = json.loads((FIXTURES / "PairRestartWitness.json").read_text())["counterexample"]
        names = {"PRClaim": "claim", "PRCancel": "cancel", "PRCommit": "commit",
                 "PRAck": "ack", "PRCrash": "crash", "PRRecover": "recover", "PRExpire": "expire"}
        keys = {"j": "job", "w": "worker", "token": "token"}
        steps = [{"action": names[a["name"]], "expect": "applied",
                  **{keys[k]: v for k, v in a.get("context", {}).items()}}
                 for _, a, _ in witness["action"]]
        receipt = run({"version": 1, "steps": steps})
        self.assertEqual([s["state"] for s in receipt["steps"]],
                         [s[1] for s in witness["state"][1:]])

    def test_cli_roundtrip_and_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "receipt.json"
            cmd = [sys.executable, str(ROOT / "scripts/scenario.py")]
            built = subprocess.run(cmd + ["run", str(EXAMPLE)], capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr)
            path.write_text(built.stdout)
            verified = subprocess.run(cmd + ["verify", str(EXAMPLE), str(path)], capture_output=True)
            self.assertEqual(verified.returncode, 0, verified.stderr)
            path.write_text('{"version":1,"version":1,"steps":[]}')
            bad = subprocess.run(cmd + ["run", str(path)], capture_output=True)
            self.assertEqual(bad.returncode, 2)
            self.assertEqual(bad.stdout, b"")


if __name__ == "__main__":
    unittest.main()
