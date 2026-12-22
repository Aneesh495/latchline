#!/usr/bin/env python3
"""Independently replay the bounded durable-restart TLC profiles."""
import argparse
import json
from pathlib import Path
import sys

from .replay import NO_WORKER, same, step as service_step, violated as service_violations

MODES = {"RestartLostPublication": "RestartPreservesAuthority",
         "RestartWitness": "NoRecoveredAcknowledgment"}
VARIABLES = ["online", "interruptedPublication", "phase", "epoch",
             "owner", "issued", "published", "replay"]
SERVICE = {"RestartClaim": "Claim", "RestartExpire": "Expire",
           "RestartCommit": "Commit", "RestartAck": "AckRetry"}


def initial():
    return {"online": True, "interruptedPublication": False, "phase": "ready",
            "epoch": 0, "owner": NO_WORKER, "issued": {"worker-a": [], "worker-b": []},
            "published": 0, "replay": [NO_WORKER, 0]}


def durable(state):
    return {key: state[key] for key in VARIABLES[2:]}


def step(state, action, mode):
    name = action["name"]
    if action.get("location", {}).get("module") != "LatchlineRestart":
        raise ValueError("wrong action module")
    if name in SERVICE and state["online"]:
        return {**state, **service_step(durable(state), {**action, "name": SERVICE[name]}, "Fenced")}
    if action.get("context", {}) != {}:
        raise ValueError("unexpected availability action arguments")
    if name == "Crash" and state["online"]:
        result = {**state, "online": False, "interruptedPublication":
                  state["interruptedPublication"] or
                  (state["phase"] == "published" and state["replay"] == [NO_WORKER, 0])}
        if mode == "RestartLostPublication" and state["phase"] == "published":
            result.update(phase="ready", owner=NO_WORKER, published=0, replay=[NO_WORKER, 0])
        return result
    if name == "Recover" and not state["online"]:
        return {**state, "online": True}
    raise ValueError("action not enabled")


def violations(before, after, mode):
    bad = service_violations(durable(after), "Fenced")
    if before["online"] != after["online"] and not same(durable(before), durable(after)):
        bad.append("RestartPreservesAuthority")
    if mode == "RestartWitness" and after["online"] and after["interruptedPublication"] and (
        after["replay"] != [NO_WORKER, 0]
    ):
        bad.append("NoRecoveredAcknowledgment")
    return bad


def replay(document, mode):
    if not same(document["vars"], VARIABLES):
        raise ValueError("incorrect trace variables")
    trace = document["counterexample"]
    actions, states = trace["action"], trace["state"]
    current = initial()
    if not isinstance(actions, list) or not actions or not isinstance(states, list) or (
        len(states) != len(actions) + 1 or not same(states[0], [1, current])
    ):
        raise ValueError("invalid initial state or trace size")
    lines = []
    for i, (before, action, after) in enumerate(actions, 1):
        if not same(before, [i, current]):
            raise ValueError("discontinuous trace")
        previous = current
        current = step(current, action, mode)
        if not same(after, [i + 1, current]) or not same(after, states[i]):
            raise ValueError("incorrect successor state")
        if violations(previous, current, mode) != ([MODES[mode]] if i == len(actions) else []):
            raise ValueError("incorrect invariant outcome")
        lines.append(f"{i:>2} {action['name']}: online={current['online']} "
                     f"phase={current['phase']} epoch={current['epoch']} "
                     f"publication={current['published']} ack={current['replay']}")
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
