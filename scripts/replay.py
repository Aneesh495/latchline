#!/usr/bin/env python3
"""Replay bounded Latchline counterexamples exported by TLC 1.8.0."""
import argparse
import json
from pathlib import Path
import sys

MODES = {
    "Unfenced": "PublicationIsCurrent",
    "OwnerOnly": "PublicationIsCurrent",
    "LooseReplay": "AckMatchesPublication",
    "ReplayWitness": "NoRetryAcknowledged",
    "MissingExhaustion": "AttemptBudgetAccounted",
    "ExhaustionWitness": "NoExhaustionReached",
    "CancelLateFinish": "CancellationTerminal",
    "CancelWitness": "NoCancelledReached",
}
NO_WORKER = "no-worker"
MAX_ATTEMPTS = 3
CANCEL_MODES = {"CancelFenced", "CancelLateFinish", "CancelWitness"}
CANCEL_TRACE_VARS = ["phase", "owner", "epoch", "issued", "published", "replay"]


def same(actual, expected):
    # JSON distinguishes booleans from integers; Python's == does not.
    return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def step(state, action, mode):
    name = action["name"]
    args = action.get("context", {})
    keys = {"Claim": {"w"}, "Expire": set(), "Commit": {"w", "token"},
            "AckRetry": {"w", "token"}}
    if mode in CANCEL_MODES:
        keys["Cancel"] = set()
        keys["LateCommit"] = {"w", "token"}
    if name not in keys or not isinstance(args, dict) or set(args) != keys[name]:
        raise ValueError("unsupported action or arguments")
    worker = args.get("w")
    token = args.get("token")
    epoch = state["epoch"]
    if "w" in args and worker not in state["issued"]:
        raise ValueError("unknown worker")
    if "token" in args and (type(token) is not int or token not in state["issued"][worker]):
        raise ValueError("attempt token was not issued to this worker")
    if name == "Claim" and state["phase"] == "ready" and epoch < MAX_ATTEMPTS:
        issued = {**state["issued"], worker: [*state["issued"][worker], epoch + 1]}
        return {**state, "phase": "leased", "epoch": epoch + 1, "owner": worker, "issued": issued}
    if name == "Expire" and state["phase"] == "leased":
        depleted = epoch == MAX_ATTEMPTS and mode != "MissingExhaustion"
        return {**state, "phase": "exhausted" if depleted else "ready", "owner": NO_WORKER}
    if name == "Commit" and state["phase"] == "leased" and (
        mode == "Unfenced" or (worker == state["owner"] and (mode == "OwnerOnly" or token == epoch))
    ):
        return {**state, "phase": "published", "published": token}
    if name == "AckRetry" and state["phase"] == "published" and (
        mode == "LooseReplay" or (worker == state["owner"] and token == state["published"])
    ):
        return {**state, "replay": [worker, token]}
    if name == "Cancel" and state["phase"] == "leased":
        return {**state, "phase": "cancelled", "owner": NO_WORKER}
    if name == "LateCommit" and mode == "CancelLateFinish" and (
        state["phase"] == "cancelled" and token == epoch
    ):
        return {**state, "phase": "published", "published": token, "owner": worker}
    raise ValueError("action is not enabled by this model")


def violated(state, mode, previous=None):
    bad = []
    if state["published"] != (state["epoch"] if state["phase"] == "published" else 0):
        bad.append("PublicationIsCurrent")
    if state["replay"] != [NO_WORKER, 0] and (
        state["phase"] != "published" or state["replay"] != [state["owner"], state["published"]]
    ):
        bad.append("AckMatchesPublication")
    if (state["phase"] == "ready" and state["epoch"] >= MAX_ATTEMPTS) or (
        state["phase"] == "exhausted"
        and (state["epoch"] != MAX_ATTEMPTS or state["owner"] != NO_WORKER)
    ):
        bad.append("AttemptBudgetAccounted")
    if mode == "ExhaustionWitness" and state["phase"] == "exhausted":
        bad.append("NoExhaustionReached")
    if mode == "ReplayWitness" and state["replay"] != [NO_WORKER, 0]:
        bad.append("NoRetryAcknowledged")
    if state["phase"] == "cancelled" and (
        state["epoch"] == 0 or state["owner"] != NO_WORKER
        or state["published"] != 0 or state["replay"] != [NO_WORKER, 0]
    ):
        bad.append("CancelledClean")
    if mode in CANCEL_MODES and previous is not None and (
        previous["phase"] == "cancelled" and not same(previous, state)
    ):
        bad.append("CancellationTerminal")
    if mode == "CancelWitness" and state["phase"] == "cancelled":
        bad.append("NoCancelledReached")
    return bad


def replay(document, mode):
    trace = document["counterexample"]
    actions, states = trace["action"], trace["state"]
    workers = ("worker-a",) if mode == "OwnerOnly" else ("worker-a", "worker-b")
    current = {"phase": "ready", "epoch": 0, "owner": NO_WORKER, "published": 0,
               "issued": {w: [] for w in workers}, "replay": [NO_WORKER, 0]}
    variables = CANCEL_TRACE_VARS if mode in CANCEL_MODES else ["phase", "epoch", "owner", "issued", "published", "replay"]
    if not same(document["vars"], variables):
        raise ValueError("trace variables do not match Latchline")
    if not isinstance(actions, list) or not actions or not isinstance(states, list):
        raise ValueError("expected a nonempty finite action trace and its state list")
    if len(states) != len(actions) + 1 or not same(states[0], [1, current]):
        raise ValueError("trace length or initial state does not match")
    lines = []
    for number, (before, action, after) in enumerate(actions, 1):
        if not same(before, [number, current]):
            raise ValueError(f"step {number} does not start at the preceding state")
        previous = current
        current = step(current, action, mode)
        if not same(after, [number + 1, current]) or not same(after, states[number]):
            raise ValueError(f"step {number} does not produce the recorded next state")
        failures = violated(current, mode, previous)
        expected = [MODES[mode]] if number == len(actions) else []
        if failures != expected:
            raise ValueError(f"step {number} does not match the expected invariant outcome")
        replay_worker, replay_token = current["replay"]
        args = action.get("context", {})
        context = ", ".join(str(args[key]) for key in ("w", "token") if key in args)
        lines.append(
            f"{number:>2} {action['name']}({context}): {current['phase']} "
            f"epoch={current['epoch']} owner={current['owner']} "
            f"published={current['published']} ack={replay_worker}:{replay_token}"
        )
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
    outcome = "final transition violates" if args.mode == "CancelLateFinish" else "final state violates"
    print(f"Verified {len(lines)} transitions; {outcome} {MODES[args.mode]}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
