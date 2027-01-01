"""Real disposable Synapse + two Matrix clients + a loopback Companion test double."""

import asyncio as a
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import socket
import subprocess as sp
import tempfile
import time
import traceback
import urllib.request
from pathlib import Path

import aiohttp
import nio
from nio.store.database import SqliteStore

from meshbridge import gateway as g
from meshbridge import radio_author as au
from meshbridge.settings import Settings
from meshbridge.setup import registration
from tests.companion import Service


async def run(base, secret, allow_tx):
    logging.disable(logging.CRITICAL)
    assert re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]+", base)
    async with aiohttp.ClientSession() as s:

        async def account(name):
            async with s.post(
                base + "/_matrix/client/v3/register",
                json={
                    "username": name,
                    "password": secrets.token_urlsafe(34),
                    "auth": {"type": "m.login.dummy"},
                },
            ) as resp:
                assert resp.status == 200
                return await resp.json()

        own = await account("pilot")
        bot = await account("meshcorebot")
        assert (
            "@pilot:example.org" == own["user_id"] and "@meshcorebot:example.org" == bot["user_id"]
        )
    os.mkdir("owner")
    os.mkdir("m7")
    client = nio.AsyncClient(
        base,
        "@pilot:example.org",
        own["device_id"],
        store_path="owner",
        config=nio.AsyncClientConfig(store=SqliteStore, encryption_enabled=True),
    )
    client.restore_login("@pilot:example.org", own["device_id"], own["access_token"])
    assert isinstance(await client.keys_upload(), nio.KeysUploadResponse)
    rf = Service()
    ls = await a.start_server(rf.serve, "127.0.0.1", 0)
    address = ls.sockets[0].getsockname()
    cfg = {
        "user": "@meshcorebot:example.org",
        "device": bot["device_id"],
        "token": bot["access_token"],
        "store": secrets.token_hex(32),
        "rf_service": secret,
    }
    settings = Settings(
        owner=own["user_id"],
        bot=bot["user_id"],
        homeserver=base,
        radio_host=address[0],
        radio_port=address[1],
        radio_sha256=hashlib.sha256(rf.selfid).hexdigest(),
        allow_insecure_http=True,
        allow_tx=allow_tx,
        virtual_senders=bool(secret),
    )

    if not secret:
        del cfg["rf_service"]

    def make():
        return g.Bridge(Path("m7"), settings, cfg)

    br = make()
    joined = set()
    received = []
    authors = []

    async def sync():
        out = await client.sync(timeout=50, full_state=not client.next_batch)
        assert isinstance(out, nio.SyncResponse)
        for rid in list(out.rooms.invite):
            if rid not in joined:
                assert isinstance(await client.join(rid), nio.JoinResponse)
                joined.add(rid)
        if client.should_query_keys:
            await client.keys_query()
        if client.should_upload_keys:
            await client.keys_upload()
        for rid, room in out.rooms.join.items():
            for e in room.timeline.events:
                if e.sender != "@pilot:example.org" and isinstance(
                    e, (nio.RoomMessageText, nio.RoomMessageNotice)
                ):
                    assert e.decrypted
                    received.append(e.body)
                    authors.append((rid, e.sender, e.body, e.event_id))

    async def step(n=1):
        for _ in range(n):
            await br.tick(60)
            await sync()

    async def send(key, text):
        rid = br.rooms[key]["rid"]
        assert client.rooms[rid].encrypted
        assert isinstance(
            await client.room_send(
                rid,
                "m.room.message",
                {"msgtype": "m.text", "body": text},
                ignore_unverified_devices=True,
            ),
            nio.RoomSendResponse,
        )

    try:
        await br.start()
        assert not rf.tx
        await step(5)
        assert len(joined) == 4 and len(br.rooms) == 4
        ch = "C:2"
        dm = "D:" + rf.peer.hex()
        assert br.rooms[ch]["rid"] in client.rooms and br.rooms[dm]["rid"] in client.rooms
        ts = int(time.time()).to_bytes(4, "little")
        rf.rx.extend(
            [
                bytes([27, 0, 0, 0, 2, 0, 1, 1, 3, 7, 8, 9]),
                bytes([17]) + bytes(3) + bytes([2, 0, 0]) + ts + b"Lab: channel-test",
                bytes([16]) + bytes(3) + rf.peer[:6] + bytes(2) + ts + b"direct-test",
            ]
        )
        br.radio.pending = True
        await step(5)
        assert br.radio.live and br.count["nonchat"] == 1 and br.count["rx"] == 2
        assert (
            sum("channel-test" in v for v in received) == 1
            and sum("direct-test" in v for v in received) == 1
            and not rf.tx
        )
        for route, expected_name in (
            (ch, "#Lokal"),
            (dm, "Labchat"),
            ("control", "MeshCore · Steuerung"),
        ):
            info = await client.room_get_state(br.rooms[route]["rid"])
            assert isinstance(info, nio.RoomGetStateResponse)
            items = {(x["type"], x["state_key"]): x["content"] for x in info.events}
            assert items["m.room.name", ""]["name"] == expected_name
            if route != "control":
                signals = [event for (ty, sk), event in items.items() if ty == "m.bridge"]
                assert (
                    len(signals) == 1
                    and signals[0]["protocol"]["id"] == "meshcore"
                    and signals[0]["protocol"]["displayname"] == "MeshCore"
                )
                assert (
                    signals[0]["bridgebot"] == "@meshcorebot:example.org"
                    and items["m.room.encryption", ""]["algorithm"] == "m.megolm.v1.aes-sha2"
                )
        print("M7_SHORT_TITLES_NETWORK_AND_ROOM_SCOPE_OK", flush=True)
        room = br.rooms[ch]["rid"]
        if not secret:
            assert not br.writers.active and not br.names.users
            assert (room, settings.bot, "Lab: channel-test") in [q[:3] for q in authors]
        else:
            assert br.writers.active
            salt = bytes.fromhex(br.store.get("salt"))
            first = au.parse(ch, room, "Lab: channel-test", False, salt, settings)
            assert (room, first.mxid, "channel-test") in [q[:3] for q in authors]
        assert (br.rooms[dm]["rid"], settings.bot, "direct-test") in [q[:3] for q in authors]
        if not allow_tx:
            assert await br.secure(ch) and await br.secure(dm)
            await send(ch, "Must not transmit")
            await step(3)
            await send(dm, "Private, also blocked")
            await step(2)
            assert not rf.tx and not (set(rf.flags) & {2, 3})
            await send("control", "!pause")
            await step(3)
            assert br.paused
            await br.close()
            br = make()
            await br.start()
            await step(3)
            assert br.paused and not br.radio.live
            await send("control", "!resume")
            await step(3)
            assert br.radio.live and not rf.tx
            mode = "virtual senders" if secret else "no appservice"
            print(f"PASS: receive-only, {mode}, same device restart, no radio send")
            return
        second = au.parse(ch, room, "Nordlicht: Empfang ok.", False, salt, settings)

        def inject(msg):
            rf.rx.append(bytes([17]) + bytes(3) + bytes([2, 0, 0]) + ts + msg.encode())
            br.radio.pending = True

        inject("Nordlicht: Empfang ok.")
        inject("Lab: @[Nordlicht] Danke: passt")
        inject("ohne Namen")
        inject("Pilot: nicht der Besitzer")
        await step(6)
        assert [q[1] for q in authors if q[0] == room] == [
            first.mxid,
            second.mxid,
            first.mxid,
            "@meshcorebot:example.org",
            "@meshcorebot:example.org",
        ] and not rf.tx
        assert [q[2] for q in authors if q[0] == room] == [
            "channel-test",
            "Empfang ok.",
            "@[Nordlicht] Danke: passt",
            "ohne Namen",
            "Pilot: nicht der Besitzer",
        ]
        assert set(br.names.ids(ch)) == {first.mxid, second.mxid} and not br.names.ids(dm)
        assert all(
            client.rooms[room].users[u].display_name == nm
            for u, nm in ((first.mxid, "Lab"), (second.mxid, "Nordlicht"))
        )
        # Explicitly ensure replies from technical members are never authorized for RF.
        assert (
            g.fence(
                settings,
                sender=first.mxid,
                ts=int(time.time() * 1000),
                decrypted=True,
                kind="m.text",
                relation={},
                text="Never relay",
                target=ch,
                now=time.time(),
            )
            is None
        )
        assert await br.secure(ch) and await br.secure(dm)
        await send(ch, "Channel reply")
        await step(2)
        assert (
            len(rf.tx) == 1
            and rf.tx[0][:3] == bytes([3, 0, 2])
            and rf.tx[0][7:] == b"Channel reply"
        )
        await send("control", "!pause")
        await step(2)
        assert br.paused and not br.radio.live
        await send(ch, "while paused")
        await step(2)
        assert len(rf.tx) == 1
        await send("control", "!weiter")
        await step(2)
        assert not br.paused and br.radio.live
        await a.sleep(max(0, br.lasttx + 5.1 - time.time()))
        await send(dm, "DM reply")
        await step(2)
        assert len(rf.tx) == 2 and rf.tx[1][7:13] == rf.peer[:6] and rf.tx[1][13:] == b"DM reply"
        await br.close()
        br = make()
        await br.start()
        await step(3)
        assert len(br.rooms) == 4 and len(joined) == 4 and len(rf.tx) == 2 and not br.store.outbox()
        assert br.names.ids(ch) == {first.mxid, second.mxid}
        inject("Nordlicht: wieder da")
        await step(5)
        assert (room, second.mxid, "wieder da") in [
            q[:3] for q in authors
        ] and not br.store.outbox()
        assert sum(q[2] == "wieder da" for q in authors) == 1
        assert await br.secure(ch)
        await send("control", "!status")
        await step(3)
        assert any("M7" in t for t in received) and len(rf.tx) == 2
        async with aiohttp.ClientSession() as http:
            for peer in ("@pilot:example.org", "@meshcorebot:example.org"):
                async with http.get(
                    base + "/_matrix/client/v3/account/whoami",
                    headers={"Authorization": "Bearer " + secret},
                    params={"user_id": peer},
                ) as resp:
                    assert resp.status == 403
            for uid in (first.mxid, second.mxid):
                async with http.get(
                    base + "/_matrix/client/v3/joined_rooms",
                    headers={"Authorization": "Bearer " + secret},
                    params={"user_id": uid},
                ) as resp:
                    assert resp.status == 200 and (await resp.json())["joined_rooms"] == [room]
        assert (
            sum(q[1] == first.mxid for q in authors) == 2
            and sum(q[1] == second.mxid for q in authors) == 2
        )
        print("AS_TEST_REAL_SYNAPSE_TWO_NAMES_ONE_E2EE_ROOM_M7_OWNER_DENIED_DM_RESTART", flush=True)
        assert set(rf.flags) <= {1, 2, 3, 4, 5, 10, 22, 31}
        print("M7_E2E_PASS_PRIVATE_DM_CHAN_BOTH_DIRECTIONS_PAUSE_RESTART_NO_REPLAY", flush=True)
    finally:
        await client.close()
        await br.close()
        ls.close()
        await ls.wait_closed()


