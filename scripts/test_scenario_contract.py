"""Distinguish an ordinary disabled guard from an invalid model execution."""

import unittest
from unittest.mock import patch

from latchline.replay_pair import GuardRejected
from latchline.replay_pair_restart import initial, step
from latchline.scenario import MODE, command, run


class ScenarioContractTests(unittest.TestCase):
    def test_internal_transition_error_cannot_become_a_valid_rejection(self):
        doc = {"version": 1, "steps": [
            {"action": "claim", "job": "index", "worker": "worker-a", "expect": "rejected"}
        ]}
        with patch("latchline.scenario.step", side_effect=ValueError("invalid model execution")):
            with self.assertRaisesRegex(ValueError, "step 1: invalid model execution"):
                run(doc)

    def test_real_disabled_guards_are_rejected_without_state_change(self):
        steps = [
            {"action": "recover", "expect": "rejected"},
            {"action": "crash", "expect": "applied"},
            {"action": "crash", "expect": "rejected"},
            {"action": "claim", "job": "index", "worker": "worker-a", "expect": "rejected"},
            {"action": "recover", "expect": "applied"},
            {"action": "commit", "job": "index", "worker": "worker-a", "token": 1, "expect": "rejected"},
        ]
        receipt = run({"version": 1, "steps": steps})
        before = receipt["initial"]
        for row in receipt["steps"]:
            if row["result"] == "rejected":
                self.assertEqual(row["state"], before)
            before = row["state"]

    def test_malformed_model_action_is_not_a_guard_rejection(self):
        action = command({"action": "recover", "expect": "rejected"})
        with self.assertRaises(GuardRejected):
            step(initial(), action, MODE)
        action["name"] = "Unknown"
        with self.assertRaises(ValueError) as received:
            step(initial(), action, MODE)
        self.assertNotIsInstance(received.exception, GuardRejected)


if __name__ == "__main__":
    unittest.main()
