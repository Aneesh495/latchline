"""Independent model certificate tests using actual transactional receipts."""
from copy import deepcopy
from pathlib import Path
import sys
import subprocess
import tempfile
import json
import unittest
from unittest.mock import patch

from latchline.history import verify
from latchline.history_tlc import check, module
from latchline.sqlite_store import Authority
from test_history import CLAIM, COMMIT, EXPIRE, history

JAR = Path(sys.argv.pop(1)).resolve()


class HistoryCertificate(unittest.TestCase):
    def test_comparison_replays_both_saved_traces_offline(self):
        from test_history_compare import competing, PLAN
        left, right = competing()
        with tempfile.TemporaryDirectory() as tmp:
            import os
            root = Path(tmp)
            paths = [root / name for name in ("left.json", "right.json", "plan.json",
                                               "left-trace.json", "right-trace.json")]
            for path, doc in zip(paths, (left, right, PLAN)):
                path.write_text(json.dumps(doc))
            for doc, output in zip((left, right), paths[3:]):
                check(JAR, doc, verify(doc, plan=PLAN), trace_output=output)
            cmd = [sys.executable, "-m", "latchline.history", str(paths[0]),
                   "--compare", str(paths[1]), "--plan", str(paths[2])]
            env = {**os.environ, "PATH": str(root), "PYTHONPATH": str(Path(__file__).resolve().parent)}
            def run(*args):
                return subprocess.run(cmd + list(map(str, args)), cwd=root, env=env,
                                      capture_output=True, text=True, timeout=20)
            proof = run("--compare-traces", *paths[3:])
            self.assertEqual(proof.returncode, 0, proof.stderr)
            result = json.loads(proof.stdout)
            self.assertEqual(result["kind"], "trace-replayed-comparison")
            self.assertEqual(result["left_witness"], [0, 1])
            self.assertEqual(result["right_witness"], [1, 0])
            self.assertNotIn("tlc_certified", result)
            for pair in (paths[3:][::-1], [paths[3], paths[3]], [paths[3], root / "missing"]):
                rejected = run("--compare-traces", *pair)
                self.assertEqual(rejected.returncode, 2, rejected.stderr)
                self.assertFalse(rejected.stdout)
            paths[4].write_text("null")
            rejected = run("--compare-traces", *paths[3:])
            self.assertEqual(rejected.returncode, 2)
            self.assertFalse(rejected.stdout)

    def test_cohort_replays_every_saved_trace_offline(self):
        from test_history_compare import competing, PLAN
        from test_history_cohort import shifted
        from latchline.history import summarize
        import os
        left, right = competing()
        documents = [left, right, shifted(left, 1000)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            captures = [root / f"capture-{i}.json" for i in range(3)]
            traces = [root / f"trace-{i}.json" for i in range(3)]
            plan = root / "plan.json"
            plan.write_text(json.dumps(PLAN))
            for capture, doc, trace in zip(captures, documents, traces):
                capture.write_text(json.dumps(doc))
                check(JAR, doc, verify(doc, plan=PLAN), trace_output=trace)
            cmd = [sys.executable, "-m", "latchline.history", str(captures[0]),
                   "--cohort", *map(str, captures[1:]), "--plan", str(plan)]
            env = {**os.environ, "PATH": str(root), "PYTHONPATH": str(Path(__file__).resolve().parent)}
            def run(*args):
                return subprocess.run(cmd + list(map(str, args)), cwd=root, env=env,
                                      capture_output=True, text=True, timeout=20)
            valid = run("--cohort-traces", *traces)
            self.assertEqual(valid.returncode, 0, valid.stderr)
            self.assertEqual(json.loads(valid.stdout), {**summarize(documents, plan=PLAN),
                                                        "kind": "trace-replayed-cohort"})
            alias = root / "alias.json"
            alias.hardlink_to(traces[0])
            for supplied in (traces[:2], [traces[1], traces[0], traces[2]],
                             [traces[0], traces[1], alias],
                             [traces[0], traces[1], root / "missing"]):
                rejected = run("--cohort-traces", *supplied)
                self.assertEqual(rejected.returncode, 2, rejected.stderr)
                self.assertFalse(rejected.stdout)
            invalid_mode = subprocess.run([sys.executable, "-m", "latchline.history",
                                           str(captures[0]), "--plan", str(plan),
                                           "--cohort-traces", str(traces[0])],
                                          cwd=root, env=env, capture_output=True,
                                          text=True, timeout=20)
            self.assertEqual(invalid_mode.returncode, 2)
            self.assertFalse(invalid_mode.stdout)
            # A valid JSON trace from another outcome cannot certify this row.
            traces[2].write_bytes(traces[1].read_bytes())
            rejected = run("--cohort-traces", *traces)
            self.assertEqual(rejected.returncode, 2)
            self.assertFalse(rejected.stdout)
            traces[2].write_text("null")
            rejected = run("--cohort-traces", *traces)
            self.assertEqual(rejected.returncode, 2)
            self.assertFalse(rejected.stdout)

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

    def test_trace_export_and_tamper_controls(self):
        from latchline.history_tlc import verify_trace
        with Authority(':memory:') as db:
            start = db.execute(CLAIM)['state']
            receipt = db.execute(COMMIT)
            rejected = db.execute(EXPIRE)
        doc = {'version': 1, 'initial': start, 'operations': [
            {'start_ns': 0, 'end_ns': 1, 'command': COMMIT, 'receipt': receipt},
            {'start_ns': 2, 'end_ns': 3, 'command': EXPIRE, 'receipt': rejected}],
            'final': rejected['state']}
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'proof.json'
            self.assertEqual(check(JAR, doc, (0, 1), trace_output=output), 2)
            original = output.read_bytes()
            trace = json.loads(original)
            verify_trace(trace, doc, (0, 1))
            states = trace['counterexample']['state']
            self.assertGreater(len(states), 5)
            for mutate in (
                lambda t: t['counterexample']['state'][1][1].update(lastJob='no-job'),
                lambda t: t['counterexample']['action'][0][1].update(name='fake'),
                lambda t: t['counterexample']['state'][-1][1].update(pc=2),
                lambda t: t['counterexample']['state'].pop(1),
                lambda t: t['counterexample']['state'][0][1].update(pc=False),
            ):
                bad = deepcopy(trace)
                mutate(bad)
                with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                    verify_trace(bad, doc, (0, 1))
            # A coherently edited trace cannot bypass the model prefix check,
            # even if both copies of each state agree.
            forged = deepcopy(trace)
            st = forged['counterexample']['state']
            edges = forged['counterexample']['action']
            st[1][1]['jobs']['ingest']['epoch'] = 2
            edges[0][2] = deepcopy(st[1])
            edges[1][0] = deepcopy(st[1])
            with self.assertRaisesRegex(ValueError, 'illegal model reachability prefix'):
                verify_trace(forged, doc, (0, 1))
            missing = output.with_name('invalid.json')
            bad_doc = deepcopy(doc)
            bad_doc['operations'][1]['receipt']['result'] = 'applied'
            with self.assertRaisesRegex(ValueError, 'GuardMatches'):
                check(JAR, bad_doc, (0, 1), trace_output=missing)
            self.assertFalse(missing.exists())
            # No replacement of existing proof, including symlinks.
            with self.assertRaises(FileExistsError):
                check(JAR, doc, (0, 1), trace_output=output)
            self.assertEqual(output.read_bytes(), original)
            alias = output.with_name('alias.json')
            alias.symlink_to(output)
            with self.assertRaises(FileExistsError):
                check(JAR, doc, (0, 1), trace_output=alias)
            self.assertEqual(output.read_bytes(), original)

    def test_prefix_replay_rejects_coherent_forgery(self):
        from latchline.history_tlc import verify_trace
        with Authority(':memory:') as db:
            db.execute(CLAIM)
            start = db.execute(COMMIT)['state']
        doc = {'version': 1, 'initial': start, 'operations': [], 'final': start}
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'proof.json'
            check(JAR, doc, (), trace_output=output)
            forged = json.loads(output.read_text())
        states = forged['counterexample']['state']
        edges = forged['counterexample']['action']
        self.assertEqual([entry[1]['pc'] for entry in states], [-1, -1, -1, 0, 1])
        # Alter only the intermediate prefix state, keeping its adjacent
        # duplicated endpoints consistent. Later receipts are unchanged.
        states[1][1]['jobs']['ingest']['epoch'] = 2
        edges[0][2] = deepcopy(states[1])
        edges[1][0] = deepcopy(states[1])
        with self.assertRaisesRegex(ValueError, 'illegal model reachability prefix'):
            verify_trace(forged, doc, ())

    def test_offline_cli_replays_real_export_without_java(self):
        doc = history([CLAIM, COMMIT, EXPIRE], [(1, 4), (2, 3), (5, 6)])
        doc['operations'].reverse()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            source, output = path / 'history.json', path / 'proof.json'
            source.write_text(json.dumps(doc))
            check(JAR, doc, verify(doc), trace_output=output)
            def cli(*args):
                import os
                env = {**os.environ, 'PATH': str(path),
                       'PYTHONPATH': str(Path(__file__).resolve().parent)}
                return subprocess.run([sys.executable, '-m', 'latchline.history',
                                       str(source), *map(str, args)],
                                      env=env, cwd=path, capture_output=True,
                                      text=True, timeout=15)
            original = output.read_bytes()
            result = cli('--trace-input', output)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), {'version': 1,
                'serial_order': [2, 1, 0], 'trace_replayed': True})
            bad = deepcopy(json.loads(original))
            bad['counterexample']['state'][-1][1]['pc'] = 1
            for payload in (json.dumps(bad), '{"vars": [], "vars": []}', 'null'):
                output.write_text(payload)
                rejected = cli('--trace-input', output)
                self.assertEqual(rejected.returncode, 2, rejected.stderr)
                self.assertFalse(rejected.stdout)
            output.write_bytes(original)
            for args in (('--trace-input', output, '--tlc-jar', JAR),
                         ('--trace-input', output, '--trace-output', path / 'new.json'),
                         ('--trace-input', path / 'missing.json')):
                rejected = cli(*args)
                self.assertEqual(rejected.returncode, 2, rejected.stderr)
                self.assertFalse(rejected.stdout)
            self.assertFalse((path / 'new.json').exists())
            self.assertEqual(output.read_bytes(), original)
            # A valid proof cannot be replayed for another legal history.
            source.write_text(json.dumps(history([])))
            rejected = cli('--trace-input', output)
            self.assertEqual(rejected.returncode, 2, rejected.stderr)
            self.assertFalse(rejected.stdout)

    def test_bad_order(self):
        doc = history([CLAIM, COMMIT])
        for order in ((1, 0), (0, 0), (False, 1), (0,), (0, 3)):
            with self.subTest(order=order), self.assertRaises(ValueError):
                module(doc, order)


if __name__ == '__main__':
    unittest.main()
