#!/usr/bin/env python3
"""Independently replay cancellation and recovery TLC counterexamples."""
import argparse
import json
from pathlib import Path
import sys

from .replay import same, step as service_step
from .replay_delivery import initial as delivery_initial, durable, step as delivery_step, violations as delivery_violations

MODES = {"CancelDeliveryLost": "CDCancellationTerminal",
         "CancelDeliveryWitness": "NoRecoveredCancellation"}
VARIABLES = ["cancelInterrupted", "online", "pending", "delivered", "crashLostResponse",
             "effects", "phase", "owner", "epoch", "issued", "published", "replay"]
SERVICE = {"CDClaim": "DeliveryClaim", "CDExpire": "DeliveryExpire",
           "CDCommit": "DeliveryCommit", "CDRetry": "DeliveryRetry",
           "CDDeliver": "Deliver", "CDDrop": "Drop",
           "CDCrash": "DeliveryCrash", "CDRecover": "DeliveryRecover"}


def initial():
    return {**delivery_initial(), "cancelInterrupted": False}


def step(state, action, mode):
    name = action["name"]
    if action.get("location", {}).get("module") != "LatchlineCancelDelivery":
        raise ValueError("wrong action module")
    if name == "CDCancel" and state["online"]:
        return {**state, **service_step(durable(state),
                 {**action, "name": "Cancel"}, "CancelFenced")}
    if name not in SERVICE:
        raise ValueError("action not enabled")
    result = delivery_step(state, {**action, "name": SERVICE[name],
                           "location": {"module": "LatchlineDelivery"}}, "DeliveryOnce")
    if name == "CDCrash":
        result["cancelInterrupted"] = state["cancelInterrupted"] or state["phase"] == "cancelled"
    if name == "CDRecover" and mode == "CancelDeliveryLost" and state["phase"] == "cancelled":
        owners = [w for w, tokens in state["issued"].items() if state["epoch"] in tokens]
        if len(owners) != 1:
            raise ValueError("ambiguous previous lease")
        result.update(phase="leased", owner=owners[0])
    return result


def violations(before, after, mode):
    bad = delivery_violations(before, after, "DeliveryOnce")
    if before["phase"] == "cancelled" and (
        not same(durable(before), durable(after)) or before["effects"] != after["effects"]
    ):
        bad.append("CDCancellationTerminal")
    if mode == "CancelDeliveryWitness" and after["online"] and (
        after["phase"] == "cancelled" and after["cancelInterrupted"]
    ):
        bad.append("NoRecoveredCancellation")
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
                     f"pending={current['pending']} effects={current['effects']} "
                     f"cancel_interrupted={current['cancelInterrupted']}")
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
