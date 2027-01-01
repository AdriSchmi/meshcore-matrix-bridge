import asyncio as a
import unittest

from meshbridge import radio as rf


class PacketCheck(unittest.IsolatedAsyncioTestCase):
    async def test_binary_then_text(self):
        class W:
            def __init__(self):
                self.f = []

            def write(self, msg):
                self.f.append(msg)

            def is_closing(self):
                return False

            async def drain(self):
                pass

        link = rf.Radio(("localhost", 5000), "0" * 64)
        link.writer = W()
        link.reader = a.StreamReader()
        link.live = True
        for v in [
            bytes([27, 0, 0, 0, 1, 0, 1, 2, 2, 42, 42]),
            bytes([17, 0, 0, 0, 1, 0, 0, 10, 0, 0, 0]) + b"text",
            bytes([10]),
        ]:
            link.reader.feed_data(b">" + len(v).to_bytes(2, "little") + v)
        data = await link.dequeue()
        self.assertEqual(data[0], 27)
        self.assertIsNone(rf.parse(data))
        self.assertTrue(link.pending)
        self.assertEqual(rf.parse(await link.dequeue()), ("C", 1, 10, "text"))
        self.assertIsNone(await link.dequeue())
        self.assertEqual(link.writer.f, [b"<\x01\0\x0a"] * 3)


if __name__ == "__main__":
    unittest.main()
