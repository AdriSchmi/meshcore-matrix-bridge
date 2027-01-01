"""Offline setup. Generates credentials in a new private directory, not in Compose."""

import argparse
import getpass
import hashlib
import json
import os
import re
import secrets
import sys
import warnings
from dataclasses import asdict
from pathlib import Path

from .settings import Settings, validate_session


def registration(domain):
    return {
        "id": "meshcore_senders",
        "url": None,
        "sender_localpart": "mcrf_bridge",
        "as_token": secrets.token_urlsafe(48),
        "hs_token": secrets.token_urlsafe(48),
        "io.element.msc4190": True,
        "rate_limited": True,
        "namespaces": {
            "users": [
                {"regex": r"^@mcrf_[0-9a-f]{40}:" + re.escape(domain) + "$", "exclusive": True}
            ],
            "rooms": [],
            "aliases": [],
        },
    }


def save(path, doc):
    with path.open("x") as out:
        os.fchmod(out.fileno(), 0o600)
        json.dump(doc, out, indent=2)
        out.write("\n")


def provision(base, cfg, device, token):
    session = dict(user=cfg.bot, device=device, token=token, store=secrets.token_hex(32))
    validate_session(cfg, session)
    base.mkdir(mode=0o700)
    for sub in ("config", "state", "state/live"):
        (base / sub).mkdir(mode=0o700)
    save(base / "config/config.json", asdict(cfg))
    save(base / "config/service.json", session)
    if cfg.virtual_senders:
        reg = registration(cfg.domain)
        (base / "synapse").mkdir(mode=0o700)
        save(base / "config/senders.json", {"as_token": reg["as_token"]})
        # JSON is a YAML subset; Synapse and this tool can read the same file.
        save(base / "synapse/registration.yaml", reg)


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--senders",
        action="store_true",
        help="generate a Synapse application service for per-channel nicknames",
    )
    p.add_argument("--directory", type=Path, default=Path("../meshcore-runtime"))
    p.add_argument(
        "--internal-http",
        action="store_true",
        help="allow a trusted private HTTP origin rather than HTTPS",
    )
    args = p.parse_args()
    if not sys.stdin.isatty():
        p.error("An interactive terminal is required")
    if args.directory.exists():
        p.error("Output directory already exists; refusing to overwrite it")
    try:
        owner = input("Owner Matrix ID: ").strip()
        bot = input("Dedicated bot Matrix ID: ").strip()
        base = input("Homeserver origin (e.g. https://matrix.example.org): ").strip().rstrip("/")
        host = input("Companion DNS name or LAN IPv4: ").strip()
        port = int(input("Companion TCP port [5000]: ").strip() or "5000")
        name = input("Companion display name (optional, exact): ").strip()
        raw = input("Companion PUBLIC key, 64 hex digits (never a private key): ").strip()
        if not re.fullmatch("[a-fA-F0-9]{64}", raw):
            raise ValueError("invalid public key")
        cfg = Settings(
            owner=owner,
            bot=bot,
            homeserver=base,
            radio_host=host,
            radio_port=port,
            radio_name=name,
            radio_sha256=hashlib.sha256(bytes.fromhex(raw)).hexdigest(),
            virtual_senders=args.senders,
            allow_insecure_http=args.internal_http,
        )
        device = input("Fresh bot device ID: ").strip()
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = getpass.getpass("Bot access token (hidden): ")
        provision(args.directory, cfg, device, token)
    except (ValueError, OSError, EOFError, getpass.GetPassWarning) as exc:
        p.error(
            f"Setup failed ({type(exc).__name__}). Check addresses, credentials and directory permissions."
        )
    print(
        "Private files created. Radio transmission is disabled. See README for ownership and startup."
    )


if __name__ == "__main__":
    main()
