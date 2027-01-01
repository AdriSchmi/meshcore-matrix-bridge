"""Synthetic wire format. No M7 or other real radio involved."""

import struct
import unittest

from meshbridge import radio as r


class Protocol(unittest.TestCase):
    def test_no_truncate_or_impersonate(self):
        self.assertEqual(r.cmd("C:4", b"\x04", 100, "Hallo"), b"\x03\x00\x04d\0\0\0Hallo")
        self.assertEqual(
            r.cmd("D:" + b"123456".hex() + "0" * 52, b"123456", 100, "hey"),
            b"\x02\0\0d\0\0\x00123456hey",
        )
        for txt in ("", "   ", "x\x00", "ü" * 81, "\u202eabcd", "f\nsecret"):
            with self.assertRaises(ValueError):
                r.cmd("C:4", b"\x04", 100, txt)
        for dest in ["R:1", "admin", "C:5", "C:4 "]:
            with self.assertRaises(ValueError):
                r.cmd(dest, b"\x04", 100, "ok")

    def test_parse(self):
        word = struct.pack("<I", 95)
        self.assertEqual(
            r.parse(b"\x11abc\x03\x00\x00" + word + b"X: Hallo"), ("C", 3, 95, "X: Hallo")
        )
        self.assertEqual(
            r.parse(b"\x07abcdef\xff\0" + word + b"Hallo"), ("D", b"abcdef", 95, "Hallo")
        )
        self.assertEqual(
            r.parse(b"\x10abcabcdef\xff\x01" + word + b"private administrative reply"), None
        )
        self.assertIsNone(r.parse(b"\x10"))
        self.assertIsNone(r.parse(b"\x0a"))

    def test_allowlist(self):
        for bad in (
            b"\x1arequest",
            b"\x42set",
            b"\x02\x03\x00xxxxabcdefcmd",
            b"\x03\x01\x00xxxxa",
            b"\x13reboot",
            b"\x1f\xff",
            b"\x0a\x01",
        ):
            with self.assertRaises(ValueError):
                r.frame(bad)
        self.assertEqual(r.frame(b"\x16\x0e"), b"<\x02\0\x16\x0e")

    def test_unambiguous_peer(self):
        key = b"123456" + b"1" * 26
        fork = b"123456" + b"2" * 26
        self.assertEqual(r.resolve({key: (1, "foo")}, key[:6]), key)
        for people in (
            {key: (1, "foo"), fork: (2, "repeater")},
            {key: (2, "foo")},
            {},
            {key: (3, "room")},
        ):
            self.assertIsNone(r.resolve(people, key[:6]))

    def test_slot_binding(self):
        a = b"\x12\x01" + b"#test".ljust(32, b"\0") + b"1" * 16
        self.assertNotEqual(r.channel(a)[1], r.channel(a[:34] + b"2" * 16)[1])
        self.assertEqual(r.channel(a)[0], "#test")
        self.assertIsNone(r.channel(b"\x12" + bytes(49)))


if __name__ == "__main__":
    unittest.main()
