"""Explore every reachable durable record through real SQLite transactions.

The reference transition function is shared with the scenario runner; TLC's
independent model check is a separate gate, not a proof of the SQLite adapter.
"""
from collections import deque
from itertools import product
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from latchline.replay_pair import JOBS, WORKERS, MAX_ATTEMPTS
from latchline.replay_pair_restart import durable, initial, step, violations
from latchline.scenario import MODE, command
from latchline.sqlite_store import Authority
from latchline.reachable_dump import key, project_dump, require_same_records


def service_commands():
    for job in JOBS:
        for name in ("expire", "cancel"):
            yield {"action": name, "job": job}
        for worker in WORKERS:
            yield {"action": "claim", "job": job, "worker": worker}
            for token, name in product(range(1, MAX_ATTEMPTS + 1),
                                       ("commit", "ack")):
                yield {"action": name, "job": job, "worker": worker,
                       "token": token}


def expected(state, spec):
    action = command({**spec, "expect": "applied"})
    try:
        after = step(state, action, MODE)
    except ValueError:
        return state, "rejected"
    if violations(state, after, MODE):
        raise AssertionError("unsafe reference transition")
    return after, "applied"


class CoverageTests(unittest.TestCase):
    def test_every_durable_record_and_service_command(self):
        commands = tuple(service_commands())
        self.assertEqual(len(commands), 24)
        stats = {"applied": 0, "rejected": 0, "idempotent": 0}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = initial()
            source = root / "state-0.db"
            with Authority(source) as db:
                record = db.read()
                self.assertEqual(record, durable(first))
            seen = {key(record)}
            todo = deque([(first, source)])
            while todo:
                before, source = todo.popleft()
                # Every starting file was reached from the original database
                # through an actual command, never by seeding a model record.
                with Authority(source, read_only=True) as db:
                    report = db.explain()
                self.assertEqual(report["state"], durable(before))
                predicted = {key(entry["command"]): entry for entry in report["commands"]}
                self.assertEqual(len(report["commands"]), len(commands))
                self.assertEqual(set(predicted), {key(spec) for spec in commands})
                for spec in commands:
                    after, result = expected(before, spec)
                    branch = root / "branch.db"
                    shutil.copyfile(source, branch)  # closed connection
                    with Authority(branch) as db:
                        self.assertEqual(db.read(), durable(before))
                        self.assertEqual(db.apply({**spec, "expect": result}),
                                         durable(after))
                    with Authority(branch) as db:
                        record = db.read()
                        self.assertEqual(record, durable(after))
                    entry = predicted[key(spec)]
                    self.assertEqual(entry["outcome"], "applied-no-change"
                                     if result == "applied" and record == durable(before) else result)
                    if result == "rejected":
                        self.assertIn(entry["reason"], ("phase", "owner", "token", "attempt-limit"))
                    else:
                        self.assertIsNone(entry["reason"])
                    stats[result] += 1
                    if result == "applied" and durable(after) == durable(before):
                        stats["idempotent"] += 1
                    successor = key(record)
                    if successor not in seen:
                        path = root / f"state-{len(seen)}.db"
                        branch.rename(path)
                        seen.add(successor)
                        todo.append((after, path))
                    else:
                        branch.unlink()
                source.unlink()
        dump = os.environ.get("LATCHLINE_TLC_DUMP")
        if dump:
            states, projection = project_dump(dump)
            self.assertEqual(len(states), 1154)
            require_same_records(seen, projection)
            print(f"TLC projection: {len(states)} full states; exact match of {len(projection)} durable records")
        print(f"SQLite coverage and guard catalogue: {len(seen)} records, {stats}", flush=True)
        # Pin these counts to the bounded model, so loss of coverage is visible.
        self.assertEqual(len(seen), 545)
        self.assertEqual(stats, {"applied": 1520, "rejected": 11560, "idempotent": 136})


if __name__ == "__main__":
    unittest.main()
