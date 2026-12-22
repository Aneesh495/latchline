import copy
import json
from pathlib import Path
import sys
import unittest

from latchline.replay_pair_restart import durable, initial, replay, step, violations

FIXTURES = Path(sys.argv.pop())


def action(name, **args):
    return {"name": name, "context": args, "location": {"module": "LatchlinePairRestart"}}


class PairRestartTests(unittest.TestCase):
    def fixture(self, mode):
        return json.loads((FIXTURES / f"{mode}.json").read_text())

    def test_original_traces(self):
        for mode, length in (("PairRestartReset", 6), ("PairRestartWitness", 7)):
            self.assertEqual(len(replay(self.fixture(mode), mode)), length)

    def test_forged_sibling_records_rejected(self):
        original = self.fixture("PairRestartWitness")
        for key, value in (("epoch", 0), ("owner", "worker-b"), ("published", 0),
                           ("acked", True)):
            with self.subTest(key=key):
                doc = copy.deepcopy(original)
                traces = doc["counterexample"]
                traces["action"][5][2][1]["jobs"]["index"][key] = value
                traces["state"][6][1]["jobs"]["index"][key] = value
                with self.assertRaises(ValueError):
                    replay(doc, "PairRestartWitness")

    def test_repeated_outages_keep_cancelled_and_published_authority(self):
        mode = "PairRestartDurable"
        state = initial()
        for command in (action("PRClaim", j="ingest", w="worker-a"),
                        action("PRCancel", j="ingest"),
                        action("PRClaim", j="index", w="worker-b"),
                        action("PRCommit", j="index", w="worker-b", token=1)):
            state = step(state, command, mode)
        saved = durable(state)
        for _ in range(3):
            offline = step(state, action("PRCrash"), mode)
            for command in (action("PRAck", j="index", w="worker-b", token=1),
                            action("PRClaim", j="ingest", w="worker-a"), action("PRCrash")):
                with self.assertRaises(ValueError):
                    step(offline, command, mode)
            state = step(offline, action("PRRecover"), mode)
            self.assertEqual(durable(state), saved)
        for bad in (action("PRCommit", j="ingest", w="worker-a", token=1),
                    action("PRAck", j="index", w="worker-a", token=1),
                    action("PRAck", j="index", w="worker-b", token=True)):
            with self.assertRaises(ValueError):
                step(state, bad, mode)
        after = step(state, action("PRAck", j="index", w="worker-b", token=1), mode)
        self.assertTrue(after["jobs"]["index"]["acked"])
        self.assertEqual(after["jobs"]["ingest"], saved["jobs"]["ingest"])

    def test_mutant_reenables_sibling_claim(self):
        doc = self.fixture("PairRestartReset")
        before, command, _ = doc["counterexample"]["action"][-1]
        failed = step(before[1], {**command, "context": {}}, "PairRestartReset")
        self.assertEqual(violations(before[1], failed, "PairRestartReset"), ["PRDurableAuthority"])
        self.assertEqual(failed["jobs"]["index"]["phase"], "ready")
        self.assertEqual(step(failed, action("PRClaim", j="index", w="worker-b"),
                              "PairRestartReset")["jobs"]["index"]["epoch"], 1)

    def test_wrong_args_cross_profile_and_truncation(self):
        doc = self.fixture("PairRestartWitness")
        with self.assertRaises(ValueError):
            replay(doc, "PairRestartReset")
        forged = copy.deepcopy(doc)
        forged["counterexample"]["action"][3][1]["context"]["token"] = True
        with self.assertRaises(ValueError):
            replay(forged, "PairRestartWitness")
        doc["counterexample"]["action"].pop()
        doc["counterexample"]["state"].pop()
        with self.assertRaises(ValueError):
            replay(doc, "PairRestartWitness")


if __name__ == "__main__":
    unittest.main()
