"""Persist a finite TLC-authoritative command history in a separate SQLite database."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile

from . import capacity_schedule as native

# Exact official artifact also checked by scripts/release.py. Never execute unverified bytes.
PIN = "660e7b331afbf57249801377f8352d12d953c838bf94e1dedd6b4c42bc6766c8"
MODEL_FILES = ("LatchlinePair.tla", "LatchlinePairCancel.tla", "LatchlinePairRestart.tla",
               "LatchlineCapacity.tla", "LatchlineCapacitySchedule.tla", "CapacityBounded.cfg")
SCHEMA = 1
MAX_RECEIPT = 1024 * 1024


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def identity():
    return canonical({"version": SCHEMA, "tlc_sha256": PIN, "models": {
        name: hashlib.sha256((native.ROOT / name).read_bytes()).hexdigest()
        for name in MODEL_FILES}})


@contextmanager
def verified_jar(jar):
    with tempfile.TemporaryDirectory(prefix="latchline-journal-tool-") as tmp:
        if not stat.S_ISREG(jar.stat().st_mode):
            raise ValueError("TLC artifact must be a regular file")
        with jar.open("rb") as stream:
            data = stream.read(4515186)
        if len(data) != 4515185 or hashlib.sha256(data).hexdigest() != PIN:
            raise ValueError("journal requires the exact pinned TLC artifact")
        path = Path(tmp) / "tlc.jar"
        path.write_bytes(data)
        yield path


@contextmanager
def transaction(db, *, create=False):
    # mode=rw prevents accidental creation from status or append.
    conn = sqlite3.connect(db.resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw"),
                           uri=True, timeout=120, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init(db):
    # Never initialize an unrelated SQLite database or overwrite a journal.
    with transaction(db, create=True) as conn:
        if conn.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchone():
            raise ValueError("journal initialization requires an empty database")
        conn.execute("CREATE TABLE capacity_journal (id INTEGER PRIMARY KEY CHECK(id=1), "
                     "identity TEXT NOT NULL, schedule TEXT NOT NULL, receipt TEXT)")
        conn.execute("INSERT INTO capacity_journal VALUES (1, ?, ?, NULL)",
                     (identity(), canonical({"version": 1, "steps": []})))
    return {"version": SCHEMA, "commands": 0}


def stored(conn):
    rows = conn.execute("SELECT id, identity, length(schedule), length(receipt) "
                        "FROM capacity_journal").fetchall()
    if len(rows) != 1 or rows[0][0] != 1 or rows[0][1] != identity():
        raise ValueError("journal identity does not match the native model and pinned tool")
    if rows[0][2] > 32768 or (rows[0][3] is not None and rows[0][3] > MAX_RECEIPT):
        raise ValueError("journal payload exceeds its finite bounds")
    schedule_text, receipt_text = conn.execute(
        "SELECT schedule, receipt FROM capacity_journal WHERE id=1").fetchone()
    schedule = json.loads(schedule_text, object_pairs_hook=native.unique_object)
    if (type(schedule) is not dict or set(schedule) != {"version", "steps"}
            or type(schedule["version"]) is not int or schedule["version"] != 1):
        raise ValueError("invalid journal schedule")
    if schedule == {"version": 1, "steps": []}:
        if receipt_text is not None:
            raise ValueError("empty journal has a receipt")
        return schedule, None
    native.validate(schedule)
    receipt = json.loads(receipt_text, object_pairs_hook=native.unique_object)
    if not isinstance(receipt, dict):
        raise ValueError("nonempty journal lacks a native receipt")
    return schedule, receipt


def verified_prefix(schedule, receipt, full):
    prefix = dict(full)
    prefix["steps"] = full["steps"][:len(schedule["steps"])]
    if receipt is not None and canonical(prefix) != canonical(receipt):
        raise ValueError("stored receipt differs from native replay prefix")


def append_batch(db, jar, commands):
    """Atomically append ordered commands after one exact native prefix replay."""
    native.validate({"version": 1, "steps": commands})
    with verified_jar(jar) as checked, transaction(db) as conn:
        previous, receipt = stored(conn)
        updated = {"version": 1, "steps": previous["steps"] + commands}
        native.validate(updated)
        # Native TLC owns every decision, including rejected commands.
        encoded = canonical(updated)
        if len(encoded) > 32768:
            raise ValueError("journal schedule exceeds its finite bound")
        full = native.run(checked, updated)
        verified_prefix(previous, receipt, full)
        encoded_receipt = canonical(full)
        if len(encoded_receipt) > MAX_RECEIPT:
            raise ValueError("native receipt exceeds its finite bound")
        conn.execute("UPDATE capacity_journal SET schedule=?, receipt=? WHERE id=1",
                     (encoded, encoded_receipt))
        return full["steps"][len(previous["steps"]):]


def append(db, jar, command):
    return append_batch(db, jar, [command])[0]


def verify(db, jar):
    with verified_jar(jar) as checked, transaction(db) as conn:
        schedule, receipt = stored(conn)
        if receipt is None:
            return {"version": SCHEMA, "commands": 0, "receipt": None}
        full = native.run(checked, schedule)
        verified_prefix(schedule, receipt, full)
        return {"version": SCHEMA, "commands": len(schedule["steps"]), "receipt": full}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    operations = parser.add_subparsers(dest="operation", required=True)
    operations.add_parser("init")
    check = operations.add_parser("verify")
    check.add_argument("jar", type=Path)
    add = operations.add_parser("append")
    add.add_argument("jar", type=Path)
    add.add_argument("command", help="one JSON command using the finite capacity schedule vocabulary")
    batch = operations.add_parser("append-batch")
    batch.add_argument("jar", type=Path)
    batch.add_argument("schedule", type=Path, help="version-1 JSON schedule of new commands")
    args = parser.parse_args()
    try:
        if args.operation == "init":
            value = init(args.database)
        elif args.operation == "verify":
            value = verify(args.database, args.jar)
        elif args.operation == "append-batch":
            commands = native.validate(native.load(args.schedule))
            value = {"version": SCHEMA, "steps": append_batch(args.database, args.jar, commands)}
        else:
            value = append(args.database, args.jar,
                           json.loads(args.command, object_pairs_hook=native.unique_object))
        print(canonical(value))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.TimeoutExpired) as error:
        print(f"Capacity journal rejected: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
