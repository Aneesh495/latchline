"""Find a legal serial order for a bounded history of completed authority calls."""
import argparse
from copy import deepcopy
from functools import lru_cache
import json
import hashlib
from pathlib import Path
import sys
import subprocess

from .capture_plan import MAX_OPERATIONS, validate_plan
from .replay import same
from .replay_pair import GuardRejected
from .replay_pair_restart import durable, initial, step, violations
from .scenario import MODE, command, load
from .sqlite_store import validate_record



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


def _plan_predecessors(document, plan):
    batches = validate_plan(plan)
    if not same(document["initial"], durable(initial())):
        raise ValueError("capture plan requires the fresh initial state")
    operations = document["operations"]
    planned = [spec for batch in batches for spec in batch]
    if not same(planned, [row["command"] for row in operations]):
        raise ValueError("history does not match plan command coverage in capture order")
    predecessors = []
    offset = 0
    prior_end = None
    for batch in batches:
        group = operations[offset:offset + len(batch)]
        if prior_end is not None and min(row["start_ns"] for row in group) < prior_end:
            raise ValueError("history crosses a plan batch barrier")
        # A plan establishes an explicit barrier even when clock samples tie.
        predecessors.extend([(1 << offset) - 1] * len(batch))
        offset += len(batch)
        prior_end = max(row["end_ns"] for row in group)
    return predecessors


def _expected_receipt(record, action):
    state = {**record, "online": True, "interruptedPair": False}
    try:
        successor = step(state, action, MODE)
    except GuardRejected as error:
        successor, result, reason = state, "rejected", error.reason
    else:
        if violations(state, successor, MODE):
            raise ValueError("model safety property violated")
        result, reason = "applied", None
    return {"version": 1, "result": result, "state": durable(successor)}, reason


def _solve(document, plan, *, diagnostic=False):
    actions = _validate(document)
    operations = document["operations"]
    count = len(operations)
    predecessors = [sum(1 << j for j, left in enumerate(operations)
                        if left["end_ns"] < right["start_ns"])
                    for right in operations]
    if plan is not None:
        predecessors = [a | b for a, b in zip(predecessors, _plan_predecessors(document, plan))]
    full = (1 << count) - 1

    def record_after(last):
        return document["initial"] if last == -1 else operations[last]["receipt"]["state"]

    @lru_cache(maxsize=None)
    def search(mask, last):
        # Every matching operation includes its exact resulting snapshot.
        # A node is defined by completed operations and its last receipt,
        # so every prefix reaching that node has the same possible suffixes.
        record = record_after(last)
        if mask == full:
            return same(record, document["final"]), ()
        longest = ()
        for i in range(count):
            bit = 1 << i
            if mask & bit or predecessors[i] & ~mask:
                continue
            expected, _ = _expected_receipt(record, actions[i])
            if not same(expected, operations[i]["receipt"]):
                continue
            success, tail = search(mask | bit, i)
            candidate = (i, *tail)
            if success:
                return True, candidate
            if len(candidate) > len(longest):
                longest = candidate
        return False, longest

    success, prefix = search(0, -1)
    if success:
        return prefix, None
    if not diagnostic:
        return None, None

    # The search has exhausted all reachable memoized nodes on failure.
    # This one longest prefix is an explanatory witness, not a proof that
    # every other prefix has the same blockers or receipt mismatches.
    mask = sum(1 << i for i in prefix)
    record = record_after(prefix[-1] if prefix else -1)
    remaining = []
    for i, row in enumerate(operations):
        if mask & (1 << i):
            continue
        blocked_by = [j for j in range(count) if predecessors[i] & ~mask & (1 << j)]
        entry = {"operation_index": i, "blocked_by": blocked_by}
        if not blocked_by:
            expected, reason = _expected_receipt(record, actions[i])
            entry.update(expected_receipt=expected, observed_receipt=row["receipt"],
                         guard_reason=reason)
        remaining.append(entry)
    return None, deepcopy({
        "version": 1,
        "kind": "no-legal-serial-order",
        "operation_count": count,
        "longest_matching_prefix": list(prefix),
        "explored_nodes": search.cache_info().currsize,
        "prefix_state": record,
        "observed_final": document["final"],
        "final_matches": same(record, document["final"]),
        "remaining": remaining,
    })


