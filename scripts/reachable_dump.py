"""Read the small record-valued TLC dump used by PairRestartDurable.

This is deliberately not a general TLA+ parser. Unknown syntax fails closed.
"""
import json
import re
from pathlib import Path

TOKEN = re.compile(r'\s*(?:(/\\|\|->|[][=,:])|("(?:[^"\\]|\\.)*")|([A-Za-z][A-Za-z0-9_]*)|(0|[1-9][0-9]*))')
FIELDS = {"jobs", "online", "lastJob", "interruptedPair"}


class Reader:
    def __init__(self, source):
        self.tokens = []
        pos = 0
        while source[pos:].strip():
            match = TOKEN.match(source, pos)
            if match is None:
                raise ValueError(f"unsupported dump syntax at offset {pos}")
            self.tokens.append(next(g for g in match.groups() if g is not None))
            pos = match.end()
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def pop(self):
        value = self.peek()
        if value is None:
            raise ValueError("truncated TLC state")
        self.pos += 1
        return value

    def take(self, token):
        if self.pop() != token:
            raise ValueError(f"expected {token!r}")

    def field(self):
        name = self.pop()
        if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', name) is None:
            raise ValueError("invalid record field")
        return name

    def value(self):
        current = self.pop()
        if current == "[":
            value = {}
            while True:
                name = self.field()
                self.take("|->")
                if name in value:
                    raise ValueError("duplicate record field")
                value[name] = self.value()
                delimiter = self.pop()
                if delimiter == "]":
                    return value
                if delimiter != ",":
                    raise ValueError("malformed record")
        if current.startswith('"'):
            return json.loads(current)
        if current in ("TRUE", "FALSE"):
            return current == "TRUE"
        if current.isdecimal():
            return int(current)
        raise ValueError(f"unsupported value {current!r}")


def key(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


def project_dump(path):
    """Return full-state and durable projection key sets from a TLC dump."""
    # Parse one numbered state at a time to avoid quadratic tokenization.
    raw = Path(path).read_text(encoding="utf-8")
    parts = re.split(r"(?m)^State ([1-9][0-9]*):\s*\n", raw)
    if parts[0].strip() or len(parts) < 3:
        raise ValueError("missing TLC states")
    states, projected = set(), set()
    for number, (label, body) in enumerate(zip(parts[1::2], parts[2::2]), 1):
        if int(label) != number:
            raise ValueError("nonconsecutive state labels")
        reader = Reader(body)
        state = {}
        while reader.peek() is not None:
            reader.take("/\\")
            name = reader.field()
            reader.take("=")
            if name in state:
                raise ValueError("duplicate state variable")
            state[name] = reader.value()
        if set(state) != FIELDS or any(type(state[x]) is not bool for x in ("online", "interruptedPair")):
            raise ValueError("incorrect state variables")
        record = {x: state[x] for x in ("jobs", "lastJob")}
        if type(record["jobs"]) is not dict or set(record["jobs"]) != {"ingest", "index"}:
            raise ValueError("incorrect job set")
        for job in record["jobs"].values():
            types = {"phase": str, "acked": bool, "owner": str, "epoch": int, "published": int}
            if type(job) is not dict or set(job) != set(types) or any(type(job[k]) is not t for k, t in types.items()):
                raise ValueError("incorrect job fields")
        if type(record["lastJob"]) is not str:
            raise ValueError("incorrect lastJob")
        encoded = key(state)
        if encoded in states:
            raise ValueError("duplicate full TLC state")
        states.add(encoded)
        projected.add(key(record))
    return states, projected


def require_same_records(actual, expected):
    missing, extra = expected - actual, actual - expected
    if missing or extra:
        raise AssertionError(f"durable record sets differ: {len(missing)} missing, {len(extra)} extra; "
                             f"examples: missing={min(missing, default=None)}, extra={min(extra, default=None)}")
