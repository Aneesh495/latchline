"""Check installed-style example selection and verified human-readable receipts."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENTRY = [sys.executable, str(ROOT / "scripts/scenario.py")]
LEGACY = ROOT / "examples/recovered-pair.json"


def cli(*args):
    return subprocess.run(ENTRY + [str(arg) for arg in args], text=True,
                          capture_output=True, timeout=20)


class GalleryTest(unittest.TestCase):
    def test_catalogue_lists_verified_builtin_examples(self):
        listed = cli("example")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        for name in ("recovered-pair", "same-worker-retry", "exhausted-pair"):
            self.assertIn(name, listed.stdout)
        match = cli("example", "recovered-pair")
        self.assertEqual(match.returncode, 0, match.stderr)
        self.assertEqual(json.loads(match.stdout), json.loads(LEGACY.read_text()))
        bad = cli("example", "../secret")
        self.assertEqual(bad.returncode, 2)
        self.assertEqual(bad.stdout, "")

    def test_retry_timeline_labels_rejection_and_no_change(self):
        with tempfile.TemporaryDirectory() as d:
            scenario = Path(d) / "scenario.json"
            receipt = Path(d) / "receipt.json"
            example = cli("example", "same-worker-retry")
            self.assertEqual(example.returncode, 0, example.stderr)
            scenario.write_text(example.stdout)
            result = cli("run", scenario)
            self.assertEqual(result.returncode, 0, result.stderr)
            receipt.write_text(result.stdout)
            report = cli("inspect", scenario, receipt)
            self.assertEqual(report.returncode, 0, report.stderr)
            self.assertIn("04 commit(ingest, worker-a, 1) | rejected | no change", report.stdout)
            self.assertIn("10 ack(ingest, worker-a, 2) | applied | no change", report.stdout)
            self.assertIn('ingest.published: 0 -> 2', report.stdout)
            self.assertIn("14 commit(index, worker-b, 1) | rejected | no change", report.stdout)

    def test_exhaustion_timeline_separates_durable_and_availability(self):
        with tempfile.TemporaryDirectory() as d:
            scenario = Path(d) / "scenario.json"
            receipt = Path(d) / "receipt.json"
            example = cli("example", "exhausted-pair")
            self.assertEqual(example.returncode, 0, example.stderr)
            scenario.write_text(example.stdout)
            result = cli("run", scenario)
            self.assertEqual(result.returncode, 0, result.stderr)
            receipt.write_text(result.stdout)
            report = cli("inspect", scenario, receipt)
            self.assertEqual(report.returncode, 0, report.stderr)
            self.assertIn('ingest.phase: "leased" -> "exhausted"', report.stdout)
            self.assertIn("14 crash() | applied | volatile: online: true -> false", report.stdout)
            self.assertIn("15 crash() | rejected | no change", report.stdout)
            self.assertIn("16 recover() | applied | volatile: online: false -> true", report.stdout)

    def test_tampered_receipt_never_prints_verified_timeline(self):
        with tempfile.TemporaryDirectory() as d:
            receipt = Path(d) / "receipt.json"
            result = cli("run", LEGACY)
            self.assertEqual(result.returncode, 0, result.stderr)
            value = json.loads(result.stdout)
            for mutation in ("epoch", "steps", "result", "online"):
                with self.subTest(mutation=mutation):
                    bad = copy.deepcopy(value)
                    if mutation == "epoch":
                        bad["steps"][0]["state"]["jobs"]["ingest"]["epoch"] = True
                    elif mutation == "steps":
                        bad["steps"].pop()
                    elif mutation == "result":
                        bad["steps"][5]["result"] = "applied"
                    else:
                        bad["steps"][-1]["state"]["online"] = False
                    receipt.write_text(json.dumps(bad))
                    report = cli("inspect", LEGACY, receipt)
                    self.assertEqual(report.returncode, 2)
                    self.assertEqual(report.stdout, "")
                    self.assertIn("receipt differs", report.stderr)


if __name__ == "__main__":
    unittest.main()
