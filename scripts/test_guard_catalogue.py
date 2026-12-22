"""Operational diagnostics must agree with real authority transactions."""
import sqlite3
import unittest

import test_authority_cli as helpers


class GuardCatalogue(unittest.TestCase):
    setUp = helpers.AuthorityCLI.setUp
    args = helpers.AuthorityCLI.args
    call = helpers.AuthorityCLI.call

    def test_explain_is_read_only_and_predicts_actual_guards(self):
        self.call("init")
        self.call("claim", "index", "worker-a")
        before = self.path.read_bytes()
        report = self.call("explain")
        self.assertEqual(report["result"], "explained")
        self.assertEqual(len(report["commands"]), 24)
        self.assertEqual(report["state"], self.call("status")["state"])
        self.assertEqual(before, self.path.read_bytes())
        def find(name, worker=None, token=None):
            spec = {"action": name, "job": "index"}
            if worker is not None:
                spec["worker"] = worker
            if token is not None:
                spec["token"] = token
            return next(x for x in report["commands"] if x["command"] == spec)
        self.assertEqual(find("claim", "worker-a")["reason"], "phase")
        self.assertEqual(find("commit", "worker-b", 1)["reason"], "owner")
        self.assertEqual(find("commit", "worker-a", 2)["reason"], "token")
        self.assertEqual(find("ack", "worker-a", 1)["reason"], "phase")
        self.assertEqual(find("commit", "worker-a", 1)["outcome"], "applied")
        self.call("commit", "index", "worker-a", "1")
        self.call("ack", "index", "worker-a", "1")
        report = self.call("explain")
        self.assertEqual(find("ack", "worker-a", 1)["outcome"], "applied-no-change")

    def test_explain_does_not_take_writer_lock_or_create_database(self):
        self.call("explain", code=2)
        self.assertFalse(self.path.exists())
        self.call("init")
        before = self.path.read_bytes()
        with sqlite3.connect(self.path, isolation_level=None) as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE authority SET state='not committed'")
            report = self.call("explain")
            self.assertEqual(report["state"]["jobs"]["index"]["phase"], "ready")
            writer.execute("ROLLBACK")
        self.assertEqual(before, self.path.read_bytes())
        with sqlite3.connect(self.path) as writer:
            writer.execute("UPDATE authority SET state='not json'")
        self.call("explain", code=2)


if __name__ == "__main__":
    unittest.main()
