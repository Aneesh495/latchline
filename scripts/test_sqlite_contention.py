"""Concurrent process receipts must admit a legal serial history."""
from itertools import permutations
import multiprocessing as mp
import os
from pathlib import Path
from queue import Empty
import tempfile
import time
import unittest

from latchline.replay_pair import GuardRejected
from latchline.replay_pair_restart import durable, initial, step
from latchline.scenario import MODE, command
from latchline.sqlite_store import Authority


def serial_witness(before, commands, observations, final):
    """Match each command's receipt and final state, respecting real-time order."""
    if len(commands) != len(observations):
        raise ValueError("missing operation receipts")
    for order in permutations(range(len(commands))):
        position = {op: i for i, op in enumerate(order)}
        if any(left[1] < right[0] and position[i] > position[j]
               for i, left in enumerate(observations)
               for j, right in enumerate(observations) if i != j):
            continue
        current = {**before, "online": True, "interruptedPair": False}
        for i in order:
            action = command({**commands[i], "expect": "applied"})
            try:
                current = step(current, action, MODE)
            except GuardRejected:
                result = "rejected"
            else:
                result = "applied"
            expected = {"version": 1, "result": result, "state": durable(current)}
            if observations[i][2] != expected:
                break
        else:
            if durable(current) == final:
                return order
    return None


def worker(path, index, spec, ready, gate, receipts):
    with Authority(path, existing=True) as db:
        ready.put(index)
        if not gate.wait(10):
            raise TimeoutError("contention start gate was not released")
        start = time.monotonic_ns()
        result = db.execute(spec)
        end = time.monotonic_ns()
        receipts.put((index, start, end, result))


def crash_worker(path, spec, point, ready, at_checkpoint, abort):
    with Authority(path, existing=True) as db:
        ready.set()
        def checkpoint(name):
            if name == point:
                at_checkpoint.set()
                if not abort.wait(10):
                    raise TimeoutError("crash gate was not released")
                os._exit(73)
        db.apply({**spec, "expect": "applied"}, checkpoint=checkpoint)


def sibling_worker(path, spec, ready, gate, attempting, receipts):
    with Authority(path, existing=True) as db:
        ready.set()
        if not gate.wait(10):
            raise TimeoutError("sibling gate was not released")
        def trace(sql):
            if sql == "BEGIN IMMEDIATE":
                attempting.set()
        db.connection.set_trace_callback(trace)
        receipts.put(db.execute(spec))


def claim(job, worker="worker-a"):
    return {"action": "claim", "job": job, "worker": worker}


def commit(job, token=1):
    return {"action": "commit", "job": job, "worker": "worker-a", "token": token}


def ack(job):
    return {**commit(job), "action": "ack"}


def expire(job):
    return {"action": "expire", "job": job}


def cancel(job):
    return {"action": "cancel", "job": job}


