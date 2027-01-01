"""Owner controls, room policy and encrypted Matrix ↔ Companion delivery."""

import asyncio as aio
import hashlib
import hmac
import json
import re
import secrets
import sys
import time
import traceback
from pathlib import Path

import nio
from nio.store.database import SqliteStore

from . import radio as rf
from . import senders as ws
from .client import MatrixClient
from .storage import Store

ALG = "m.megolm.v1.aes-sha2"
CONTROL = "control"
SPACE = "space"


class Gate(Exception):
    pass


def require(value):
    if not value:
        raise Gate()


def check(reply, kind):
    if not isinstance(reply, kind):
        raise Gate(type(reply).__name__)
    return reply


def fence(cfg, *, sender, ts, decrypted, kind, relation, text, target, now):
    if target != CONTROL and not cfg.allow_tx:
        return None
    if sender != cfg.owner or not decrypted or kind != "m.text" or not -8 <= now - ts / 1000 <= 115:
        return None
    if (
        not isinstance(relation, dict)
        or relation.get("rel_type") is not None
        or not isinstance(text, str)
    ):
        return None
    if not (target == CONTROL or target.startswith(("C:", "D:"))):
        return None
    if relation.get("m.in_reply_to") and text.startswith("> "):
        quoted, mark, text = text.partition("\n\n")
        if not mark or any(not s.startswith(">") for s in quoted.splitlines()):
            return None
    text = text.strip()
    if not text or (target != CONTROL and text.startswith(("!", "/"))):
        return None
    return text


def short_name(key, label):
    # Only a Matrix display label. Never change the stored channel binding or DM peer.
    import unicodedata

    label = unicodedata.normalize("NFC", label.strip())
    if re.fullmatch(r"C:(?:[0-9]|[1-3][0-9])", key):
        require(rf.clean(label))
        return label
    require(re.fullmatch("D:[0-9a-f]{64}", key))
    normal = unicodedata.normalize("NFKC", label).casefold()
    if (
        not rf.clean(label)
        or normal.startswith(("#", "@", "!", "meshcore · "))
        or normal in ("meshcore", "steuerung", "public", "meshcore · steuerung")
        or any(unicodedata.category(v).startswith("C") for v in label)
    ):
        return "Kontakt"
    return label


def area_event(cfg, tag, protocol):
    require(re.fullmatch("[a-f0-9]{64}", tag) and isinstance(protocol, dict))
    target = {"id": "meshcore", "displayname": "MeshCore"}
    if protocol:
        require(protocol.get("id") == "meshcore" and protocol.get("displayname") == "MeshCore")
        uri = protocol.get("avatar_url")
        if uri:
            require(re.fullmatch("mxc://" + re.escape(cfg.domain) + "/[a-zA-Z0-9_=-]{5,125}", uri))
            target["avatar_url"] = uri
    ident = hashlib.sha256(("meshcore/initial/v1/" + tag).encode()).hexdigest()[:32]
    return dict(
        type="m.bridge",
        state_key="meshcore://meshcore/" + ident,
        content=dict(bridgebot=cfg.bot, creator=cfg.bot, protocol=target, channel={"id": ident}),
    )


def bind(store, cfg, device):
    """Prevent a restart with a different owner, device or radio on an old store."""
    expected = [cfg.owner, cfg.bot, device, cfg.radio_sha256, cfg.marker]
    previous = store.get("installation")
    if previous is None:
        store.set("installation", expected)
    else:
        require(previous == expected)


HELP = "MeshCore · Bei aktiviertem Versand gehen neue Textnachrichten aus den Funkräumen direkt über Funk. Öffentliches bleibt öffentlich. Keine Anhänge, Änderungen oder Befehle über Funk. Hier: !status, !pause (App nutzen), !weiter (M7 übernehmen), !kontakte, !dm <Nummer aus der Liste>. Nach !pause zuerst die App trennen, dann !weiter senden."


