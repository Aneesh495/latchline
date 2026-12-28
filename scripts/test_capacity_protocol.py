"""Independently enumerate native journal protocol and replay its controls."""
from collections import deque
import json
from pathlib import Path
import re
import sys

from latchline.reachable_dump import Reader
from test_capacity_batch import expected

JOBS = ("ingest", "index", "report")
SCHEDULE = [
    {"action":"claim","job":"ingest","worker":"worker-a"},
    {"action":"claim","job":"index","worker":"worker-a"},
    {"action":"claim","job":"index","worker":"worker-b"},
    {"action":"crash"}, {"action":"recover"}, {"action":"expire","job":"ingest"},
    {"action":"claim","job":"report","worker":"worker-a"},
    {"action":"commit","job":"report","worker":"worker-a","token":1},
    {"action":"ack","job":"report","worker":"worker-a","token":1},
]
N = len(SCHEDULE)
RECEIPT = expected({"version":1,"steps":SCHEDULE})
SNAPSHOTS = [dict(RECEIPT["initial"], pc=0, verdict="initial")] + [
    dict(row["state"], pc=row["step"], verdict=row["reason"] or "applied")
    for row in RECEIPT["steps"]]
INITIAL = (0,0,False,0,0,False)
FIELDS = {"jobs","lastJob","online","interruptedPair","pc","verdict",
          "durable","active","target","publishedBoundary","abortedAfterCommit"}


def project(raw):
    if set(raw) != FIELDS or type(raw["active"]) is not bool or type(raw["abortedAfterCommit"]) is not bool:
        raise ValueError("unexpected native journal state fields")
    live = {k:v for k,v in raw.items() if k in SNAPSHOTS[0]}
    durable = raw["durable"]
    if type(durable) is not dict or set(durable) != set(SNAPSHOTS[0]):
        raise ValueError("malformed durable snapshot")
    indexes = (live["pc"], durable["pc"], raw["target"], raw["publishedBoundary"])
    if any(type(i) is not int or not 0 <= i <= N for i in indexes):
        raise ValueError("native checkpoint outside bounded schedule")
    work, committed, target, published = indexes
    # The entire labeled native record, including every job field and result,
    # must match the independent expected prefix, not just its counter.
    if live != SNAPSHOTS[work] or durable != SNAPSHOTS[committed]:
        raise ValueError("native journal snapshot differs from independent labeled prefix")
    return (work,committed,raw["active"],target,published,raw["abortedAfterCommit"])


def transitions(state, early=False, lost=False):
    work, durable, active, target, published, aborted = state
    if not active:
        for end in range(work+1,N+1):
            yield (work,durable,True,end,published,aborted)
        return
    if work < target:
        yield (work+1,durable,True,target,published,aborted)
    if work == target or early:
        yield (work,work,False,work,target,aborted)
    yield (0 if lost and durable else durable, durable, False, durable, published,
           aborted or (durable>0 and work>durable))


def shape(s):
    work,durable,active,target,published,_ = s
    return published==durable and (durable<=work<=target and durable<target if active
                                   else work==target==durable)


def reachable():
    seen={INITIAL}
    pending=deque([INITIAL])
    while pending:
        before=pending.popleft()
        for after in transitions(before):
            assert shape(after)
            assert after[1]>=before[1]
            if before[2] and after[2]:
                assert after[1]==before[1]
            if after not in seen:
                seen.add(after)
                pending.append(after)
    return seen


def read_dump(path):
    parts=re.split(r"(?m)^State ([1-9][0-9]*):\s*\n",path.read_text())
    if parts[0].strip() or len(parts)<3:
        raise ValueError("missing numbered journal states")
    seen=set()
    for i,(number,body) in enumerate(zip(parts[1::2],parts[2::2]),1):
        if int(number)!=i:
            raise ValueError("nonconsecutive state numbers")
        reader=Reader(body)
        state={}
        while reader.peek() is not None:
            reader.take("/\\")
            name=reader.field()
            reader.take("=")
            if name in state:
                raise ValueError("duplicate state variable")
            state[name]=reader.value()
        item=project(state)
        if item in seen:
            raise ValueError("duplicate native journal state")
        seen.add(item)
    return seen


def replay(path, invariant, *, early=False, lost=False):
    trace=json.loads(path.read_text())["counterexample"]
    states=trace["state"]
    actions=trace["action"]
    assert [row[0] for row in states]==list(range(1,len(states)+1))
    assert len(actions)==len(states)-1
    assert all(edge[0]==states[i] and edge[2]==states[i+1] for i,edge in enumerate(actions))
    projected=[project(row[1]) for row in states]
    assert projected[0]==INITIAL
    for before,after in zip(projected,projected[1:]):
        assert after in set(transitions(before,early,lost))
    assert all(invariant(x) for x in projected[:-1])
    assert not invariant(projected[-1])
    print(f"{path.stem}: independently replayed {len(projected)} protocol states")


def main(directory):
    root=Path(directory)
    literal=reachable()
    native=read_dump(root/"capacity-journal.dump")
    assert literal==native, (len(literal-native),len(native-literal))
    assert any(s[1]==N and not s[2] for s in native)
    assert any(s[5] for s in native)
    print(f"Journal protocol exact reachable-state equivalence: {len(native)} states")
    replay(root/"CapacityJournalEarly.json",shape,early=True)
    replay(root/"CapacityJournalLostPrefix.json",shape,lost=True)
    replay(root/"CapacityJournalCommitWitness.json",lambda s:s[1]==0)
    replay(root/"CapacityJournalAbortWitness.json",lambda s:not s[5])


if __name__=="__main__":
    main(sys.argv[1])
