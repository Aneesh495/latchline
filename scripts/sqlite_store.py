#!/usr/bin/env python3
"""SQLite-backed authority for the bounded two-job model, not a distributed queue."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import sys

from replay_pair_restart import durable, initial, mixed_pending, step, violations
from scenario import MODE, command, load, run


class Authority:
    """One serialized authority record; availability belongs to the caller."""

    def __init__(self, path):
        self.connection = sqlite3.connect(path, isolation_level=None, timeout=5)
        try:
            self.connection.execute("PRAGMA synchronous=FULL")
            with self.transaction():
                version = self.connection.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    self.connection.execute(
                        "CREATE TABLE authority (id INTEGER PRIMARY KEY CHECK(id=1), "
                        "state TEXT NOT NULL)")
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
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.connection.execute("COMMIT")
        except BaseException:
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    def read(self):
        row = self.connection.execute("SELECT state FROM authority WHERE id=1").fetchone()
        if row is None:
            raise ValueError("missing durable authority")
        return json.loads(row[0])

    def apply(self, spec, *, checkpoint=None):
        action = command(spec)
        if spec["action"] in ("crash", "recover"):
            raise ValueError("availability is managed outside the storage transaction")
        with self.transaction():
            before = {**self.read(), "online": True, "interruptedPair": False}
            try:
                after = step(before, action, MODE)
            except ValueError:
                after, result = before, "rejected"
            else:
                result = "applied"
                if violations(before, after, MODE):
                    raise ValueError("model safety property violated")
            if result != spec["expect"]:
                raise ValueError(f"expected {spec['expect']}, got {result}")
            if result == "applied":
                self.connection.execute("UPDATE authority SET state=? WHERE id=1",
                                        (json.dumps(durable(after)),))
            if checkpoint is not None:
                checkpoint("before_commit")
        if checkpoint is not None:
            checkpoint("after_commit")
        return durable(after)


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
