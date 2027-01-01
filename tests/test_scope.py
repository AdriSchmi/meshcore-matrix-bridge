import secrets
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from meshbridge.settings import Settings
from tests.test_settings import sample


class Scope(unittest.TestCase):
    def test_no_virtual_user_without_opt_in(self):
        self.assertIsNotNone(
            find_spec("meshbridge.senders"), "Missing optional scoped registration"
        )
        from meshbridge.senders import Book
        from meshbridge.storage import Store

        with tempfile.TemporaryDirectory() as dp:
            store = Store(Path(dp), secrets.token_bytes(32))
            self.addCleanup(store.db.close)
            store.set("salt", secrets.token_hex(32))
            rooms = {"C:1": {"rid": "!one:example.org"}}
            cfg = Settings(**sample())
            b = Book(store, rooms, cfg)
            self.assertIsNone(b.choose("tx", "C:1", "Alpha: good", False))
            self.assertFalse(b.users)
            store.save_inbound("C:1", "Alpha: good")
            tx = store.outbox()[0][0]
            b = Book(store, rooms, Settings(**sample(virtual_senders=True)))
            self.assertTrue(b.choose(tx, "C:1", "Alpha: good", False))
            self.assertRaises(ValueError, Book, store, rooms, cfg)

    def test_encrypted_only(self):
        self.assertIsNotNone(find_spec("meshbridge.senders"), "Scoped transport missing")
        from meshbridge.senders import valid_query

        prefix = "/_matrix/client/v3/"
        self.assertTrue(valid_query("GET", prefix + "account/whoami"))
        self.assertTrue(valid_query("PUT", prefix + "rooms/room/send/m.room.encrypted/x"))
        for method, endpoint in [
            ("GET", "sync"),
            ("GET", "account/whoami?other=true"),
            ("PUT", "rooms/room/send/m.room.message/x"),
            ("PUT", "rooms/room/send/m.room.encrypted/x?bad"),
            ("GET", "rooms/room/messages"),
            ("PUT", "profile/uid/displayname"),
        ]:
            self.assertFalse(valid_query(method, prefix + endpoint))
