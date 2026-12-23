"""Find a legal serial order for a bounded history of completed authority calls."""
import argparse
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
import sys
import subprocess

from .replay import same
from .replay_pair import GuardRejected
from .replay_pair_restart import durable, step, violations
from .scenario import MODE, command, load
from .sqlite_store import validate_record

MAX_OPERATIONS = 12


def _fields(value, fields, message):
    if type(value) is not dict or set(value) != set(fields):
        raise ValueError(message)


def _validate(document):
    _fields(document, ("version", "initial", "operations", "final"),
            "invalid history fields")
    if type(document["version"]) is not int or document["version"] != 1:
        raise ValueError("unsupported history version")
    validate_record(document["initial"])
    validate_record(document["final"])
    operations = document["operations"]
    if type(operations) is not list or len(operations) > MAX_OPERATIONS:
        raise ValueError(f"expected an array of at most {MAX_OPERATIONS} operations")
    actions = []
    for row in operations:
        _fields(row, ("start_ns", "end_ns", "command", "receipt"),
                "invalid operation fields")
        start, end = row["start_ns"], row["end_ns"]
        if (type(start) is not int or type(end) is not int
                or not 0 <= start <= end):
            raise ValueError("invalid operation interval")
        spec = row["command"]
        if type(spec) is not dict or "expect" in spec:
            raise ValueError("invalid operational command")
        action = command({**spec, "expect": "applied"})
        if spec["action"] in ("crash", "recover"):
            raise ValueError("availability is not an operational command")
        receipt = row["receipt"]
        _fields(receipt, ("version", "result", "state"), "invalid receipt fields")
        if (type(receipt["version"]) is not int or receipt["version"] != 1
                or receipt["result"] not in ("applied", "rejected")):
            raise ValueError("invalid operational receipt")
        validate_record(receipt["state"])
        actions.append(action)
    return actions


def serial_order(document):
    """Return a tuple of operation indices, or None for an impossible history.

    Intervals must use a shared monotonic clock. Equal boundaries allow
    either order. Only completed calls are represented. Snapshot validity
    is checked, but independent TLC reachability is a separate proof.
    """
    actions = _validate(document)
    operations = document["operations"]
    count = len(operations)
    predecessors = [sum(1 << j for j, left in enumerate(operations)
                        if left["end_ns"] < right["start_ns"])
                    for right in operations]
    full = (1 << count) - 1

    @lru_cache(maxsize=None)
    def search(mask, last):
        # Every accepted operation includes the exact resulting snapshot,
        # so the last receipt determines the state for this search node.
        record = document["initial"] if last == -1 else operations[last]["receipt"]["state"]
        if mask == full:
            return () if same(record, document["final"]) else None
        state = {**record, "online": True, "interruptedPair": False}
        for i in range(count):
            bit = 1 << i
            if mask & bit or predecessors[i] & ~mask:
                continue
            try:
                successor = step(state, actions[i], MODE)
            except GuardRejected:
                successor, result = state, "rejected"
            else:
                if violations(state, successor, MODE):
                    raise ValueError("model safety property violated")
                result = "applied"
            expected = {"version": 1, "result": result, "state": durable(successor)}
            if not same(expected, operations[i]["receipt"]):
                continue
            tail = search(mask | bit, i)
            if tail is not None:
                return (i, *tail)
        return None

    return search(0, -1)


def verify(document):
    order = serial_order(document)
    if order is None:
        raise ValueError("no legal serial order for the supplied receipts")
    return order


def _explain_witness(document, order):
    """Replay an already verified witness and derive model guard diagnostics."""
    operations = document["operations"]
    origin = min((row["start_ns"] for row in operations), default=None)
    current = document["initial"]
    rows = []
    for i in order:
        row = operations[i]
        state = {**current, "online": True, "interruptedPair": False}
        action = command({**row["command"], "expect": "applied"})
        try:
            successor = step(state, action, MODE)
        except GuardRejected as error:
            result, reason, successor = "rejected", error.reason, state
        else:
            if violations(state, successor, MODE):
                raise ValueError("model safety property violated")
            result, reason = "applied", None
        after = durable(successor)
        if not same({"version": 1, "result": result, "state": after}, row["receipt"]):
            raise ValueError("explanation does not reproduce verified receipt")
        outcome = "applied-no-change" if result == "applied" and same(current, after) else result
        rows.append({
            "operation_index": i,
            "start_offset_ns": row["start_ns"] - origin,
            "end_offset_ns": row["end_ns"] - origin,
            "must_follow": [j for j, other in enumerate(operations)
                            if other["end_ns"] < row["start_ns"]],
            "command": row["command"],
            "outcome": outcome,
            "reason": reason,
            "before": current,
            "after": after,
        })
        current = after
    if not same(current, document["final"]):
        raise ValueError("explanation does not reproduce verified final state")
    return deepcopy({"serial_order": list(order), "clock_origin_ns": origin, "steps": rows})


def explain(document):
    """Explain one legal witness, never an unverified or presumed actual order."""
    return _explain_witness(document, verify(document))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", type=Path)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--tlc-jar", type=Path,
                        help="independently certify the chosen witness and initial reachability")
    source.add_argument("--trace-input", type=Path,
                        help="replay a saved witness offline without invoking TLC")
    parser.add_argument("--trace-output", type=Path,
                        help="save the independently replayed TLC witness (requires --tlc-jar)")
    parser.add_argument("--explain", action="store_true",
                        help="include guard diagnostics and snapshots for the verified witness")
    args = parser.parse_args()
    if args.trace_output is not None and args.tlc_jar is None:
        parser.error("--trace-output requires --tlc-jar")
    proof = {"version": 1}
    try:
        document = load(args.history)
        order = verify(document)
        proof["serial_order"] = order
        if args.tlc_jar is not None:
            from .history_tlc import check
            check(args.tlc_jar, document, order, trace_output=args.trace_output)
            proof["tlc_certified"] = True
        elif args.trace_input is not None:
            from .history_tlc import verify_trace
            verify_trace(load(args.trace_input), document, order)
            proof["trace_replayed"] = True
        if args.explain:
            proof["explanation"] = _explain_witness(document, order)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"History rejected: {error}", file=sys.stderr)
        return 2
    print(json.dumps(proof))
    return 0


if __name__ == "__main__":
    sys.exit(main())
