#!/usr/bin/env python3
"""Check a scenario receipt independently against actual TLA+ actions."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from .replay import same
from .scenario import command, load, MODE
from .replay_pair import JOBS, WORKERS, MAX_ATTEMPTS

ROOT = Path(__file__).resolve().with_name("models")
RECORD_FIELDS = ("phase", "epoch", "owner", "published", "acked")
STATE_FIELDS = ("jobs", "lastJob", "online", "interruptedPair")


def atom(value, allowed):
    if type(value) is not str or value not in allowed:
        raise ValueError("invalid model string")
    return json.dumps(value)


def boolean(value):
    if type(value) is not bool:
        raise ValueError("invalid model Boolean")
    return "TRUE" if value else "FALSE"


def integer(value):
    if type(value) is not int or not 0 <= value <= MAX_ATTEMPTS:
        raise ValueError("invalid model integer")
    return str(value)


def record(fields):
    return "[" + ", ".join(f"{key} |-> {value}" for key, value in fields) + "]"


def state_literal(state):
    if not isinstance(state, dict) or set(state) != set(STATE_FIELDS):
        raise ValueError("invalid state fields")
    jobs = state["jobs"]
    if not isinstance(jobs, dict) or set(jobs) != set(JOBS):
        raise ValueError("invalid job set")
    entries = []
    for job in sorted(JOBS):
        rec = jobs[job]
        if not isinstance(rec, dict) or set(rec) != set(RECORD_FIELDS):
            raise ValueError("invalid job record")
        entries.append((job, record([
            ("phase", atom(rec["phase"], ("ready", "leased", "published", "cancelled", "exhausted"))),
            ("epoch", integer(rec["epoch"])),
            ("owner", atom(rec["owner"], (*WORKERS, "no-worker"))),
            ("published", integer(rec["published"])),
            ("acked", boolean(rec["acked"])),
        ])))
    return record([
        ("jobs", record(entries)),
        ("lastJob", atom(state["lastJob"], (*JOBS, "no-job"))),
        ("online", boolean(state["online"])),
        ("interruptedPair", boolean(state["interruptedPair"])),
    ])


def action_literal(spec):
    action = command(spec)
    args = []
    for key, val in action["context"].items():
        args.append(integer(val) if key == "token" else atom(val, (*JOBS, *WORKERS)))
    return action["name"] + ("(" + ", ".join(args) + ")" if args else "")


def module(document, receipt):
    if (not isinstance(document, dict) or set(document) != {"version", "steps"}
            or type(document["version"]) is not int or document["version"] != 1
            or not isinstance(document["steps"], list) or not document["steps"]):
        raise ValueError("invalid version-1 scenario")
    if (not isinstance(receipt, dict) or set(receipt) != {"version", "model", "initial", "steps"}
            or type(receipt["version"]) is not int or receipt["version"] != 1
            or receipt["model"] != MODE or not isinstance(receipt["steps"], list)
            or len(receipt["steps"]) != len(document["steps"])):
        raise ValueError("invalid receipt envelope")
    states = [state_literal(receipt["initial"])]
    guards, actions = [], []
    for i, (cmd, row) in enumerate(zip(document["steps"], receipt["steps"]), 1):
        act = action_literal(cmd)
        if (not isinstance(row, dict) or set(row) != {"step", "command", "result", "state"}
                or type(row["step"]) is not int or row["step"] != i
                or not same(row["command"], cmd) or row["result"] != cmd["expect"]):
            raise ValueError(f"invalid receipt command at {i}")
        applied = cmd["expect"] == "applied"
        guards.append(f"IF pc = {i-1} THEN " + ("" if applied else "~") + f"ENABLED ({act}) ELSE ")
        actions.append(f"IF pc = {i-1} THEN (" + (act if applied else "UNCHANGED prVars") + ") ELSE ")
        states.append(state_literal(row["state"]))
    n = len(actions)
    expected = ",\n".join(states)
    # The extra terminal step ensures the last receipt state was already checked
    # before the reachability sentinel can fail.
    return """---- MODULE CustomScenario ----
EXTENDS LatchlinePairRestart
VARIABLE pc
""" + f"""Length == {n}
Expected == <<{expected}>>
Actual == [jobs |-> jobs, lastJob |-> lastJob, online |-> online,
           interruptedPair |-> interruptedPair]
ReceiptMatches == IF pc <= Length THEN Actual = Expected[pc + 1] ELSE TRUE
GuardMatches == {"".join(guards)} TRUE
ScInit == PRInit /\\ pc = 0
ScNext ==
    /\\ pc <= Length
    /\\ pc' = pc + 1
    /\\ {"".join(actions)} (UNCHANGED prVars)
NoFinished == pc <= Length
====
"""


def check(jar, document, receipt):
    generated = module(document, receipt)
    with tempfile.TemporaryDirectory(prefix="latchline-tlc-") as tmp:
        directory = Path(tmp)
        for name in ("LatchlinePair.tla", "LatchlinePairCancel.tla", "LatchlinePairRestart.tla"):
            shutil.copyfile(ROOT / name, directory / name)
        (directory / "CustomScenario.tla").write_text(generated)
        config = (ROOT / "PairRestartDurable.cfg").read_text()
        config = config.replace("SPECIFICATION PRSpec", "INIT ScInit\nNEXT ScNext")
        config = config.replace("INVARIANTS PRTypeOkay JobSafety CancelledClean",
                                "INVARIANTS PRTypeOkay JobSafety CancelledClean ReceiptMatches GuardMatches NoFinished")
        # Safety action properties are exhaustively checked by the base model;
        # this deterministic run additionally checks the full state and guards.
        config = config.split("PROPERTIES", 1)[0]
        (directory / "CustomScenario.cfg").write_text(config)
        result = subprocess.run(["java", "-cp", str(Path(jar).resolve()), "tlc2.TLC",
                                 "-noGenerateSpecTE", "-workers", "1", "-metadir", "states",
                                 "-config", "CustomScenario.cfg", "CustomScenario.tla"],
                                cwd=directory, text=True, capture_output=True, timeout=90)
        output = result.stdout + result.stderr
        # A deliberate terminal invariant violation certifies reachability,
        # not just an empty or deadlocked state graph.
        if result.returncode != 12 or "Invariant NoFinished is violated." not in output:
            raise ValueError("TLC did not certify the schedule:\n" + output[-5000:])
    return len(document["steps"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jar", type=Path)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    try:
        count = check(args.jar, load(args.scenario), load(args.receipt))
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"Scenario not certified: {error}", file=sys.stderr)
        return 2
    print(f"TLC certified all {count} steps, with guard and full-state agreement.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
