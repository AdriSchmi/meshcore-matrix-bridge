"""Encrypted route ledger and store-and-forward queue; transaction IDs survive restarts."""

import hashlib
import json
import os
import secrets
import sqlite3
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class Store:
    def __init__(self, dir, key):
        self.db = sqlite3.connect(dir / "m7.db", isolation_level=None)
        self.box = AESGCM(key)
        self.db.executescript(
            "PRAGMA synchronous=FULL;PRAGMA secure_delete=ON;CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,doc BLOB);CREATE TABLE IF NOT EXISTS dedup(k TEXT PRIMARY KEY,stamp INTEGER);CREATE TABLE IF NOT EXISTS q(seq INTEGER PRIMARY KEY AUTOINCREMENT,tx TEXT UNIQUE,box BLOB);"
        )

    def enc(self, key, obj):
        n = os.urandom(12)
        return n + self.box.encrypt(n, json.dumps(obj, ensure_ascii=False).encode(), key.encode())

    def dec(self, key, raw):
        return json.loads(self.box.decrypt(raw[:12], raw[12:], key.encode()))

    def set(self, k, obj):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, self.enc(k, obj)))

    def get(self, k, default=None):
        item = self.db.execute("SELECT doc FROM meta WHERE k=?", (k,)).fetchone()
        return self.dec(k, item[0]) if item else default

    def finish_creation(self, rooms):
        # Autocommit is enabled. Explicitly begin so the context rolls back both writes on error.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.set("rooms", rooms)
            self.set("intent", None)

    def once(self, event):
        now = int(time.time())
        self.db.execute("DELETE FROM dedup WHERE stamp<?", (now - 1209600,))
        return (
            self.db.execute(
                "INSERT OR IGNORE INTO dedup VALUES (?,?)",
                (hashlib.sha256(event.encode()).hexdigest(), now),
            ).rowcount
            == 1
        )

    def save_inbound(self, k, text, notice=False):
        tx = "m7" + secrets.token_hex(18)
        self.db.execute("INSERT INTO q(tx,box) VALUES (?,?)", (tx, self.enc(tx, [k, text, notice])))

    def outbox(self):
        return [
            (tx, *self.dec(tx, doc))
            for tx, doc in self.db.execute("SELECT tx,box FROM q ORDER BY seq")
        ]

    def delete(self, tx):
        self.db.execute("DELETE FROM q WHERE tx=?", (tx,))

    def size(self):
        return self.db.execute("SELECT count(*) FROM q").fetchone()[0]
