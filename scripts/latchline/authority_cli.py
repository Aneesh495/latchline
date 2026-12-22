#!/usr/bin/env python3
"""Operate the bounded local Latchline authority; no distributed service."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

from .replay_pair import JOBS, WORKERS, MAX_ATTEMPTS
from .scenario import ACTIONS
from .sqlite_store import Authority


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    sub = parser.add_subparsers(dest="operation", required=True)
    sub.add_parser("init", help="create a new authority database exclusively")
    sub.add_parser("status", help="read the current durable authority")
    sub.add_parser("explain", help="inspect all command guards on a read-only snapshot")
    for name, (_, fields) in ACTIONS.items():
        if name in ("crash", "recover"):
            continue
        action = sub.add_parser(name)
        for field in fields:
            if field == "job":
                action.add_argument(field, choices=JOBS)
            elif field == "worker":
                action.add_argument(field, choices=WORKERS)
            elif field == "token":
                action.add_argument(field, type=int, choices=range(1, MAX_ATTEMPTS + 1))
    args = parser.parse_args()
    try:
        if args.operation == "init":
            # Never overwrite an existing path, including an empty file.
            with args.database.open("xb"):
                pass
            with Authority(args.database) as db:
                with db.transaction():
                    receipt = {"version": 1, "result": "initialized", "state": db.read()}
        else:
            with Authority(args.database, existing=True, read_only=args.operation in ("status", "explain")) as db:
                if args.operation == "status":
                    with db.transaction():
                        receipt = {"version": 1, "result": "read", "state": db.read()}
                elif args.operation == "explain":
                    receipt = db.explain()
                else:
                    _, fields = ACTIONS[args.operation]
                    receipt = db.execute({"action": args.operation,
                                          **{field: getattr(args, field) for field in fields}})
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"Authority error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(receipt, sort_keys=True))
    return 1 if receipt["result"] == "rejected" else 0


if __name__ == "__main__":
    sys.exit(main())