def serial_order(document, *, plan=None):
    """Return a tuple of operation indices, or None for an impossible history.

    Intervals must use a shared monotonic clock. Equal boundaries allow
    either order unless a supplied capture plan establishes a barrier.
    Only completed calls are represented. Snapshot validity
    is checked, but independent TLC reachability is a separate proof.
    """
    return _solve(document, plan)[0]


def diagnose(document, *, plan=None):
    """Return one longest receipt-matching prefix on failure, otherwise None."""
    return _solve(document, plan, diagnostic=True)[1]


def verify(document, *, plan=None):
    order = serial_order(document, plan=plan)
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


def _plan_binding(plan, batches):
    return {
        "sha256": hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
        "batch_sizes": list(map(len, batches)),
        "operations": sum(map(len, batches)),
    }


def _state_changes(left, right, path=()):
    """Return leaf differences for two validated durable snapshots."""
    if type(left) is dict and type(right) is dict:
        for key in sorted(left.keys() | right.keys()):
            # The durable schema has fixed fields; validation precedes comparison.
            yield from _state_changes(left[key], right[key], (*path, key))
    elif not same(left, right):
        yield {"path": list(path), "left": left, "right": right}


def compare(left, right, *, plan):
    """Compare two legal captures of the same plan, not their physical schedules.

    The plan positions identify calls including repeated identical commands.
    Report the observed results and receipt states, not a purported unique
    execution order. Each witness is checked by the Python model only.
    """
    batches = validate_plan(plan)
    orders = []
    for side, document in (("left", left), ("right", right)):
        try:
            orders.append(list(verify(document, plan=plan)))
        except ValueError as error:
            raise ValueError(f"{side} capture: {error}") from error
    result_changes, receipt_state_changes = [], []
    for index, (a, b) in enumerate(zip(left["operations"], right["operations"])):
        ra, rb = a["receipt"], b["receipt"]
        if ra["result"] != rb["result"]:
            result_changes.append({"operation_index": index, "command": a["command"],
                                   "left": ra["result"], "right": rb["result"]})
        if not same(ra["state"], rb["state"]):
            receipt_state_changes.append(index)
    return deepcopy({
        "version": 1,
        "kind": "model-verified-comparison",
        "plan_verification": _plan_binding(plan, batches),
        "left_witness": orders[0],
        "right_witness": orders[1],
        "result_changes": result_changes,
        "receipt_state_changes": receipt_state_changes,
        "final_changes": list(_state_changes(left["final"], right["final"])),
    })



