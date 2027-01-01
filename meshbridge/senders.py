"""Per-channel virtual senders for plain MeshCore channel traffic. Local scope only."""

import re
import time
import traceback
import urllib.parse as u
from pathlib import Path

import aiohttp
import nio
from nio.store.database import SqliteStore

from . import radio_author
from .client import MatrixClient

DEVICE = "MCRF01"
MAX_PER_ROOM = 100
MAX_TOTAL = 240
RATE = 12
PERIOD = 600
META = "rf-authors-v1"
STATE = "m.megolm.v1.aes-sha2"


def need(ok):
    if not ok:
        raise ValueError("sender check")


def expect(reply, kind):
    if not isinstance(reply, kind):
        raise ValueError(type(reply).__name__)
    return reply


class Book:
    def __init__(self, storage, rooms, cfg):
        self.cfg = cfg
        self.store = storage
        self.rooms = rooms
        meta = storage.get(META, {"users": {}, "flights": {}})
        self.users = meta["users"]
        self.flights = meta["flights"]
        need(
            len(self.users) <= MAX_TOTAL
            and (cfg.virtual_senders or not (self.users or self.flights))
        )
        for uid, (key, nick, _created, phase) in self.users.items():
            p = self.parse(key, nick + ": test", False)
            need(
                p
                and p.mxid == uid
                and self.cfg.ghost(uid)
                and phase in ("reserved", "named", "inviting", "joined", "device", "ready")
            )
        live = {tx for (tx,) in self.store.db.execute("SELECT tx FROM q")}
        if set(self.flights) - live:
            self.flights = {tx: v for tx, v in self.flights.items() if tx in live}
            self.commit()

    def commit(self):
        self.store.set(META, {"users": self.users, "flights": self.flights})

    def parse(self, key, text, notice):
        if not self.cfg.virtual_senders or not key.startswith("C:") or notice:
            return None
        salt = bytes.fromhex(self.store.get("salt"))
        return radio_author.parse(key, self.rooms[key]["rid"], text, notice, salt, self.cfg)

    def ids(self, key):
        return {uid for uid, p in self.users.items() if p[0] == key}

    def safe(self, key, joined, invited=()):
        joined = set(joined)
        invited = set(invited)
        allowed = self.ids(key)
        return (
            {self.cfg.bot, self.cfg.owner} <= joined
            and (joined - {self.cfg.bot, self.cfg.owner}) <= allowed
            and not (joined & invited)
            and invited <= {uid for uid in allowed if self.users[uid][3] == "inviting"}
        )

    def bound(self, tx):
        return tx in self.flights

    def done(self, tx):
        if self.flights.pop(tx, None) is not None:
            self.commit()

    def phase(self, uid):
        return self.users[uid][3]

    def note(self, uid, stage):
        self.users[uid][3] = stage
        self.commit()

    def choose(self, tx, key, text, notice):
        p = self.parse(key, text, notice)
        if tx in self.flights:
            original, uid = self.flights[tx]
            need(original == key)
            if not uid:
                return None
            need(p and p.mxid == uid and uid in self.ids(key))
            return p
        if not p:
            return None
        uid = p.mxid
        need(self.cfg.ghost(uid))
        now = int(time.time())
        if uid not in self.users:
            limited = (
                len(self.users) >= MAX_TOTAL
                or len(self.ids(key)) >= MAX_PER_ROOM
                or sum(1 for v in self.users.values() if v[2] > now - PERIOD) >= RATE
            )
            if limited:
                uid = ""
                p = None
            else:
                self.users[uid] = [key, p.nick, now, "reserved"]
        self.flights[tx] = [key, uid]
        self.commit()
        return p


API = "/_matrix/client/v3/"


def valid_query(method, path):
    if not path.startswith(API) or "?" in path or "#" in path:
        return False
    suffix = path[len(API) :]
    method = method.upper()
    if method == "GET":
        return suffix == "account/whoami" or bool(
            re.fullmatch("rooms/[^/]+/joined_members", suffix)
        )
    if method == "POST":
        return suffix in ("keys/query", "keys/upload", "keys/claim")
    if method == "PUT":
        return bool(
            re.fullmatch(
                r"(?:rooms/[^/]+/send|sendToDevice)/m[.]room[.]encrypted/[a-zA-Z0-9._-]+", suffix
            )
        )
    return False


