"""Certify one operational history witness with the independent TLA+ model."""
from pathlib import Path
import shutil
import subprocess
import tempfile

from .history import _validate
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


def check(jar, document, order):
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
                                 "-config", "HistoryCertificate.cfg", "HistoryCertificate.tla"],
                                cwd=directory, text=True, capture_output=True, timeout=90)
        output = result.stdout + result.stderr
        if result.returncode != 12 or "Invariant NoFinished is violated." not in output:
            raise ValueError("TLC did not certify the history:\n" + output[-5000:])
    return len(order)
