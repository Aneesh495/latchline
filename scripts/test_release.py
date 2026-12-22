#!/usr/bin/env python3
"""Boundary tests for the clean-HEAD release builder (no tool downloads)."""
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import release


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
        with patch.object(release, "TLC_SHA256", release.digest(self.jar)):
            with self.assertRaisesRegex(ValueError, "clean .* checkout"):
                release.release(self.jar, self.output)
        self.assertFalse(self.output.exists())

    def test_reject_existing_candidate_without_modifying(self):
        self.output.mkdir()
        sentinel = self.output / "existing"
        sentinel.write_bytes(b"keep")
        with patch.object(release, "TLC_SHA256", release.digest(self.jar)):
            with self.assertRaisesRegex(ValueError, "must not exist"):
                release.release(self.jar, self.output)
        self.assertEqual(sentinel.read_bytes(), b"keep")

    def test_reject_output_inside_source(self):
        with patch.object(release, "TLC_SHA256", release.digest(self.jar)):
            with self.assertRaisesRegex(ValueError, "outside source checkout"):
                release.release(self.jar, self.root / "candidate")
        self.assertFalse((self.root / "candidate").exists())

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
