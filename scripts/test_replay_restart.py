import copy
import json
from pathlib import Path
import sys
import unittest

from latchline.replay_restart import replay, step, durable, initial

FIXTURES = Path(sys.argv.pop())


class RestartReplayTest(unittest.TestCase):
    def fixture(self, mode):
        return json.loads((FIXTURES / f"{mode}.json").read_text())

    def test_original_traces(self):
        for mode, count in (("RestartWitness", 5), ("RestartLostPublication", 3)):
            self.assertEqual(len(replay(self.fixture(mode), mode)), count)

    def test_forged_persisted_state_rejected(self):
        original = self.fixture("RestartWitness")
        for key, value in (("epoch", 0), ("owner", "worker-b"), ("published", 0),
                           ("issued", {"worker-a": [], "worker-b": []})):
            with self.subTest(key=key):
                doc = copy.deepcopy(original)
                doc["counterexample"]["action"][2][2][1][key] = value
                doc["counterexample"]["state"][3][1][key] = value
                with self.assertRaises(ValueError):
                    replay(doc, "RestartWitness")

    def test_no_service_while_offline_and_repeated_restart_preserves_record(self):
        mode = "RestartDurable"
        def action(name, **args):
            return {"name": name, "context": args, "location": {"module": "LatchlineRestart"}}
        state = step(initial(), action("RestartClaim", w="worker-a"), mode)
        for _ in range(3):
            offline = step(state, action("Crash"), mode)
            for command in (action("RestartCommit", w="worker-a", token=1),
                            action("RestartExpire"), action("Crash")):
                with self.assertRaises(ValueError):
                    step(offline, command, mode)
            recovered = step(offline, action("Recover"), mode)
            self.assertEqual(durable(state), durable(recovered))
            state = recovered
        state = step(state, action("RestartExpire"), mode)
        state = step(state, action("RestartClaim", w="worker-a"), mode)
        with self.assertRaises(ValueError):
            step(state, action("RestartCommit", w="worker-a", token=1), mode)
        self.assertEqual(step(state, action("RestartCommit", w="worker-a", token=2), mode)["published"], 2)

    def test_cross_profile_and_truncated_trace(self):
        witness = self.fixture("RestartWitness")
        with self.assertRaises(ValueError):
            replay(witness, "RestartLostPublication")
        witness["counterexample"]["action"].pop()
        witness["counterexample"]["state"].pop()
        with self.assertRaises(ValueError):
            replay(witness, "RestartWitness")


if __name__ == "__main__":
    unittest.main()
