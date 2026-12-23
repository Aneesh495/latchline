"""Certify one operational history witness with the independent TLA+ model."""
from pathlib import Path
from itertools import product
import os
import shutil
import subprocess
import tempfile

from .history import _validate
from .replay import same
from .replay_pair import GuardRejected, JOBS, WORKERS, MAX_ATTEMPTS
from .replay_pair_restart import initial, step, violations
from .scenario import ACTIONS, MODE, command, load
from .scenario_tlc import ROOT, action_literal, state_literal


def full_state(record):
    return state_literal({**record, "online": True, "interruptedPair": False})


def module(document, order):
    """Encode reachability and every observed transition as one TLC search.

    The prefix explores PRNext from PRInit, not a caller-supplied initial
    predicate. Only an exact match of the initial snapshot enters the
    witnessed history. The final sentinel is reached after all checks.
    """
    _validate(document)
    operations = document["operations"]
    n = len(operations)
    if (not isinstance(order, (list, tuple)) or len(order) != n
            or any(type(i) is not int for i in order) or set(order) != set(range(n))):
        raise ValueError("witness must be a permutation of operation indices")
    for k, i in enumerate(order):
        for j in order[k + 1:]:
            if operations[j]["end_ns"] < operations[i]["start_ns"]:
                raise ValueError("witness violates real-time precedence")
    expected = [full_state(document["initial"])]
    guards, actions = [], []
    for pc, i in enumerate(order):
        row = operations[i]
        applied = row["receipt"]["result"] == "applied"
        act = action_literal({**row["command"], "expect": "applied"})
        guards.append(f"IF pc = {pc} THEN " + ("" if applied else "~") + f"ENABLED ({act}) ELSE ")
        actions.append(f"IF pc = {pc} THEN ({act if applied else 'UNCHANGED prVars'}) ELSE ")
        expected.append(full_state(row["receipt"]["state"]))
    return r"""---- MODULE HistoryCertificate ----
EXTENDS LatchlinePairRestart, Integers
VARIABLE pc
""" + f"Length == {n}\nExpected == <<" + ",\n".join(expected) + ">>\nFinal == " + full_state(document["final"]) + r"""
Actual == [jobs |-> jobs, lastJob |-> lastJob, online |-> online,
           interruptedPair |-> interruptedPair]
CertInit == PRInit /\ pc = -1
ReceiptMatches == IF pc \in 0..Length THEN Actual = Expected[pc + 1] ELSE TRUE
FinalMatches == IF pc = Length THEN Actual = Final ELSE TRUE
GuardMatches == """ + "".join(guards) + r"""TRUE
CertNext ==
    IF pc = -1 THEN
        \/ PRNext /\ UNCHANGED pc
        \/ Actual = Expected[1] /\ UNCHANGED prVars /\ pc' = 0
    ELSE
        /\ pc <= Length
        /\ pc' = pc + 1
        /\ """ + "".join(actions) + r"""(UNCHANGED prVars)
NoFinished == pc <= Length
====
"""


def _prefix_actions():
    values = {"job": JOBS, "worker": WORKERS,
              "token": range(1, MAX_ATTEMPTS + 1)}
    for name, (_, args) in ACTIONS.items():
        for selected in product(*(values[k] for k in args)):
            yield command({"action": name, "expect": "applied",
                           **dict(zip(args, selected))})


def _transition(before, action):
    try:
        after = step(before, action, MODE)
    except GuardRejected:
        return before, "rejected"
    if violations(before, after, MODE):
        raise ValueError("trace violated a model safety property")
    return after, "applied"


