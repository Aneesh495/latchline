"""Exact per-command controls and bounded native journal batch timings."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from latchline import capacity_journal as journal
from latchline import capacity_schedule as native
from test_capacity_model import initial, encode, successors, decode


def literal_step(state, cmd):
    """Independent labeled transition and rejection oracle; never used by runtime."""
    records, last, online, interrupted = state
    op = cmd["action"]
    if op == "crash":
        if not online:
            return state, "guard-rejected"
        mixed = any(r[0] == "cancelled" for r in records) and any(
            r[0] == "published" and not r[4] for r in records)
        return (records, last, False, interrupted or mixed), None
    if op == "recover":
        return ((records, last, True, interrupted), None) if not online else (state, "guard-rejected")
    job = cmd["job"]
    idx = ("ingest", "index", "report").index(job)
    phase, epoch, owner, published, acked = records[idx]
    if op == "claim":
        if not online:
            return state, "offline"
        if phase != "ready":
            return state, "job-not-ready"
        if epoch >= 2:
            return state, "attempt-limit"
        active = [r for r in records if r[0] == "leased"]
        if len(active) >= 2:
            return state, "global-capacity"
        if any(r[2] == cmd["worker"] for r in active):
            return state, "worker-capacity"
        replacement = ("leased", epoch + 1, cmd["worker"], 0, False)
    elif not online:
        return state, "guard-rejected"
    elif op == "expire" and phase == "leased":
        replacement = ("exhausted" if epoch == 2 else "ready", epoch, "no-worker", 0, False)
    elif op == "cancel" and phase == "leased":
        replacement = ("cancelled", epoch, "no-worker", 0, False)
    elif op == "commit" and phase == "leased" and owner == cmd["worker"] and epoch == cmd["token"]:
        replacement = ("published", epoch, owner, epoch, False)
    elif op == "ack" and phase == "published" and owner == cmd["worker"] and published == cmd["token"]:
        replacement = ("published", epoch, owner, published, True)
    else:
        return state, "guard-rejected"
    return (records[:idx] + (replacement,) + records[idx+1:], job, online, interrupted), None


def expected(document):
    state = initial()
    result = {"version": 1, "model": "CapacityBounded", "limits": {"global": 2, "per_worker": 1},
              "initial": encode(state), "steps": []}
    for i, cmd in enumerate(document["steps"], 1):
        new, reason = literal_step(state, cmd)
        if reason is None:
            assert new in set(successors(state))
        else:
            assert new == state
        result["steps"].append({"step": i, "command": cmd,
                                 "result": "applied" if reason is None else "rejected",
                                 "reason": reason, "state": encode(new)})
        state = new
    return result


def workload():
    steps = list(native.example()["steps"])
    rng = random.Random(2120)
    while len(steps) < native.MAX_STEPS:
        op = rng.choice(tuple(native.ACTIONS))
        cmd = {"action": op}
        for field in native.ACTIONS[op]:
            cmd[field] = rng.choice({"job": native.JOBS, "worker": native.WORKERS, "token": (1, 2)}[field])
        steps.append(cmd)
    return steps


class CapacityBatch(unittest.TestCase):
    def test_full_bound_batch_prefix_and_independent_legal_path(self):
        commands = workload()
        full = expected({"version": 1, "steps": commands})
        with tempfile.TemporaryDirectory() as tmp, journal.verified_jar(JAR) as checked:
            db = Path(tmp) / "capacity.db"
            journal.init(db)
            prior = 0
            seen = []
            for length in (1, 8, 32, 64, 128):
                document = {"version": 1, "steps": commands[:length]}
                truth = dict(full, steps=full["steps"][:length])
                start = time.perf_counter()
                direct = native.run(checked, document)
                native_ms = (time.perf_counter() - start) * 1000
                self.assertEqual(direct, truth)
                start = time.perf_counter()
                added = journal.append_batch(db, JAR, commands[prior:length])
                append_ms = (time.perf_counter() - start) * 1000
                self.assertEqual(added, truth["steps"][prior:length])
                seen.extend(added)
                start = time.perf_counter()
                reopened = journal.verify(db, JAR)
                reopen_ms = (time.perf_counter() - start) * 1000
                self.assertEqual(reopened["receipt"], truth)
                print(f"Native prefix {length}: replay {native_ms:.2f} ms, "
                      f"atomic append {length-prior} commands {append_ms:.2f} ms, reopen {reopen_ms:.2f} ms")
                prior = length
            self.assertEqual(seen, full["steps"])
            snapshot = db.read_bytes()
            with patch.object(native, "run", wraps=native.run) as run:
                with self.assertRaisesRegex(ValueError, "128 commands"):
                    journal.append(db, JAR, {"action": "crash"})
                run.assert_not_called()
            self.assertEqual(db.read_bytes(), snapshot)
            self.assertEqual(journal.verify(db, JAR)["commands"], 128)

    def test_batch_replay_matches_single_appends_and_serializes_whole_batches(self):
        commands = workload()[:8]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            individual, batched = root / "individual.db", root / "batched.db"
            journal.init(individual)
            journal.init(batched)
            start = time.perf_counter()
            one_by_one = [journal.append(individual, JAR, cmd) for cmd in commands]
            sequential_ms = (time.perf_counter() - start) * 1000
            start = time.perf_counter()
            together = journal.append_batch(batched, JAR, commands)
            batch_ms = (time.perf_counter() - start) * 1000
            self.assertEqual(one_by_one, together)
            self.assertEqual(journal.verify(individual, JAR), journal.verify(batched, JAR))
            print(f"Eight commands: eight individual transactions {sequential_ms:.2f} ms vs "
                  f"one atomic native batch {batch_ms:.2f} ms; exact same final receipt")
            # A failed replay or invalid later member must not partially append a batch.
            before = batched.read_bytes()
            with patch.object(native, "run", side_effect=ValueError("native replay failed")):
                with self.assertRaisesRegex(ValueError, "native replay failed"):
                    journal.append_batch(batched, JAR, [{"action": "crash"}, {"action": "recover"}])
            with self.assertRaises(ValueError):
                journal.append_batch(batched, JAR, [{"action": "crash"}, {"action": "unknown"}])
            self.assertEqual(batched.read_bytes(), before)
            # Two batches never interleave even when neither caller is the predetermined winner.
            concurrent = root / "concurrent.db"
            journal.init(concurrent)
            groups = [
                [{"action": "claim", "job": "ingest", "worker": "worker-a"}, {"action": "crash"}],
                [{"action": "recover"}, {"action": "claim", "job": "index", "worker": "worker-b"}],
            ]
            with ThreadPoolExecutor(max_workers=2) as executor:
                outcomes = list(executor.map(lambda group: journal.append_batch(concurrent, JAR, group), groups))
            ordered = sorted(outcomes, key=lambda rows: rows[0]["step"])
            self.assertEqual([[r["step"] for r in rows] for rows in ordered], [[1,2],[3,4]])
            commands = [r["command"] for rows in ordered for r in rows]
            self.assertEqual(journal.verify(concurrent, JAR)["receipt"],
                             expected({"version":1,"steps":commands}))

    def test_wrong_model_identity_refuses_batch_without_native_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "journal.db"
            journal.init(db)
            with sqlite3.connect(db) as conn:
                conn.execute("UPDATE capacity_journal SET identity='wrong-model'")
            before = db.read_bytes()
            with patch.object(native, "run") as run:
                with self.assertRaisesRegex(ValueError, "identity"):
                    journal.append_batch(db, JAR, [{"action": "crash"}])
                run.assert_not_called()
            self.assertEqual(db.read_bytes(), before)


if __name__ == "__main__":
    JAR = Path(sys.argv.pop(1))
    unittest.main()
