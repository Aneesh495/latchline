#!/usr/bin/env python3
"""Verify a wheel's model payload and run installed CLI paths outside the checkout."""
import argparse
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import venv
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


def checked(command, cwd, *, status=0):
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env["PYTHONNOUSERSITE"] = "1"
    result = subprocess.run([str(arg) for arg in command], cwd=cwd, env=env,
                            text=True, capture_output=True, timeout=120)
    if result.returncode != status:
        raise ValueError(f"expected exit {status}, got {result.returncode}: "
                         f"{command}\n{result.stdout}\n{result.stderr}")
    return result


def inspect(wheel):
    expected = {f"latchline/models/{path.name}": path.read_bytes()
                for path in (ROOT / "scripts/latchline/models").iterdir()
                if path.suffix in (".tla", ".cfg")}
    examples = {f"latchline/examples/{path.name}": path.read_bytes()
                for path in (ROOT / "scripts/latchline/examples").glob("*.json")}
    if len(examples) != 3:
        raise ValueError("expected all three authored scenario examples")
    with ZipFile(wheel) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or archive.testzip() is not None:
            raise ValueError("wheel archive integrity failure")
        actual = {name for name in names if name.startswith("latchline/models/")
                  and name != "latchline/models/__init__.py"}
        if actual != set(expected):
            raise ValueError("wheel model payload differs from source")
        if any(archive.read(name) != source for name, source in expected.items()):
            raise ValueError("wheel model bytes differ from source")
        actual_examples = {name for name in names if name.startswith("latchline/examples/")
                           and name != "latchline/examples/__init__.py"}
        if actual_examples != set(examples) or any(
                archive.read(name) != expected_bytes for name, expected_bytes in examples.items()):
            raise ValueError("wheel example payload differs from source")
        if any(name.endswith(".jar") or "/test_" in name for name in names):
            raise ValueError("wheel contains an unexpected jar or test module")
        metadata = {name.split("/", 1)[0] for name in names
                    if name.split("/", 1)[0].endswith(".dist-info")}
        if len(metadata) != 1 or not next(iter(metadata)).startswith("latchline-"):
            raise ValueError("wheel distribution metadata is unexpected")
        if any(not name.startswith(("latchline/", next(iter(metadata)) + "/"))
               for name in names):
            raise ValueError("wheel contains unnamespaced files")
    return len(expected), len(examples)


def exercise(wheel, jar):
    with tempfile.TemporaryDirectory(prefix="latchline-install-") as tmp:
        directory = Path(tmp)
        environment = directory / "venv"
        venv.EnvBuilder(with_pip=True).create(environment)
        bindir = environment / ("Scripts" if os.name == "nt" else "bin")
        ext = ".exe" if os.name == "nt" else ""
        def command(name):
            return bindir / (name + ext)
        python = command("python")
        checked([python, "-m", "pip", "install", "--no-index", "--no-deps", wheel], directory)
        # Prove imports resolve from the installed package, not the source.
        provenance = checked([python, "-I", "-c",
            "import latchline; from pathlib import Path; print(Path(latchline.__file__).resolve())"],
            directory).stdout.strip()
        if not Path(provenance).is_relative_to(environment):
            raise ValueError("CLI was not imported from the isolated installation")
        authority, scenario, persist, certify = (command(name) for name in
            ("latchline", "latchline-scenario", "latchline-persist", "latchline-certify"))
        db = directory / "fresh #?.db"
        checked([authority, db, "status"], directory, status=2)
        if db.exists():
            raise ValueError("status unexpectedly created a database")
        checked([authority, db, "init"], directory)
        applied = json.loads(checked([authority, db, "claim", "index", "worker-a"], directory).stdout)
        rejected = json.loads(checked([authority, db, "commit", "index", "worker-b", "1"],
                                      directory, status=1).stdout)
        if applied["result"] != "applied" or rejected["result"] != "rejected" or applied["state"] != rejected["state"]:
            raise ValueError("inconsistent installed command receipts")
        snapshot = db.read_bytes()
        report = json.loads(checked([authority, db, "explain"], directory).stdout)
        outcomes = {(entry["command"]["action"], entry["command"]["job"],
                     entry["command"].get("worker"), entry["command"].get("token")):
                    (entry["outcome"], entry["reason"]) for entry in report["commands"]}
        if (report["state"] != applied["state"] or len(report["commands"]) != 24
                or outcomes[("commit", "index", "worker-b", 1)] != ("rejected", "owner")
                or outcomes[("commit", "index", "worker-a", 2)] != ("rejected", "token")
                or outcomes[("commit", "index", "worker-a", 1)] != ("applied", None)
                or db.read_bytes() != snapshot):
            raise ValueError("installed guard catalogue disagrees with authority")
        checked([authority, db, "commit", "index", "worker-a", "1"], directory)
        ack = json.loads(checked([authority, db, "ack", "index", "worker-a", "1"], directory).stdout)
        read = json.loads(checked([authority, db, "status"], directory).stdout)
        if not ack["state"]["jobs"]["index"]["acked"] or ack["state"] != read["state"]:
            raise ValueError("installed authority failed persistence")

        for name in ("recovered-pair", "same-worker-retry", "exhausted-pair"):
            example = directory / f"{name}.json"
            example.write_text(checked([scenario, "example", name], directory).stdout)
            expected = json.loads((ROOT / f"scripts/latchline/examples/{name}.json").read_text())
            if json.loads(example.read_text()) != expected:
                raise ValueError("installed example differs from its source")
            model = checked([scenario, "run", example], directory).stdout
            receipt = directory / f"{name}-receipt.json"
            receipt.write_text(model)
            checked([scenario, "verify", example, receipt], directory)
            persisted = checked([persist, example, directory / f"{name}.db"], directory).stdout
            if json.loads(persisted) != json.loads(model):
                raise ValueError("installed scenario and persistence receipts differ")
            report = checked([scenario, "inspect", example, receipt], directory)
            if f"Verified {len(expected['steps'])} steps" not in report.stdout:
                raise ValueError("installed receipt inspection did not verify every step")
            certification = checked([certify, jar, example, receipt], directory)
            if f"TLC certified all {len(expected['steps'])} steps" not in certification.stdout:
                raise ValueError("installed TLC certification did not report success")
            bad = json.loads(model)
            bad["steps"][-1]["state"]["online"] = not bad["steps"][-1]["state"]["online"]
            receipt.write_text(json.dumps(bad))
            checked([scenario, "verify", example, receipt], directory, status=2)
            rejected = checked([scenario, "inspect", example, receipt], directory, status=2)
            if rejected.stdout:
                raise ValueError("inspection reported a tampered receipt")
            checked([certify, jar, example, receipt], directory, status=2)
            print(f"{name}: {certification.stdout.strip()}")
        print("Installed operational, scenario, persistence and certification CLIs passed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("jar", type=Path)
    args = parser.parse_args()
    try:
        wheel, jar = args.wheel.resolve(), args.jar.resolve()
        count, example_count = inspect(wheel)
        exercise(wheel, jar)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"Package rejected: {error}", file=sys.stderr)
        return 2
    print(f"Verified {count} byte-identical TLA+ model/config files and {example_count} examples.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
