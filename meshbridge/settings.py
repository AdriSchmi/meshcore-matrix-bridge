"""One validated owner, origin and Companion per installation. No defaults for identity."""

import ipaddress
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

CONFIG = Path("/cfg")
STATE = Path("/state/live")


def hostname(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 253:
        return False
    try:
        ipaddress.IPv4Address(value)
        return True
    except ValueError:
        pass
    return all(
        re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
        for label in value.split(".")
    )


@dataclass(frozen=True, repr=False)
class Settings:
    owner: str
    bot: str
    homeserver: str
    radio_host: str
    radio_sha256: str
    radio_port: int = 5000
    radio_name: str = ""
    allow_tx: bool = False
    allow_insecure_http: bool = False
    virtual_senders: bool = False
    marker: str = "io.github.meshcore_matrix_bridge.route"

    @property
    def domain(self):
        return self.owner.split(":", 1)[1]

    @property
    def service(self):
        return "@mcrf_bridge:" + self.domain

    @property
    def reserved(self):
        return (self.owner[1:].split(":")[0], self.bot[1:].split(":")[0], self.radio_name)

    def ghost(self, uid):
        return isinstance(uid, str) and bool(
            re.fullmatch(r"@mcrf_[0-9a-f]{40}:" + re.escape(self.domain), uid)
        )

    def __post_init__(self):
        if any(
            type(x) is not bool
            for x in (self.allow_tx, self.allow_insecure_http, self.virtual_senders)
        ):
            raise ValueError("boolean expected")
        for uid in (self.owner, self.bot):
            if (
                not isinstance(uid, str)
                or not re.fullmatch(r"@[a-z0-9._=+-]{1,128}:[A-Za-z0-9.-]+", uid)
                or len(uid) > 255
                or uid.startswith("@mcrf_")
            ):
                raise ValueError("invalid user or reserved namespace")
        if (
            not hostname(self.domain)
            or self.domain != self.bot.split(":")[1]
            or self.owner == self.bot
            or len(self.domain) > 207
        ):
            raise ValueError("expected two distinct local users")
        u = urlsplit(self.homeserver)
        if (
            not hostname(u.hostname)
            or u.port == 0
            or not re.fullmatch(r"https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?", self.homeserver)
            or (u.scheme != "https" and not self.allow_insecure_http)
        ):
            raise ValueError("expected a trusted Matrix origin")
        if (
            not hostname(self.radio_host)
            or type(self.radio_port) is not int
            or not 1 <= self.radio_port <= 65535
            or not re.fullmatch("[a-f0-9]{64}", self.radio_sha256)
            or not isinstance(self.radio_name, str)
            or len(self.radio_name.encode()) > 32
        ):
            raise ValueError("invalid companion settings")
        if self.marker.startswith("m.") or not re.fullmatch("[a-z][a-z0-9_.-]{2,100}", self.marker):
            raise ValueError("invalid route marker")


def private_json(path):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
        or info.st_nlink != 1
        or info.st_size > 16384
    ):
        raise PermissionError("private file required")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        return json.load(stream)


def validate_session(cfg, session):
    if (
        session["user"] != cfg.bot
        or not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", session["device"])
        or not re.fullmatch("[0-9a-f]{64}", session["store"])
        or not re.fullmatch("[!-~]{12,8192}", session["token"])
    ):
        raise ValueError("invalid bot session")


def load(directory=CONFIG):
    cfg = Settings(**private_json(directory / "config.json"))
    src = private_json(directory / "service.json")
    if set(src) != {"device", "user", "store", "token"}:
        raise ValueError("unexpected service fields")
    validate_session(cfg, src)
    if cfg.virtual_senders:
        secret = private_json(directory / "senders.json")["as_token"]
        if not re.fullmatch("[a-zA-Z0-9_-]{64}", secret):
            raise ValueError("invalid appservice token")
        src["rf_service"] = secret
    return cfg, src
