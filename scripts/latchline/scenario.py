#!/usr/bin/env python3
"""Run and verify versioned scenarios against Latchline's bounded pair model."""
import argparse
import json
from pathlib import Path
import sys

from .replay import same
from .replay_pair import JOBS, WORKERS, MAX_ATTEMPTS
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
            except ValueError:
                # Only fully validated commands can be rejected by a model guard.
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


def load(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError(f"invalid JSON constant: {value}")

    return json.loads(path.read_text(encoding="utf-8"),
                      object_pairs_hook=unique, parse_constant=invalid_constant)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    sub.add_parser("run").add_argument("scenario", type=Path)
    check = sub.add_parser("verify")
    check.add_argument("scenario", type=Path)
    check.add_argument("receipt", type=Path)
    args = parser.parse_args()
    try:
        document = load(args.scenario)
        if args.operation == "run":
            print(json.dumps(run(document), indent=2, sort_keys=True))
        else:
            verify(document, load(args.receipt))
            print("Scenario receipt verified.")
    except (OSError, ValueError) as error:
        print(f"Scenario rejected: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
