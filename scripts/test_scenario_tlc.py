"""Test independent TLC checks of custom scenarios and forged receipts."""
import copy
import json
from pathlib import Path
import sys
import unittest

from latchline.scenario import run
from latchline.scenario_tlc import check

ROOT = Path(__file__).resolve().parents[1]
JAR = Path(sys.argv.pop()).resolve()


class TLCScenarioTests(unittest.TestCase):
    def setUp(self):
        self.document = json.loads((ROOT / "examples/recovered-pair.json").read_text())
        self.receipt = run(self.document)

    def test_custom_schedule_reaches_end(self):
        self.assertEqual(check(JAR, self.document, self.receipt), 9)

    def test_forged_state_rejected_by_tlc(self):
        self.receipt["steps"][2]["state"]["jobs"]["ingest"]["epoch"] = 2
        with self.assertRaisesRegex(ValueError, "Invariant ReceiptMatches is violated"):
            check(JAR, self.document, self.receipt)

    def test_final_state_mismatch_cannot_be_hidden_by_terminal_sentinel(self):
        self.receipt["steps"][-1]["state"]["jobs"]["index"]["acked"] = False
        with self.assertRaisesRegex(ValueError, "Invariant ReceiptMatches is violated"):
            check(JAR, self.document, self.receipt)

    def test_expired_token_and_attempt_budget(self):
        self.document["steps"] = [
            {"action": "claim", "job": "ingest", "worker": "worker-a", "expect": "applied"},
            {"action": "expire", "job": "ingest", "expect": "applied"},
            {"action": "claim", "job": "ingest", "worker": "worker-a", "expect": "applied"},
            {"action": "commit", "job": "ingest", "worker": "worker-a", "token": 1,
             "expect": "rejected"},
            {"action": "expire", "job": "ingest", "expect": "applied"},
            {"action": "claim", "job": "ingest", "worker": "worker-b", "expect": "rejected"},
        ]
        self.assertEqual(check(JAR, self.document, run(self.document)), 6)

    def test_enabled_action_cannot_be_reported_as_rejected(self):
        self.document["steps"] = [{"action": "crash", "expect": "rejected"}]
        self.receipt["steps"] = [{"step": 1, "command": self.document["steps"][0],
                                 "result": "rejected", "state": self.receipt["initial"]}]
        with self.assertRaisesRegex(ValueError, "Invariant GuardMatches is violated"):
            check(JAR, self.document, self.receipt)

    def test_disabled_action_cannot_be_reported_as_applied(self):
        self.document["steps"] = [{"action": "recover", "expect": "applied"}]
        self.receipt["steps"] = [{"step": 1, "command": self.document["steps"][0],
                                 "result": "applied", "state": self.receipt["initial"]}]
        with self.assertRaisesRegex(ValueError, "Invariant GuardMatches is violated"):
            check(JAR, self.document, self.receipt)

    def test_stuttering_ack_can_still_be_enabled(self):
        self.document["steps"].append(copy.deepcopy(self.document["steps"][-1]))
        self.assertEqual(check(JAR, self.document, run(self.document)), 10)


if __name__ == "__main__":
    unittest.main()
