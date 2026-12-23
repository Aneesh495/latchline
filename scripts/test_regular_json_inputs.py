"""CLI document inputs must not block on named pipes or accept special files."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from latchline.scenario import example, load

ROOT = Path(__file__).resolve().parent


class RegularJsonInputs(unittest.TestCase):
    def test_regular_file_and_symlink_remain_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scenario.json"
            doc = example("recovered-pair")
            path.write_text(json.dumps(doc))
            alias = path.with_name("alias.json")
            alias.symlink_to(path)
            self.assertEqual(load(path), doc)
            self.assertEqual(load(alias), doc)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX named pipes unavailable")
    def test_cli_rejects_fifo_without_writer_or_partial_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            os.mkfifo(path)
            alias = path.with_name("alias.json")
            alias.symlink_to(path)
            for target in (path, alias):
                for module, args in (("scenario", ["run", str(target)]),
                                     ("history", [str(target)]),
                                     ("capture", ["--validate-plan", str(target)])):
                    with self.subTest(target=target.name, module=module):
                        proc = subprocess.run(
                            [sys.executable, "-m", "latchline." + module, *args],
                            cwd=tmp, env=dict(os.environ, PYTHONPATH=str(ROOT)),
                            capture_output=True, text=True, timeout=1.5)
                        self.assertEqual(proc.returncode, 2, proc.stderr)
                        self.assertIn("regular file", proc.stderr)
                        self.assertFalse(proc.stdout)

    def test_directory_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "regular file"):
                load(Path(tmp))
