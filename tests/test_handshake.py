import asyncio
import hashlib
import unittest
from importlib.util import find_spec

from tests.companion import Service


class Handshake(unittest.IsolatedAsyncioTestCase):
    async def test_exact_device_fields_before_app_start(self):
        from meshbridge.radio import Disconnected, Radio

        rf = Service()
        async with await asyncio.start_server(rf.serve, "127.0.0.1", 0) as listener:
            addr = listener.sockets[0].getsockname()
            for model, version, valid in (
                (b"M7", b"1.19.0", True),
                (b"ThinkNode M7", b"v1.19.0", True),
                (b"Elecrow ThinkNode M7", b"v1.19.0-a1b2c3d", True),
                (b"M7", b"1.19.0-abcdef012345", True),
                (b"ThinkNode M70", b"1.19.0", False),
                (b"not M7", b"1.19.0", False),
                (b"other\0M7", b"1.19.0", False),
                (b"M7", b"1.19.0-rc1", False),
                (b"M7", b"11.19.0", False),
                (b"M7", b"1.19.00", False),
                (b"M7", b"2.0\0v1.19.0", False),
                (b"M7", b"v1.19.0-abc123", False),
                (b"M7", b"v1.19.0-123456789abc", False),  # no room for a NUL
            ):
                with self.subTest(model=model, version=version):
                    rf.model, rf.version = model, version
                    rf.flags.clear()
                    link = Radio(addr, hashlib.sha256(rf.selfid).hexdigest())
                    try:
                        if valid:
                            await link.connect()
                            self.assertTrue(link.live)
                        else:
                            with self.assertRaises(Disconnected):
                                await link.connect()
                            self.assertEqual(rf.flags, [22])
                    finally:
                        link.close()
            self.assertFalse(rf.tx)

    async def test_pins_before_dequeue(self):
        self.assertIsNotNone(
            find_spec("meshbridge.radio"), "Missing configurable companion transport"
        )
        from meshbridge.radio import Disconnected, Radio

        rf = Service()
        async with await asyncio.start_server(rf.serve, "127.0.0.1", 0) as listener:
            addr = listener.sockets[0].getsockname()
            pin = hashlib.sha256(rf.selfid).hexdigest()
            for identity, name in [(pin, "Someone else"), ("0" * 64, "Pilot")]:
                link = Radio(addr, identity, name)
                with self.assertRaises(Disconnected):
                    await link.connect()
                link.close()
                self.assertEqual(rf.flags[-2:], [22, 1])
            link = Radio(addr, pin, "Pilot")
            await link.connect()
            self.assertTrue(link.live)
            self.assertEqual(set(link.channels), {2})
            self.assertFalse(rf.tx)
            self.assertNotIn(10, rf.flags)
            link.close()