def isolated(senders, allow_tx):
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = "http://127.0.0.1:" + str(port)
    y = {
        "server_name": "example.org",
        "pid_file": "pid",
        "database": {"name": "sqlite3", "args": {"database": "data.db"}},
        "media_store_path": "media",
        "signing_key_path": "sign.key",
        "listeners": [
            {
                "type": "http",
                "port": port,
                "tls": False,
                "bind_addresses": ["127.0.0.1"],
                "resources": [{"names": ["client"]}],
            }
        ],
        "enable_registration": True,
        "enable_registration_without_verification": True,
        "allow_guest_access": False,
        "report_stats": False,
        "trusted_key_servers": [],
        "federation_domain_whitelist": [],
        "suppress_key_server_warning": True,
        "macaroon_secret_key": secrets.token_urlsafe(48),
        "form_secret": secrets.token_urlsafe(42),
        "send_federation": False,
        "start_pushers": False,
        "require_auth_for_profile_requests": True,
        "limit_profile_requests_to_users_who_share_rooms": True,
        "allow_profile_lookup_over_federation": False,
    }

    reg = registration(y["server_name"])
    if senders:
        Path("rf.yaml").write_text(json.dumps(reg))
        y["app_service_config_files"] = [str(Path("rf.yaml").resolve())]
    for name in ("rc_joins", "rc_invites"):
        y[name] = {
            k: {"per_second": 20, "burst_count": 50}
            for k in (["local"] if name == "rc_joins" else ["per_user", "per_room", "per_issuer"])
        }
    y["rc_message"] = {"per_second": 50, "burst_count": 250}
    y["rc_registration"] = {"per_second": 50, "burst_count": 250}
    Path("lab.yaml").write_text(json.dumps(y))
    exe = [
        os.environ["SYNAPSE_PYTHON"],
        "-IB",
        "-m",
        "synapse.app.homeserver",
        "-c",
        str(Path("lab.yaml").resolve()),
    ]
    env = dict(PATH=os.defpath, HOME=os.getcwd(), TMPDIR=os.getcwd())
    assert (
        sp.run(exe + ["--generate-keys"], capture_output=True, env=env, timeout=40).returncode == 0
    )
    p = sp.Popen(exe, stdout=sp.DEVNULL, stderr=sp.DEVNULL, env=env)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for _ in range(160):
            assert p.poll() is None
            try:
                with opener.open(base + "/health", timeout=0.45) as reply:
                    if reply.status == 200:
                        break
            except OSError:
                pass
            time.sleep(0.2)
        else:
            raise TimeoutError()
        a.run(a.wait_for(run(base, reg["as_token"] if senders else None, allow_tx), 145))
    finally:
        p.terminate()
        p.wait(timeout=15)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Do not disable assertions")
    try:
        for senders, allow_tx in ((False, False), (True, False), (True, True)):
            with tempfile.TemporaryDirectory() as dp, contextlib.chdir(dp):
                isolated(senders, allow_tx)
    except BaseException as exc:
        print(
            "LAB_ERROR",
            type(exc).__name__,
            [
                (Path(v.filename).name, v.lineno)
                for v in traceback.extract_tb(exc.__traceback__)[-9:]
            ],
            flush=True,
        )
        raise SystemExit(2) from None