class Sender(MatrixClient):
    async def send(self, method, path, *args, **kw):
        need(
            self.homeserver == self.cfg.homeserver
            and self.cfg.ghost(self.user_id)
            and self.device_id == DEVICE
            and valid_query(method, path)
        )
        if "/rooms/" in path:
            need(u.unquote(path[len(API) :].split("/")[1]) == self.target)
        qs = u.urlencode({"user_id": self.user_id, "device_id": self.device_id})
        return await super().send(method, path + "?" + qs, *args, **kw)


class AuthorService:
    def __init__(self, bridge, server, secret, pickle):
        self.cfg = bridge.cfg
        need(server == self.cfg.homeserver and bridge.client.user_id == self.cfg.bot)
        if self.cfg.virtual_senders:
            need(re.fullmatch("[a-zA-Z0-9_-]{64}", secret))
        self.bridge = bridge
        self.base = server
        self.auth = secret
        self.pickle = pickle
        self.path = bridge.dir / "authors"
        self.path.mkdir(exist_ok=True, mode=0o700)
        need(not self.path.is_symlink() and self.path.stat().st_mode & 0o077 == 0)
        self.n = bridge.names
        self.tries = {}
        self.active = False
        self.ok = 0
        self.retries = 0
        self.suppressed = 0
        self.last_error = None

    def metrics(self):
        return {
            "enabled": self.active,
            "profiles": sum(v[3] == "ready" for v in self.n.users.values()),
            "enrolled": len(self.n.users),
            "pending": len(self.n.flights),
            "delivered_this_run": self.ok,
            "retries_this_run": self.retries,
            "fallback_this_run": self.suppressed,
            "error": self.last_error,
        }

    async def api(self, method, path, uid=None, payload=None, already=False):
        need(self.cfg.virtual_senders)
        need(uid is None or self.cfg.ghost(uid))
        allowed = {"account/whoami", "register", "joined_rooms", "devices/" + DEVICE}
        if uid:
            allowed.add("profile/" + u.quote(uid, safe="") + "/displayname")
            allowed.update(
                "join/" + u.quote(v["rid"], safe="")
                for k, v in self.bridge.rooms.items()
                if k.startswith("C:") and uid in self.n.ids(k)
            )
        need(path in allowed and (uid or path in ("register", "account/whoami")))
        if path == "register":
            need(
                method == "POST"
                and self.cfg.ghost("@" + payload["username"] + ":" + self.cfg.domain)
                and payload["inhibit_login"] is True
                and payload["type"] == "m.login.application_service"
            )
        headers = {"Authorization": "Bearer " + self.auth}
        async with aiohttp.ClientSession(
            trust_env=False, timeout=aiohttp.ClientTimeout(total=9)
        ) as h:
            async with h.request(
                method,
                self.base + API + path,
                headers=headers,
                params={"user_id": uid} if uid else None,
                json=payload,
                allow_redirects=False,
            ) as response:
                data = await response.json()
                if (
                    already
                    and path == "register"
                    and response.status == 400
                    and data.get("errcode") == "M_USER_IN_USE"
                ):
                    return None
                if response.status not in (200, 201):
                    raise RuntimeError("AS HTTP " + str(response.status))
                return data

    async def ready(self):
        if not self.cfg.virtual_senders:
            return
        who = await self.api("GET", "account/whoami")
        need(who["user_id"] == self.cfg.service)
        self.active = True

    async def provision(self, author, key):
        br = self.bridge
        uid = author.mxid
        rid = br.rooms[key]["rid"]
        need(uid in self.n.ids(key))
        if self.n.phase(uid) == "reserved":
            result = await self.api(
                "POST",
                "register",
                payload={
                    "type": "m.login.application_service",
                    "username": uid[1:].split(":")[0],
                    "inhibit_login": True,
                },
                already=True,
            )
            if result is None:
                need((await self.api("GET", "account/whoami", uid))["user_id"] == uid)
                need(not (await self.api("GET", "joined_rooms", uid))["joined_rooms"])
            else:
                need(result["user_id"] == uid and "access_token" not in result)
            await self.api(
                "PUT",
                "profile/" + u.quote(uid, safe="") + "/displayname",
                uid,
                {"displayname": author.nick},
            )
            self.n.note(uid, "named")
        if self.n.phase(uid) in ("named", "inviting"):
            need(await br.secure(key))
            members = br.members[key]
            if uid not in members:
                self.n.note(uid, "inviting")
                expect(await br.client.room_invite(rid, uid), nio.RoomInviteResponse)
            else:
                need(members[uid] in ("invite", "join") and self.n.phase(uid) == "inviting")
            if members.get(uid) != "join":
                need(
                    (await self.api("POST", "join/" + u.quote(rid, safe=""), uid, {}))["room_id"]
                    == rid
                )
            need((await self.api("GET", "joined_rooms", uid))["joined_rooms"] == [rid])
            self.n.note(uid, "joined")
        if self.n.phase(uid) == "joined":
            await self.api("PUT", "devices/" + DEVICE, uid, {"display_name": "MeshCore · Funkname"})
            self.n.note(uid, "device")
        need(self.n.phase(uid) in ("device", "ready"))

    async def deliver(self, author, key, tx):
        br = self.bridge
        uid = author.mxid
        rid = br.rooms[key]["rid"]
        need(self.n.bound(tx) and self.n.flights[tx] == [key, uid] and uid in self.n.ids(key))
        await self.provision(author, key)
        need(await br.secure(key) and br.members[key].get(uid) == "join")
        filename = uid.split(":")[0][1:] + ".db"
        db = self.path / filename
        need(not db.is_symlink() and (db.exists() or self.n.phase(uid) == "device"))
        cli = Sender(
            self.base,
            uid,
            DEVICE,
            store_path=str(self.path),
            config=nio.AsyncClientConfig(
                store=SqliteStore,
                store_name=filename,
                encryption_enabled=True,
                pickle_key=self.pickle,
                store_sync_tokens=False,
                max_timeouts=0,
                max_limit_exceeded=1,
                request_timeout=10,
            ),
        )
        cli.target = rid
        cli.cfg = self.cfg
        try:
            cli.restore_login(uid, DEVICE, self.auth)
            need(cli.olm and db.is_file() and db.stat().st_mode & 0o077 == 0)
            who = expect(await cli.whoami(), nio.WhoamiResponse)
            need(who.user_id == uid and who.device_id == DEVICE)
            if cli.should_upload_keys:
                expect(await cli.keys_upload(), nio.KeysUploadResponse)
            if self.n.phase(uid) == "device":
                self.n.note(uid, "ready")
            room = cli.rooms[rid] = nio.MatrixRoom(rid, uid, encrypted=True)
            members = expect(await cli.joined_members(rid), nio.JoinedMembersResponse)
            actual = {a.user_id: a.display_name for a in members.members}
            need(
                actual.get(uid) == author.nick
                and self.n.safe(key, actual)
                and room.members_synced
                and room.encrypted
            )
            # These virtual writers have no inbox. Distribute to the human and the existing bot,
            # never to a growing list of other synthetic senders.
            for peer in list(room.users):
                if peer not in (self.cfg.owner, self.cfg.bot, uid):
                    room.remove_member(peer)
            need(set(room.users) == {self.cfg.owner, self.cfg.bot, uid})
            cli.olm.users_for_key_query.intersection_update({self.cfg.owner, self.cfg.bot})
            cli.olm.users_for_key_query.update({self.cfg.owner, self.cfg.bot})
            expect(await cli.keys_query(), nio.KeysQueryResponse)
            targets = {
                (self.cfg.owner, d.id)
                for d in cli.olm.device_store.active_user_devices(self.cfg.owner)
                if not cli.olm.is_device_blacklisted(d)
            }
            need(targets)
            shared = expect(
                await cli.share_group_session(rid, ignore_unverified_devices=True),
                nio.ShareGroupSessionResponse,
            )
            need(targets <= set(shared.users_shared_with))
            need(not cli.olm.should_share_group_session(rid))
            result = expect(
                await cli.room_send(
                    rid,
                    "m.room.message",
                    {"msgtype": "m.text", "body": author.body},
                    tx_id=tx,
                    ignore_unverified_devices=True,
                ),
                nio.RoomSendResponse,
            )
            self.ok += 1
            self.last_error = None
            self.tries.pop(tx, None)
            return result
        finally:
            await cli.close()
            if cli.store and not cli.store.database.is_closed():
                cli.store.database.close()

    def deferred(self, tx):
        return time.monotonic() < self.tries.get(tx, 0)

    def failed(self, tx, exc):
        self.retries += 1
        self.last_error = type(exc).__name__
        self.tries[tx] = time.monotonic() + min(60, 5 + 5 * self.retries)
        pos = [
            t.lineno
            for t in traceback.extract_tb(exc.__traceback__)
            if Path(t.filename).name in ("gateway.py", "senders.py")
        ]
        print("M7_WRITER", self.last_error, pos[-4:], flush=True)
