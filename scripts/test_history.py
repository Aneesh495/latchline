"""Operational history schema and serial-order decision controls."""
from copy import deepcopy
from itertools import permutations
from pathlib import Path
import random
import tempfile
import unittest

from latchline.replay_pair import GuardRejected
from latchline.replay_pair_restart import durable, initial, step
from latchline.scenario import MODE, command
from latchline.sqlite_store import Authority
from latchline.history import MAX_OPERATIONS, serial_order, verify


def history(specs, intervals=None):
    # Obtain actual transaction receipts, not fabricated model outputs.
    with tempfile.TemporaryDirectory() as tmp:
        with Authority(Path(tmp) / "authority.db") as db:
            before = db.read()
            operations = []
            for i, spec in enumerate(specs):
                start, end = intervals[i] if intervals else (2*i, 2*i+1)
                operations.append({"start_ns": start, "end_ns": end, "command": spec,
                                   "receipt": db.execute(spec)})
            return {"version": 1, "initial": before, "operations": operations,
                    "final": db.read()}


CLAIM = {"action": "claim", "job": "index", "worker": "worker-a"}
COMMIT = {"action": "commit", "job": "index", "worker": "worker-a", "token": 1}
CANCEL = {"action": "cancel", "job": "index"}
EXPIRE = {"action": "expire", "job": "index"}


class HistoryTests(unittest.TestCase):
    def test_reorders_overlapping_operations(self):
        doc = history([CLAIM, COMMIT], [(1, 4), (2, 3)])
        doc["operations"].reverse()
        self.assertEqual(verify(doc), (1, 0))

    def test_real_time_violation(self):
        doc = history([CLAIM, COMMIT], [(2, 3), (0, 1)])
        self.assertIsNone(serial_order(doc))
        with self.assertRaisesRegex(ValueError, "no legal serial order"):
            verify(doc)

    def test_tampered_receipt_final_and_rejection(self):
        doc = history([CLAIM, COMMIT, EXPIRE])
        for mutate in (
            lambda d: d["operations"][2]["receipt"].update(result="applied"),
            lambda d: d.update(final=d["operations"][0]["receipt"]["state"]),
            lambda d: d["operations"][0]["receipt"].update(state=d["final"]),
        ):
            bad = deepcopy(doc)
            mutate(bad)
            with self.assertRaisesRegex(ValueError, "no legal serial order"):
                verify(bad)

    def test_strict_schema_rejects_bool_float_extra_and_availability(self):
        doc = history([CLAIM])
        for mutate in (
            lambda d: d.update(version=True),
            lambda d: d["operations"][0].update(start_ns=False),
            lambda d: d["operations"][0].update(end_ns=1.0),
            lambda d: d["operations"][0].update(start_ns=2),
            lambda d: d["operations"][0].update(command={"action": "crash"}),
            lambda d: d["operations"][0]["receipt"].update(version=True),
            lambda d: d["operations"][0]["receipt"]["state"]["jobs"]["index"].update(epoch=True),
            lambda d: d.update(extra=None),
            lambda d: d["operations"][0].update(extra=None),
        ):
            bad = deepcopy(doc)
            mutate(bad)
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    verify(bad)

    def test_bound_and_empty(self):
        doc = history([])
        self.assertEqual(verify(doc), ())
        doc = history([EXPIRE] * MAX_OPERATIONS, [(0, 1)]*MAX_OPERATIONS)
        self.assertEqual(verify(doc), tuple(range(MAX_OPERATIONS)))
        doc["operations"].append(doc["operations"][0])
        with self.assertRaisesRegex(ValueError, "at most"):
            verify(doc)

    def test_impossible_highly_overlapping_noops(self):
        doc = history([CLAIM] + [CLAIM]* (MAX_OPERATIONS-1),
                      [(0, 1)]*MAX_OPERATIONS)
        doc["final"] = doc["initial"]
        self.assertIsNone(serial_order(doc))

    def test_search_matches_independent_permutation_oracle(self):
        rng = random.Random(2312)
        # Compare a bounded memoized search against an exhaustive reference
        # on sampled real histories, including corrupted timestamps/results.
        for _ in range(70):
            actions = [rng.choice([CLAIM, COMMIT, CANCEL, EXPIRE]) for _ in range(4)]
            intervals = [(rng.randrange(3), rng.randrange(3, 6)) for _ in actions]
            doc = history(actions, intervals)
            ops = doc["operations"]
            rng.shuffle(ops)
            if rng.random() < 0.5:
                ops[0]["receipt"]["result"] = ("applied" if ops[0]["receipt"]["result"]
                                               == "rejected" else "rejected")
            possible = False
            for order in permutations(range(len(ops))):
                if any(ops[i]["end_ns"] < ops[j]["start_ns"]
                       for k, j in enumerate(order) for i in order[k+1:]):
                    continue
                current = {**doc["initial"], "online": True, "interruptedPair": False}
                for i in order:
                    try:
                        current = step(current, command({**ops[i]["command"], "expect": "applied"}), MODE)
                    except GuardRejected:
                        result = "rejected"
                    else:
                        result = "applied"
                    if ops[i]["receipt"] != {"version": 1, "result": result, "state": durable(current)}:
                        break
                else:
                    if durable(current) == doc["final"]:
                        possible = True
                        break
            self.assertEqual(serial_order(doc) is not None, possible)


if __name__ == "__main__":
    unittest.main()
