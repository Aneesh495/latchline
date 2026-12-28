#!/usr/bin/env python3
"""Build and verify an exact, reproducible source/wheel candidate from clean HEAD."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
# Pin the exact maintainer-republished v1.8.0 asset, not the mutable tag.
TLC_SHA256 = "660e7b331afbf57249801377f8352d12d953c838bf94e1dedd6b4c42bc6766c8"
TLC_SHA1 = "125b1b2e65ce3d6568a7a0d4b6305f3b64ecd23b"  # Additional release-note consistency check, not the trust anchor.
TLC_BYTES = 4515185
TLC_REVISION = "52a6ba2d8259ab43c365cc525d4f36e4da2986c9"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_tool(jar):
    """Check the pinned artifact and its source revision before any execution."""
    payload = jar.read_bytes()
    if (len(payload) != TLC_BYTES or hashlib.sha256(payload).hexdigest() != TLC_SHA256
            or hashlib.sha1(payload).hexdigest() != TLC_SHA1):
        raise ValueError("TLC jar does not match the pinned official release")
    # Java manifests fold long values onto space-prefixed continuation lines.
    # Check only the main manifest section and reject duplicate revision fields.
    try:
        with zipfile.ZipFile(jar) as archive:
            lines = archive.read("META-INF/MANIFEST.MF").decode("utf-8").splitlines()
    except (zipfile.BadZipFile, KeyError, UnicodeError) as error:
        raise ValueError("TLC jar manifest is unavailable") from error
    fields = []
    for line in lines:
        if not line:
            break
        if line.startswith(" ") and fields:
            fields[-1] += line[1:]
        else:
            fields.append(line)
    revisions = [line.split(": ", 1)[1] for line in fields
                 if line.startswith("X-Git-Revision: ")]
    if revisions != [TLC_REVISION]:
        raise ValueError("TLC jar manifest does not match the pinned source revision")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def make_archive(commit, target):
    # Explicit zero gzip timestamp and no filename; git supplies tracked modes.
    archive = subprocess.check_output(["git", "archive", "--format=tar",
                                       "--prefix=latchline/", commit], cwd=ROOT)
    target.write_bytes(gzip.compress(archive, mtime=0))


def run(args, directory, env, *, report=None):
    command = [str(arg) for arg in args]
    if report is None:
        subprocess.run(command, cwd=directory, env=env, check=True)
        return
    # Persist the stdout/stderr of the actual detached verification, not
    # a reconstructed or hard-coded summary. Never publish failed checks.
    with report.open("ab") as out:
        result = subprocess.run(command, cwd=directory, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out.write(result.stdout)
        sys.stdout.buffer.write(result.stdout)
        sys.stdout.buffer.flush()
        result.check_returncode()


def build(archive, directory, env):
    directory.mkdir()
    run(["tar", "-xzf", archive, "-C", directory], directory, env)
    source = directory / "latchline"
    out = directory / "wheel"
    run([sys.executable, "-m", "pip", "wheel", "--no-index", "--no-deps",
         "--no-build-isolation", "--wheel-dir", out, "."], source, env)
    wheels = list(out.glob("latchline-*-py3-none-any.whl"))
    if len(wheels) != 1:
        raise ValueError("expected precisely one Latchline wheel")
    return source, wheels[0]


def release(jar, output):
    from importlib.metadata import version

    verify_tool(jar)
    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("release requires a clean tracked and untracked checkout")
    if output.exists() or output.is_symlink():
        raise ValueError("release output directory must not exist")
    if not output.parent.is_dir():
        raise ValueError("release output parent must exist")
    if output.resolve().is_relative_to(ROOT):
        raise ValueError("release output must be outside source checkout")

    commit = git("rev-parse", "HEAD")
    tree = git("rev-parse", commit + "^{tree}")
    epoch = git("show", "-s", "--format=%ct", commit)
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.update(SOURCE_DATE_EPOCH=epoch, PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", PIP_DISABLE_PIP_VERSION_CHECK="1")

    with tempfile.TemporaryDirectory(prefix="latchline-release-", dir=output.parent) as tmp:
        tmp = Path(tmp)
        staging = tmp / "candidate"
        staging.mkdir()
        archive = staging / "latchline-source.tar.gz"
        second = tmp / "second.tar.gz"
        make_archive(commit, archive)
        make_archive(commit, second)
        if digest(archive) != digest(second):
            raise ValueError("source archive reproducibility failure")
        a, first = build(archive, tmp / "a", env)
        _, other = build(second, tmp / "b", env)
        if first.name != other.name or digest(first) != digest(other):
            raise ValueError("wheel reproducibility failure")
        # Verify the actual source archive and wheel, not the working tree.
        report = staging / "verification.txt"
        report.write_text("Archived source verification\n")
        run(["sh", "scripts/check.sh", jar], a, env, report=report)
        with report.open("a") as out:
            out.write("\nInstalled wheel verification\n")
        run([sys.executable, "scripts/check_package.py", first, jar], a, env, report=report)
        shutil.copyfile(first, staging / first.name)
        receipt = {
            "schema": 1, "commit": commit, "tree": tree, "source_date_epoch": int(epoch),
            "tlc_sha256": TLC_SHA256, "tlc_sha1": TLC_SHA1,
            "tlc_bytes": TLC_BYTES, "tlc_revision": TLC_REVISION,
            "toolchain": {"python": sys.version.split()[0], "setuptools": version("setuptools"),
                          "wheel": version("wheel")},
            "checks": {"independent_source_builds": 2, "independent_wheel_builds": 2,
                       "archived_source_check": "passed", "installed_wheel_check": "passed"},
            "artifacts": {p.name: digest(p) for p in sorted(staging.iterdir())},
        }
        (staging / "evidence.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
        (staging / "SHA256SUMS").write_text("".join(
            f"{digest(p)}  {p.name}\n" for p in sorted(staging.iterdir())))
        # Refuse to clobber prior candidate output even if created while testing.
        output.mkdir()
        for path in staging.iterdir():
            with (output / path.name).open("xb") as dest, path.open("rb") as src:
                shutil.copyfileobj(src, dest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jar", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        release(args.jar.resolve(), args.output.absolute())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Release candidate rejected: {error}", file=sys.stderr)
        return 2
    print(f"Verified local release candidate: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
