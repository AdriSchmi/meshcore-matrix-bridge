"""Loopback test peer. It never opens a radio connection."""

import asyncio as a
import time


class Service:
    def __init__(self):
        self.rx = []
        self.tx = []
        self.reads = 0
        self.ports = set()
        self.peer = bytes(range(32))
        self.flags = []
        self.selfid = b"x" * 32
        self.model = b"M7"
        self.version = b"1.19.0"

    async def serve(self, rd, wr):
        self.ports.add(wr)

        async def put(msg):
            wr.write(b">" + len(msg).to_bytes(2, "little") + msg)
            await wr.drain()

        try:
            while True:
                header = await rd.readexactly(3)
                assert header[0] == 60
                packet = await rd.readexactly(int.from_bytes(header[1:], "little"))
                op = packet[0]
                self.flags.append(op)
                if op == 22:
                    await put(
                        bytes([13, 14, 175, 40])
                        + bytes(16)
                        + self.model.ljust(40, b"\0")
                        + self.version.ljust(20, b"\0")
                    )
                elif op == 1:
                    await put(bytes([5, 1, 1, 1]) + self.selfid + bytes(22) + b"Pilot")
                elif op == 5:
                    await put(bytes([9]) + int(time.time()).to_bytes(4, "little"))
                elif op == 31:
                    n = packet[1]
                    await put(
                        bytes([18, n])
                        + ((b"#Lokal".ljust(32, b"\x00") + b"p" * 16) if n == 2 else bytes(48))
                    )
                elif op == 4:
                    await put(b"\x02\x01\0\0\0")
                    await put(
                        bytes([3])
                        + self.peer
                        + b"\x01"
                        + bytes(66)
                        + b"Labchat".ljust(32, b"\0")
                        + bytes(16)
                    )
                    await put(b"\x04" + bytes(4))
                elif op == 10:
                    self.reads += 1
                    await put(self.rx.pop(0) if self.rx else b"\x0a")
                elif op in (2, 3):
                    self.tx.append(packet)
                    await put(b"\x00" if op == 3 else b"\x06" + bytes(9))
                else:
                    raise AssertionError()
        except (a.IncompleteReadError, ConnectionError):
            pass
        finally:
            wr.close()
            self.ports.discard(wr)
