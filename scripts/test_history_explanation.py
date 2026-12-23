"""Diagnostic witness output follows actual authority receipts and guards."""
from copy import deepcopy
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

from latchline.history import explain
from latchline.sqlite_store import Authority
from test_history import history, CLAIM, COMMIT, CANCEL, EXPIRE

WRONG_OWNER = {**COMMIT, "worker": "worker-b"}
WRONG_TOKEN = {**COMMIT, "token": 2}
ACK = {**COMMIT, "action": "ack"}


class ExplanationTests(unittest.TestCase):
    def test_guard_and_no_change_explanation(self):
        doc = history([CLAIM, CLAIM, WRONG_OWNER, WRONG_TOKEN,
                       COMMIT, ACK, ACK, EXPIRE])
        rows = explain(doc)["steps"]
        self.assertEqual([r["outcome"] for r in rows],
                         ["applied", "rejected", "rejected", "rejected",
                          "applied", "applied", "applied-no-change", "rejected"])
        self.assertEqual([r["reason"] for r in rows],
                         [None, "phase", "owner", "token", None, None, None, "phase"])
        self.assertEqual(rows[0]["before"], doc["initial"])
        self.assertEqual(rows[-1]["after"], doc["final"])
        for i, row in enumerate(rows):
            self.assertEqual(row["operation_index"], i)
            self.assertEqual(row["after"], doc["operations"][i]["receipt"]["state"])
            if i:
                self.assertEqual(row["before"], rows[i-1]["after"])
            if row["outcome"] != "applied":
                self.assertEqual(row["before"], row["after"])

    def test_trace_uses_input_indices_and_relative_clock(self):
        origin = 10**18
        doc = history([CLAIM, COMMIT, ACK],
                      [(origin, origin+5), (origin+1, origin+5),
                       (origin+6, origin+8)])
        doc["operations"].reverse()
        before = deepcopy(doc)
        report = explain(doc)
        self.assertEqual(report["serial_order"], [2, 1, 0])
        self.assertEqual(report["clock_origin_ns"], origin)
        rows = report["steps"]
        self.assertEqual([(r["start_offset_ns"], r["end_offset_ns"]) for r in rows],
                         [(0, 5), (1, 5), (6, 8)])
        self.assertEqual([r["must_follow"] for r in rows], [[], [], [1, 2]])
        self.assertEqual(doc, before)

    def test_equal_boundaries_do_not_invent_precedence(self):
        doc = history([CLAIM, COMMIT], [(0, 2), (2, 4)])
        report = explain(doc)
        self.assertEqual(report["steps"][1]["must_follow"], [])

    def test_empty_history(self):
        doc = history([])
        self.assertEqual(explain(doc), {"serial_order": [], "clock_origin_ns": None,
                                       "steps": []})

    def test_consistency_against_reexecuted_authority_catalogue(self):
        rng = random.Random(83029)
        for _ in range(12):
            specs = [rng.choice([CLAIM, COMMIT, CANCEL, EXPIRE, WRONG_OWNER,
                                WRONG_TOKEN, ACK]) for _ in range(8)]
            doc = history(specs, [(0, 2)]*len(specs))
            rng.shuffle(doc["operations"])
            report = explain(doc)
            with tempfile.TemporaryDirectory() as tmp:
                with Authority(Path(tmp)/"authority.db") as db:
                    self.assertEqual(db.read(), doc["initial"])
                    for row in report["steps"]:
                        before = db.explain()
                        predicted = next(x for x in before["commands"]
                                         if x["command"] == row["command"])
                        self.assertEqual(row["before"], before["state"])
                        self.assertEqual(row["reason"], predicted["reason"])
                        self.assertEqual(row["outcome"], predicted["outcome"])
                        actual = db.execute(row["command"])
                        self.assertEqual(actual, doc["operations"][row["operation_index"]]["receipt"])
                        self.assertEqual(row["after"], db.read())
                    self.assertEqual(db.read(), doc["final"])

    def test_cli_rejects_forgery_without_diagnostics_and_default_stays_stable(self):
        doc = history([CLAIM, WRONG_OWNER])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/"history.json"
            p.write_text(json.dumps(doc))
            def call(*args):
                return subprocess.run([sys.executable, "-m", "latchline.history",
                                       str(p), *args], capture_output=True, text=True,
                                      cwd=tmp, env={**os.environ, "PYTHONPATH":
                                                    str(Path(__file__).resolve().parent)})
            default = call()
            self.assertEqual(default.returncode, 0, default.stderr)
            self.assertEqual(json.loads(default.stdout), {"version": 1, "serial_order": [0, 1]})
            result = call("--explain")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout),
                             {"version": 1, "serial_order": [0, 1], "explanation": explain(doc)})
            doc["operations"][1]["receipt"]["result"] = "applied"
            p.write_text(json.dumps(doc))
            bad = call("--explain")
            self.assertEqual(bad.returncode, 2)
            self.assertEqual(bad.stdout, "")
            self.assertIn("no legal serial order", bad.stderr)


if __name__ == "__main__":
    unittest.main()
