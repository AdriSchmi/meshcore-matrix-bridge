"""M7 companion v1.19.0 protocol subset. No config, key exports, CLI, admin, login, telemetry writes or adverts."""

import asyncio as aio
import hashlib
import hmac
import re
import struct
import time
import unicodedata

START = b"\x01" + bytes(7) + b"Matrix-M7"
SLOTS = 40
MODELS = (b"Elecrow ThinkNode M7", b"ThinkNode M7", b"M7")


class Disconnected(RuntimeError):
    pass


class Refused(ValueError):
    pass


def clean(text):
    return bool(text.strip()) and not any(
        unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp")
        or unicodedata.bidirectional(c)
        in ("LRE", "LRO", "RLE", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI")
        for c in text
    )


def frame(msg):
    ok = msg in (START, b"\x16\x0e", b"\x04", b"\x05", b"\x0a") or (
        len(msg) == 2 and msg[0] == 31 and msg[1] < SLOTS
    )
    if msg[:1] == b"\x02":
        ok = 14 <= len(msg) <= 173 and msg[1:3] == b"\0\0" and clean(msg[13:].decode())
    if msg[:1] == b"\x03":
        ok = 8 <= len(msg) <= 159 and not msg[1] and msg[2] < SLOTS and clean(msg[7:].decode())
    if not ok:
        raise Refused()
    return b"<" + struct.pack("<H", len(msg)) + msg


def cmd(target, address, stamp, text):
    if not clean(text):
        raise Refused()
    data = text.encode()
    ts = struct.pack("<I", stamp)
    if (
        len(address) == 1
        and target == "C:" + str(address[0])
        and address[0] < SLOTS
        and len(data) <= 152
    ):
        return b"\x03\x00" + address + ts + data
    if (
        len(address) == 6
        and target.startswith("D:" + address.hex())
        and len(target) == 66
        and len(data) <= 160
    ):
        return b"\x02\0\0" + ts + address + data
    raise Refused()


def resolve(roster, prefix):
    keys = [x for x in roster if x[:6] == prefix]
    if len(keys) == 1 and roster[keys[0]][0] == 1:
        return keys[0]
    return None


def label(raw):
    v = raw.split(b"\x00")[0].decode("utf8", "replace").strip()
    return v if clean(v) else ""


def device_field(raw):
    value, nul, _ = raw.partition(b"\0")
    if not nul:
        raise Disconnected()
    return value


def channel(raw):
    if len(raw) != 50 or raw[0] != 18 or raw[1] >= SLOTS or not any(raw[34:]):
        return None
    name = label(raw[2:34])
    return (
        (
            name,
            hashlib.sha256(
                bytes([raw[1]]) + raw[2:34].split(b"\x00")[0] + b"\0" + raw[34:]
            ).hexdigest(),
        )
        if name
        else None
    )


def parse(packet):
    if not packet or packet[0] not in (7, 8, 16, 17):
        return None
    dm = packet[0] in (7, 16)
    pos = 4 if packet[0] >= 16 else 1
    end = pos + (6 if dm else 1)
    if len(packet) <= end + 6 or packet[end + 1] != 0:
        return None
    msg = packet[end + 6 :].rstrip(b"\0").decode("utf8", "replace")
    stamp = int.from_bytes(packet[end + 2 : end + 6], "little")
    if not msg.strip():
        return None
    return ("D" if dm else "C", packet[pos:end] if dm else packet[pos], stamp, msg)


class Radio:
    def __init__(self, address, identity, name=""):
        self.name = name
        self.address = address
        self.identity = identity
        self.clear()
        self.writer = None
        self.channels = {}
        self.roster = {}
        self.me = None
        self.last_check = 0
        self.acks = []

    def clear(self):
        self.live = False
        self.pending = True
        self.refresh = True
        self.current = 0

    def close(self):
        self.clear()
        if self.writer:
            self.writer.close()
            self.writer = None

    async def read(self, accepted):
        async with aio.timeout(9):
            while True:
                h = await self.reader.readexactly(3)
                n = int.from_bytes(h[1:], "little")
                if h[0] != 62 or not 1 <= n <= 512:
                    raise Disconnected()
                v = await self.reader.readexactly(n)
                if v[0] in accepted:
                    return v
                if v[0] < 128:
                    raise Disconnected()
                if v[0] == 0x83:
                    self.pending = True
                if v[0] == 0x8A:
                    self.refresh = True
                if v[0] == 0x82 and len(v) == 9:
                    self.acks = (self.acks + [v[1:5]])[-40:]

    async def ask(self, msg, *accepted):
        if not self.writer or self.writer.is_closing():
            raise Disconnected()
        self.writer.write(frame(msg))
        await aio.wait_for(self.writer.drain(), 4)
        return await self.read(accepted)

    async def connect(self):
        self.close()
        self.reader, self.writer = await aio.wait_for(aio.open_connection(*self.address), 6)
        info = await self.ask(b"\x16\x0e", 13)
        if (
            len(info) < 80
            or device_field(info[20:60]) not in MODELS
            or not re.fullmatch(rb"v?1\.19\.0(?:-[0-9a-f]{7,12})?", device_field(info[60:80]))
            or info[3] != SLOTS
        ):
            raise Disconnected()
        me = await self.ask(START, 5)
        if (
            len(me) < 59
            or me[1] != 1
            or not hmac.compare_digest(self.identity, hashlib.sha256(me[4:36]).hexdigest())
            or (self.name and label(me[58:]) != self.name)
        ):
            raise Disconnected()
        self.me = me[4:36]
        self.channels = await self.read_slots()
        await self.contacts()
        await self.clock()
        self.live = True

    async def clock(self):
        resp = await self.ask(b"\x05", 9)
        if len(resp) != 5:
            raise Disconnected()
        self.skew = int.from_bytes(resp[1:], "little") - int(time.time())
        self.last_check = time.monotonic()

    async def read_slots(self):
        slots = {}
        for i in range(SLOTS):
            resp = await self.ask(bytes([31, i]), 18, 1)
            if resp[0] == 1:
                continue
            if len(resp) != 50 or resp[1] != i:
                raise Disconnected()
            data = channel(resp)
            if data:
                slots[i] = data
        return slots

    async def contacts(self):
        self.refresh = False
        resp = await self.ask(b"\x04", 2)
        count = int.from_bytes(resp[1:5], "little")
        peers = {}
        if len(resp) < 5 or count > 510:
            raise Disconnected()
        for _ in range(512):
            p = await self.read((3, 4))
            if p[0] == 4:
                break
            if len(p) != 148:
                raise Disconnected()
            peers[p[1:33]] = (p[33], label(p[100:132]))
        else:
            raise Disconnected()
        if len(peers) != count:
            raise Disconnected()
        self.roster = peers
        self.current = time.monotonic()

    async def dequeue(self):
        self.pending = False
        p = await self.ask(b"\x0a", 7, 8, 10, 16, 17, 27)
        if p[0] != 10:
            self.pending = True
            return p
        return None

    async def destination(self, route, bind):
        if not self.live:
            raise Disconnected()
        await self.clock()
        if abs(self.skew) > 90:
            raise Refused()
        mode, value = route.split(":", 1)
        if mode == "C":
            i = int(value)
            v = channel(await self.ask(bytes([31, i]), 18, 1))
            if not v or not hmac.compare_digest(v[1], bind) or self.channels.get(i) != v:
                raise Refused()
            return bytes([i])
        if mode != "D" or value != bind:
            raise Refused()
        key = bytes.fromhex(value)
        await self.contacts()
        if len(key) != 32 or key == self.me or resolve(self.roster, key[:6]) != key:
            raise Refused()
        return key[:6]

    async def submit(self, payload):
        if payload[0] not in (2, 3) or not self.live:
            raise Refused()
        reply = await self.ask(payload, 1, 6 if payload[0] == 2 else 0)
        if reply[0] == 1:
            raise Refused()
        if payload[0] == 2 and len(reply) != 10:
            raise Disconnected()
        return reply[2:6] if payload[0] == 2 else None
