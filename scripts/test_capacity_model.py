"""Independent finite enumeration and trace replay of the capacity profile."""
import json
import re
import sys
from collections import deque
from pathlib import Path

from latchline.reachable_dump import Reader, key, require_same_records

JOBS = ("ingest", "index", "report")
WORKERS = ("worker-a", "worker-b")
FIELDS = ("phase", "epoch", "owner", "published", "acked")
READY = ("ready", 0, "no-worker", 0, False)


def initial():
    return ((READY,) * len(JOBS), "no-job", True, False)


def count(records):
    return sum(r[0] == "leased" for r in records)


def successors(state, limit=2, skip_global=False, skip_worker=False):
    records, last, online, interrupted = state
    if not online:
        yield (records, last, True, interrupted)
        return
    mixed = any(r[0] == "cancelled" for r in records) and any(
        r[0] == "published" and not r[4] for r in records
    )
    yield (records, last, False, interrupted or mixed)
    for i, (phase, epoch, owner, pub, ack) in enumerate(records):
        variants = []
        if phase == "ready" and epoch < 2 and (skip_global or count(records) < limit):
            for w in WORKERS:
                if skip_worker or not any(r[0] == "leased" and r[2] == w for r in records):
                    variants.append(("leased", epoch + 1, w, 0, False))
        if phase == "leased":
            variants.extend([
                ("exhausted" if epoch == 2 else "ready", epoch, "no-worker", 0, False),
                ("cancelled", epoch, "no-worker", 0, False),
                ("published", epoch, owner, epoch, False),
            ])
        if phase == "published":
            variants.append(("published", epoch, owner, pub, True))
        for variant in variants:
            yield (records[:i] + (variant,) + records[i+1:], JOBS[i], True, interrupted)


def encode(s):
    records, last, online, interrupted = s
    return {"jobs": {j: dict(zip(FIELDS, r)) for j, r in zip(JOBS, records)},
            "lastJob": last, "online": online, "interruptedPair": interrupted}


def decode(doc):
    if set(doc) != {"jobs", "lastJob", "online", "interruptedPair"}:
        raise ValueError("unknown state fields")
    if set(doc["jobs"]) != set(JOBS):
        raise ValueError("unknown job identity")
    if doc["lastJob"] not in (*JOBS, "no-job"):
        raise ValueError("unknown last job")
    if type(doc["online"]) is not bool or type(doc["interruptedPair"]) is not bool:
        raise ValueError("nonboolean restart state")
    rows = []
    for j in JOBS:
        rec = doc["jobs"][j]
        if set(rec) != set(FIELDS) or any(
            type(rec[f]) is not t for f, t in zip(FIELDS, (str, int, str, int, bool))
        ):
            raise ValueError("malformed job record")
        rows.append(tuple(rec[f] for f in FIELDS))
    return (tuple(rows), doc["lastJob"], doc["online"], doc["interruptedPair"])


def reachable():
    seen = {initial()}
    pending = deque(seen)
    while pending:
        current = pending.popleft()
        for nxt in successors(current):
            if nxt not in seen:
                seen.add(nxt)
                pending.append(nxt)
    return seen


def read_dump(path):
    raw = path.read_text(encoding="utf-8")
    parts = re.split(r"(?m)^State ([1-9][0-9]*):\s*\n", raw)
    if parts[0].strip() or len(parts) < 3:
        raise ValueError("missing TLC state labels")
    result = set()
    for expected, (label, body) in enumerate(zip(parts[1::2], parts[2::2]), 1):
        if int(label) != expected:
            raise ValueError("nonconsecutive TLC labels")
        reader = Reader(body)
        state = {}
        while reader.peek() is not None:
            reader.take("/\\")
            name = reader.field()
            reader.take("=")
            if name in state:
                raise ValueError("duplicate state variable")
            state[name] = reader.value()
        decoded = decode(state)
        if decoded in result:
            raise ValueError("duplicate TLC state")
        result.add(decoded)
    return result


def global_ok(s, limit):
    return count(s[0]) <= limit


def workers_ok(s):
    return all(sum(r[0] == "leased" and r[2] == w for r in s[0]) <= 1 for w in WORKERS)


def replay(path, limit, skip_global, skip_worker, invariant):
    counterexample = json.loads(path.read_text())["counterexample"]
    trace = counterexample["state"]
    actions = counterexample["action"]
    assert len(actions) == len(trace) - 1
    assert all(edge[0] == trace[i] and edge[2] == trace[i+1] for i, edge in enumerate(actions))
    if len(trace) < 2 or [entry[0] for entry in trace] != list(range(1, len(trace) + 1)):
        raise AssertionError("missing or malformed counterexample")
    states = [decode(entry[1]) for entry in trace]
    assert states[0] == initial()
    for before, after in zip(states, states[1:]):
        assert after in set(successors(before, limit, skip_global, skip_worker))
    assert all(invariant(s) for s in states[:-1])
    assert not invariant(states[-1])
    print(path.stem, "independently replayed", len(states), "states")


def main():
    tmp = Path(sys.argv[1])
    expected = reachable()
    actual = read_dump(tmp / "capacity.dump")
    require_same_records({key(encode(s)) for s in actual}, {key(encode(s)) for s in expected})
    assert all(global_ok(s, 2) and workers_ok(s) for s in expected)
    assert any(not s[2] and count(s[0]) == 2 for s in expected)
    assert any(s[3] and s[2] for s in expected)
    print("Capacity exact state equivalence:", len(actual), "states")
    replay(tmp / "CapacityGlobalMissing.json", 1, True, False, lambda s: global_ok(s, 1))
    replay(tmp / "CapacityWorkerMissing.json", 2, False, True, workers_ok)
    replay(tmp / "CapacitySaturation.json", 2, False, False, lambda s: count(s[0]) < 2)


if __name__ == "__main__":
    main()
