"""Full attempted-cohort accounting without weakening complete history proofs."""
import subprocess
import os
from pathlib import Path
from threading import Barrier
import unittest
from unittest.mock import patch

from latchline.capture import capture_with_attempts, example
from latchline.replay_pair_restart import durable, initial


class AttemptTests(unittest.TestCase):
    def setUp(self):
        env=patch.dict(os.environ,{"PYTHONPATH":str(Path(__file__).resolve().parent)})
        env.start()
        self.addCleanup(env.stop)

    def test_failed_batch_reports_unstarted_without_emitting_history(self):
        plan=example("independent-jobs")
        state=durable(initial())
        barrier=Barrier(len(plan["batches"][0]),timeout=5)
        def fake(database,args,expected=None):
            if args[0]=="init":
                return 0,1,{"state":state}
            barrier.wait()
            raise subprocess.TimeoutExpired(args,30)
        with patch("latchline.capture._invoke",side_effect=fake):
            document,report=capture_with_attempts(plan)
        self.assertIsNone(document)
        self.assertEqual(report["planned"],sum(map(len,plan["batches"])))
        self.assertEqual(report["attempted"],len(plan["batches"][0]))
        self.assertEqual(report["timeout"],report["attempted"])
        self.assertEqual(report["not_started"],report["planned"]-report["attempted"])
        self.assertEqual(report["receipt_observed"],0)
        self.assertIsNone(report["receipt_mean_ns"])
        self.assertGreaterEqual(report["observed_attempt_ns"],0)
        self.assertFalse(report["complete_history_verified"])

    def test_real_history_has_full_attempt_coverage(self):
        plan=example("competing-claims")
        document,report=capture_with_attempts(plan)
        self.assertIsNotNone(document)
        self.assertTrue(report["complete_history_verified"])
        self.assertEqual(report["receipt_observed"],report["planned"])
        self.assertEqual(report["not_started"]+report["timeout"]+report["error"],0)
        self.assertEqual(report["attempted"],len(document["operations"]))


if __name__=="__main__":
    unittest.main()
