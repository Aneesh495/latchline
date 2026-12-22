#!/usr/bin/env python3
"""Replay bounded LatchlinePair action traces exported by TLC 1.8.0."""
import argparse
import json
from pathlib import Path
import sys

from .replay import same

JOBS = ("ingest", "index")
WORKERS = ("worker-a", "worker-b")
MAX_ATTEMPTS = 2
NO_JOB = "no-job"
NO_WORKER = "no-worker"
MODES = {
    "PairCrossExpiry": "JobIsolation",
    "PairMixedWitness": "NoMixedOutcome",
    "PairCrossCancel": "JobIsolation",
    "PairCancelWitness": "NoCancelledSiblingAck",
}
CANCEL_MODES = {"PairCancelIsolated", "PairCrossCancel", "PairCancelWitness"}
ACTION_ARGS = {
    "Claim": ("j", "w"),
    "Expire": ("j",),
    "Cancel": ("j",),
    "Commit": ("j", "w", "token"),
    "AckRetry": ("j", "w", "token"),
}


def initial_job():
    return {"phase": "ready", "epoch": 0, "owner": NO_WORKER,
            "published": 0, "acked": False}


class GuardRejected(ValueError):
    def __init__(self, name, job, reason):
        self.reason = reason
        super().__init__(f"{name} is not enabled for {job}: {reason}")


def transition(state, action, mode):
    name = action["name"]
    args = action["context"]
    module = "LatchlinePairCancel" if name == "Cancel" else "LatchlinePair"
    if (action["location"]["module"] != module
            or (name == "Cancel" and mode not in CANCEL_MODES)):
        raise ValueError("unexpected action module or profile")
    if name not in ACTION_ARGS or not isinstance(args, dict) or set(args) != set(ACTION_ARGS[name]):
        raise ValueError("unexpected action arguments")
    job, worker, token = args["j"], args.get("w"), args.get("token")
    if job not in JOBS or ("w" in args and worker not in WORKERS):
        raise ValueError("unknown job or worker")
    if "token" in args and (type(token) is not int or not 1 <= token <= MAX_ATTEMPTS):
        raise ValueError("invalid attempt token")
    previous = state["jobs"][job]
    phase, epoch = previous["phase"], previous["epoch"]
    expected = dict(previous)
    jobs = dict(state["jobs"])
    required_phase = {"Claim": "ready", "Expire": "leased", "Cancel": "leased",
                      "Commit": "leased", "AckRetry": "published"}[name]
    if phase != required_phase:
        raise GuardRejected(name, job, "phase")
    if name == "Claim" and epoch >= MAX_ATTEMPTS:
        raise GuardRejected(name, job, "attempt-limit")
    if name in ("Commit", "AckRetry"):
        if worker != previous["owner"]:
            raise GuardRejected(name, job, "owner")
        if token != (epoch if name == "Commit" else previous["published"]):
            raise GuardRejected(name, job, "token")
    if name == "Claim":
        expected.update(phase="leased", epoch=epoch + 1, owner=worker)
    elif name == "Expire":
        expected.update(phase="exhausted" if epoch == MAX_ATTEMPTS else "ready", owner=NO_WORKER)
        if mode == "PairCrossExpiry":
            jobs = {j: initial_job() for j in JOBS}
    elif name == "Cancel":
        expected.update(phase="cancelled", owner=NO_WORKER)
        if mode == "PairCrossCancel":
            jobs = {j: initial_job() for j in JOBS}
    elif name == "Commit":
        expected.update(phase="published", published=token)
    elif name == "AckRetry":
        expected["acked"] = True
    jobs[job] = expected
    return {"jobs": jobs, "lastJob": job}


def outcome(before, after, mode):
    others_changed = [
        j for j in JOBS if j != after["lastJob"] and before["jobs"][j] != after["jobs"][j]
    ]
    failures = ["JobIsolation"] if others_changed else []
    if mode == "PairMixedWitness" and any(
        after["jobs"][j]["phase"] == "exhausted" and after["jobs"][k]["acked"]
        for j in JOBS for k in JOBS if j != k
    ):
        failures.append("NoMixedOutcome")
    if mode in CANCEL_MODES and any(
        before["jobs"][j]["phase"] == "cancelled"
        and not same(before["jobs"][j], after["jobs"][j])
        for j in JOBS
    ):
        failures.append("CancellationTerminal")
    if mode == "PairCancelWitness" and any(
        after["jobs"][j]["phase"] == "cancelled" and after["jobs"][k]["acked"]
        for j in JOBS for k in JOBS if j != k
    ):
        failures.append("NoCancelledSiblingAck")
    return failures, others_changed


def replay(document, mode):
    if not same(document["vars"], ["jobs", "lastJob"]):
        raise ValueError("trace variables do not match LatchlinePair")
    trace = document["counterexample"]
    actions, states = trace["action"], trace["state"]
    initial = {"jobs": {j: initial_job() for j in JOBS}, "lastJob": NO_JOB}
    if not isinstance(actions, list) or not actions or not isinstance(states, list):
        raise ValueError("expected a nonempty finite action trace and state list")
    if len(states) != len(actions) + 1 or not same(states[0], [1, initial]):
        raise ValueError("trace length or initial state does not match")
    current, lines = initial, []
    for n, (before, action, after) in enumerate(actions, 1):
        if not same(before, [n, current]):
            raise ValueError(f"step {n} does not start at the preceding state")
        previous = current
        current = transition(previous, action, mode)
        if not same(after, [n + 1, current]) or not same(after, states[n]):
            raise ValueError(f"step {n} does not produce the recorded next state")
        failures, changed = outcome(previous, current, mode)
        if failures != ([MODES[mode]] if n == len(actions) else []):
            raise ValueError(f"step {n} does not match the expected property outcome")
        args = ", ".join(str(action["context"][key]) for key in ACTION_ARGS[action["name"]])
        summary = ", ".join(
            f"{j}={s['phase']}@{s['epoch']}" + (" (acknowledged)" if s["acked"] else "")
            for j, s in current["jobs"].items()
        )
        line = f"{n:>2} {action['name']}({args}): {summary}"
        if changed:
            line += "; non-target records changed: " + ", ".join(changed)
        lines.append(line)
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=MODES)
    parser.add_argument("trace", type=Path)
    args = parser.parse_args()
    try:
        lines = replay(json.loads(args.trace.read_text(encoding="utf-8")), args.mode)
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(f"Trace rejected: {error}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    print(f"Verified {len(lines)} transitions; final step demonstrates {MODES[args.mode]}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
