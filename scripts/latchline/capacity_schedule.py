#!/usr/bin/env python3
"""Run a bounded admission schedule in TLC; Python only encodes input and reads its trace."""
import argparse
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().with_name("models")
JOBS = ("ingest", "index", "report")
WORKERS = ("worker-a", "worker-b")
ACTIONS = {"claim": ("job", "worker"), "expire": ("job",), "cancel": ("job",),
           "commit": ("job", "worker", "token"), "ack": ("job", "worker", "token"),
           "crash": (), "recover": ()}
VERDICTS = {"applied", "offline", "job-not-ready", "attempt-limit",
            "global-capacity", "worker-capacity", "guard-rejected"}
VARS = {"jobs", "lastJob", "online", "interruptedPair", "pc", "verdict"}
MAX_STEPS = 128


def unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate schedule or trace field")
        result[name] = value
    return result


def validate(document):
    if (type(document) is not dict or set(document) != {"version", "steps"}
            or type(document["version"]) is not int or document["version"] != 1
            or type(document["steps"]) is not list
            or not 1 <= len(document["steps"]) <= MAX_STEPS):
        raise ValueError("expected version-1 schedule with 1 to 128 commands")
    for cmd in document["steps"]:
        if type(cmd) is not dict or type(cmd.get("action")) is not str or cmd["action"] not in ACTIONS:
            raise ValueError("unknown schedule command")
        fields = ACTIONS[cmd["action"]]
        if set(cmd) != {"action", *fields}:
            raise ValueError("command fields do not match action")
        if "job" in fields and cmd["job"] not in JOBS:
            raise ValueError("unknown job")
        if "worker" in fields and cmd["worker"] not in WORKERS:
            raise ValueError("unknown worker")
        if "token" in fields and (type(cmd["token"]) is not int or cmd["token"] not in (1, 2)):
            raise ValueError("invalid token")
    return document["steps"]


def load(path):
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("schedule must be a regular file")
    with path.open("rb") as stream:
        raw = stream.read(32769)
    if len(raw) > 32768:
        raise ValueError("schedule exceeds 32 KiB")
    return json.loads(raw, object_pairs_hook=unique_object)


def example():
    return {"version": 1, "steps": [
        {"action": "claim", "job": "ingest", "worker": "worker-a"},
        {"action": "claim", "job": "index", "worker": "worker-a"},
        {"action": "claim", "job": "index", "worker": "worker-b"},
        {"action": "claim", "job": "report", "worker": "worker-a"},
        {"action": "crash"},
        {"action": "claim", "job": "report", "worker": "worker-a"},
        {"action": "recover"},
        {"action": "claim", "job": "report", "worker": "worker-b"},
        {"action": "expire", "job": "ingest"},
        {"action": "claim", "job": "report", "worker": "worker-a"},
        {"action": "cancel", "job": "index"},
        {"action": "claim", "job": "ingest", "worker": "worker-b"},
        {"action": "commit", "job": "report", "worker": "worker-a", "token": 1},
        {"action": "ack", "job": "report", "worker": "worker-a", "token": 2},
        {"action": "ack", "job": "report", "worker": "worker-a", "token": 1},
        {"action": "expire", "job": "ingest"},
        {"action": "claim", "job": "ingest", "worker": "worker-b"},
    ]}


def module(steps):
    # All strings originate from closed literal enumerations; no user-written
    # TLA+ expression or command-line option is interpolated.
    rows = []
    for cmd in steps:
        rows.append("[op |-> " + json.dumps(cmd["action"])
                    + ", job |-> " + json.dumps(cmd.get("job", "no-job"))
                    + ", worker |-> " + json.dumps(cmd.get("worker", "no-worker"))
                    + ", token |-> " + str(cmd.get("token", 0)) + "]")
    return ("---- MODULE CapacityInput ----\nEXTENDS LatchlineCapacitySchedule\n"
            + "InputSchedule == <<" + ",\n".join(rows) + ">>\n====\n")