class Bridge:
    def __init__(self, dir, settings, cfg):
        self.cfg = settings
        server = settings.homeserver
        require(cfg["user"] == self.cfg.bot)
        self.dir = dir
        self.radio = rf.Radio(
            (settings.radio_host, settings.radio_port), settings.radio_sha256, settings.radio_name
        )
        self.store = Store(dir, bytes.fromhex(cfg["store"]))
        self.rooms = self.store.get("rooms", {})
        self.paused = self.store.get("pause", False)
        device_db = dir / (settings.bot + "_" + cfg["device"] + ".db")
        require(not device_db.is_symlink() and (device_db.is_file() or not self.store.get("salt")))
        bind(self.store, settings, cfg["device"])
        self.client = MatrixClient(
            server,
            self.cfg.bot,
            cfg["device"],
            store_path=str(dir),
            config=nio.AsyncClientConfig(
                store=SqliteStore,
                encryption_enabled=True,
                pickle_key=cfg["store"],
                store_sync_tokens=False,
                max_limit_exceeded=2,
                max_timeouts=1,
                request_timeout=22,
            ),
        )
        self.client.restore_login(self.cfg.bot, cfg["device"], cfg["token"])
        require(self.client.olm is not None)
        self.count = self.store.get(
            "counters",
            {"rx": 0, "tx": 0, "skip": 0, "refused": 0, "uncertain": 0, "acks": 0, "nonchat": 0},
        )
        self.lasttx = self.store.get("lasttx", 0)
        self.retry = 0
        self.next_flush = 0
        self.next_radio = 0
        self.synced = 0
        self.ready = False
        self.fail = 0
        self.opened = time.time()
        self.lastwrite = 0
        self.msg_cache = {}
        self.pending_ack = {}
        self.last_warn = 0
        self.allowed = {}
        self.rerr = False
        self.members = {}
        self.names = ws.Book(self.store, self.rooms, settings)
        self.writers = ws.AuthorService(self, server, cfg.get("rf_service"), cfg["store"])

    def bump(self, k):
        self.count[k] += 1
        self.store.set("counters", self.count)

    def health(self, force=False):
        now = int(time.time())
        if not force and now - self.lastwrite < 4:
            return
        report = self.dir / "senders.new"
        report.write_text(json.dumps(self.writers.metrics()))
        report.replace(self.dir / "senders.json")
        self.lastwrite = now
        tmp = self.dir / "health.new"
        tmp.write_text(
            json.dumps(
                dict(
                    at=now,
                    sync=self.synced,
                    paired=self.radio.live,
                    paused=self.paused,
                    ready=self.ready,
                    skew_ok=abs(getattr(self.radio, "skew", 9999)) <= 90,
                    slots=len(self.radio.channels),
                    channels=sum(k.startswith("C:") for k in self.rooms),
                    dm=sum(k.startswith("D:") for k in self.rooms),
                    rooms=len(self.rooms),
                    queued=self.store.size(),
                    counts=self.count,
                    radio_failure=self.rerr,
                    joined=sum(self.allowed.values()),
                )
            )
        )
        tmp.replace(self.dir / "health.json")

    def info(self, key, text):
        self.store.save_inbound(key, text, True)

    def token(self, key):
        return hmac.digest(self.store.get("salt").encode(), key.encode(), "sha256").hex()

    async def join_space(self, key):
        m = self.rooms[key]
        space = self.rooms[SPACE]["rid"]
        if key != SPACE and not m.get("linked"):
            check(
                await self.client.room_put_state(
                    space,
                    "m.space.child",
                    {"via": [self.cfg.domain], "order": m["order"]},
                    m["rid"],
                ),
                nio.RoomPutStateResponse,
            )
            check(
                await self.client.room_put_state(
                    m["rid"], "m.space.parent", {"via": [self.cfg.domain], "canonical": True}, space
                ),
                nio.RoomPutStateResponse,
            )
            m["linked"] = True
            self.store.set("rooms", self.rooms)

    async def create(self, key, binding, name, topic, order):
        bound = key in self.rooms
        if bound:
            require(self.rooms[key]["bind"] == binding)
        intent = self.store.get("intent")
        # Older stores could commit a binding (including a DM not revisited at startup) first.
        if intent and any(self.token(k) == intent for k in self.store.get("rooms", {})):
            self.store.set("intent", None)
            intent = None
        if bound:
            await self.join_space(key)
            return
        tag = self.token(key)
        is_space = key == SPACE
        if intent:
            require(intent == tag)
            matches = []
            for rid in self.client.rooms:
                state = check(await self.client.room_get_state(rid), nio.RoomGetStateResponse)
                if any(
                    v["type"] == self.cfg.marker
                    and v["sender"] == self.cfg.bot
                    and v["content"].get("id") == tag
                    for v in state.events
                ):
                    matches.append(rid)
            require(len(matches) == 1)
            rid = matches[0]
        else:
            initial = [
                {"type": self.cfg.marker, "state_key": "", "content": {"id": tag}},
                {
                    "type": "m.room.history_visibility",
                    "state_key": "",
                    "content": {"history_visibility": "joined"},
                },
                {"type": "m.room.join_rules", "state_key": "", "content": {"join_rule": "invite"}},
                {
                    "type": "m.room.guest_access",
                    "state_key": "",
                    "content": {"guest_access": "forbidden"},
                },
            ]
            if not is_space:
                initial.append(
                    {"type": "m.room.encryption", "state_key": "", "content": {"algorithm": ALG}}
                )
            if key == CONTROL:
                initial.append(area_event(self.cfg, tag, {}))
            if key.startswith(("C:", "D:")):
                # With no network prefix, keep the same network badge in the first sync of a new room.
                ctl = check(
                    await self.client.room_get_state(self.rooms[CONTROL]["rid"]),
                    nio.RoomGetStateResponse,
                )
                protocols = [
                    v["content"]["protocol"]
                    for v in ctl.events
                    if v["type"] == "m.bridge"
                    and v["sender"] == self.cfg.bot
                    and v.get("state_key", "").startswith("meshcore://meshcore/")
                ]
                require(len(protocols) <= 1)
                initial.append(area_event(self.cfg, tag, protocols[0] if protocols else {}))
            self.store.set("intent", tag)
            response = await self.client.room_create(
                room_version="11",
                space=is_space,
                name=name[:110],
                topic=topic,
                federate=False,
                invite=[self.cfg.owner],
                initial_state=initial,
                power_level_override={
                    "users": {self.cfg.bot: 100, self.cfg.owner: 0},
                    "users_default": 0,
                    "events_default": 0,
                    "state_default": 100,
                    "invite": 100,
                    "kick": 100,
                    "ban": 100,
                    "redact": 100,
                    "events": {
                        "m.room.power_levels": 100,
                        "m.room.join_rules": 100,
                        "m.room.history_visibility": 100,
                        "m.room.name": 100,
                        "m.room.topic": 100,
                        self.cfg.marker: 100,
                        "m.room.encryption": 100,
                    },
                },
            )
            if getattr(response, "status_code", None) == "M_LIMIT_EXCEEDED":
                self.store.set("intent", None)
            rid = check(response, nio.RoomCreateResponse).room_id
        require(rid.startswith("!") and rid not in [v["rid"] for v in self.rooms.values()])
        room = {"bind": binding, "rid": rid, "order": order}
        self.store.finish_creation({**self.rooms, key: room})
        self.rooms[key] = room
        await self.join_space(key)

    async def dm(self, key):
        if (
            key not in self.radio.roster
            or key == self.radio.me
            or rf.resolve(self.radio.roster, key[:6]) != key
        ):
            raise rf.Refused()
        nick = self.radio.roster[key][1] or "Kontakt"
        ref = key.hex()
        await self.create(
            "D:" + ref,
            ref,
            short_name("D:" + ref, nick),
            "Direktfunk · Prüfe die Gegenstelle vor dem Senden. Text bis 160 UTF-8-Bytes.",
            "30" + ref[:12],
        )
        return "D:" + ref

    async def connect(self):
        await self.radio.connect()
        self.rerr = False
        current = {str(i): v[1] for i, v in self.radio.channels.items()}
        initial = self.store.get("channels")
        if initial is None:
            self.store.set("channels", current)
            initial = current
        require(initial == current)
        await self.create(SPACE, "", "MeshCore", "Privat · M7 über LAN", "00")
        new_control = CONTROL not in self.rooms
        await self.create(
            CONTROL,
            "",
            "MeshCore · Steuerung",
            "Nur lokal: !status · !pause · !weiter · !kontakte · !hilfe. Hier wird nichts gefunkt.",
            "01",
        )
        if new_control:
            self.info(CONTROL, HELP + ("" if self.cfg.allow_tx else " Nur Empfang / receive only."))
        for i, (name, bind) in self.radio.channels.items():
            await self.create(
                "C:" + str(i),
                bind,
                short_name("C:" + str(i), name),
                "Funkkanal · Bei aktiviertem Versand können Nachrichten öffentlich sein. Maximal 152 UTF-8-Bytes.",
                "10" + str(i).zfill(2),
            )
        if not self.store.get("seeded"):
            candidates = [
                k
                for k in self.radio.roster
                if k != self.radio.me and rf.resolve(self.radio.roster, k[:6]) == k
            ]
            if len(candidates) == 1:
                await self.dm(candidates[0])
            self.store.set("seeded", True)
        self.next_radio = 0

    async def secure(self, key):
        if key == SPACE or key not in self.rooms:
            return False
        rid = self.rooms[key]["rid"]
        room = self.client.rooms.get(rid)
        self.allowed[key] = False
        if (
            not room
            or not room.encrypted
            or not self.names.safe(
                key, set(room.users) - set(room.invited_users), room.invited_users
            )
        ):
            return False
        state = check(await self.client.room_get_state(rid), nio.RoomGetStateResponse)
        kv = {(v["type"], v.get("state_key", "")): v for v in state.events}
        members = {
            st: v["content"].get("membership")
            for (ty, st), v in kv.items()
            if ty == "m.room.member"
        }

        def value(ty, name):
            return kv.get((ty, ""), {}).get("content", {}).get(name)

        joined = {who for who, kind in members.items() if kind == "join"}
        pending = {who for who, kind in members.items() if kind == "invite"}
        if (
            set(members) != joined | pending
            or not self.names.safe(key, joined, pending)
            or any(kv["m.room.member", user].get("sender") != self.cfg.bot for user in pending)
        ):
            return False
        if (
            value("m.room.guest_access", "guest_access") != "forbidden"
            or value("m.room.power_levels", "invite") != 100
            or value("m.room.power_levels", "state_default") != 100
            or value("m.room.power_levels", "users") != {self.cfg.bot: 100, self.cfg.owner: 0}
        ):
            return False
        self.members[key] = members
        if (
            value("m.room.encryption", "algorithm") != ALG
            or value("m.room.join_rules", "join_rule") != "invite"
            or value("m.room.history_visibility", "history_visibility") != "joined"
            or value("m.room.create", "m.federate") is not False
            or value(self.cfg.marker, "id") != self.token(key)
        ):
            return False
        self.allowed[key] = True
        return True

    async def flush(self):
        now = time.monotonic()
        if self.next_flush > now:
            return
        self.next_flush = now + 4
        bad = set()
        sent = 0
        for tx, key, text, notice in self.store.outbox():
            if key in bad or self.writers.deferred(tx):
                bad.add(key)
                continue
            if key.startswith("D:") and key not in self.rooms and self.radio.live:
                intent = self.store.get("intent")
                if intent and intent != self.token(key):
                    # Only the pending route can recover its room; never replace its intent.
                    bad.add(key)
                    continue
                try:
                    await self.dm(bytes.fromhex(key[2:]))
                except rf.Refused:
                    # Keep the original full-key route and transaction until it is unambiguous.
                    bad.add(key)
                    continue
            if not await self.secure(key):
                bad.add(key)
                continue
            rid = self.rooms[key]["rid"]
            require(self.client.olm and self.client.rooms[rid].encrypted)
            author = self.names.choose(tx, key, text, notice)
            if author:
                try:
                    reply = await aio.wait_for(self.writers.deliver(author, key, tx), 23)
                except Exception as exc:
                    self.writers.failed(tx, exc)
                    bad.add(key)
                    continue
            else:
                reply = await self.client.room_send(
                    rid,
                    "m.room.message",
                    {"msgtype": "m.notice" if notice else "m.text", "body": text},
                    tx_id=tx,
                    ignore_unverified_devices=True,
                )
                if key.startswith("C:") and not notice:
                    self.writers.suppressed += 1
            check(reply, nio.RoomSendResponse)
            self.store.delete(tx)
            self.names.done(tx)
            sent += 1
            if author:
                self.health()
            if sent >= 8:
                break
        if sent:
            self.next_flush = 0

    async def control(self, text):
        value = text.strip().lower()
        value = {"!resume": "!weiter", "!contacts": "!kontakte", "!help": "!hilfe"}.get(
            value, value
        )
        if value == "!pause":
            self.store.set("pause", True)
            self.paused = True
            self.radio.close()
            self.info(
                CONTROL,
                "Pausiert. Du kannst jetzt die MeshCore-App am M7 nutzen. Vor !weiter bitte dort trennen.",
            )
        elif value == "!weiter":
            self.store.set("pause", False)
            self.paused = False
            self.retry = 0
            if not self.radio.live:
                await self.link()
            self.info(
                CONTROL,
                "M7 verbunden."
                if self.radio.live
                else "M7 nicht erreichbar, ich versuche es erneut.",
            )
        elif value == "!status":
            link = "pausiert" if self.paused else "verbunden" if self.radio.live else "getrennt"
            self.info(
                CONTROL,
                f"M7 {link} · {len(self.radio.channels)} Kanäle · {self.count['rx']} empfangen · {self.count['tx']} an den M7 übergeben · {self.count['acks']} Direktnachrichten bestätigt · {self.store.size()} zur Zustellung vorgemerkt.",
            )
        elif value == "!kontakte" and self.radio.live:
            await self.radio.contacts()
            peers = [
                k
                for k in self.radio.roster
                if k != self.radio.me and rf.resolve(self.radio.roster, k[:6]) == k
            ]
            self.store.set("index", [p.hex() for p in peers])
            self.info(
                CONTROL,
                "Direktkontakte des M7 · !dm <Nummer> öffnet einen Raum, sendet aber nichts.\n"
                + "\n".join(
                    f"{i + 1} · {self.radio.roster[k][1]} ({k.hex()[:8]})"
                    for i, k in enumerate(peers)
                ),
            )
        elif re.fullmatch("!dm [1-9][0-9]{0,2}", value) and self.radio.live:
            peers = self.store.get("index", [])
            i = int(value[4:]) - 1
            if i >= len(peers):
                self.info(CONTROL, "Zuerst !kontakte aufrufen.")
                return
            await self.radio.contacts()
            try:
                await self.dm(bytes.fromhex(peers[i]))
                self.info(CONTROL, "Der Direktchat ist im MeshCore-Space.")
            except rf.Refused:
                self.info(
                    CONTROL,
                    "Gegenstelle nicht eindeutig oder nicht mehr bekannt. Kein Funkversand.",
                )
        else:
            self.info(CONTROL, HELP + ("" if self.cfg.allow_tx else " Nur Empfang / receive only."))

    async def handle(self, key, e):
        if not isinstance(e, nio.RoomMessageText) or e.sender != self.cfg.owner:
            return
        content = e.source.get("content", {})
        text = fence(
            self.cfg,
            sender=e.sender,
            ts=e.server_timestamp,
            decrypted=e.decrypted,
            kind=content.get("msgtype"),
            relation=content.get("m.relates_to", {}),
            text=e.body,
            target=key,
            now=time.time(),
        )
        if not await self.secure(key):
            return
        dev = (
            self.client.olm.device_store.device_from_sender_key(self.cfg.owner, e.sender_key)
            if e.sender_key
            else None
        )
        if not self.store.once(e.event_id):
            return
        if key != CONTROL and not self.cfg.allow_tx:
            return
        if not text or not dev or dev.deleted or self.client.olm.is_device_blacklisted(dev):
            if e.server_timestamp / 1000 > self.opened:
                self.info(
                    key,
                    "Nicht gesendet: Diese Nachricht ist keine aktuelle, berechtigte verschlüsselte Textnachricht.",
                )
                self.bump("refused")
            return
        if key == CONTROL:
            await self.control(text)
            return
        if self.paused or not self.radio.live:
            self.info(
                key,
                "Nicht gesendet: Der M7 ist pausiert oder getrennt. Kein automatischer Nachversand.",
            )
            self.bump("refused")
            return
        if time.time() - self.lasttx < 5:
            self.info(
                key,
                "Nicht gesendet: Bitte mindestens 5 Sekunden Abstand zwischen Funksendungen lassen.",
            )
            self.bump("refused")
            return
        try:
            addr = await self.radio.destination(key, self.rooms[key]["bind"])
            ts = int(time.time())
            payload = rf.cmd(key, addr, ts, text)
            if ts - e.server_timestamp / 1000 > 115:
                raise rf.Refused()
            require(self.cfg.allow_tx)
            self.lasttx = time.time()
            self.store.set("lasttx", self.lasttx)
            ack = await self.radio.submit(payload)
            self.bump("tx")
            if ack:
                self.pending_ack[ack] = (key, time.monotonic() + 80)
        except (rf.Refused, UnicodeError):
            self.info(
                key,
                "Nicht gesendet. Nur eine Textzeile (bis 152 Bytes im Kanal, 160 direkt). Bei geänderter Gegenstelle, Kanalbelegung oder Uhrzeit bleibt der Versand gesperrt.",
            )
            self.bump("refused")
        except Exception:
            self.info(key, "Funkstatus unklar. Kein automatisches Wiederholen.")
            self.bump("uncertain")
            self.down()

    def down(self):
        # Only exception class and the stage of our own code, no packet, traceback contents or peer identity.
        exc = sys.exception()
        loc = (
            [
                v.lineno
                for v in traceback.extract_tb(exc.__traceback__)
                if Path(v.filename).name in ("gateway.py", "radio.py")
            ]
            if exc
            else []
        )
        print("M7_LINK", type(exc).__name__, loc[-4:], flush=True)
        self.radio.close()
        self.retry = time.monotonic() + 20
        self.rerr = True

    async def link(self):
        if self.paused or self.radio.live or time.monotonic() < self.retry:
            return
        try:
            await self.connect()
        except (rf.Disconnected, TimeoutError, ConnectionError, OSError, aio.IncompleteReadError):
            self.down()

    async def pull(self):
        if not self.radio.live or self.paused:
            return
        try:
            if time.monotonic() - self.radio.last_check >= 17:
                await self.radio.clock()
            if self.radio.refresh or time.monotonic() - self.radio.current > 1200:
                await self.radio.contacts()
            if self.radio.pending or time.monotonic() >= self.next_radio:
                self.next_radio = time.monotonic() + 6
                for _ in range(12):
                    if self.store.size() >= 9000:
                        break
                    packet = await self.radio.dequeue()
                    if packet is None:
                        break
                    decoded = rf.parse(packet)
                    if not decoded:
                        self.bump("nonchat")
                        continue
                    kind, to, ts, body = decoded
                    if kind == "C":
                        route = "C:" + str(to)
                        if (
                            route not in self.rooms
                            or to not in self.radio.channels
                            or self.radio.channels[to][1] != self.rooms[route]["bind"]
                        ):
                            route = CONTROL
                            body = "Kanal nicht zugeordnet: " + body
                    else:
                        peer = rf.resolve(self.radio.roster, to)
                        if not peer or peer == self.radio.me:
                            route = CONTROL
                            body = (
                                "Direktnachricht · kein eindeutiger Chatkontakt, Antworten gesperrt: "
                                + body
                            )
                        else:
                            route = "D:" + peer.hex()
                    self.store.save_inbound(route, body)
                    self.bump("rx")
                    self.next_flush = 0
            for a in self.radio.acks:
                if a in self.pending_ack:
                    dst, _ = self.pending_ack.pop(a)
                    self.bump("acks")
                    self.info(dst, "Empfang durch die Gegenstelle bestätigt.")
            self.radio.acks.clear()
            for a, (dst, exp) in list(self.pending_ack.items()):
                if exp < time.monotonic():
                    self.pending_ack.pop(a)
                    self.info(dst, "Keine Funkbestätigung empfangen. Nicht erneut gesendet.")
        except (rf.Disconnected, TimeoutError, ConnectionError, OSError, aio.IncompleteReadError):
            self.down()

    async def sync(self, wait, first=False):
        out = check(
            await aio.wait_for(
                self.client.sync(
                    timeout=wait,
                    since=self.store.get("sync"),
                    full_state=first,
                    sync_filter={"room": {"timeline": {"limit": 80}}, "presence": {"types": []}},
                ),
                40,
            ),
            nio.SyncResponse,
        )
        if self.client.should_upload_keys:
            check(await self.client.keys_upload(), nio.KeysUploadResponse)
        if self.client.should_query_keys:
            check(await self.client.keys_query(), nio.KeysQueryResponse)
        if self.client.should_claim_keys:
            await self.client.keys_claim(self.client.get_users_for_key_claiming())
        await self.client.send_to_device_messages()
        reverse = {x["rid"]: k for k, x in self.rooms.items()}
        self.synced = int(time.time())
        batch = []
        for rid, room in out.rooms.join.items():
            if rid not in reverse or reverse[rid] == SPACE:
                continue
            key = reverse[rid]
            mx = self.client.rooms[rid]
            self.allowed[key] = (
                self.names.safe(key, set(mx.users) - set(mx.invited_users), mx.invited_users)
                and mx.encrypted
            )
            for e in room.timeline.events:
                if getattr(e, "sender", None) != self.cfg.owner:
                    continue
                if isinstance(e, nio.MegolmEvent) and time.time() - e.server_timestamp / 1000 < 115:
                    self.msg_cache[e.event_id] = (key, e, time.monotonic())
                elif isinstance(e, nio.RoomMessageText):
                    batch.append((key, e))
        for eid, (k, e, born) in list(self.msg_cache.items()):
            try:
                plain = self.client.decrypt_event(e)
            except Exception:
                if time.monotonic() - born > 27:
                    if self.store.once(eid):
                        self.info(k, "Nicht entschlüsselbar. Keine Funkübertragung.")
                    self.msg_cache.pop(eid)
            else:
                self.msg_cache.pop(eid)
                batch.append((k, plain))
        for k, e in sorted(batch, key=lambda pair: pair[1].server_timestamp):
            await self.handle(k, e)
        self.store.set("sync", out.next_batch)

    async def start(self):
        if not self.store.get("salt"):
            self.store.set("salt", secrets.token_hex(32))
        who = check(await self.client.whoami(), nio.WhoamiResponse)
        require(who.user_id == self.cfg.bot and who.device_id == self.client.device_id)
        if not self.store.get("named"):
            check(
                await self.client.set_displayname("MeshCore · M7"),
                nio.ProfileSetDisplayNameResponse,
            )
            self.store.set("named", True)
        await self.writers.ready()
        await self.sync(0, True)
        await self.link()
        self.ready = True
        self.health(True)

    async def tick(self, timeout=1400):
        await self.sync(timeout)
        await self.link()
        await self.pull()
        await self.flush()
        self.health()

    async def close(self):
        self.radio.close()
        await self.client.close()
        self.store.db.close()
        if self.client.store and not self.client.store.database.is_closed():
            self.client.store.database.close()
