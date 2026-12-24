"""Capture bounded completed CLI histories against a fresh disposable authority."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from importlib.resources import files
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from .history import _fields, verify
from .capture_plan import MAX_OPERATIONS, validate_plan
from .replay import same
from .replay_pair_restart import durable, initial
from .scenario import ACTIONS, load, loads
from .sqlite_store import validate_record


EXAMPLES = {
    "competing-claims": "Two workers compete for one lease; exactly one wins.",
    "independent-jobs": "Two workers claim, commit and acknowledge separate jobs in parallel.",
    "stale-worker": "Expire and reclaim a job; reject stale owner and epoch; acknowledge twice.",
}


def example(name):
    """Read a known packaged experiment, never an arbitrary resource path."""
    if name not in EXAMPLES:
        raise ValueError(f"unknown capture example: {name}")
    document = loads(files("latchline.capture_examples").joinpath(name + ".json").read_text(encoding="utf-8"))
    validate_plan(document)
    return document



def _invoke(database, args, expected=None):
    # All clocks are sampled by this one parent process, on calls to the
    # actual package entry point. The interval includes process startup,
    # command execution and receipt collection, not just transaction latency.
    start = time.monotonic_ns()
    child = subprocess.run(
        [sys.executable, "-m", "latchline.authority_cli", str(database), *args],
        capture_output=True, text=True, timeout=30,
    )
    end = time.monotonic_ns()
    if child.returncode not in (0, 1) or child.stderr:
        raise ValueError(f"authority command failed: {args[0]} (exit {child.returncode})")
    receipt = loads(child.stdout)
    _fields(receipt, ("version", "result", "state"), "invalid observed receipt fields")
    if type(receipt["version"]) is not int or receipt["version"] != 1:
        raise ValueError("invalid observed receipt version")
    result = expected if expected is not None else ("applied" if child.returncode == 0 else "rejected")
    if receipt["result"] != result or (expected is not None and child.returncode != 0):
        raise ValueError("authority result does not agree with exit status")
    validate_record(receipt["state"])
    return start, end, receipt


def capture(plan, *, audit=None):
    """Execute a validated plan in a new temporary database and verify its history.

    Each inner batch is launched concurrently in independent CLI processes;
    the parent waits for every process before beginning the next batch.
    Parallel scheduling is deliberately nondeterministic. No existing database
    or user path is opened, and an error discards the whole experiment.
    """
    batches = validate_plan(plan)
    with tempfile.TemporaryDirectory(prefix="latchline-capture-") as directory:
        database = Path(directory) / "authority.db"
        _, _, first = _invoke(database, ["init"], "initialized")
        if not same(first["state"], durable(initial())):
            raise ValueError("capture authority did not report the fresh initial state")
        operations = []

        def invoke(item):
            index,spec=item
            name = spec["action"]
            _, fields = ACTIONS[name]
            before=time.monotonic_ns()
            try:
                start, end, receipt = _invoke(database, [name, *(str(spec[field]) for field in fields)])
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                if audit is not None:
                    audit[index]={"state":"timeout" if isinstance(error,subprocess.TimeoutExpired) else "error",
                                  "duration_ns":time.monotonic_ns()-before}
                raise
            if audit is not None:
                audit[index]={"state":"receipt","duration_ns":time.monotonic_ns()-before}
            return {"start_ns": start, "end_ns": end,
                    "command": dict(spec), "receipt": receipt}

        offset=0
        for batch in batches:
            with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                # Input order is stable for readability, not a claimed serial
                # order. Times and actual receipts determine the witness.
                operations.extend(pool.map(invoke, enumerate(batch,offset)))
            offset+=len(batch)
        _, _, final = _invoke(database, ["status"], "read")
    document = {"version": 1, "initial": first["state"], "operations": operations,
                "final": final["state"]}
    verify(document, plan=plan)
    return document


def capture_with_attempts(plan):
    """Diagnostic cohort report; unsuccessful capture never becomes a history.

    The measured intervals are wrapper wall-clock observations for attempted
    commands, including failures/timeouts. Later plans never launched have
    no observed duration. A verified history still requires every receipt
    and the independent serial witness; this report is not a proof.
    """
    batches=validate_plan(plan)
    count=sum(map(len,batches))
    audit=[None]*count
    doc=None
    failure=None
    try:
        doc=capture(plan,audit=audit)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        failure=type(error).__name__
    rows=[r for r in audit if r is not None]
    receipt_times=[r["duration_ns"] for r in rows if r["state"]=="receipt"]
    return doc, {"version":1,"planned":count,"attempted":len(rows),
                 "receipt_observed":len(receipt_times),
                 "timeout":sum(r["state"]=="timeout" for r in rows),
                 "error":sum(r["state"]=="error" for r in rows),
                 "not_started":count-len(rows),
                 "receipt_mean_ns":sum(receipt_times)/len(receipt_times) if receipt_times else None,
                 "observed_attempt_ns":sum(r["duration_ns"] for r in rows),
                 "complete_history_verified":doc is not None,
                 "failure_type":failure,"operations":audit}


def save(document, output, *, plan=None):
    """Publish only a verified complete history, atomically and without clobbering."""
    order = verify(document, plan=plan)
    output = Path(output)
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".latchline-history-") as temp:
        temp.write((json.dumps(document, sort_keys=True, indent=2) + "\n").encode("utf-8"))
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, output)
    return order


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--list-examples", action="store_true", help="list packaged capture plans as JSON")
    modes.add_argument("--example", choices=EXAMPLES, help="run a packaged plan; supply only the output path")
    modes.add_argument("--show-example", choices=EXAMPLES, help="print an editable example plan as JSON")
    modes.add_argument("--attempt-report", type=Path, help="run a disposable plan and report all observed attempts, not a history artifact")
    modes.add_argument("--validate-plan", type=Path, help="validate a plan without launching any operations")
    parser.add_argument("paths", nargs="*", type=Path, metavar="PATH",
                        help="PLAN OUTPUT, or OUTPUT with --example")
    args = parser.parse_args()
    if args.attempt_report is not None:
        if args.paths:
            parser.error("--attempt-report takes no positional paths")
        try:
            _, report=capture_with_attempts(load(args.attempt_report))
        except (OSError, ValueError) as error:
            print(f"Capture rejected: {error}",file=sys.stderr)
            return 2
        print(json.dumps(report,sort_keys=True))
        return 0 if report["complete_history_verified"] else 2
    if args.list_examples:
        if args.paths:
            parser.error("--list-examples takes no paths")
        print(json.dumps(EXAMPLES, sort_keys=True))
        return 0
    if args.show_example or args.validate_plan is not None:
        if args.paths:
            parser.error("--show-example and --validate-plan take no positional paths")
        try:
            if args.show_example:
                report = example(args.show_example)
            else:
                batches = validate_plan(load(args.validate_plan))
                report = {"version": 1, "batch_sizes": list(map(len, batches)),
                          "operations": sum(map(len, batches))}
        except (OSError, ValueError) as error:
            print(f"Capture rejected: {error}", file=sys.stderr)
            return 2
        print(json.dumps(report, sort_keys=True, indent=2))
        return 0
    if len(args.paths) != (1 if args.example else 2):
        parser.error("expected OUTPUT with --example, otherwise PLAN OUTPUT")
    output = args.paths[-1]
    try:
        if output.exists() or output.is_symlink():
            raise FileExistsError(f"output already exists: {output}")
        plan = example(args.example) if args.example else load(args.paths[0])
        history = capture(plan)
        order = save(history, output, plan=plan)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"Capture rejected: {error}", file=sys.stderr)
        return 2
    print(json.dumps({"version": 1, "serial_order": order}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
