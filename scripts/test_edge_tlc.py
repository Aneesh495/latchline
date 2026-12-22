"""Negative controls: an edge certificate must reject forged observations."""
from pathlib import Path
import sys
import unittest

from latchline.edge_tlc import check, module
from latchline.sqlite_store import Authority

JAR = Path(sys.argv.pop(1))


class EdgeCertificate(unittest.TestCase):
    def setUp(self):
        self.commands = [{"action": "claim", "job": "index", "worker": "worker-a"}]
        with Authority(":memory:") as db:
            self.records = [db.read(), db.execute(self.commands[0])["state"]]

    def test_actual_and_forged_edges(self):
        self.assertEqual(check(JAR, self.records, self.commands, [[2], [0]]), 2)
        with self.assertRaisesRegex(ValueError, "Invariant GuardMatches is violated"):
            check(JAR, self.records, self.commands, [[0], [0]])
        with self.assertRaisesRegex(ValueError, "Invariant GuardMatches is violated"):
            check(JAR, self.records, self.commands, [[2], [2]])
        with self.assertRaisesRegex(ValueError, "Invariant SuccessorMatches is violated"):
            check(JAR, self.records, self.commands, [[1], [0]])

    def test_enabled_idempotent_ack_is_not_a_rejection(self):
        with Authority(":memory:") as db:
            db.execute(self.commands[0])
            fields = {"job": "index", "worker": "worker-a", "token": 1}
            db.execute({"action": "commit", **fields})
            ack = {"action": "ack", **fields}
            first = db.execute(ack)["state"]
            repeated = db.execute(ack)
            self.assertEqual(repeated["result"], "applied")
            self.assertEqual(repeated["state"], first)
        self.assertEqual(check(JAR, [first], [ack], [[1]]), 1)
        with self.assertRaisesRegex(ValueError, "Invariant GuardMatches is violated"):
            check(JAR, [first], [ack], [[0]])

    def test_incomplete_matrix_rejected(self):
        for bad in ([], [[2]], [[2], []], [[3], [0]], [[True], [0]]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                module(self.records, self.commands, bad)


if __name__ == "__main__":
    unittest.main()
