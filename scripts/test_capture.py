"""Capture real CLI operations on an isolated SQLite authority."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from latchline.capture import capture, save
from latchline.history import MAX_OPERATIONS, verify
from test_history import CLAIM, COMMIT, EXPIRE

ROOT = Path(__file__).resolve().parent
OTHER_CLAIM = {**CLAIM, "worker": "worker-b"}
PLAN = {"version": 1, "batches": [[CLAIM, OTHER_CLAIM], [COMMIT], [EXPIRE]]}


class CaptureTests(unittest.TestCase):
    def setUp(self):
        # Source checkout entry point, not a fake authority.
        env = patch.dict(os.environ, {"PYTHONPATH": str(ROOT)})
        env.start()
        self.addCleanup(env.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_real_concurrent_calls_and_realtime_bounds(self):
        doc = capture(PLAN)
        self.assertEqual(len(doc["operations"]), 4)
        self.assertEqual(sorted(row["receipt"]["result"]
                         for row in doc["operations"][:2]), ["applied", "rejected"])
        self.assertEqual([row["command"] for row in doc["operations"]],
                         [CLAIM, OTHER_CLAIM, COMMIT, EXPIRE])
        for row in doc["operations"]:
            self.assertGreaterEqual(row["end_ns"], row["start_ns"])
        self.assertLessEqual(max(row["end_ns"] for row in doc["operations"][:2]),
                             doc["operations"][2]["start_ns"])
        self.assertLessEqual(doc["operations"][2]["end_ns"], doc["operations"][3]["start_ns"])
        self.assertEqual(len(verify(doc)), 4)
        self.assertEqual(doc["final"], doc["operations"][-1]["receipt"]["state"])

    def test_empty_plan_and_maximum(self):
        empty = capture({"version": 1, "batches": []})
        self.assertEqual(verify(empty), ())
        self.assertEqual(empty["initial"], empty["final"])
        full = capture({"version": 1, "batches": [[EXPIRE] * MAX_OPERATIONS]})
        self.assertEqual(len(verify(full)), MAX_OPERATIONS)
        self.assertTrue(all(row["receipt"]["result"] == "rejected"
                            for row in full["operations"]))

    def test_plan_is_fully_validated_before_starting_children(self):
        invalid = [
            {"version": True, "batches": []},
            {"version": 1, "batches": [], "database": "existing.db"},
            {"version": 1, "batches": [{}]},
            {"version": 1, "batches": [[]]},
            {"version": 1, "batches": [[EXPIRE] * (MAX_OPERATIONS + 1)]},
            {"version": 1, "batches": [[CLAIM], [{"action": "crash"}]]},
            {"version": 1, "batches": [[{**COMMIT, "token": True}]]},
            {"version": 1, "batches": [[{**CLAIM, "expect": "applied"}]]},
        ]
        with patch("latchline.capture.subprocess.run") as child:
            for plan in invalid:
                with self.subTest(plan=plan), self.assertRaises(ValueError):
                    capture(plan)
            child.assert_not_called()

    def test_capture_refuses_corrupt_child_receipt_or_exit(self):
        # Actual source output for initial receipt and an operation.
        real = capture({"version": 1, "batches": [[CLAIM]]})
        initial_receipt = {"version": 1, "result": "initialized", "state": real["initial"]}
        applied = real["operations"][0]["receipt"]
        final_receipt = {"version": 1, "result": "read", "state": real["final"]}
        def response(code, payload, stderr=""):
            return subprocess.CompletedProcess([], code, json.dumps(payload), stderr)
        for bad in (response(2, applied), response(1, applied), response(0, applied, "failure"),
                    response(0, {**applied, "version": True}),
                    response(0, {**applied, "state": real["initial"]})):
            with self.subTest(bad=bad), patch("latchline.capture.subprocess.run",
                    side_effect=[response(0, initial_receipt), bad, response(0, final_receipt)]):
                with self.assertRaises(ValueError):
                    capture({"version": 1, "batches": [[CLAIM]]})

    def test_invalid_snapshot_and_duplicate_receipt_do_not_certify_capture(self):
        real = capture({"version": 1, "batches": [[CLAIM]]})
        noninitial = {"version": 1, "result": "initialized", "state": real["final"]}
        matching_final = {"version": 1, "result": "read", "state": real["final"]}
        with patch("latchline.capture.subprocess.run", side_effect=[
            subprocess.CompletedProcess([], 0, json.dumps(noninitial), ""),
            subprocess.CompletedProcess([], 0, json.dumps(matching_final), ""),
        ]):
            with self.assertRaisesRegex(ValueError, "fresh initial state"):
                capture({"version": 1, "batches": []})

        legitimate = {"version": 1, "result": "initialized", "state": real["initial"]}
        duplicate = json.dumps(legitimate).replace('"version": 1', '"version": 2, "version": 1')
        with patch("latchline.capture.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0, duplicate, "")):
            with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
                capture({"version": 1, "batches": []})

    def test_output_never_replaces_existing_path_or_symlink(self):
        doc = capture({"version": 1, "batches": [[CLAIM]]})
        output = self.root / "captured #?.json"
        save(doc, output)
        original = output.read_bytes()
        self.assertEqual(json.loads(original), doc)
        with self.assertRaises(FileExistsError):
            save(doc, output)
        alias = self.root / "alias.json"
        alias.symlink_to(output)
        with self.assertRaises(FileExistsError):
            save(doc, alias)
        self.assertEqual(output.read_bytes(), original)
        invalid = self.root / "invalid.json"
        bad = deepcopy(doc)
        bad["operations"][0]["receipt"]["state"] = bad["initial"]
        with self.assertRaises(ValueError):
            save(bad, invalid)
        self.assertFalse(invalid.exists())
        self.assertEqual(set(self.root.iterdir()), {output, alias})

    def test_capture_cli_does_not_publish_invalid_plan(self):
        source, output = self.root / "plan.json", self.root / "history.json"
        source.write_text('{"version":1,"batches":[],"batches":[]}')
        def run():
            return subprocess.run([sys.executable, "-m", "latchline.capture",
                                   str(source), str(output)], cwd=self.root,
                                  capture_output=True, text=True, timeout=30)
        bad = run()
        self.assertEqual(bad.returncode, 2, bad.stderr)
        self.assertFalse(bad.stdout)
        self.assertFalse(output.exists())
        source.write_text(json.dumps(PLAN))
        ok = run()
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(len(verify(json.loads(output.read_bytes()))), 4)
        original = output.read_bytes()
        duplicate = run()
        self.assertEqual(duplicate.returncode, 2, duplicate.stderr)
        self.assertFalse(duplicate.stdout)
        self.assertEqual(output.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
