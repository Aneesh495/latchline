"""Build a read-only gallery from the original bundled local authority experiments."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
JAR = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2]).resolve()
REV = sys.argv[3]
EXAMPLES = ROOT / "scripts/latchline/capture_examples"
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "scripts")}
IDS = ["stale-worker", "competing-claims", "independent-jobs"]


def run(module, *args):
    p = subprocess.run([sys.executable, "-m", module, *map(str, args)],
                       env=ENV, cwd=ROOT, capture_output=True, timeout=120, check=True)
    return p.stdout


def receipt(raw):
    return {"raw": raw.decode("utf-8"), "sha256": hashlib.sha256(raw).hexdigest(),
            "data": json.loads(raw)}


def capture(key, tmp):
    path = EXAMPLES / (key + ".json")
    history = tmp / (key + "-history.json")
    trace = tmp / (key + "-trace.json")
    run("latchline.capture", path, history)
    native = receipt(history.read_bytes())
    proof = receipt(run("latchline.history", history, "--plan", path, "--explain",
                        "--tlc-jar", JAR, "--trace-output", trace))
    replay = receipt(run("latchline.history", history, "--plan", path, "--explain",
                         "--trace-input", trace))
    assert proof["data"]["tlc_certified"] is True and replay["data"]["trace_replayed"] is True
    assert proof["data"]["serial_order"] == replay["data"]["serial_order"]
    assert proof["data"]["explanation"] == replay["data"]["explanation"]
    steps = proof["data"]["explanation"]["steps"]
    assert len(steps) == len(native["data"]["operations"])
    assert steps[0]["before"] == native["data"]["initial"]
    assert steps[-1]["after"] == native["data"]["final"]
    if key == "stale-worker":
        assert [s["reason"] for s in steps if s["outcome"] == "rejected"] == ["owner", "token"]
        assert steps[-1]["outcome"] == "applied-no-change"
    elif key == "competing-claims":
        assert sum(s["outcome"] == "rejected" for s in steps) == 1
    elif key == "independent-jobs":
        assert not any(s["outcome"] == "rejected" for s in steps)
    return {"key": key, "plan": receipt(path.read_bytes()), "history": native,
            "proof": proof, "trace": receipt(trace.read_bytes()), "replay": replay}


def main():
    assert hashlib.sha256(JAR.read_bytes()).hexdigest() == (
        "660e7b331afbf57249801377f8352d12d953c838bf94e1dedd6b4c42bc6766c8")
    with tempfile.TemporaryDirectory() as tmp:
        cases = [capture(key, Path(tmp)) for key in IDS]
    OUT.mkdir(parents=True, exist_ok=True)
    for name in ["index.html", "style.css", "app.js"]:
        (OUT / name).write_bytes((ROOT / "web/gallery" / name).read_bytes())
    (OUT / "evidence.json").write_text(json.dumps({"revision": REV, "cases": cases}) + "\n")
    print("Original installed-model authority capture, pinned TLC certification and independent offline replay: three synthetic fixtures, exact native receipts.")


if __name__ == "__main__":
    main()
