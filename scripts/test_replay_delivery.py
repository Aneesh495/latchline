import copy
import json
from pathlib import Path
import sys
import unittest

from latchline.replay_delivery import initial, replay, step, violations

FIXTURES = Path(sys.argv.pop())


def action(name, **args):
    return {"name": name, "context": args, "location": {"module": "LatchlineDelivery"}}


class DeliveryReplayTest(unittest.TestCase):
    def fixture(self, mode):
        return json.loads((FIXTURES / f"{mode}.json").read_text())

    def test_counterexamples(self):
        for mode, count in (("DeliveryDuplicate", 4), ("DeliveryWitness", 6)):
            self.assertEqual(len(replay(self.fixture(mode), mode)), count)

    def test_lost_response_and_replay_without_duplicate_effect(self):
        mode = "DeliveryOnce"
        state = step(initial(), action("DeliveryClaim", w="worker-a"), mode)
        state = step(state, action("DeliveryExpire"), mode)
        state = step(state, action("DeliveryClaim", w="worker-b"), mode)
        state = step(state, action("DeliveryCommit", w="worker-b", token=2), mode)
        with self.assertRaises(ValueError):
            step(state, action("DeliveryRetry", w="worker-b", token=2), mode)
        state = step(state, action("DeliveryCrash"), mode)
        with self.assertRaises(ValueError):
            step(state, action("Deliver"), mode)
        state = step(state, action("DeliveryRecover"), mode)
        for command in (action("DeliveryRetry", w="worker-a", token=1),
                        action("DeliveryCommit", w="worker-b", token=2)):
            with self.assertRaises(ValueError):
                step(state, command, mode)
        for response_action in ("Drop", "Deliver", "Deliver"):
            prior = state
            state = step(state, action("DeliveryRetry", w="worker-b", token=2), mode)
            self.assertEqual(violations(prior, state, mode), [])
            state = step(state, action(response_action), mode)
            self.assertEqual(state["effects"], 1)
        self.assertTrue(state["delivered"])
        self.assertTrue(state["crashLostResponse"])

    def test_forged_effect_and_delivery_rejected(self):
        for key, value in (("effects", 2), ("pending", True), ("delivered", True)):
            doc = self.fixture("DeliveryWitness")
            doc["counterexample"]["action"][2][2][1][key] = value
            doc["counterexample"]["state"][3][1][key] = value
            with self.assertRaises(ValueError):
                replay(doc, "DeliveryWitness")

    def test_cross_profile_and_truncated_trace(self):
        doc = self.fixture("DeliveryWitness")
        with self.assertRaises(ValueError):
            replay(doc, "DeliveryDuplicate")
        doc = copy.deepcopy(doc)
        doc["counterexample"]["action"].pop()
        doc["counterexample"]["state"].pop()
        with self.assertRaises(ValueError):
            replay(doc, "DeliveryWitness")


if __name__ == "__main__":
    unittest.main()
