"""Unauthenticated MeshCore channel nicknames only. No raw nickname in the ID, no DM or command parsing."""

import hmac
import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Author:
    nick: str
    body: str
    mxid: str


def parse(channel, rid, text, notice, salt, cfg):
    if notice or not re.fullmatch(r"C:(?:[0-9]|[1-3][0-9])", channel):
        return None
    if not (
        isinstance(salt, bytes)
        and len(salt) == 32
        and re.fullmatch(r"![A-Za-z0-9_.-]+:" + re.escape(cfg.domain), rid)
    ):
        raise ValueError("bad room binding")
    name, sep, body = text.partition(": ")
    if (
        not sep
        or not name
        or not body.strip()
        or name.strip() != name
        or len(name.encode()) > 32
        or "\ufffd" in name
        or any(
            unicodedata.category(c).startswith("C") or unicodedata.category(c) in ("Zl", "Zp")
            for c in name
        )
        or "\x00" in text
    ):
        return None
    safe = unicodedata.normalize("NFKC", name).casefold()
    reserved = {
        re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", v).casefold()) for v in cfg.reserved
    }
    if re.search(r"[<@>:\[\]/\\]", safe) or re.sub(r"[\W_]+", "", safe) in reserved.union(
        (
            "owner",
            "du",
            "you",
            "meshcore",
            "meshcorem7",
            "meshcorebot",
            "system",
            "admin",
            "administrator",
            "matrix",
            "sennit",
            "",
        )
    ):
        return None
    name = unicodedata.normalize("NFC", name)
    ref = hmac.digest(salt, "\0".join(("mcrf/1", channel, rid, name)).encode(), "sha256").hex()[:40]
    return Author(name, body, "@mcrf_" + ref + ":" + rid.split(":", 1)[1])
