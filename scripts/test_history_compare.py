"""Compare the same planned experiment without assuming a scheduler order."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_history import history, CLAIM, COMMIT, EXPIRE

ROOT = Path(__file__).resolve().parent
OTHER = {**CLAIM, "worker": "worker-b"}
PLAN = {"version": 1, "batches": [[CLAIM, OTHER]]}


def competing():
    left = history([CLAIM, OTHER], [(0, 10), (0, 10)])
    right = history([OTHER, CLAIM], [(100, 200), (100, 200)])
    right["operations"].reverse()
    return left, right


class CompareHistoryTests(unittest.TestCase):
    def compare(self, left, right, plan=PLAN):
        from latchline.history import compare
        return compare(left, right, plan=plan)

    def test_competition_aligns_by_plan_position_not_serial_order(self):
        left, right = competing()
        result = self.compare(left, right)
        self.assertEqual(result["kind"], "model-verified-comparison")
        self.assertEqual(result["left_witness"], [0, 1])
        self.assertEqual(result["right_witness"], [1, 0])
        self.assertEqual(result["result_changes"], [
            {"operation_index": 0, "command": CLAIM, "left": "applied", "right": "rejected"},
            {"operation_index": 1, "command": OTHER, "left": "rejected", "right": "applied"},
        ])
        self.assertEqual(result["receipt_state_changes"], [0, 1])
        self.assertEqual(result["final_changes"], [
            {"path": ["jobs", "index", "owner"], "left": "worker-a", "right": "worker-b"},
        ])
        self.assertNotIn("tlc_certified", result)

    def test_clock_shift_alone_is_not_an_observable_difference(self):
        left, _ = competing()
        right = deepcopy(left)
        for row in right["operations"]:
            row["start_ns"] += 123_456_789
            row["end_ns"] += 123_456_789
        result = self.compare(left, right)
        self.assertEqual(result["result_changes"], [])
        self.assertEqual(result["receipt_state_changes"], [])
        self.assertEqual(result["final_changes"], [])

    def test_equal_final_different_intermediate_states(self):
        a = CLAIM
        b = {**CLAIM, "job": "ingest"}
        left = history([a, b, EXPIRE], [(0, 5)] * 2 + [(6, 7)])
        right = history([b, a, EXPIRE], [(0, 5)] * 2 + [(6, 7)])
        right["operations"][:2] = right["operations"][:2][::-1]
        result = self.compare(left, right, {"version": 1, "batches": [[a, b], [EXPIRE]]})
        self.assertEqual(result["result_changes"], [])
        self.assertEqual(result["final_changes"], [])
        self.assertEqual(result["receipt_state_changes"], [0, 1])

    def test_duplicate_commands_remain_distinct_and_empty_is_valid(self):
        plan = {"version": 1, "batches": [[CLAIM, CLAIM]]}
        left = history([CLAIM, CLAIM], [(0, 5)] * 2)
        right = deepcopy(left)
        right["operations"].reverse()
        self.assertEqual([r["operation_index"] for r in self.compare(left, right, plan)["result_changes"]], [0, 1])
        empty = self.compare(history([]), history([]), {"version": 1, "batches": []})
        self.assertEqual(empty["left_witness"], [])
        self.assertEqual(empty["final_changes"], [])

    def test_invalid_or_incomplete_capture_refused(self):
        left, right = competing()
        for mutate in (
            lambda d: d["operations"].pop(),
            lambda d: d["operations"].reverse(),
            lambda d: d["operations"][0]["receipt"].update(result="applied"),
            lambda d: d.update(final=d["initial"]),
        ):
            bad = deepcopy(right)
            mutate(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.compare(left, bad)
        with self.assertRaises(ValueError):
            self.compare(left, right, None)

    def test_cli_requires_plan_and_refuses_proof_flags_and_bad_input(self):
        left, right = competing()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / name for name in ("left.json", "right.json", "plan.json")]
            for path, doc in zip(paths, (left, right, PLAN)):
                path.write_text(json.dumps(doc))
            env = dict(os.environ, PYTHONPATH=str(ROOT))
            cmd = [sys.executable, "-m", "latchline.history", str(paths[0]), "--compare", str(paths[1])]
            def run(args):
                return subprocess.run(cmd + [str(a) for a in args], cwd=root, env=env,
                                      capture_output=True, text=True, timeout=20)
            valid = run(["--plan", paths[2]])
            self.assertEqual(valid.returncode, 0, valid.stderr)
            self.assertEqual(json.loads(valid.stdout), self.compare(left, right))
            for opts in ([], ["--plan", paths[2], "--diagnose"], ["--plan", paths[2], "--explain"],
                         ["--plan", paths[2], "--tlc-jar", root / "missing.jar"],
                         ["--plan", paths[2], "--trace-input", root / "missing.json"]):
                invalid = run(opts)
                self.assertEqual(invalid.returncode, 2)
                self.assertFalse(invalid.stdout)
            paths[2].write_text("null")
            invalid = run(["--plan", paths[2]])
            self.assertEqual(invalid.returncode, 2)
            self.assertFalse(invalid.stdout)


if __name__ == "__main__":
    unittest.main()
