import secrets
import tempfile
import unittest
from pathlib import Path

from meshbridge import senders as v
from meshbridge.settings import Settings
from meshbridge.storage import Store
from tests.test_settings import sample

cfg = Settings(**sample(virtual_senders=True))


class Names(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root, b"T" * 32)
        self.store.set("salt", secrets.token_hex(32))
        self.rooms = {
            "C:0": {"rid": "!abc:example.org"},
            "C:1": {"rid": "!xyz:example.org"},
            "control": {"rid": "!ctl:example.org"},
        }
        self.book = v.Book(self.store, self.rooms, cfg)
        self.tx = "m7" + "b" * 36

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def test_binding_and_members(self):
        b = self.book
        old = b.choose(self.tx, "C:0", "Aktiv: A: B", False)
        self.assertEqual(old.body, "A: B")
        self.assertEqual(b.ids("C:0"), {old.mxid})
        self.assertFalse(b.ids("C:1"))
        self.assertFalse(b.ids("control"))
        self.assertFalse(b.ids("D:abcd"))
        both = {cfg.bot, cfg.owner}
        self.assertTrue(b.safe("C:0", both))
        self.assertTrue(b.safe("C:0", both | {old.mxid}))
        self.assertFalse(b.safe("C:1", both | {old.mxid}))
        self.assertFalse(b.safe("C:0", both | {"@mcrf_" + "a" * 40 + ":example.org"}))
        self.assertFalse(b.safe("C:0", {cfg.bot, old.mxid}))
        self.assertFalse(b.safe("C:0", both, {"@stranger:example.org"}))
        self.assertFalse(b.safe("control", both | {old.mxid}))
        self.assertFalse(b.safe("C:0", both | {old.mxid}, {old.mxid}))
        b2 = v.Book(self.store, self.rooms, cfg)
        self.assertEqual(b2.choose(self.tx, "C:0", "Aktiv: A: B", False), old)
        self.assertEqual(b2.ids("C:0"), {old.mxid})
        self.assertRaises(ValueError, b2.choose, self.tx, "C:1", "Aktiv: A: B", False)
        b2.done(self.tx)
        self.assertFalse(b2.bound(self.tx))
        self.assertIn(old.mxid, b2.ids("C:0"))
        for key in ("control", "space", "D:abcd"):
            self.assertIsNone(b2.choose("m7" + secrets.token_hex(18), key, "Aktiv: A: B", False))
        self.assertIsNone(b2.choose("m7" + secrets.token_hex(18), "C:0", "Aktiv: A: B", True))
        self.assertIsNone(b2.choose("m7" + secrets.token_hex(18), "C:0", "unklar", False))

    def test_rate_limit_binds(self):
        b = self.book
        tags = []
        for n in range(v.RATE):
            t = "m7" + secrets.token_hex(18)
            p = b.choose(t, "C:0", "Person" + str(n) + ": Text", False)
            self.assertIsNotNone(p)
            b.done(t)
            tags.append(p.mxid)
        self.assertIsNone(b.choose(self.tx, "C:0", "Neu: Nachricht", False))
        self.assertTrue(b.bound(self.tx))
        self.assertNotIn("Neu", str(b.ids("C:0")))
        self.assertEqual(
            b.choose("m7" + secrets.token_hex(18), "C:0", "Person0: Test", False).mxid, tags[0]
        )
        self.assertEqual(len(tags), len(set(tags)))

    def test_identity_validation(self):
        self.assertTrue(cfg.ghost("@mcrf_" + "b" * 40 + ":example.org"))
        for user in [
            cfg.owner,
            cfg.bot,
            "@mcrf_" + "b" * 40 + ":outside",
            "@mcrf_123:example.org",
            "@mcrf_" + "b" * 40 + ":example.orgx",
        ]:
            self.assertFalse(cfg.ghost(user))
        self.assertFalse(cfg.ghost("@mcrf_" + "b" * 40 + ":exampleXorg"))

    def test_history_free(self):
        self.book.choose(self.tx, "C:0", "SecretLabel: Nachricht", False)
        self.assertNotIn(b"SecretLabel", (self.root / "m7.db").read_bytes())


if __name__ == "__main__":
    unittest.main()
