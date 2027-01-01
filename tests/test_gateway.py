import json
import secrets
import sqlite3
import tempfile
import time
import unittest
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import AsyncMock

import nio

from meshbridge.gateway import Bridge
from meshbridge.settings import Settings
from tests.test_settings import sample


class Routing(unittest.TestCase):
    def test_no_tx_by_default(self):
        self.assertIsNotNone(
            find_spec("meshbridge.gateway"), "No per-installation radio consent fence"
        )
        from meshbridge.gateway import fence

        cfg = Settings(**sample())
        args = dict(
            sender=cfg.owner,
            ts=1000000,
            now=1001,
            decrypted=True,
            kind="m.text",
            relation={},
            text="hi",
            target="C:3",
        )
        self.assertIsNone(fence(cfg, **args))
        self.assertEqual(fence(cfg, **{**args, "target": "control", "text": "!pause"}), "!pause")
        cfg = replace(cfg, allow_tx=True)
        self.assertEqual(fence(cfg, **args), "hi")
        for patch in (
            dict(sender=cfg.bot),
            dict(sender="@wrong:example.org"),
            dict(decrypted=False),
            dict(ts=1),
            dict(ts=2000000),
            dict(kind="m.notice"),
            dict(kind="m.image"),
            dict(relation={"rel_type": "m.replace"}),
            dict(text="!login"),
            dict(target="R:admin"),
            dict(target=""),
        ):
            self.assertIsNone(fence(cfg, **{**args, **patch}))
        self.assertEqual(
            fence(
                cfg,
                **{
                    **args,
                    "text": "> <bot> old\n> old2\n\nreply",
                    "relation": {"m.in_reply_to": {"event_id": "$ab"}},
                },
            ),
            "reply",
        )

    def test_disk(self):
        from meshbridge.storage import Store

        with tempfile.TemporaryDirectory() as dp:
            key = secrets.token_bytes(32)
            st = Store(Path(dp), key)
            self.assertTrue(st.once("$msg"))
            self.assertFalse(st.once("$msg"))
            st.save_inbound("C:2", "sensitive payload")
            st.save_inbound("C:2", "second")
            first = st.outbox()[0]
            self.assertEqual(first[2], "sensitive payload")
            st.db.close()
            other = Store(Path(dp), key)
            self.assertFalse(other.once("$msg"))
            self.assertEqual(first, other.outbox()[0])
            other.delete(first[0])
            self.assertEqual(other.outbox()[0][2], "second")
            other.db.close()
            self.assertNotIn(
                b"sensitive payload",
                b"".join(p.read_bytes() for p in Path(dp).glob("*") if p.is_file()),
            )

    def test_reject_profile_switch(self):
        self.assertIsNotNone(find_spec("meshbridge.gateway"), "No durable identity binding")
        from meshbridge.gateway import Gate, bind
        from meshbridge.storage import Store

        with tempfile.TemporaryDirectory() as dp:
            store = Store(Path(dp), secrets.token_bytes(32))
            self.addCleanup(store.db.close)
            cfg = Settings(**sample())
            bind(store, cfg, "DEVICE")
            bind(store, replace(cfg, allow_tx=True), "DEVICE")
            for field in (
                dict(owner="@other:example.org"),
                dict(radio_sha256=secrets.token_hex(32)),
                dict(marker="other.test"),
                dict(bot="@other:example.org"),
            ):
                with self.assertRaises(Gate):
                    bind(store, replace(cfg, **field), "DEVICE")
            with self.assertRaises(Gate):
                bind(store, cfg, "ANOTHER")


class Delivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg = Settings(**sample(homeserver="https://127.0.0.1", radio_host="127.0.0.1"))
        session = dict(
            user=cfg.bot, device="LAB", token=secrets.token_urlsafe(), store=secrets.token_hex(32)
        )
        self.br = Bridge(root, cfg, session)
        self.addAsyncCleanup(self.br.close)
        self.br.store.set("salt", secrets.token_hex(32))

    async def test_unresolved_dm_does_not_block_channel_or_health(self):
        br = self.br
        peer = b"a" * 32
        fork = peer[:6] + b"b" * 26
        route = "D:" + peer.hex()
        rid = "!channel:example.org"
        br.rooms["C:2"] = {"rid": rid, "bind": "slot"}
        br.store.set("rooms", br.rooms)
        br.store.save_inbound(route, "held DM")
        held = br.store.outbox()
        br.store.set("intent", br.token(route))
        br.client.rooms[rid] = nio.MatrixRoom(rid, br.cfg.bot, encrypted=True)
        br.client.room_create = AsyncMock()
        br.client.room_send = AsyncMock(return_value=nio.RoomSendResponse("$ok", rid))
        br.sync = AsyncMock()
        br.secure = AsyncMock(side_effect=lambda key: key in br.rooms)
        br.radio.live = True
        br.radio.refresh = False
        br.radio.current = br.radio.last_check = time.monotonic()
        br.radio.channels = {2: ("#Test", "slot")}
        br.radio.submit = AsyncMock()
        for roster in ({fork: (1, "Peer")}, {peer: (1, "Peer"), fork: (1, "Other")}):
            br.radio.roster = roster
            br.radio.pending = True
            br.radio.dequeue = AsyncMock(side_effect=[b"\x08\x02" + bytes(6) + b"channel", None])
            br.lastwrite = 0
            await br.tick()
            self.assertEqual(br.store.outbox(), held)
            self.assertEqual(br.store.get("intent"), br.token(route))
            self.assertNotIn(route, br.rooms)
            br.client.room_create.assert_not_awaited()
            br.radio.submit.assert_not_awaited()
            br.client.room_send.assert_awaited_once()
            args = br.client.room_send.await_args.args
            self.assertEqual((args[0], args[2]["body"]), (rid, "channel"))
            br.client.room_send.reset_mock()
            report = (br.dir / "health.json").read_text()
            self.assertEqual(json.loads(report)["queued"], 1)
            self.assertNotIn("held DM", report)

    async def test_new_dm_waits_for_a_different_unresolved_creation(self):
        br = self.br
        intent = br.token("D:" + "a" * 64)
        br.store.set("intent", intent)
        peer = b"c" * 32
        br.radio.live = True
        br.radio.refresh = False
        br.radio.current = br.radio.last_check = time.monotonic()
        br.radio.roster = {peer: (1, "Other")}
        br.radio.dequeue = AsyncMock(
            side_effect=[b"\x07" + peer[:6] + bytes(6) + b"other DM", None]
        )
        br.sync = AsyncMock()
        br.client.room_create = AsyncMock()
        await br.tick()
        self.assertEqual(br.store.get("intent"), intent)
        self.assertEqual(br.store.outbox()[0][1:], ("D:" + peer.hex(), "other DM", False))
        br.client.room_create.assert_not_awaited()

    async def test_only_stored_room_tags_retire_stale_intents(self):
        from meshbridge.gateway import Gate

        br = self.br
        args = ("space", "", "MeshCore", "", "00")
        br.client.room_create = AsyncMock(return_value=nio.RoomCreateResponse("!space:example.org"))
        await br.create(*args)
        pending = br.token("control")
        br.store.set("intent", pending)
        await br.create(*args)
        with self.assertRaises(Gate):
            await br.create("C:1", "slot", "#Test", "", "10")
        self.assertEqual(br.store.get("intent"), pending)

        br.store.set("intent", br.token("space"))
        with self.assertRaises(Gate):
            await br.create("space", "wrong", "MeshCore", "", "00")
        self.assertEqual(br.store.get("intent"), br.token("space"))
        await br.create(*args)
        self.assertIsNone(br.store.get("intent"))
        br.client.room_create.assert_awaited_once()

    async def test_binding_rolls_back_if_intent_clear_fails(self):
        br = self.br
        rid = "!space:example.org"
        args = ("space", "", "MeshCore", "", "00")
        br.client.room_create = AsyncMock(return_value=nio.RoomCreateResponse(rid))
        br.store.db.execute(
            "CREATE TEMP TRIGGER fail_clear BEFORE INSERT ON meta "
            "WHEN NEW.k='intent' AND EXISTS (SELECT 1 FROM meta WHERE k='rooms') "
            "BEGIN SELECT RAISE(ABORT, 'intent clear failed'); END"
        )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "intent clear failed"):
            await br.create(*args)
        self.assertFalse(br.store.db.in_transaction)
        self.assertEqual(br.store.get("intent"), br.token("space"))
        self.assertIsNone(br.store.get("rooms"))
        self.assertNotIn("space", br.rooms)

        br.store.db.execute("DROP TRIGGER fail_clear")
        marker = dict(type=br.cfg.marker, sender=br.cfg.bot, content={"id": br.token("space")})
        br.client.rooms[rid] = nio.MatrixRoom(rid, br.cfg.bot)
        br.client.room_get_state = AsyncMock(return_value=nio.RoomGetStateResponse([marker], rid))
        await br.create(*args)
        br.client.room_create.assert_awaited_once()
        self.assertIsNone(br.store.get("intent"))
        self.assertEqual(br.store.get("rooms"), br.rooms)
        self.assertEqual(br.names.rooms["space"]["rid"], rid)