def verify_trace(trace, document, order):
    """Replay the actual TLC path, including the pre-history prefix.

    The generated search certifies TLA+ reachability. This second check
    validates the exported trace against the independent Python model.
    It does not certify that the supplied operational log is authentic.
    """
    module(document, order)
    try:
        if set(trace) != {"vars", "counterexample"}:
            raise ValueError("invalid trace envelope")
        variables = trace["vars"]
        if not isinstance(variables, list) or sorted(variables) != sorted(
                ["pc", "jobs", "lastJob", "online", "interruptedPair"]):
            raise ValueError("invalid trace variables")
        counterexample = trace["counterexample"]
        if set(counterexample) != {"state", "action"}:
            raise ValueError("invalid trace body")
        states, actions = counterexample["state"], counterexample["action"]
        if (not isinstance(states, list) or not isinstance(actions, list)
                or len(states) != len(actions) + 1
                or len(states) < len(order) + 3
                or not same(states[0], [1, {**initial(), "pc": -1}])):
            raise ValueError("invalid trace initial state or length")
        for n, row in enumerate(states, 1):
            number, state = row
            if type(number) is not int or number != n:
                raise ValueError("invalid state numbering")
            if type(state["pc"]) is not int:
                raise ValueError("invalid trace program counter")
            state_literal({k: v for k, v in state.items() if k != "pc"})
        prefix_actions = tuple(_prefix_actions())
        for n, (left, label, right) in enumerate(actions):
            if (not same(left, states[n]) or not same(right, states[n+1])
                    or label["name"] != "CertNext"
                    or label["location"]["module"] != "HistoryCertificate"):
                raise ValueError("discontinuous or unexpected trace action")
            pc, next_pc = left[1]["pc"], right[1]["pc"]
            before = {k: v for k, v in left[1].items() if k != "pc"}
            after = {k: v for k, v in right[1].items() if k != "pc"}
            if pc == -1 and next_pc == -1:
                if not any(result == "applied" and same(successor, after)
                           for successor, result in
                           (_transition(before, action) for action in prefix_actions)):
                    raise ValueError("illegal model reachability prefix")
            elif pc == -1 and next_pc == 0:
                if not same(before, after) or not same(
                        after, {**document["initial"], "online": True,
                                "interruptedPair": False}):
                    raise ValueError("incorrect witness initial state")
            elif 0 <= pc < len(order) and next_pc == pc + 1:
                row = document["operations"][order[pc]]
                expected, result = _transition(before, command(
                    {**row["command"], "expect": "applied"}))
                if (result != row["receipt"]["result"]
                        or not same(expected, after)
                        or not same(after, {**row["receipt"]["state"],
                                            "online": True, "interruptedPair": False})):
                    raise ValueError("incorrect witness transition")
            elif pc == len(order) and next_pc == pc + 1 and n == len(actions) - 1:
                if (not same(before, after) or not same(after, {
                        **document["final"], "online": True, "interruptedPair": False})):
                    raise ValueError("incorrect witness final state")
            else:
                raise ValueError("invalid witness program counter transition")
        if states[-1][1]["pc"] != len(order) + 1:
            raise ValueError("trace did not reach the terminal witness")
    except (KeyError, TypeError, IndexError, AttributeError) as error:
        raise ValueError("malformed TLC trace") from error


def _publish_trace(source, target):
    # Stage beside the destination, then atomically link without replacing
    # any existing file or symlink. A partial proof is never exposed.
    target = Path(target)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".latchline-proof-") as tmp:
        tmp.write(source.read_bytes())
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, target)


def check(jar, document, order, *, trace_output=None):
    generated = module(document, order)
    with tempfile.TemporaryDirectory(prefix="latchline-history-tlc-") as tmp:
        directory = Path(tmp)
        for name in ("LatchlinePair.tla", "LatchlinePairCancel.tla", "LatchlinePairRestart.tla"):
            shutil.copyfile(ROOT / name, directory / name)
        (directory / "HistoryCertificate.tla").write_text(generated)
        config = (ROOT / "PairRestartDurable.cfg").read_text().split("PROPERTIES", 1)[0]
        config = config.replace("SPECIFICATION PRSpec", "INIT CertInit\nNEXT CertNext")
        config = config.replace("INVARIANTS PRTypeOkay JobSafety CancelledClean",
                                "INVARIANTS PRTypeOkay JobSafety CancelledClean ReceiptMatches FinalMatches GuardMatches NoFinished")
        (directory / "HistoryCertificate.cfg").write_text(config)
        result = subprocess.run(["java", "-cp", str(Path(jar).resolve()), "tlc2.TLC",
                                 "-noGenerateSpecTE", "-workers", "1", "-metadir", "states",
                                 "-dumpTrace", "json", "trace.json",
                                 "-config", "HistoryCertificate.cfg", "HistoryCertificate.tla"],
                                cwd=directory, text=True, capture_output=True, timeout=90)
        output = result.stdout + result.stderr
        if result.returncode != 12 or "Invariant NoFinished is violated." not in output:
            raise ValueError("TLC did not certify the history:\n" + output[-5000:])
        trace = directory / "trace.json"
        verify_trace(load(trace), document, order)
        if trace_output is not None:
            _publish_trace(trace, trace_output)
    return len(order)
