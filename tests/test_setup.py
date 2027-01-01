import json
import re
import secrets
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from meshbridge.settings import Settings, load
from tests.test_settings import sample


class Provision(unittest.TestCase):
    def test_no_overwrite_and_scoped_senders(self):
        self.assertIsNotNone(find_spec("meshbridge.setup"), "Missing safe offline initializer")
        from meshbridge.setup import provision

        for mode in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                cfg = Settings(**sample(virtual_senders=mode))
                base = Path(tmp) / "runtime"
                token = secrets.token_urlsafe(34)
                provision(base, cfg, "RADIO", token)
                cfg2, session = load(base / "config")
                self.assertEqual(cfg, cfg2)
                self.assertEqual(token, session["token"])
                self.assertTrue((base / "state/live").is_dir())
                self.assertNotIn(token, (base / "config/config.json").read_text())
                self.assertEqual((base / "synapse/registration.yaml").exists(), mode)
                if mode:
                    reg = json.loads((base / "synapse/registration.yaml").read_text())
                    pat = reg["namespaces"]["users"][0]["regex"]
                    self.assertEqual(reg["as_token"], session["rf_service"])
                    self.assertNotEqual(reg["as_token"], reg["hs_token"])
                    self.assertNotIn(reg["hs_token"], str(session))
                    self.assertIsNone(reg["url"])
                    self.assertTrue(reg["io.element.msc4190"])
                    self.assertTrue(re.fullmatch(pat, "@mcrf_" + "1" * 40 + ":example.org"))
                    for uid in (cfg.owner, cfg.bot, "@mcrf_" + "1" * 40 + ":exampleXorg"):
                        self.assertFalse(re.fullmatch(pat, uid))
                with self.assertRaises(FileExistsError):
                    provision(base, cfg, "OTHER", secrets.token_urlsafe(34))
                self.assertEqual(load(base / "config")[1], session)
