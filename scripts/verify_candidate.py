#!/usr/bin/env python3
"""Check downloaded candidate bytes and the archived Git tree without executing it."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys
import tarfile


def object_id(kind, data):
    return hashlib.sha1(f"{kind} {len(data)}\0".encode() + data).digest()


def tree_id(archive):
    root = {}
    seen = set()
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            parts = PurePosixPath(member.name).parts
            if not parts or parts[0] != "latchline" or ".." in parts:
                raise ValueError("unexpected source archive path")
            if member.name in seen:
                raise ValueError("duplicate source archive member")
            seen.add(member.name)
            if member.isdir():
                continue
            if not member.isfile() or len(parts) < 2:
                raise ValueError("unexpected source archive member type")
            node = root
            for part in parts[1:-1]:
                node = node.setdefault(part, {})
                if not isinstance(node, dict):
                    raise ValueError("source archive path conflict")
            if parts[-1] in node:
                raise ValueError("source archive path conflict")
            node[parts[-1]] = (b"100755" if member.mode & 0o111 else b"100644",
                               object_id("blob", tar.extractfile(member).read()))
    def digest(node):
        entries = []
        for name, child in node.items():
            key = name.encode("utf-8")
            if isinstance(child, dict):
                entries.append((key + b"/", b"40000 " + key + b"\0" + digest(child)))
            else:
                mode, sha = child
                entries.append((key, mode + b" " + key + b"\0" + sha))
        return object_id("tree", b"".join(value for _, value in sorted(entries)))
    return digest(root).hex()


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate evidence field")
        result[key] = value
    return result


def verify(directory, expected_commit, expected_tree):
    entries = {}
    manifest = directory / "SHA256SUMS"
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError("checksum manifest is not a regular file")
    for line in manifest.read_text().splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9_.-]+)", line)
        if not match or match[2] in entries or match[2] in (".", "..", "SHA256SUMS"):
            raise ValueError("invalid or duplicate checksum entry")
        entries[match[2]] = match[1]
    actual = {p.name for p in directory.iterdir()}
    if actual != set(entries) | {"SHA256SUMS"}:
        raise ValueError("candidate directory differs from checksum manifest")
    for name, expected in entries.items():
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("candidate member is not a regular file")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"checksum mismatch: {name}")
    receipt = json.loads((directory / "evidence.json").read_text(), object_pairs_hook=unique_json)
    if not isinstance(receipt, dict) or receipt.get("schema") != 1 or receipt.get("commit") != expected_commit:
        raise ValueError("unexpected candidate commit or schema")
    if receipt.get("tree") != expected_tree:
        raise ValueError("unexpected candidate tree")
    artifacts = {name: sha for name, sha in entries.items() if name != "evidence.json"}
    if receipt.get("artifacts") != artifacts:
        raise ValueError("evidence artifact inventory mismatch")
    wheels = [name for name in artifacts if re.fullmatch(r"latchline-[0-9.]+-py3-none-any\.whl", name)]
    if len(wheels) != 1 or set(artifacts) != {wheels[0], "latchline-source.tar.gz", "verification.txt"}:
        raise ValueError("unexpected candidate artifacts")
    if tree_id(directory / "latchline-source.tar.gz") != expected_tree:
        raise ValueError("archive tree differs from trusted Git tree")
    if receipt.get("checks") != {
        "archived_source_check": "passed", "installed_wheel_check": "passed",
        "independent_source_builds": 2, "independent_wheel_builds": 2,
    }:
        raise ValueError("candidate reports incomplete verification")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("commit", help="trusted expected Git commit")
    parser.add_argument("tree", help="trusted expected Git tree")
    args = parser.parse_args()
    try:
        if not all(re.fullmatch(r"[0-9a-f]{40}", value) for value in (args.commit, args.tree)):
            raise ValueError("expected complete SHA-1 Git object IDs")
        result = verify(args.directory, args.commit, args.tree)
    except (OSError, ValueError, TypeError, tarfile.TarError) as error:
        print(f"Candidate rejected: {error}", file=sys.stderr)
        return 2
    print(f"Verified checksums, receipt inventory and archive tree for {result['commit']}.")
    print("This checks artifact consistency, not who produced or executed the report.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
