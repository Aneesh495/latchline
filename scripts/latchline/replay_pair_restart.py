#!/usr/bin/env python3
"""Replay durable two-job cancellation and recovery traces independently."""
import argparse
import json
from pathlib import Path
import sys

from .replay import same
from .replay_pair import JOBS, NO_JOB, initial_job, transition, outcome, GuardRejected

MODES = {"PairRestartReset": "PRDurableAuthority",
         "PairRestartWitness": "NoRecoveredPair"}
VARIABLES = ["online", "interruptedPair", "jobs", "lastJob"]
SERVICE = {"PRClaim": "Claim", "PRExpire": "Expire", "PRCancel": "Cancel",
           "PRCommit": "Commit", "PRAck": "AckRetry"}


def initial():
    return {"online": True, "interruptedPair": False,
            "jobs": {j: initial_job() for j in JOBS}, "lastJob": NO_JOB}


def durable(state):
    return {k: state[k] for k in ("jobs", "lastJob")}


def mixed_pending(state):
    return any(state["jobs"][j]["phase"] == "cancelled"
               and state["jobs"][k]["phase"] == "published"
               and not state["jobs"][k]["acked"]
               for j in JOBS for k in JOBS if j != k)


def step(state, action, mode):
    name = action["name"]
    if action["location"]["module"] != "LatchlinePairRestart":
        raise ValueError("wrong action module")
    if name in SERVICE:
        if not state["online"]:
            raise GuardRejected(name, action["context"].get("j"), "offline")
        mapped = SERVICE[name]
        pair_action = {**action, "name": mapped,
                       "location": {"module": "LatchlinePairCancel" if mapped == "Cancel"
                                    else "LatchlinePair"}}
        return {**state, **transition(durable(state), pair_action, "PairCancelIsolated")}
    if action.get("context", {}) != {}:
        raise ValueError("unexpected availability action arguments")
    if name == "PRCrash" and state["online"]:
        return {**state, "online": False,
                "interruptedPair": state["interruptedPair"] or mixed_pending(state)}
    if name == "PRRecover" and not state["online"]:
        result = {**state, "online": True}
        if mode == "PairRestartReset" and mixed_pending(state):
            result["jobs"] = {j: initial_job() if record["phase"] == "published" else record
                              for j, record in state["jobs"].items()}
        return result
    if name in ("PRCrash", "PRRecover"):
        raise GuardRejected(name, NO_JOB, "availability")
    raise ValueError("unknown availability action")


def violations(before, after, mode):
    failures = []
    if before["online"] == after["online"]:
        pair_failures, _ = outcome(durable(before), durable(after), "PairCancelIsolated")
        failures.extend(pair_failures)
    elif not same(durable(before), durable(after)):
        failures.append("PRDurableAuthority")
    if mode == "PairRestartWitness" and after["online"] and after["interruptedPair"] and any(
        after["jobs"][j]["phase"] == "cancelled" and after["jobs"][k]["acked"]
        for j in JOBS for k in JOBS if j != k
    ):
        failures.append("NoRecoveredPair")
    return failures


def replay(document, mode):
    if not same(document["vars"], VARIABLES):
        raise ValueError("incorrect trace variables")
    trace = document["counterexample"]
    actions, states = trace["action"], trace["state"]
    current = initial()
    if (not isinstance(actions, list) or not actions or not isinstance(states, list)
            or len(states) != len(actions) + 1 or not same(states[0], [1, current])):
        raise ValueError("invalid initial state or trace size")
    lines = []
    for n, (before, action, after) in enumerate(actions, 1):
        if not same(before, [n, current]):
            raise ValueError("discontinuous trace")
        previous = current
        current = step(current, action, mode)
        if not same(after, [n + 1, current]) or not same(after, states[n]):
            raise ValueError("incorrect successor state")
        if violations(previous, current, mode) != ([MODES[mode]] if n == len(actions) else []):
            raise ValueError("incorrect property outcome")
        details = ", ".join(f"{j}={r['phase']}@{r['epoch']}" +
                            (" (acknowledged)" if r["acked"] else "")
                            for j, r in current["jobs"].items())
        lines.append(f"{n:>2} {action['name']}: online={current['online']}; {details}")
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
    print(f"Verified {len(lines)} transitions; expected outcome: {MODES[args.mode]}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