def state(raw, pc):
    if type(raw) is not dict or set(raw) != VARS or type(raw["pc"]) is not int or raw["pc"] != pc:
        raise ValueError("native trace has unexpected state variables or step")
    if type(raw["online"]) is not bool or type(raw["interruptedPair"]) is not bool:
        raise ValueError("native trace has invalid restart flags")
    if raw["lastJob"] not in (*JOBS, "no-job") or type(raw["jobs"]) is not dict or set(raw["jobs"]) != set(JOBS):
        raise ValueError("native trace has invalid job set")
    for row in raw["jobs"].values():
        if (type(row) is not dict or set(row) != {"phase", "epoch", "owner", "published", "acked"}
                or row["phase"] not in ("ready", "leased", "published", "exhausted", "cancelled")
                or row["owner"] not in (*WORKERS, "no-worker")
                or type(row["epoch"]) is not int or row["epoch"] not in (0, 1, 2)
                or type(row["published"]) is not int or row["published"] not in (0, 1, 2)
                or type(row["acked"]) is not bool):
            raise ValueError("native trace has invalid job record")
    return {k: raw[k] for k in ("jobs", "lastJob", "online", "interruptedPair")}


def receipt(document, trace):
    steps = validate(document)
    if set(trace["vars"]) != VARS or len(trace["vars"]) != len(VARS):
        raise ValueError("native trace variables do not match capacity schedule")
    rows = trace["counterexample"]["state"]
    actions = trace["counterexample"]["action"]
    if (len(rows) != len(steps) + 2 or len(actions) != len(rows) - 1
            or [row[0] for row in rows] != list(range(1, len(rows) + 1))
            or any(edge[0] != rows[i] or edge[2] != rows[i+1] for i, edge in enumerate(actions))):
        raise ValueError("native schedule trace is incomplete or discontinuous")
    states = [state(row[1], pc) for pc, row in enumerate(rows)]
    if (rows[0][1]["verdict"] != "initial" or rows[-1][1]["verdict"] != "finished"
            or states[-1] != states[-2]):
        raise ValueError("missing native initial or terminal witness")
    result = []
    for i, cmd in enumerate(steps, 1):
        verdict = rows[i][1]["verdict"]
        if verdict not in VERDICTS or (verdict != "applied" and states[i] != states[i-1]):
            raise ValueError("invalid native command verdict or rejected-state mutation")
        result.append({"step": i, "command": cmd, "result": "applied" if verdict == "applied" else "rejected",
                       "reason": None if verdict == "applied" else verdict, "state": states[i]})
    return {"version": 1, "model": "CapacityBounded", "limits": {"global": 2, "per_worker": 1},
            "initial": states[0], "steps": result}


def run(jar, document):
    steps = validate(document)
    with tempfile.TemporaryDirectory(prefix="latchline-capacity-") as tmp:
        directory = Path(tmp)
        for name in ("LatchlinePair.tla", "LatchlinePairCancel.tla", "LatchlinePairRestart.tla",
                     "LatchlineCapacity.tla", "LatchlineCapacitySchedule.tla"):
            shutil.copyfile(ROOT / name, directory / name)
        (directory / "CapacityInput.tla").write_text(module(steps), encoding="utf-8")
        config = (ROOT / "CapacityBounded.cfg").read_text().split("INVARIANTS", 1)[0]
        config = config.replace("SPECIFICATION CapSpec", "INIT SchedInit\nNEXT SchedNext")
        config += ("    Schedule <- InputSchedule\n"
                   "INVARIANTS PRTypeOkay JobSafety CancelledClean GlobalCapacity WorkerCapacity "
                   "SchedType GuardAgrees NoFinished\n")
        (directory / "CapacityInput.cfg").write_text(config, encoding="utf-8")
        result = subprocess.run(["java", "-cp", str(jar.resolve()), "tlc2.TLC",
                                 "-noGenerateSpecTE", "-workers", "1", "-metadir", "states",
                                 "-dumpTrace", "json", "schedule.json", "-config",
                                 "CapacityInput.cfg", "CapacityInput.tla"],
                                cwd=directory, text=True, capture_output=True, timeout=90)
        output = result.stdout + result.stderr
        if result.returncode != 12 or "Invariant NoFinished is violated." not in output:
            raise ValueError("TLC did not reach the schedule terminal witness:\n" + output[-5000:])
        return receipt(document, json.loads((directory / "schedule.json").read_text(),
                                            object_pairs_hook=unique_object))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    sub.add_parser("example", help="emit an admission, restart and recovery schedule")
    execute = sub.add_parser("run", help="execute finite commands using the actual TLA+ model")
    execute.add_argument("jar", type=Path)
    execute.add_argument("schedule", type=Path)
    args = parser.parse_args()
    try:
        value = example() if args.operation == "example" else run(args.jar, load(args.schedule))
        print(json.dumps(value, sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        print(f"Capacity schedule rejected: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