class ContentionTests(unittest.TestCase):
    def exercise(self, setup, commands):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "authority.db"
            with Authority(path) as db:
                for spec in setup:
                    self.assertEqual(db.execute(spec)["result"], "applied")
                before = db.read()
            # Spawn independent SQLite connections and release them together
            # only after every process has opened its own authority.
            ctx = mp.get_context("spawn")
            gate, ready, receipts = ctx.Event(), ctx.Queue(), ctx.Queue()
            children = [ctx.Process(target=worker, args=(path, i, spec, ready, gate, receipts))
                        for i, spec in enumerate(commands)]
            started = []
            try:
                for child in children:
                    child.start()
                    started.append(child)
                self.assertEqual({ready.get(timeout=10) for _ in children},
                                 set(range(len(children))))
                gate.set()
                results = {}
                for _ in children:
                    i, start, end, receipt = receipts.get(timeout=10)
                    self.assertNotIn(i, results)
                    self.assertLessEqual(start, end)
                    results[i] = (start, end, receipt)
                for child in children:
                    child.join(10)
                    self.assertEqual(child.exitcode, 0)
            except Empty:
                self.fail("process failed to report its authority operation")
            finally:
                gate.set()
                for child in started:
                    if child.is_alive():
                        child.terminate()
                    child.join(10)
                    child.close()
                ready.close()
                receipts.close()
                ready.join_thread()
                receipts.join_thread()
            with Authority(path, existing=True, read_only=True) as db:
                final = db.read()
            self.assertIsNotNone(serial_witness(before, commands,
                                                [results[i] for i in range(len(commands))],
                                                final))

    def test_conflicting_terminal_actions(self):
        self.exercise([claim("index")], [commit("index"), cancel("index"), expire("index")])

    def test_sibling_cancel_and_ack(self):
        self.exercise([claim("index"), commit("index"), claim("ingest")],
                      [cancel("ingest"), ack("index"), expire("ingest")])

    def test_expiry_and_reclaim_with_stale_commit(self):
        self.exercise([claim("index")], [expire("index"), claim("index", "worker-b"),
                                         commit("index")])

    def test_sibling_claims_preserve_both_jobs(self):
        self.exercise([], [claim("index"), claim("ingest")])

    def exercise_crash(self, point):
        # Both writers establish independent connections before the first
        # transaction. The sibling attempts its command after the checkpoint
        # but before the interrupted writer is permitted to exit.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "authority.db"
            with Authority(path) as db:
                for spec in (claim("index"), claim("ingest")):
                    self.assertEqual(db.execute(spec)["result"], "applied")
                before = db.read()
            ctx = mp.get_context("spawn")
            ready, gate, attempting, crash_ready, at_checkpoint, abort = (
                ctx.Event() for _ in range(6))
            receipts = ctx.Queue()
            sibling = ctx.Process(target=sibling_worker,
                                  args=(path, cancel("ingest"), ready, gate,
                                        attempting, receipts))
            crashed = ctx.Process(target=crash_worker,
                                  args=(path, commit("index"), point, crash_ready,
                                        at_checkpoint, abort))
            started = []
            try:
                sibling.start()
                started.append(sibling)
                self.assertTrue(ready.wait(10))
                crashed.start()
                started.append(crashed)
                self.assertTrue(crash_ready.wait(10))
                self.assertTrue(at_checkpoint.wait(10))
                gate.set()
                self.assertTrue(attempting.wait(10))
                if point == "before_commit":
                    # The write lock must still protect the uncommitted record.
                    with self.assertRaises(Empty):
                        receipts.get(timeout=0.15)
                abort.set()
                crashed.join(10)
                self.assertEqual(crashed.exitcode, 73)
                receipt = receipts.get(timeout=10)
                sibling.join(10)
                self.assertEqual(sibling.exitcode, 0)
            finally:
                gate.set()
                abort.set()
                for child in started:
                    if child.is_alive():
                        child.terminate()
                    child.join(10)
                    child.close()
                receipts.close()
                receipts.join_thread()
            current = {**before, "online": True, "interruptedPair": False}
            if point == "after_commit":
                current = step(current, command({**commit("index"), "expect": "applied"}), MODE)
            current = step(current, command({**cancel("ingest"), "expect": "applied"}), MODE)
            expected = durable(current)
            self.assertEqual(receipt, {"version": 1, "result": "applied", "state": expected})
            with Authority(path, existing=True, read_only=True) as db:
                self.assertEqual(db.read(), expected)
            with Authority(path, existing=True) as db:
                retry = db.execute(commit("index"))
                self.assertEqual(retry["result"],
                                 "applied" if point == "before_commit" else "rejected")
                self.assertEqual(retry["state"]["jobs"]["ingest"], expected["jobs"]["ingest"])
                self.assertEqual(db.execute(ack("index"))["result"], "applied")

    def test_contending_sibling_survives_rollback_on_process_exit(self):
        self.exercise_crash("before_commit")

    def test_contending_sibling_survives_lost_commit_reply(self):
        self.exercise_crash("after_commit")

    def test_oracle_rejects_two_successful_competing_claims(self):
        before = durable(initial())
        commands = [claim("index"), claim("index", "worker-b")]
        states = [durable(step(initial(), command({**spec, "expect": "applied"}), MODE))
                  for spec in commands]
        receipts = [(0, 3, {"version": 1, "result": "applied", "state": state})
                    for state in states]
        self.assertIsNone(serial_witness(before, commands, receipts, states[-1]))

    def test_oracle_rejects_wrong_real_time_order_or_final_state(self):
        before = durable(initial())
        commands = [claim("index"), commit("index")]
        leased = step(initial(), command({**commands[0], "expect": "applied"}), MODE)
        published = step(leased, command({**commands[1], "expect": "applied"}), MODE)
        claim_receipt = {"version": 1, "result": "applied", "state": durable(leased)}
        commit_receipt = {"version": 1, "result": "applied", "state": durable(published)}
        observations = [(0, 1, claim_receipt), (2, 3, commit_receipt)]
        self.assertEqual(serial_witness(before, commands, observations, durable(published)), (0, 1))
        self.assertIsNone(serial_witness(before, commands, observations, durable(leased)))
        self.assertIsNone(serial_witness(before, commands,
                                              [(2, 3, claim_receipt), (0, 1, commit_receipt)],
                                              durable(published)))


if __name__ == "__main__":
    unittest.main()
