#!/usr/bin/env python3
"""Exercise the real native scheduled admission model against an independent oracle."""
from pathlib import Path
import sys
import tempfile
import unittest

from latchline import capacity_schedule as capacity
from test_capacity_model import decode, initial, successors, global_ok, workers_ok


class CapacitySchedule(unittest.TestCase):
    def test_native_outcomes_and_full_state_path(self):
        schedule = capacity.example()
        receipt = capacity.run(JAR, schedule)
        self.assertEqual(len(receipt["steps"]), 17)
        self.assertEqual(decode(receipt["initial"]), initial())
        self.assertEqual(receipt["limits"], {"global": 2, "per_worker": 1})
        self.assertEqual([row["reason"] for row in receipt["steps"]], [
            None, "worker-capacity", None, "global-capacity", None, "offline",
            None, "global-capacity", None, None, None, None, None,
            "guard-rejected", None, None, "job-not-ready"])
        before = initial()
        for cmd, row in zip(schedule["steps"], receipt["steps"]):
            self.assertEqual(row["command"], cmd)
            after = decode(row["state"])
            self.assertTrue(global_ok(after, 2) and workers_ok(after))
            if row["result"] == "applied":
                self.assertIn(after, set(successors(before)))
            else:
                self.assertEqual(before, after)
            before = after
        rows = receipt["steps"]
        self.assertFalse(rows[4]["state"]["online"])
        self.assertEqual(rows[4]["state"]["jobs"], rows[6]["state"]["jobs"])
        self.assertEqual(rows[9]["state"]["jobs"]["report"]["owner"], "worker-a")
        self.assertEqual(rows[10]["state"]["jobs"]["index"]["phase"], "cancelled")
        self.assertEqual(rows[11]["state"]["jobs"]["ingest"]["epoch"], 2)
        self.assertTrue(rows[14]["state"]["jobs"]["report"]["acked"])
        self.assertEqual(rows[15]["state"]["jobs"]["ingest"]["phase"], "exhausted")

    def test_invalid_commands_fail_before_tlc(self):
        from unittest.mock import patch
        cases = [
            {"action": "claim", "job": "report", "worker": "worker-a", "extra": 1},
            {"action": "claim", "job": "report\\\" -> FALSE", "worker": "worker-a"},
            {"action": "commit", "job": "report", "worker": "worker-a", "token": True},
            {"action": "recover", "job": "report"},
            {"action": "not-a-command"},
        ]
        with patch.object(capacity.subprocess, "run") as runner:
            for cmd in cases:
                with self.subTest(cmd=cmd), self.assertRaises(ValueError):
                    capacity.run(JAR, {"version": 1, "steps": [cmd]})
            with self.assertRaises(ValueError):
                capacity.run(JAR, {"version": 1, "steps": [{"action": "crash"}] * 129})
            runner.assert_not_called()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "duplicate.json"
            path.write_text('{"version":1,"version":1,"steps":[]}')
            with self.assertRaisesRegex(ValueError, "duplicate"):
                capacity.load(path)


if __name__ == "__main__":
    JAR = Path(sys.argv.pop(1))
    unittest.main()
