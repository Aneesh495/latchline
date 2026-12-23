"""Run the shipped experimental plans through the real source CLI."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from latchline.history import explain

ROOT = Path(__file__).resolve().parent
NAMES = ["competing-claims", "independent-jobs", "stale-worker"]


class CaptureGalleryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def run_cli(self, *args, status=0):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        result = subprocess.run([sys.executable, "-m", "latchline.capture", *map(str, args)],
                                cwd=self.root, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def capture_example(self, name):
        output = self.root / (name + ".json")
        proof = json.loads(self.run_cli("--example", name, output).stdout)
        document = json.loads(output.read_text())
        details = explain(document)
        self.assertEqual(proof["serial_order"], details["serial_order"])
        self.assertEqual(details["steps"][-1]["after"], document["final"])
        return document, details

    def test_discoverable_examples(self):
        listing = json.loads(self.run_cli("--list-examples").stdout)
        self.assertEqual(list(listing), NAMES)
        self.assertTrue(all(isinstance(value, str) and value for value in listing.values()))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_export_and_validate_custom_plan(self):
        document = json.loads(self.run_cli("--show-example", "independent-jobs").stdout)
        self.assertEqual([len(batch) for batch in document["batches"]], [2, 2, 2])
        path = self.root / "custom-plan.json"
        # Edit a real packaged plan, then run the ordinary entry point.
        document["batches"] = document["batches"][:2]
        path.write_text(json.dumps(document))
        summary = json.loads(self.run_cli("--validate-plan", path).stdout)
        self.assertEqual(summary, {"version": 1, "batch_sizes": [2, 2], "operations": 4})
        self.assertEqual(set(self.root.iterdir()), {path})
        output = self.root / "custom-history.json"
        self.run_cli(path, output)
        history = json.loads(output.read_text())
        self.assertEqual(len(history["operations"]), 4)
        self.assertEqual(len(explain(history)["steps"]), 4)

    def test_export_and_validation_invalid_inputs(self):
        bad = self.root / "bad.json"
        bad.write_text('{"version":1,"batches":[[]]}')
        for args in (("--show-example", "../x"), ("--show-example", "stale-worker", bad),
                     ("--validate-plan", bad), ("--validate-plan", self.root / "missing.json"),
                     ("--validate-plan", bad, self.root / "out.json")):
            with self.subTest(args=args):
                self.assertFalse(self.run_cli(*args, status=2).stdout)
        self.assertEqual(set(self.root.iterdir()), {bad})

    def test_competing_claims_only_one_wins(self):
        doc, details = self.capture_example("competing-claims")
        self.assertEqual(sorted(row["receipt"]["result"] for row in doc["operations"]),
                         ["applied", "rejected"])
        self.assertEqual([row["reason"] for row in details["steps"]], [None, "phase"])
        self.assertIn(doc["final"]["jobs"]["index"]["owner"], ("worker-a", "worker-b"))

    def test_stale_worker_has_token_and_owner_rejections(self):
        doc, details = self.capture_example("stale-worker")
        self.assertEqual([row["reason"] for row in details["steps"]],
                         [None, None, None, "owner", "token", None, None, None])
        self.assertEqual(details["steps"][-1]["outcome"], "applied-no-change")
        self.assertTrue(doc["final"]["jobs"]["ingest"]["acked"])

    def test_independent_jobs_commit_and_ack(self):
        doc, details = self.capture_example("independent-jobs")
        self.assertEqual(len(details["steps"]), 6)
        self.assertTrue(all(row["outcome"] == "applied" for row in details["steps"]))
        self.assertTrue(all(job["acked"] for job in doc["final"]["jobs"].values()))

    def test_invalid_invocations_and_no_clobber(self):
        path = self.root / "output.json"
        for args in (("--example", "../x", path), ("--example", "stale-worker"),
                     ("--example", "stale-worker", "plan.json", path),
                     ("--list-examples", path), ("--example", "stale-worker", "--list-examples"),
                     (path,)):
            with self.subTest(args=args):
                self.assertFalse(self.run_cli(*args, status=2).stdout)
                self.assertFalse(path.exists())
        path.write_text("preserve")
        self.assertFalse(self.run_cli("--example", "stale-worker", path, status=2).stdout)
        self.assertEqual(path.read_text(), "preserve")


if __name__ == "__main__":
    unittest.main()
