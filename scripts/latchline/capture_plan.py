"""Shared validation of bounded capture plans."""
from .scenario import command

MAX_OPERATIONS = 12

def validate_plan(document):
    if type(document) is not dict or set(document) != {"version", "batches"}:
        raise ValueError("invalid capture plan fields")
    if type(document["version"]) is not int or document["version"] != 1:
        raise ValueError("unsupported capture plan version")
    batches = document["batches"]
    if type(batches) is not list or any(type(batch) is not list or not batch for batch in batches):
        raise ValueError("expected an array of nonempty command batches")
    if sum(map(len, batches)) > MAX_OPERATIONS:
        raise ValueError(f"capture supports at most {MAX_OPERATIONS} completed calls")
    for batch in batches:
        for spec in batch:
            if type(spec) is not dict or "expect" in spec:
                raise ValueError("invalid capture command")
            command({**spec, "expect": "applied"})
            if spec["action"] in ("crash", "recover"):
                raise ValueError("capture accepts completed operational commands only")
    return batches
