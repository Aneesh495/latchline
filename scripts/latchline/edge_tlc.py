"""Independently certify observed SQLite command edges using the TLA+ model."""
import re
from pathlib import Path
import shutil
import subprocess
import tempfile

from .reachable_dump import key
from .scenario_tlc import ROOT, action_literal, state_literal


def module(records, commands, edges):
    """Encode complete observed results as a finite TLC invariant.

    Each nonzero entry indexes the actual reopened durable successor; zero
    means rejection. Check enabledness and both existence and uniqueness of
    the specified successor, including enabled commands that stutter.
    """
    if not records or len(edges) != len(records) or not commands:
        raise ValueError("incomplete edge certificate")
    if len({key(r) for r in records}) != len(records):
        raise ValueError("duplicate records")
    if len({key(c) for c in commands}) != len(commands):
        raise ValueError("duplicate commands")
    if any(len(row) != len(commands) or any(type(x) is not int or not 0 <= x <= len(records)
                                           for x in row) for row in edges):
        raise ValueError("invalid successor indices")
    states = ",\n".join(state_literal({**r, "online": True, "interruptedPair": False})
                          for r in records)
    rows = ",\n".join("<<" + ",".join(map(str, r)) + ">>" for r in edges)
    acts = "\n    [] ".join(f"c = {i} -> {action_literal({**cmd, 'expect': 'applied'})}"
                              for i, cmd in enumerate(commands, 1))
    return r"""---- MODULE EdgeCertificate ----
EXTENDS LatchlinePairRestart, Sequences
VARIABLE row
""" + f"Records == <<{states}>>\nEdges == <<{rows}>>\n" + r"""
Action(c) == CASE """ + acts + r"""
CertInit ==
    /\ row \in 1..Len(Records)
    /\ jobs = Records[row].jobs
    /\ lastJob = Records[row].lastJob
    /\ online = TRUE
    /\ interruptedPair = FALSE
CertNext == UNCHANGED <<row, prVars>>
Expected(c) == Edges[row][c]
GuardMatches ==
    \A c \in 1..Len(Edges[row]) :
        (Expected(c) # 0) = ENABLED Action(c)
SuccessorMatches ==
    \A c \in 1..Len(Edges[row]) :
        IF Expected(c) = 0 THEN TRUE
        ELSE LET r == Records[Expected(c)] IN
            /\ ENABLED (Action(c) /\ jobs' = r.jobs /\ lastJob' = r.lastJob)
            /\ ~ENABLED (Action(c) /\ (jobs' # r.jobs \/ lastJob' # r.lastJob))
====
"""


def check(jar, records, commands, edges):
    generated = module(records, commands, edges)
    with tempfile.TemporaryDirectory(prefix="latchline-edges-") as tmp:
        directory = Path(tmp)
        for name in ("LatchlinePair.tla", "LatchlinePairCancel.tla", "LatchlinePairRestart.tla"):
            shutil.copyfile(ROOT / name, directory / name)
        (directory / "EdgeCertificate.tla").write_text(generated)
        config = (ROOT / "PairRestartDurable.cfg").read_text().split("PROPERTIES", 1)[0]
        config = config.replace("SPECIFICATION PRSpec", "INIT CertInit\nNEXT CertNext")
        config = config.replace("INVARIANTS PRTypeOkay JobSafety CancelledClean",
                                "INVARIANTS PRTypeOkay JobSafety CancelledClean GuardMatches SuccessorMatches")
        (directory / "EdgeCertificate.cfg").write_text(config)
        result = subprocess.run(["java", "-cp", str(Path(jar).resolve()), "tlc2.TLC",
                                 "-noGenerateSpecTE", "-workers", "1", "-metadir", "states",
                                 "-config", "EdgeCertificate.cfg", "EdgeCertificate.tla"],
                                cwd=directory, text=True, capture_output=True, timeout=180)
        output = result.stdout + result.stderr
        if (result.returncode != 0 or "Model checking completed. No error has been found." not in output
                or not re.search(rf"\b{len(records)} distinct states found\b", output)):
            raise ValueError("TLC edge certificate failed:\n" + output[-5000:])
    return len(records) * len(commands)
