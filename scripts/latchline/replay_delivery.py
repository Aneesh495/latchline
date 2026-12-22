#!/usr/bin/env python3
"""Independently replay the bounded completion-delivery TLC profiles."""
import argparse
import json
from pathlib import Path
import sys

from .replay import same, step as service_step, violated as service_violations
from .replay_restart import initial as restart_initial, durable as restart_durable

MODES = {"DeliveryDuplicate": "EffectExactlyOnce",
         "DeliveryWitness": "NoRecoveredDelivery"}
VARIABLES = ["online", "pending", "delivered", "crashLostResponse", "effects",
             "phase", "epoch", "owner", "issued", "published", "replay"]
SERVICE = {"DeliveryClaim": "Claim", "DeliveryExpire": "Expire",
           "DeliveryCommit": "Commit", "DeliveryRetry": "AckRetry"}


def initial():
    return {**restart_durable(restart_initial()), "online": True,
            "pending": False, "delivered": False, "crashLostResponse": False,
            "effects": 0}


def durable(state):
    return {key: state[key] for key in VARIABLES[5:]}


def step(state, action, mode):
    name = action["name"]
    if action.get("location", {}).get("module") != "LatchlineDelivery":
        raise ValueError("wrong action module")
    if name in SERVICE and state["online"]:
        if name == "DeliveryRetry" and state["pending"]:
            raise ValueError("response still pending")
        result = {**state, **service_step(durable(state),
                  {**action, "name": SERVICE[name]}, "Fenced")}
        if name in {"DeliveryCommit", "DeliveryRetry"}:
            result["pending"] = True
            if name == "DeliveryCommit" or mode == "DeliveryDuplicate":
                result["effects"] += 1
        return result
    if action.get("context", {}) != {}:
        raise ValueError("unexpected delivery action arguments")
    if name == "DeliveryCrash" and state["online"]:
        return {**state, "online": False, "pending": False,
                "crashLostResponse": state["crashLostResponse"] or
                (state["pending"] and not state["delivered"])}
    if name == "DeliveryRecover" and not state["online"]:
        return {**state, "online": True}
    if name in {"Drop", "Deliver"} and state["online"] and state["pending"]:
        return {**state, "pending": False,
                "delivered": state["delivered"] or name == "Deliver"}
    raise ValueError("action not enabled")


def violations(before, after, mode):
    bad = service_violations(durable(after), "Fenced")
    if after["effects"] != int(after["phase"] == "published"):
        bad.append("EffectExactlyOnce")
    if (after["pending"] or after["delivered"]) and after["phase"] != "published":
        bad.append("ResponseIsCommitted")
    if not after["online"] and after["pending"]:
        bad.append("OfflineHasNoPending")
    if mode == "DeliveryWitness" and after["crashLostResponse"] and after["delivered"]:
        bad.append("NoRecoveredDelivery")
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
                     f"pending={current['pending']} delivered={current['delivered']} effects={current['effects']}")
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
