#!/usr/bin/env python3
"""Verify a wheel's model payload and run installed CLI paths outside the checkout."""
import argparse
import json
import hashlib
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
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
    capture_examples = {f"latchline/capture_examples/{path.name}": path.read_bytes()
                        for path in (ROOT / "scripts/latchline/capture_examples").glob("*.json")}
    if len(capture_examples) != 3:
        raise ValueError("expected all three authored capture plans")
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
        actual_capture = {name for name in names if name.startswith("latchline/capture_examples/")
                          and name != "latchline/capture_examples/__init__.py"}
        if actual_capture != set(capture_examples) or any(
                archive.read(name) != payload for name, payload in capture_examples.items()):
            raise ValueError("wheel capture plan payload differs from source")
        if any(name.endswith(".jar") or "/test_" in name for name in names):
            raise ValueError("wheel contains an unexpected jar or test module")
        metadata = {name.split("/", 1)[0] for name in names
                    if name.split("/", 1)[0].endswith(".dist-info")}
        if len(metadata) != 1 or not next(iter(metadata)).startswith("latchline-"):
            raise ValueError("wheel distribution metadata is unexpected")
        if any(not name.startswith(("latchline/", next(iter(metadata)) + "/"))
               for name in names):
            raise ValueError("wheel contains unnamespaced files")
    return len(expected), len(examples), len(capture_examples)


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
        authority, scenario, persist, certify, history, capture = (command(name) for name in
            ("latchline", "latchline-scenario", "latchline-persist", "latchline-certify",
             "latchline-history", "latchline-capture"))
        # Capture actual independent subprocess calls in a throwaway database.
        plan, output = directory / "capture-plan.json", directory / "captured-history.json"
        plan.write_text(json.dumps({"version": 1, "batches": [
            [{"action": "claim", "job": "index", "worker": "worker-a"},
             {"action": "claim", "job": "index", "worker": "worker-b"}],
            [{"action": "expire", "job": "index"}],
            [{"action": "expire", "job": "index"}],
        ]}))
        capture_proof = json.loads(checked([capture, plan, output], directory).stdout)
        captured_doc = json.loads(output.read_text())
        if (len(captured_doc["operations"]) != 4
                or sorted(row["receipt"]["result"] for row in captured_doc["operations"][:2])
                    != ["applied", "rejected"]
                or [row["receipt"]["result"] for row in captured_doc["operations"][2:]]
                    != ["applied", "rejected"]):
            raise ValueError("capture lost or invented an observed command result")
        if json.loads(checked([history, output], directory).stdout) != capture_proof:
            raise ValueError("captured history disagrees with standalone verification")
        capture_trace = directory / "captured-trace.json"
        live = json.loads(checked([history, output, "--tlc-jar", jar,
                                   "--trace-output", capture_trace], directory).stdout)
        if live != {**capture_proof, "tlc_certified": True}:
            raise ValueError("captured history was not independently certified")
        offline = json.loads(checked([history, output, "--trace-input", capture_trace], directory).stdout)
        if offline != {**capture_proof, "trace_replayed": True}:
            raise ValueError("captured history was not replayed offline")
        observed = json.loads(checked([history, output, "--trace-input", capture_trace,
                                       "--explain"], directory).stdout)
        explanation = observed.pop("explanation")
        rows = explanation["steps"]
        if (observed != offline or explanation["serial_order"] != offline["serial_order"]
                or len(rows) != 4
                or [r["operation_index"] for r in rows] != offline["serial_order"]
                or [r["outcome"] for r in rows] != ["applied", "rejected", "applied", "rejected"]
                or [r["reason"] for r in rows] != [None, "phase", None, "phase"]
                or rows[0]["before"] != captured_doc["initial"]
                or rows[-1]["after"] != captured_doc["final"]):
            raise ValueError("installed explanation disagrees with captured and replayed history")
        for r in rows:
            actual = captured_doc["operations"][r["operation_index"]]
            if (r["command"] != actual["command"] or r["after"] != actual["receipt"]["state"]
                    or r["start_offset_ns"] + explanation["clock_origin_ns"] != actual["start_ns"]
                    or r["end_offset_ns"] + explanation["clock_origin_ns"] != actual["end_ns"]):
                raise ValueError("installed explanation changed a captured observation")
        before = output.read_bytes()
        duplicate = checked([capture, plan, output], directory, status=2)
        if duplicate.stdout or output.read_bytes() != before:
            raise ValueError("capture replaced an existing history")

        # Test every discoverable gallery entry from the installed wheel.
        gallery = json.loads(checked([capture, "--list-examples"], directory).stdout)
        names = ("competing-claims", "independent-jobs", "stale-worker")
        if tuple(gallery) != names:
            raise ValueError("installed capture gallery does not match source")
        for name in names:
            captured_path = directory / f"gallery-{name}.json"
            path = directory / f"gallery-{name}-trace.json"
            reported = json.loads(checked([capture, "--example", name, captured_path], directory).stdout)
            doc = json.loads(captured_path.read_bytes())
            exported = json.loads(checked([capture, "--show-example", name], directory).stdout)
            export_path = directory / f"gallery-{name}-plan.json"
            export_path.write_text(json.dumps(exported))
            summary = json.loads(checked([capture, "--validate-plan", export_path], directory).stdout)
            if summary != {"version": 1, "batch_sizes": list(map(len, exported["batches"])),
                           "operations": len(doc["operations"])}:
                raise ValueError("installed editable plan summary differs from capture")
            packaged_plan = json.loads((ROOT / f"scripts/latchline/capture_examples/{name}.json").read_bytes())
            if exported != packaged_plan:
                raise ValueError("installed plan export differs from packaged source")
            if [r["command"] for r in doc["operations"]] != [
                    command for batch in packaged_plan["batches"] for command in batch]:
                raise ValueError("installed experiment did not execute the packaged plan")
            certified = json.loads(checked([history, captured_path, "--plan", export_path,
                                             "--tlc-jar", jar, "--trace-output", path,
                                             "--explain"], directory).stdout)
            offline = json.loads(checked([history, captured_path, "--plan", export_path,
                                           "--trace-input", path, "--explain"], directory).stdout)
            expected_binding = {"sha256": hashlib.sha256(json.dumps(packaged_plan, sort_keys=True,
                                  separators=(",", ":")).encode()).hexdigest(),
                                "batch_sizes": summary["batch_sizes"], "operations": len(doc["operations"])}
            if certified.get("plan_verification") != expected_binding or offline.get("plan_verification") != expected_binding:
                raise ValueError("installed proof was not bound to the intended capture plan")
            # A legal receipt document with an incomplete experiment plan must
            # fail even though its ordinary serial-order proof still succeeds.
            bad_plan = directory / f"gallery-{name}-wrong-plan.json"
            bad_plan.write_text(json.dumps({"version": 1, "batches": []}))
            bad = checked([history, captured_path, "--plan", bad_plan,
                           "--trace-input", path], directory, status=2)
            if bad.stdout or "plan command coverage" not in bad.stderr:
                raise ValueError("installed verification accepted a mismatched capture plan")
            rows = certified["explanation"]["steps"]
            if (not certified.get("tlc_certified") or not offline.get("trace_replayed")
                    or certified["serial_order"] != reported["serial_order"]
                    or certified["explanation"] != offline["explanation"]):
                raise ValueError("gallery history failed cross-verification")
            if name == "competing-claims":
                if [r["reason"] for r in rows] != [None, "phase"]:
                    raise ValueError("competing claims allowed more than one winner")
            elif name == "stale-worker":
                if ([r["reason"] for r in rows] != [None, None, None, "owner", "token", None, None, None]
                        or rows[-1]["outcome"] != "applied-no-change"
                        or not doc["final"]["jobs"]["ingest"]["acked"]):
                    raise ValueError("stale worker violated fencing or idempotent acknowledgement")
            elif (len(rows) != 6 or any(r["outcome"] != "applied" for r in rows)
                  or not all(j["acked"] for j in doc["final"]["jobs"].values())):
                raise ValueError("independent jobs did not both complete")
            print(f"Capture gallery {name}: {len(rows)} completed calls, independently certified and replayed")

        # Compare two actual executions of the same installed plan. A second
        # scheduler outcome is permitted, not required.
        first_capture = directory / "gallery-competing-claims.json"
        second_capture = directory / "competing-repeat.json"
        shared_plan = directory / "gallery-competing-claims-plan.json"
        checked([capture, shared_plan, second_capture], directory)
        first_doc, second_doc = (json.loads(p.read_bytes()) for p in (first_capture, second_capture))
        left_proof, right_proof = (
            json.loads(checked([history, p, "--plan", shared_plan], directory).stdout)
            for p in (first_capture, second_capture))
        comparison = json.loads(checked([history, first_capture, "--compare", second_capture,
                                         "--plan", shared_plan], directory).stdout)
        # Compare actual observed receipts independently of the chosen witness.
        pairs = list(zip(first_doc["operations"], second_doc["operations"]))
        expected_results = [
            {"operation_index": i, "command": a["command"],
             "left": a["receipt"]["result"], "right": b["receipt"]["result"]}
            for i, (a, b) in enumerate(pairs)
            if a["receipt"]["result"] != b["receipt"]["result"]
        ]
        expected_states = [i for i, (a, b) in enumerate(pairs)
                           if a["receipt"]["state"] != b["receipt"]["state"]]
        left_owner, right_owner = (doc["final"]["jobs"]["index"]["owner"]
                                   for doc in (first_doc, second_doc))
        expected_final = ([] if left_owner == right_owner else [
            {"path": ["jobs", "index", "owner"], "left": left_owner, "right": right_owner}])
        if comparison != {
            "version": 1, "kind": "model-verified-comparison",
            "plan_verification": left_proof["plan_verification"],
            "left_witness": left_proof["serial_order"], "right_witness": right_proof["serial_order"],
            "result_changes": expected_results, "receipt_state_changes": expected_states,
            "final_changes": expected_final,
        }:
            raise ValueError("installed comparison differs from independently checked captures")
        bad = checked([history, first_capture, "--compare", directory / "gallery-stale-worker.json",
                       "--plan", shared_plan], directory, status=2)
        if bad.stdout or "plan command coverage" not in bad.stderr:
            raise ValueError("installed comparison accepted different experimental plans")
        left_trace = directory / "gallery-competing-claims-trace.json"
        right_trace = directory / "competing-repeat-trace.json"
        checked([history, second_capture, "--plan", shared_plan, "--tlc-jar", jar,
                 "--trace-output", right_trace], directory)
        replayed = json.loads(checked([history, first_capture, "--compare", second_capture,
                                       "--plan", shared_plan, "--compare-traces",
                                       left_trace, right_trace], directory).stdout)
        if replayed != {**comparison, "kind": "trace-replayed-comparison"}:
            raise ValueError("installed paired trace replay differs from comparison")
        # Even if the two captures happened to have identical outcomes, a
        # single file passed twice must not count as two supplied traces.
        bad = checked([history, first_capture, "--compare", second_capture,
                       "--plan", shared_plan, "--compare-traces", left_trace,
                       left_trace], directory, status=2)
        if bad.stdout or "separate trace files" not in bad.stderr:
            raise ValueError("installed comparison accepted reuse of the same trace file")
        print("Installed repeated experiment comparison matched actual receipts and replayed both saved traces.")

        third_capture = directory / "competing-third.json"
        checked([capture, shared_plan, third_capture], directory)
        third_doc = json.loads(third_capture.read_bytes())
        docs = [first_doc, second_doc, third_doc]
        cohort = json.loads(checked([history, first_capture, "--cohort", second_capture, third_capture,
                                     "--plan", shared_plan], directory).stdout)
        expected_observations = []
        for i, doc in enumerate(docs):
            observation = {"receipts": [row["receipt"] for row in doc["operations"]],
                           "final": doc["final"]}
            group = next((x for x in expected_observations
                          if x["receipts"] == observation["receipts"] and x["final"] == observation["final"]), None)
            if group is None:
                group = {**observation, "capture_indices": [], "count": 0}
                expected_observations.append(group)
            group["capture_indices"].append(i)
            group["count"] += 1
        expected_counts = [{"operation_index": i,
                            **{result: sum(doc["operations"][i]["receipt"]["result"] == result
                                           for doc in docs) for result in ("applied", "rejected")}}
                           for i in range(len(first_doc["operations"]))]
        if cohort != {"version": 1, "kind": "model-verified-cohort",
                      "plan_verification": left_proof["plan_verification"], "capture_count": 3,
                      "operation_results": expected_counts, "outcomes": expected_observations}:
            raise ValueError("installed cohort did not group actual observed receipts")
        bad = checked([history, first_capture, "--cohort", second_capture, first_capture,
                       "--plan", shared_plan], directory, status=2)
        if bad.stdout or "duplicate capture" not in bad.stderr:
            raise ValueError("installed cohort accepted duplicate capture")
        third_trace = directory / "competing-third-trace.json"
        checked([history, third_capture, "--plan", shared_plan, "--tlc-jar", jar,
                 "--trace-output", third_trace], directory)
        replayed = json.loads(checked([history, first_capture, "--cohort", second_capture, third_capture,
                                       "--plan", shared_plan, "--cohort-traces",
                                       left_trace, right_trace, third_trace], directory).stdout)
        if replayed != {**cohort, "kind": "trace-replayed-cohort"}:
            raise ValueError("installed cohort trace replay differs from observed receipts")
        for traces in ([left_trace, right_trace], [left_trace, right_trace, left_trace]):
            rejected = checked([history, first_capture, "--cohort", second_capture, third_capture,
                                "--plan", shared_plan, "--cohort-traces", *traces], directory, status=2)
            if rejected.stdout:
                raise ValueError("installed cohort emitted a partial proof")
        print("Installed cohort grouped three actual captures, replayed all three witnesses and rejected duplicate input.")


        db = directory / "fresh #?.db"
        checked([authority, db, "status"], directory, status=2)
        if db.exists():
            raise ValueError("status unexpectedly created a database")
        initial = json.loads(checked([authority, db, "init"], directory).stdout)["state"]
        operations = []

        def record(spec, cli, status=0):
            start = time.monotonic_ns()
            receipt = json.loads(checked([authority, db, *cli], directory, status=status).stdout)
            end = time.monotonic_ns()
            operations.append({"start_ns": start, "end_ns": end,
                               "command": spec, "receipt": receipt})
            return receipt

        applied = record({"action": "claim", "job": "index", "worker": "worker-a"},
                         ["claim", "index", "worker-a"])
        rejected = record({"action": "commit", "job": "index", "worker": "worker-b", "token": 1},
                          ["commit", "index", "worker-b", "1"], status=1)
        if applied["result"] != "applied" or rejected["result"] != "rejected" or applied["state"] != rejected["state"]:
            raise ValueError("inconsistent installed command receipts")
        # Real subprocess start/end intervals, reversed in the input document.
        # The rejected command is still in the completed operation history.
        captured = directory / "authority-history.json"
        document = {"version": 1, "initial": initial, "operations": operations[::-1],
                    "final": rejected["state"]}
        captured.write_text(json.dumps(document))
        proof = json.loads(checked([history, captured], directory).stdout)
        if proof != {"version": 1, "serial_order": [1, 0]}:
            raise ValueError("installed history checker lost actual call ordering")
        trace = directory / "history-proof.json"
        independent = json.loads(checked([history, captured, "--tlc-jar", jar,
                                          "--trace-output", trace, "--explain"], directory).stdout)
        details = independent.pop("explanation")
        if (details["serial_order"] != [1, 0] or len(details["steps"]) != 2
                or details["steps"][1]["reason"] != "owner"
                or details["steps"][1]["outcome"] != "rejected"
                or details["steps"][1]["must_follow"] != [1]
                or details["steps"][1]["before"] != details["steps"][1]["after"]):
            raise ValueError("TLC-certified explanation lost the wrong-owner rejection")
        if not trace.is_file() or json.loads(trace.read_text())["counterexample"]["state"][-1][1]["pc"] != 3:
            raise ValueError("installed history checker did not export the terminal TLC witness")
        replay = json.loads(checked([history, captured, "--trace-input", trace], directory).stdout)
        if replay != {**proof, "trace_replayed": True}:
            raise ValueError("installed offline verifier confused replay with new certification")
        forged_trace = json.loads(trace.read_text())
        forged_trace["counterexample"]["state"][-1][1]["pc"] = 0
        tampered = directory / "tampered-trace.json"
        tampered.write_text(json.dumps(forged_trace))
        invalid_trace = checked([history, captured, "--trace-input", tampered, "--explain"], directory, status=2)
        if invalid_trace.stdout:
            raise ValueError("installed offline verifier accepted a forged trace")
        checked([history, captured, "--trace-output", directory / "unproven.json"], directory, status=2)
        if (directory / "unproven.json").exists():
            raise ValueError("installed history checker exported an uncertified trace")
        if independent != {**proof, "tlc_certified": True}:
            raise ValueError("installed history checker did not independently certify the witness")
        missing = checked([history, captured, "--tlc-jar", directory / "missing.jar"], directory, status=2)
        if missing.stdout or "TLC did not certify" not in missing.stderr:
            raise ValueError("installed history checker accepted unavailable TLC")
        document["operations"][0]["receipt"]["result"] = "applied"
        captured.write_text(json.dumps(document))
        invalid = checked([history, captured], directory, status=2)
        if invalid.stdout or "no legal serial order" not in invalid.stderr:
            raise ValueError("installed history checker accepted a forged receipt")
        bad_trace_path = directory / "rejected-diagnosis-trace.json"
        rejected_history = checked([history, captured, "--diagnose", "--tlc-jar", jar,
                                    "--trace-output", bad_trace_path], directory, status=2)
        diagnosis = json.loads(rejected_history.stdout)
        remaining, = diagnosis["remaining"]
        if (diagnosis["kind"] != "no-legal-serial-order"
                or diagnosis["longest_matching_prefix"] != [1]
                or remaining["operation_index"] != 0 or remaining["blocked_by"]
                or remaining["expected_receipt"]["result"] != "rejected"
                or remaining["observed_receipt"]["result"] != "applied"
                or remaining["guard_reason"] != "owner"
                or "serial_order" in diagnosis or "tlc_certified" in diagnosis
                or bad_trace_path.exists()):
            raise ValueError("installed rejection diagnosis masked an impossible receipt")
        print("Installed rejected-history diagnosis preserved failure status and withheld proof.")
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
        capacity = command("latchline-capacity")
        capacity_input = directory / "capacity.json"
        capacity_input.write_text(checked([capacity, "example"], directory).stdout)
        native = json.loads(checked([capacity, "run", jar, capacity_input], directory).stdout)
        if (native["model"] != "CapacityBounded" or len(native["steps"]) != 17
                or [r["reason"] for r in native["steps"]] != [
                    None, "worker-capacity", None, "global-capacity", None, "offline",
                    None, "global-capacity", None, None, None, None, None,
                    "guard-rejected", None, None, "job-not-ready"]
                or not native["steps"][-1]["state"]["jobs"]["report"]["acked"]):
            raise ValueError("installed capacity CLI disagrees with the native schedule")
        print("Installed native capacity schedule: 17 commands, 6 guarded rejections.")
        journal = command("latchline-capacity-journal")
        journal_db = directory / "capacity-journal.db"
        checked([journal, journal_db, "init"], directory)
        first = json.loads(checked([journal, journal_db, "append", jar,
                                   json.dumps(native["steps"][0]["command"])], directory).stdout)
        second = json.loads(checked([journal, journal_db, "append", jar,
                                    json.dumps(native["steps"][1]["command"])], directory).stdout)
        reopened = json.loads(checked([journal, journal_db, "verify", jar], directory).stdout)
        if [first, second] != native["steps"][:2] or reopened["receipt"]["steps"] != [first, second]:
            raise ValueError("installed capacity journal failed exact native replay")
        batch_input = directory / "capacity-batch.json"
        batch_input.write_text(json.dumps({"version":1,"steps":[r["command"] for r in native["steps"][2:]]}))
        added = json.loads(checked([journal, journal_db, "append-batch", jar, batch_input], directory).stdout)
        verified = json.loads(checked([journal, journal_db, "verify", jar], directory).stdout)
        if added["steps"] != native["steps"][2:] or verified["receipt"] != native:
            raise ValueError("installed atomic journal batch failed native replay")
        print("Installed SQLite capacity journal: 2 single commands and 15-command atomic batch, exact native receipt verified.")
        print("Installed operational, scenario, persistence, certification, history and capture CLIs passed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("jar", type=Path)
    args = parser.parse_args()
    try:
        wheel, jar = args.wheel.resolve(), args.jar.resolve()
        count, example_count, capture_count = inspect(wheel)
        exercise(wheel, jar)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"Package rejected: {error}", file=sys.stderr)
        return 2
    print(f"Verified {count} byte-identical TLA+ model/config files and {example_count} scenarios, {capture_count} capture plans.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
