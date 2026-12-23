#!/usr/bin/env python3
"""Run and verify versioned scenarios against Latchline's bounded pair model."""
import argparse
import json
from importlib.resources import files
from pathlib import Path
import os
import stat
import sys

from .replay import same
from .replay_pair import JOBS, WORKERS, MAX_ATTEMPTS, GuardRejected
from .replay_pair_restart import initial, step, violations

MODE = "PairRestartDurable"
ACTIONS = {
    "claim": ("PRClaim", ("job", "worker")),
    "expire": ("PRExpire", ("job",)),
    "cancel": ("PRCancel", ("job",)),
    "commit": ("PRCommit", ("job", "worker", "token")),
    "ack": ("PRAck", ("job", "worker", "token")),
    "crash": ("PRCrash", ()),
    "recover": ("PRRecover", ()),
}
ARGS = {"job": "j", "worker": "w", "token": "token"}
EXAMPLES = {
    "recovered-pair": "cancel a leased job, survive an outage, acknowledge its sibling",
    "same-worker-retry": "reclaim the same job, reject old epochs, acknowledge idempotently",
    "exhausted-pair": "exhaust one job; publish another on its final attempt before expiry",
}


def command(spec):
    if not isinstance(spec, dict):
        raise ValueError("step must be an object")
    name = spec.get("action")
    if not isinstance(name, str) or name not in ACTIONS:
        raise ValueError("unknown action")
    model_name, args = ACTIONS[name]
    if set(spec) != {"action", "expect", *args}:
        raise ValueError("incorrect step fields")
    if spec["expect"] not in ("applied", "rejected"):
        raise ValueError("expected result must be applied or rejected")
    if ("job" in args and spec["job"] not in JOBS
            or "worker" in args and spec["worker"] not in WORKERS):
        raise ValueError("unknown job or worker")
    if "token" in args and (type(spec["token"]) is not int
                            or not 1 <= spec["token"] <= MAX_ATTEMPTS):
        raise ValueError("invalid model token")
    return {"name": model_name, "context": {ARGS[k]: spec[k] for k in args},
            "location": {"module": "LatchlinePairRestart"}}


def run(document):
    if (not isinstance(document, dict) or set(document) != {"version", "steps"}
            or type(document["version"]) is not int or document["version"] != 1
            or not isinstance(document["steps"], list) or not document["steps"]):
        raise ValueError("expected version 1 and a nonempty steps array")
    current = initial()
    receipt = {"version": 1, "model": MODE, "initial": current, "steps": []}
    for i, spec in enumerate(document["steps"], 1):
        try:
            action = command(spec)
            try:
                successor = step(current, action, MODE)
            except GuardRejected:
                # A disabled guard is an expected rejection, not a model error.
                successor, result = current, "rejected"
            else:
                result = "applied"
                if violations(current, successor, MODE):
                    raise ValueError("model safety property violated")
            if result != spec["expect"]:
                raise ValueError(f"expected {spec['expect']}, got {result}")
        except ValueError as error:
            raise ValueError(f"step {i}: {error}") from error
        receipt["steps"].append({"step": i, "command": dict(spec),
                                 "result": result, "state": successor})
        current = successor
    return receipt


def verify(document, receipt):
    if not same(run(document), receipt):
        raise ValueError("receipt differs from the recomputed scenario")


def loads(text):
    """Decode strict JSON for both files and observed CLI receipts."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError(f"invalid JSON constant: {value}")

    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid_constant)


def load(path):
    """Read a regular JSON file; refuse special files without waiting for a writer."""
    path = Path(path)
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"JSON input must be a regular file: {path}")
    # Nonblocking open also handles a FIFO replacing the path after stat().
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"JSON input must be a regular file: {path}")
        with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as source:
            return loads(source.read())
    finally:
        os.close(fd)


def example(name):
    if name not in EXAMPLES:
        raise ValueError("unknown built-in example")
    document = loads(files("latchline.examples").joinpath(name + ".json").read_text(encoding="utf-8"))
    run(document)  # Never emit a broken bundled scenario.
    return document


def timeline(document, receipt):
    """Render only an entirely verified receipt; this is not TLC certification."""
    verify(document, receipt)
    rows = receipt["steps"]
    applied = sum(row["result"] == "applied" for row in rows)
    lines = [f"Verified {len(rows)} steps against {MODE}: "
             f"{applied} applied, {len(rows) - applied} rejected.",
             "State changes below are model transitions; TLC certification is separate."]
    before = receipt["initial"]

    def diff(result, key, old, new):
        if old != new:
            result.append(f"{key}: {json.dumps(old)} -> {json.dumps(new)}")

    for row in rows:
        after, spec = row["state"], row["command"]
        name = spec["action"]
        _, fields = ACTIONS[name]
        arguments = ", ".join(str(spec[field]) for field in fields)
        durable_changes, volatile_changes = [], []
        for job in JOBS:
            for field in ("phase", "epoch", "owner", "published", "acked"):
                diff(durable_changes, f"{job}.{field}",
                     before["jobs"][job][field], after["jobs"][job][field])
        diff(durable_changes, "lastJob", before["lastJob"], after["lastJob"])
        for field in ("online", "interruptedPair"):
            diff(volatile_changes, field, before[field], after[field])
        changes = []
        if durable_changes:
            changes.append("durable: " + "; ".join(durable_changes))
        if volatile_changes:
            changes.append("volatile: " + "; ".join(volatile_changes))
        lines.append(f"{row['step']:02d} {name}({arguments}) | {row['result']} | "
                     + (" | ".join(changes) if changes else "no change"))
        before = after
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    sub.add_parser("run").add_argument("scenario", type=Path)
    check = sub.add_parser("verify")
    check.add_argument("scenario", type=Path)
    check.add_argument("receipt", type=Path)
    inspect = sub.add_parser("inspect", help="verify a receipt, then display its state changes")
    inspect.add_argument("scenario", type=Path)
    inspect.add_argument("receipt", type=Path)
    gallery = sub.add_parser("example", help="list examples or export one as JSON")
    gallery.add_argument("name", nargs="?", choices=EXAMPLES)
    args = parser.parse_args()
    try:
        if args.operation == "example":
            if args.name is None:
                print("\n".join(f"{name}: {description}" for name, description in EXAMPLES.items()))
            else:
                print(json.dumps(example(args.name), indent=2, sort_keys=True))
            return 0
        document = load(args.scenario)
        if args.operation == "run":
            print(json.dumps(run(document), indent=2, sort_keys=True))
        elif args.operation == "inspect":
            print(timeline(document, load(args.receipt)))
        else:
            verify(document, load(args.receipt))
            print("Scenario receipt verified.")
    except (OSError, ValueError) as error:
        print(f"Scenario rejected: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
