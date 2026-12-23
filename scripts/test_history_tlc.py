"""Independent model certificate tests using actual transactional receipts."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from latchline.history import verify
from latchline.history_tlc import check, module
from latchline.sqlite_store import Authority
from test_history import CLAIM, COMMIT, EXPIRE, history

JAR = Path(sys.argv.pop(1)).resolve()


class HistoryCertificate(unittest.TestCase):
    def test_actual_overlapping_and_rejected_calls(self):
        doc = history([CLAIM, COMMIT, EXPIRE], [(1, 4), (2, 3), (5, 6)])
        doc['operations'].reverse()
        order = verify(doc)
        self.assertEqual(order, (2, 1, 0))
        self.assertEqual(check(JAR, doc, order), 3)

    def test_noninitial_snapshot_reachable(self):
        with Authority(':memory:') as db:
            start = db.execute(CLAIM)['state']
            receipt = db.execute(COMMIT)
        doc = {'version': 1, 'initial': start, 'operations': [
            {'start_ns': 0, 'end_ns': 1, 'command': COMMIT, 'receipt': receipt}],
            'final': receipt['state']}
        self.assertEqual(check(JAR, doc, (0,)), 1)
        generated = module(doc, (0,))
        # Disable the prefix exploration. Starting from PRInit can no longer
        # reach this valid noninitial snapshot, so success must be impossible.
        with patch('latchline.history_tlc.module', return_value=generated.replace('PRNext /\\ UNCHANGED pc', 'FALSE /\\ UNCHANGED pc')):
            with self.assertRaisesRegex(ValueError, 'did not certify'):
                check(JAR, doc, (0,))

    def test_forged_guard_and_successor(self):
        doc = history([CLAIM, COMMIT, EXPIRE])
        bad = deepcopy(doc)
        bad['operations'][2]['receipt']['result'] = 'applied'
        with self.assertRaisesRegex(ValueError, 'Invariant GuardMatches is violated'):
            check(JAR, bad, (0, 1, 2))
        bad = deepcopy(doc)
        bad['operations'][0]['receipt']['state'] = bad['final']
        with self.assertRaisesRegex(ValueError, 'Invariant ReceiptMatches is violated'):
            check(JAR, bad, (0, 1, 2))

    def test_forged_rejection_of_enabled_stutter(self):
        ack = {"action": "ack", "job": "index", "worker": "worker-a", "token": 1}
        doc = history([CLAIM, COMMIT, ack, ack])
        self.assertEqual(doc['operations'][3]['receipt']['state'],
                         doc['operations'][2]['receipt']['state'])
        self.assertEqual(check(JAR, doc, (0, 1, 2, 3)), 4)
        doc['operations'][3]['receipt']['result'] = 'rejected'
        with self.assertRaisesRegex(ValueError, 'Invariant GuardMatches is violated'):
            check(JAR, doc, (0, 1, 2, 3))

    def test_final_and_empty_history(self):
        doc = history([])
        self.assertEqual(check(JAR, doc, ()), 0)
        doc['final'] = history([CLAIM])['final']
        with self.assertRaisesRegex(ValueError, 'Invariant FinalMatches is violated'):
            check(JAR, doc, ())

    def test_bad_order(self):
        doc = history([CLAIM, COMMIT])
        for order in ((1, 0), (0, 0), (False, 1), (0,), (0, 3)):
            with self.subTest(order=order), self.assertRaises(ValueError):
                module(doc, order)


if __name__ == '__main__':
    unittest.main()
