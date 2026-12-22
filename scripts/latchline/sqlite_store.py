#!/usr/bin/env python3
"""SQLite-backed authority for the bounded two-job model, not a distributed queue."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import sys

from .replay_pair import JOBS, WORKERS, MAX_ATTEMPTS, NO_JOB, NO_WORKER, initial_job, GuardRejected
from .replay_pair_restart import durable, initial, mixed_pending, step, violations
from .scenario import MODE, ACTIONS, command, load, run
from itertools import product


SCHEMA = ("CREATE TABLE authority (id INTEGER PRIMARY KEY CHECK(id=1), "
          "state TEXT NOT NULL)")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate durable authority field")
        result[key] = value
    return result


def validate_record(record):
    """Reject records outside the bounded durable state domain."""
    if type(record) is not dict or set(record) != {"jobs", "lastJob"}:
        raise ValueError("invalid durable authority record")
    jobs, last = record["jobs"], record["lastJob"]
    if type(jobs) is not dict or set(jobs) != set(JOBS):
        raise ValueError("invalid durable job set")
    if last not in (*JOBS, NO_JOB):
        raise ValueError("invalid last job")
    for job in jobs.values():
        if type(job) is not dict or set(job) != set(initial_job()):
            raise ValueError("invalid durable job fields")
        phase, epoch, owner, published, acked = (
            job[k] for k in ("phase", "epoch", "owner", "published", "acked"))
        if (type(epoch) is not int or not 0 <= epoch <= MAX_ATTEMPTS
                or type(published) is not int or type(acked) is not bool):
            raise ValueError("invalid durable field type or epoch")
        if phase == "ready":
            valid = epoch < MAX_ATTEMPTS and owner == NO_WORKER and published == 0 and not acked
        elif phase == "leased":
            valid = epoch > 0 and owner in WORKERS and published == 0 and not acked
        elif phase == "published":
            valid = epoch > 0 and owner in WORKERS and published == epoch
        elif phase == "exhausted":
            valid = epoch == MAX_ATTEMPTS and owner == NO_WORKER and published == 0 and not acked
        elif phase == "cancelled":
            valid = epoch > 0 and owner == NO_WORKER and published == 0 and not acked
        else:
            valid = False
        if not valid:
            raise ValueError("invalid durable job phase")
    if last == NO_JOB:
        if record != durable(initial()):
            raise ValueError("missing last modified job")
    elif jobs[last] == initial_job():
        raise ValueError("last modified job cannot be initial")
    return record


class Authority:
    """One serialized authority record; availability belongs to the caller."""

    def __init__(self, path, *, existing=False, read_only=False):
        existing = existing or read_only
        self.read_only = read_only
        mode = "ro" if read_only else "rw"
        target = Path(path).resolve().as_uri() + "?mode=" + mode if existing else path
        self.connection = sqlite3.connect(target, uri=existing, isolation_level=None, timeout=5)
        try:
            if not self.read_only:
                self.connection.execute("PRAGMA synchronous=FULL")
            with self.transaction():
                version = self.connection.execute("PRAGMA user_version").fetchone()[0]
                if version == 0 and not existing:
                    if self.schema():
                        raise ValueError("unversioned database is not empty")
                    self.connection.execute(SCHEMA)
                    self.connection.execute("INSERT INTO authority VALUES (1, ?)",
                                            (json.dumps(durable(initial())),))
                    self.connection.execute("PRAGMA user_version=1")
                elif version != 1:
                    raise ValueError("unsupported authority schema")
                self.read()
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.connection.close()

    @contextmanager
    def transaction(self):
        self.connection.execute("BEGIN" if self.read_only else "BEGIN IMMEDIATE")
        try:
            yield
            self.connection.execute("COMMIT")
        except BaseException:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def schema(self):
        return self.connection.execute(
            "SELECT type, name, sql FROM sqlite_schema ORDER BY name").fetchall()

    def read(self):
        if (self.connection.execute("PRAGMA user_version").fetchone()[0] != 1
                or self.schema() != [("table", "authority", SCHEMA)]):
            raise ValueError("unexpected durable authority schema")
        rows = self.connection.execute("SELECT id, state FROM authority LIMIT 2").fetchall()
        if len(rows) != 1 or rows[0][0] != 1 or type(rows[0][1]) is not str:
            raise ValueError("invalid durable authority row")
        return validate_record(json.loads(rows[0][1], object_pairs_hook=unique_object))

    def explain(self):
        """Evaluate every service command against one non-mutating snapshot."""
        with self.transaction():
            record = self.read()
            state = {**record, "online": True, "interruptedPair": False}
            return {"version": 1, "result": "explained", "state": record,
                    "commands": catalogue(state)}

    def apply(self, spec, *, checkpoint=None):
        command(spec)  # Preserve the scenario's required expectation field.
        return self._execute(spec, expected=spec["expect"], checkpoint=checkpoint)["state"]

    def execute(self, spec):
        """Return actual outcome without predicting the guard outside the transaction."""
        if type(spec) is not dict or "expect" in spec:
            raise ValueError("invalid operational command")
        return self._execute({**spec, "expect": "applied"})

    def _execute(self, spec, *, expected=None, checkpoint=None):
        action = command(spec)
        if spec["action"] in ("crash", "recover"):
            raise ValueError("availability is managed outside the storage transaction")
        with self.transaction():
            before = {**self.read(), "online": True, "interruptedPair": False}
            try:
                after = step(before, action, MODE)
            except GuardRejected:
                after, result = before, "rejected"
            else:
                result = "applied"
                if violations(before, after, MODE):
                    raise ValueError("model safety property violated")
            if expected is not None and result != expected:
                raise ValueError(f"expected {expected}, got {result}")
            if result == "applied":
                self.connection.execute("UPDATE authority SET state=? WHERE id=1",
                                        (json.dumps(durable(after)),))
            if checkpoint is not None:
                checkpoint("before_commit")
        if checkpoint is not None:
            checkpoint("after_commit")
        return {"version": 1, "result": result, "state": durable(after)}


def catalogue(state):
    """Use the very same transition function as execution, never a parallel guard table."""
    domains = {"job": JOBS, "worker": WORKERS, "token": range(1, MAX_ATTEMPTS + 1)}
    entries = []
    for name, (_, fields) in ACTIONS.items():
        if name in ("crash", "recover"):
            continue
        for values in product(*(domains[f] for f in fields)):
            spec = {"action": name, **dict(zip(fields, values))}
            action = command({**spec, "expect": "applied"})
            try:
                after = step(state, action, MODE)
            except GuardRejected as error:
                outcome, reason = "rejected", error.reason
            else:
                if violations(state, after, MODE):
                    raise ValueError("model safety property violated")
                outcome = "applied-no-change" if durable(after) == durable(state) else "applied"
                reason = None
            entries.append({"command": spec, "outcome": outcome, "reason": reason})
    return entries


def run_persisted(document, path):
    """Execute a validated scenario on a new database; reopen on model recovery."""
    run(document)  # Reject malformed commands and inconsistent guards up front.
    path = Path(path)
    try:
        with path.open("xb"):
            pass
    except FileExistsError as error:
        raise ValueError("scenario requires a fresh database") from error
    db = Authority(path)
    current = initial()
    receipt = {"version": 1, "model": MODE, "initial": current, "steps": []}
    try:
        for i, spec in enumerate(document["steps"], 1):
            name = spec["action"]
            if name == "crash" and db is not None:
                db.close()
                db = None
                current = {**current, "online": False, "interruptedPair":
                           current["interruptedPair"] or mixed_pending(current)}
                result = "applied"
            elif name == "recover" and db is None:
                db = Authority(path)
                current = {**current, **db.read(), "online": True}
                result = "applied"
            elif db is None or name in ("crash", "recover"):
                result = "rejected"
            else:
                current = {**current, **db.apply(spec)}
                result = spec["expect"]
            if result != spec["expect"]:
                raise ValueError(f"step {i}: unexpected persisted outcome")
            receipt["steps"].append({"step": i, "command": dict(spec),
                                     "result": result, "state": current})
        return receipt
    finally:
        if db is not None:
            db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("database", type=Path)
    args = parser.parse_args()
    try:
        receipt = run_persisted(load(args.scenario), args.database)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"Persisted scenario rejected: {error}", file=sys.stderr)
        return 2
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
