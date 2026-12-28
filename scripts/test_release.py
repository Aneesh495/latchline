#!/usr/bin/env python3
"""Boundary tests for the clean-HEAD release builder (no tool downloads)."""
from pathlib import Path
import hashlib
import zipfile
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import release
import verify_candidate
import json


class ToolchainPin(unittest.TestCase):
    def test_release_guard_ci_and_documentation_agree(self):
        # The official release digest is deliberately fixed, not discovered at runtime.
        root = Path(release.__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/verify.yml").read_text()
        readme = (root / "README.md").read_text()
        self.assertIn("'" + release.TLC_SHA256 + "'", workflow)
        self.assertIn("`" + release.TLC_SHA256 + "`", readme)
        self.assertRegex(release.TLC_SHA256, r"^[0-9a-f]{64}$")
        self.assertIn("`" + release.TLC_REVISION + "`", readme)
        self.assertIn("`" + release.TLC_SHA1 + "`", readme)
        self.assertIn("release.verify_tool", workflow)

    def test_tool_manifest_binds_fixed_artifact_to_source_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            jar = Path(folder) / "fixture.jar"
            def write_manifest(revision, duplicate=False):
                # A harmless ZIP fixture: no code is loaded or executed.
                manifest = "Manifest-Version: 1.0\r\nX-Git-Revision: " + revision[:20] + "\r\n " + revision[20:] + "\r\n"
                if duplicate:
                    manifest += "X-Git-Revision: " + revision + "\r\n"
                with zipfile.ZipFile(jar, "w") as archive:
                    archive.writestr("META-INF/MANIFEST.MF", manifest + "\r\n")
            def check(revision, duplicate=False):
                write_manifest(revision, duplicate)
                payload = jar.read_bytes()
                with patch.multiple(release, TLC_BYTES=len(payload),
                                    TLC_SHA256=hashlib.sha256(payload).hexdigest(),
                                    TLC_SHA1=hashlib.sha1(payload).hexdigest()):
                    release.verify_tool(jar)
            check(release.TLC_REVISION)
            with self.assertRaisesRegex(ValueError, "pinned source revision"):
                check("0" * 40)
            with self.assertRaisesRegex(ValueError, "pinned source revision"):
                check(release.TLC_REVISION, True)
            # Unpinned payload is rejected before ZIP parsing or any execution.
            with self.assertRaisesRegex(ValueError, "pinned official release"):
                release.verify_tool(jar)


class ReleaseBoundaries(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.root = self.directory / "repo"
        self.root.mkdir()
        self.patch = patch.object(release, "ROOT", self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.git("init", "-q")
        script = self.root / "runner"
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        self.git("add", "runner")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@localhost",
                 "commit", "-qm", "fixture")
        self.jar = self.directory / "fixture.jar"
        self.jar.write_bytes(b"not a TLC executable; guard fixture only")
        self.output = self.directory / "candidate"

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True,
                       stdout=subprocess.DEVNULL)

    def test_reject_wrong_tool_digest_before_output(self):
        with self.assertRaisesRegex(ValueError, "pinned official release"):
            release.release(self.jar, self.output)
        self.assertFalse(self.output.exists())

    def test_reject_dirty_source(self):
        (self.root / "untracked").write_text("new")
        with patch.object(release, "verify_tool"):
            with self.assertRaisesRegex(ValueError, "clean .* checkout"):
                release.release(self.jar, self.output)
        self.assertFalse(self.output.exists())

    def test_reject_existing_candidate_without_modifying(self):
        self.output.mkdir()
        sentinel = self.output / "existing"
        sentinel.write_bytes(b"keep")
        with patch.object(release, "verify_tool"):
            with self.assertRaisesRegex(ValueError, "must not exist"):
                release.release(self.jar, self.output)
        self.assertEqual(sentinel.read_bytes(), b"keep")

    def test_reject_output_inside_source(self):
        with patch.object(release, "verify_tool"):
            with self.assertRaisesRegex(ValueError, "outside source checkout"):
                release.release(self.jar, self.root / "candidate")
        self.assertFalse((self.root / "candidate").exists())

    def test_verification_report_keeps_actual_output_and_failure_status(self):
        import os
        report = self.directory / "verification.txt"
        with self.assertRaises(subprocess.CalledProcessError):
            release.run([sys.executable, "-c",
                         "import sys; print('actual failure', file=sys.stderr); sys.exit(7)"],
                        self.root, os.environ.copy(), report=report)
        self.assertIn(b"actual failure", report.read_bytes())

    def candidate(self):
        self.output.mkdir()
        commit = release.git("rev-parse", "HEAD")
        tree = release.git("rev-parse", "HEAD^{tree}")
        release.make_archive(commit, self.output / "latchline-source.tar.gz")
        (self.output / "latchline-0.2.0-py3-none-any.whl").write_bytes(b"fixture wheel")
        (self.output / "verification.txt").write_text("fixture report")
        self.refresh_receipt(commit, tree)
        return commit, tree

    def refresh_receipt(self, commit, tree):
        receipt = {"schema": 1, "commit": commit, "tree": tree,
                   "checks": {"archived_source_check": "passed", "installed_wheel_check": "passed",
                              "independent_source_builds": 2, "independent_wheel_builds": 2},
                   "artifacts": {p.name: release.digest(p) for p in self.output.iterdir()
                                 if p.name not in ("SHA256SUMS", "evidence.json")}}
        (self.output / "evidence.json").write_text(json.dumps(receipt))
        (self.output / "SHA256SUMS").write_text("".join(
            f"{release.digest(p)}  {p.name}\n" for p in sorted(self.output.iterdir())
            if p.name != "SHA256SUMS"))

    def test_candidate_verifier_matches_git_tree_and_rejects_checksum_drift(self):
        commit, tree = self.candidate()
        verify_candidate.verify(self.output, commit, tree)
        (self.output / "verification.txt").write_text("changed")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            verify_candidate.verify(self.output, commit, tree)

    def test_candidate_verifier_rejects_rehashed_altered_source(self):
        commit, tree = self.candidate()
        runner = self.root / "runner"
        runner.chmod(0o644)
        self.git("add", "runner")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@localhost",
                 "commit", "-qm", "mode change")
        release.make_archive(release.git("rev-parse", "HEAD"),
                             self.output / "latchline-source.tar.gz")
        self.refresh_receipt(commit, tree)
        with self.assertRaisesRegex(ValueError, "archive tree differs"):
            verify_candidate.verify(self.output, commit, tree)

    def test_candidate_verifier_rejects_wrong_expected_identity_and_extra_file(self):
        commit, tree = self.candidate()
        with self.assertRaisesRegex(ValueError, "unexpected candidate commit"):
            verify_candidate.verify(self.output, "0" * 40, tree)
        (self.output / "extra").write_text("unlisted")
        with self.assertRaisesRegex(ValueError, "directory differs"):
            verify_candidate.verify(self.output, commit, tree)

    def test_archive_reproducibility_and_git_mode(self):
        commit = release.git("rev-parse", "HEAD")
        first, second = (self.directory / name for name in ("a.tar.gz", "b.tar.gz"))
        release.make_archive(commit, first)
        # Untracked data must not be included in a committed source archive.
        (self.root / "untracked").write_text("secret fixture")
        release.make_archive(commit, second)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with tarfile.open(first, "r:gz") as tar:
            self.assertEqual(set(tar.getnames()), {"latchline", "latchline/runner"})
            executable = tar.getmember("latchline/runner")
            self.assertTrue(executable.mode & 0o111)
            self.assertEqual(tar.extractfile(executable).read(), b"#!/bin/sh\nexit 0\n")


if __name__ == "__main__":
    unittest.main()
