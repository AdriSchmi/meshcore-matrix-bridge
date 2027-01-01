import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


class Cli(unittest.TestCase):
    def test_cli_no_credentials(self):
        x = subprocess.run(
            [sys.executable, "-EB", "-m", "meshbridge", "--version"],
            capture_output=True,
            timeout=12,
        )
        self.assertEqual(x.returncode, 0, "No working CLI")
        self.assertIn(b"meshcore-matrix-bridge", x.stdout)

    def test_health_is_fresh_and_not_a_radio_probe(self):
        self.assertTrue(Path("meshbridge/__main__.py").is_file(), "No health check")
        from meshbridge.__main__ import healthy

        with tempfile.TemporaryDirectory() as dp:
            p = Path(dp)
            self.assertFalse(healthy(p))
            now = int(time.time())
            ok = dict(at=now, sync=now, ready=True, paired=True, paused=False, radio_failure=False)
            for patch, want in (
                ({}, True),
                ({"sync": now - 100}, False),
                ({"paired": False}, False),
                ({"paired": False, "paused": True}, True),
                ({"radio_failure": True}, False),
                ({"ready": False}, False),
            ):
                (p / "health.json").write_text(json.dumps({**ok, **patch}))
                self.assertEqual(healthy(p), want)
