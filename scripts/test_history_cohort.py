"""Check repeated plan experiments without pretending to estimate scheduler odds."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_history import history, CLAIM, EXPIRE
from test_history_compare import competing, PLAN

ROOT = Path(__file__).resolve().parent

def shifted(document, offset):
    result = deepcopy(document)
    for row in result["operations"]:
        row["start_ns"] += offset
        row["end_ns"] += offset
    return result


class CohortTests(unittest.TestCase):
    def summarize(self, documents, plan=PLAN):
        from latchline.history import summarize
        return summarize(documents, plan=plan)

    def test_group_exact_observations_not_timestamps(self):
        a, b = competing()
        report = self.summarize([a, b, shifted(a, 1000)])
        self.assertEqual(report["kind"], "model-verified-cohort")
        self.assertEqual(report["capture_count"], 3)
        self.assertEqual([group["capture_indices"] for group in report["outcomes"]], [[0, 2], [1]])
        self.assertEqual([group["count"] for group in report["outcomes"]], [2, 1])
        self.assertEqual(report["operation_results"], [
            {"operation_index": 0, "applied": 2, "rejected": 1},
            {"operation_index": 1, "applied": 1, "rejected": 2},
        ])
        self.assertEqual(report["outcomes"][0]["final"], a["final"])
        self.assertEqual(report["outcomes"][1]["receipts"], [row["receipt"] for row in b["operations"]])
        self.assertNotIn("tlc_certified", report)

    def test_identical_final_with_different_intermediate_receipts(self):
        a = CLAIM
        b = {**CLAIM, "job": "ingest"}
        left = history([a, b, EXPIRE], [(0, 5)] * 2 + [(6, 7)])
        right = history([b, a, EXPIRE], [(0, 5)] * 2 + [(6, 7)])
        right["operations"][:2] = right["operations"][:2][::-1]
        result = self.summarize([left, right], {"version": 1, "batches": [[a, b], [EXPIRE]]})
        self.assertEqual(len(result["outcomes"]), 2)
        self.assertEqual(result["outcomes"][0]["final"], result["outcomes"][1]["final"])

    def test_duplicate_or_invalid_capture_refused(self):
        a, b = competing()
        bad = deepcopy(b)
        bad["operations"][0]["receipt"]["result"] = "applied"
        for group in ([], [a], [a, deepcopy(a)], [a, b, bad], [a, b] * 501):
            with self.subTest(size=len(group)), self.assertRaises(ValueError):
                self.summarize(group)
        with self.assertRaises(ValueError):
            self.summarize([a, b], None)

    def test_cli_rejects_entire_invalid_cohort_without_partial_json(self):
        a, b = competing()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second, plan = [root / name for name in ("first.json", "second.json", "plan.json")]
            for path, doc in zip((first, second, plan), (a, b, PLAN)):
                path.write_text(json.dumps(doc))
            alias = root / "alias.json"
            alias.symlink_to(first)
            command = [sys.executable, "-m", "latchline.history", str(first)]
            def run(*args):
                return subprocess.run(command + list(map(str, args)), env=dict(os.environ, PYTHONPATH=str(ROOT)),
                                      cwd=root, capture_output=True, text=True, timeout=20)
            valid = run("--cohort", second, "--plan", plan)
            self.assertEqual(valid.returncode, 0, valid.stderr)
            self.assertEqual(json.loads(valid.stdout), self.summarize([a, b]))
            for args in (
                ("--cohort", second), ("--cohort", alias, "--plan", plan),
                ("--cohort", second, "--plan", plan, "--explain"),
                ("--cohort", second, "--plan", plan, "--compare", second),
            ):
                invalid = run(*args)
                self.assertEqual(invalid.returncode, 2, invalid.stderr)
                self.assertFalse(invalid.stdout)
            second.write_text(json.dumps(a, sort_keys=True))
            invalid = run("--cohort", second, "--plan", plan)
            self.assertEqual(invalid.returncode, 2)
            self.assertFalse(invalid.stdout)


if __name__ == "__main__":
    unittest.main()
