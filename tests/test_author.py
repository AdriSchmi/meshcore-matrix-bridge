import secrets
import unittest
from importlib.util import find_spec

from meshbridge.settings import Settings
from tests.test_settings import sample


class Names(unittest.TestCase):
    def test_binding_and_reserved(self):
        self.assertIsNotNone(
            find_spec("meshbridge.radio_author"),
            "Untrusted nicknames need local owner and server scope",
        )
        from meshbridge.radio_author import parse

        cfg = Settings(**sample(radio_name="Airship"))
        salt = secrets.token_bytes(32)

        def get(msg, key="C:1", notice=False, rid="!one:example.org"):
            return parse(key, rid, msg, notice, salt, cfg)

        x = get("North: @[A] copy: thanks")
        self.assertEqual(x.body, "@[A] copy: thanks")
        self.assertTrue(cfg.ghost(x.mxid))
        self.assertEqual(x.mxid, get("North: echo").mxid)
        for y in (
            get("North: echo", key="C:2"),
            get("North: echo", rid="!two:example.org"),
            get("West: echo"),
        ):
            self.assertNotEqual(x.mxid, y.mxid)
        for bad in (
            "",
            ": Text",
            "  : Text",
            "a",
            " Name: Text",
            "A: ",
            "A: \x00",
            "\u202eK: Text",
            "@owner:localhost: Test",
            "@room: Text",
            "A\nB: Text",
            "N" * 34 + ": no",
            "MeshCore · M7: ctrl",
            "Pilot: ctrl",
            "ＰＩＬＯＴ: ctrl",
            "Relay: ctrl",
            "Airship: ctrl",
            "\u200bPilot: ctrl",
            "Key: \n",
            "https://bad: thing",
        ):
            self.assertIsNone(get(bad))
        for key in ("control", "space", "D:" + "a" * 64, "C:44"):
            self.assertIsNone(get("North: Hello", key=key))
        self.assertIsNone(get("North: Hello", notice=True))
        with self.assertRaises(ValueError):
            get("North: echo", rid="!two:other.example.org")
