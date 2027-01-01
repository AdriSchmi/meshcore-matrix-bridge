import json
import secrets
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path


def sample(**changes):
    obj = dict(
        homeserver="https://chat.example.org",
        owner="@pilot:example.org",
        bot="@relay:example.org",
        radio_host="companion.home.arpa",
        radio_sha256=secrets.token_hex(32),
    )
    return {**obj, **changes}


class SettingsTests(unittest.TestCase):
    def test_isolated_owner(self):
        self.assertIsNotNone(find_spec("meshbridge.settings"), "Portable settings are missing")
        from meshbridge.settings import Settings

        cfg = Settings(**sample())
        self.assertEqual(cfg.domain, "example.org")
        self.assertFalse(cfg.allow_tx)
        self.assertFalse(cfg.virtual_senders)
        self.assertEqual(cfg.radio_port, 5000)
        for change in (
            dict(bot="@pilot:example.org"),
            dict(owner="@pilot:remote.test"),
            dict(owner="@mcrf_bridge:example.org"),
            dict(bot="@mcrf_" + ("a" * 40) + ":example.org"),
            dict(radio_sha256=""),
            dict(radio_host="radio/name"),
            dict(radio_port=0),
            dict(homeserver="https://guest:x@chat.example.org"),
            dict(homeserver="https://chat.example.org?bad"),
            dict(homeserver="http://server"),
            dict(allow_tx="false"),
            dict(marker="m.room.message"),
        ):
            with self.subTest(field=next(iter(change))), self.assertRaises(ValueError):
                Settings(**sample(**change))

    def test_no_lax_or_linked_credentials(self):
        self.assertIsNotNone(find_spec("meshbridge.settings"), "Credential validation is missing")
        from meshbridge.settings import load

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            cfg = sample()
            s = path / "service.json"
            (path / "config.json").write_text(json.dumps(cfg))
            (path / "config.json").chmod(0o600)
            token = secrets.token_urlsafe(32)
            s.write_text(
                json.dumps(
                    dict(user=cfg["bot"], device="RADIO", store=secrets.token_hex(32), token=token)
                )
            )
            s.chmod(0o644)
            with self.assertRaises(PermissionError):
                load(path)
            s.chmod(0o600)
            settings, credentials = load(path)
            self.assertNotIn(token, repr(settings))
            self.assertEqual(credentials["token"], token)
            s.rename(path / "elsewhere")
            s.symlink_to(path / "elsewhere")
            with self.assertRaises(PermissionError):
                load(path)
