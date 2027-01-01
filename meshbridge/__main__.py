"""Run the bridge or perform offline checks without connecting to a radio."""

import argparse
import asyncio
import contextlib
import fcntl
import json
import logging
import os
import signal
import stat
import sys
import time

from .settings import STATE, load


def healthy(path):
    try:
        h = json.loads((path / "health.json").read_bytes())
        return bool(
            h["ready"]
            and 0 <= time.time() - min(h["at"], h["sync"]) < 80
            and (h["paused"] or (h["paired"] and not h["radio_failure"]))
        )
    except (ValueError, TypeError, KeyError, OSError):
        return False


def validate_state(path):
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
        raise PermissionError("invalid state directory")
    if not (path / "m7.db").exists() and any(p.name != "lock" for p in path.iterdir()):
        raise RuntimeError("missing state database")


async def run(settings, session):
    from .gateway import Bridge

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    while not stop.is_set():
        bridge = None
        try:
            bridge = Bridge(STATE, settings, session)
            await bridge.start()
            while not stop.is_set():
                await bridge.tick()
        except Exception as exc:
            print("BRIDGE_RETRY", type(exc).__name__, file=sys.stderr, flush=True)
        finally:
            if bridge:
                await bridge.close()
        if not stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 14)


def main():
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--version", action="version", version="meshcore-matrix-bridge 0.1.0")
    cli.add_argument("command", nargs="?", default="run", choices=["run", "check", "health"])
    args = cli.parse_args()
    if args.command == "health":
        return 0 if healthy(STATE) else 1
    try:
        if not __debug__ or os.geteuid() == 0:
            raise PermissionError("non-root, non-optimized Python required")
        settings, session = load()
        validate_state(STATE)
        if args.command == "check":
            print("Config and local permissions OK. No network checks performed.")
            return 0
        with (STATE / "lock").open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            (STATE / "health.json").unlink(missing_ok=True)
            asyncio.run(run(settings, session))
        return 0
    except Exception as exc:
        print("BRIDGE_START_FAILED", type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
