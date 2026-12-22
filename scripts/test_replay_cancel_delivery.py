import copy
import json
from pathlib import Path
import sys
import unittest

from latchline.replay_cancel_delivery import durable, initial, replay, step, violations

FIXTURES = Path(sys.argv.pop())


def action(name, **args):
    return {"name": name, "context": args, "location": {"module": "LatchlineCancelDelivery"}}


class CancelDeliveryReplayTest(unittest.TestCase):
    def fixture(self, mode):
        return json.loads((FIXTURES / f"{mode}.json").read_text())

    def test_counterexamples(self):
        for mode in ("CancelDeliveryLost", "CancelDeliveryWitness"):
            self.assertEqual(len(replay(self.fixture(mode), mode)), 4)

    def test_cancelled_authority_remains_terminal_across_repeated_recovery(self):
        mode = "CancelDeliveryDurable"
        state = step(initial(), action("CDClaim", w="worker-a"), mode)
        state = step(state, action("CDExpire"), mode)
        state = step(state, action("CDClaim", w="worker-b"), mode)
        cancelled = step(state, action("CDCancel"), mode)
        state = cancelled
        for _ in range(3):
            offline = step(state, action("CDCrash"), mode)
            for forbidden in (action("CDClaim", w="worker-a"), action("CDCancel"),
                              action("CDCommit", w="worker-b", token=2), action("CDDeliver")):
                with self.assertRaises(ValueError):
                    step(offline, forbidden, mode)
            state = step(offline, action("CDRecover"), mode)
            self.assertEqual(durable(state), durable(cancelled))
            self.assertEqual(state["effects"], 0)
            self.assertTrue(state["cancelInterrupted"])
            for forbidden in (action("CDClaim", w="worker-a"), action("CDCancel"),
                              action("CDExpire"), action("CDCommit", w="worker-b", token=2),
                              action("CDCommit", w="worker-a", token=1),
                              action("CDRetry", w="worker-b", token=2), action("CDDeliver")):
                with self.assertRaises(ValueError):
                    step(state, forbidden, mode)

    def test_faulty_recovery_reenables_cancelled_attempt(self):
        mode = "CancelDeliveryLost"
        state = step(initial(), action("CDClaim", w="worker-a"), mode)
        state = step(state, action("CDCancel"), mode)
        offline = step(state, action("CDCrash"), mode)
        restored = step(offline, action("CDRecover"), mode)
        self.assertEqual(violations(offline, restored, mode), ["CDCancellationTerminal"])
        published = step(restored, action("CDCommit", w="worker-a", token=1), mode)
        self.assertEqual(published["effects"], 1)

    def test_publication_winner_can_retry_after_crash(self):
        mode = "CancelDeliveryDurable"
        state = step(initial(), action("CDClaim", w="worker-a"), mode)
        state = step(state, action("CDCommit", w="worker-a", token=1), mode)
        with self.assertRaises(ValueError):
            step(state, action("CDCancel"), mode)
        state = step(state, action("CDCrash"), mode)
        state = step(state, action("CDRecover"), mode)
        state = step(state, action("CDRetry", w="worker-a", token=1), mode)
        state = step(state, action("CDDeliver"), mode)
        self.assertTrue(state["delivered"])
        self.assertEqual(state["effects"], 1)

    def test_forged_state_and_cross_profile_rejected(self):
        original = self.fixture("CancelDeliveryWitness")
        for key, value in (("owner", "worker-a"), ("cancelInterrupted", False),
                           ("phase", "leased"), ("effects", 1)):
            doc = copy.deepcopy(original)
            doc["counterexample"]["action"][-1][2][1][key] = value
            doc["counterexample"]["state"][-1][1][key] = value
            with self.assertRaises(ValueError):
                replay(doc, "CancelDeliveryWitness")
        with self.assertRaises(ValueError):
            replay(original, "CancelDeliveryLost")


if __name__ == "__main__":
    unittest.main()