def _canonical(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


def summarize(documents, *, plan, trace_paths=None):
    """Group verified capture outcomes, ignoring clock samples and witness choice.

    Counts describe supplied distinct captures, not independent random trials.
    Identical full documents are rejected to prevent obvious accidental reuse.
    Optional trace paths must supply one separately stored witness per capture;
    replay checks model compatibility, not file provenance.
    """
    batches = validate_plan(plan)
    if not 2 <= len(documents) <= 1000:
        raise ValueError("cohort requires between 2 and 1000 captures")
    if trace_paths is not None and len(trace_paths) != len(documents):
        raise ValueError("cohort requires one trace per capture")
    seen, seen_traces, groups = set(), set(), {}
    results = [{"operation_index": i, "applied": 0, "rejected": 0}
               for i in range(sum(map(len, batches)))]
    for i, document in enumerate(documents):
        try:
            order = verify(document, plan=plan)
        except ValueError as error:
            raise ValueError(f"capture {i}: {error}") from error
        identity = _canonical(document)
        if identity in seen:
            raise ValueError(f"capture {i}: duplicate capture document")
        seen.add(identity)
        if trace_paths is not None:
            from .history_tlc import verify_trace
            try:
                path = Path(trace_paths[i])
                stat = path.stat()
                identity = (stat.st_dev, stat.st_ino)
                if identity in seen_traces:
                    raise ValueError("cohort requires separate trace files")
                seen_traces.add(identity)
                verify_trace(load(path), document, order)
            except (OSError, ValueError) as error:
                raise ValueError(f"capture {i} trace: {error}") from error
        receipts = [row["receipt"] for row in document["operations"]]
        for index, receipt in enumerate(receipts):
            results[index][receipt["result"]] += 1
        observation = {"receipts": receipts, "final": document["final"]}
        key = _canonical(observation)
        group = groups.setdefault(key, {**observation, "capture_indices": [], "count": 0})
        group["capture_indices"].append(i)
        group["count"] += 1
    return deepcopy({
        "version": 1,
        "kind": "trace-replayed-cohort" if trace_paths is not None else "model-verified-cohort",
        "plan_verification": _plan_binding(plan, batches),
        "capture_count": len(documents),
        "operation_results": results,
        "outcomes": list(groups.values()),
    })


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
    parser.add_argument("--plan", type=Path, help="verify capture plan coverage and batch barriers")
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--compare", type=Path, help="compare a second capture of the same plan")
    comparison.add_argument("--cohort", type=Path, nargs="+", help="summarize two or more captures of the same plan")
    parser.add_argument("--compare-traces", nargs=2, type=Path, metavar=("LEFT_TRACE", "RIGHT_TRACE"),
                        help="replay separate saved witness traces for both compared captures")
    parser.add_argument("--cohort-traces", nargs="+", type=Path, metavar="TRACE",
                        help="replay one separate saved witness per cohort capture, in capture order")
    parser.add_argument("--explain", action="store_true",
                        help="include guard diagnostics and snapshots for the verified witness")
    parser.add_argument("--diagnose", action="store_true",
                        help="on serial-search rejection, emit a longest matching prefix and blockers")
    args = parser.parse_args()
    if args.trace_output is not None and args.tlc_jar is None:
        parser.error("--trace-output requires --tlc-jar")
    if args.compare_traces is not None and args.compare is None:
        parser.error("--compare-traces requires --compare")
    if args.cohort_traces is not None and args.cohort is None:
        parser.error("--cohort-traces requires --cohort")
    if (args.compare is not None or args.cohort is not None) and (args.plan is None or args.explain or args.diagnose
            or args.tlc_jar is not None or args.trace_input is not None or args.trace_output is not None):
        parser.error("--compare/--cohort require --plan and cannot be combined with proof or diagnostic options")
    proof = {"version": 1}
    try:
        document = load(args.history)
        plan = load(args.plan) if args.plan is not None else None
        if args.plan is not None:
            # Explicit null is invalid; do not silently drop a requested check.
            batches = validate_plan(plan)
        if args.cohort is not None:
            if len(args.cohort) >= 1000:
                raise ValueError("cohort requires between 2 and 1000 captures")
            print(json.dumps(summarize([document, *(load(path) for path in args.cohort)],
                                       plan=plan, trace_paths=args.cohort_traces)))
            return 0
        if args.compare is not None:
            right = load(args.compare)
            result = compare(document, right, plan=plan)
            if args.compare_traces is not None:
                from .history_tlc import verify_trace
                left_trace, right_trace = args.compare_traces
                if left_trace.samefile(right_trace):
                    raise ValueError("comparison requires two separate trace files")
                for side, path, capture in (("left", left_trace, document),
                                            ("right", right_trace, right)):
                    try:
                        verify_trace(load(path), capture, result[side + "_witness"])
                    except (OSError, ValueError) as error:
                        raise ValueError(f"{side} trace: {error}") from error
                result["kind"] = "trace-replayed-comparison"
            print(json.dumps(result))
            return 0
        order, diagnosis = _solve(document, plan, diagnostic=args.diagnose)
        if order is None:
            if diagnosis is not None:
                print(json.dumps(diagnosis))
            raise ValueError("no legal serial order for the supplied receipts")
        proof["serial_order"] = order
        if args.plan is not None:
            proof["plan_verification"] = _plan_binding(plan, batches)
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
