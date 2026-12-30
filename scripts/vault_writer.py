# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Serialize local writers, including a manual save spanning two CLI invocations.

SQLite releases a live transaction on process exit. Between begin and end there
is no live checkpoint process, so reserve the vault with a time-limited owner.
The store is outside the vault and shared by all adapters for the same user.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

import osb_env

LEASE_SECONDS = 3600
POLL_SECONDS = 0.25


class SaveConflict(RuntimeError):
    """The previous reservation was lost. Do not snapshot someone else's writes."""


def database(vault: Path) -> Path:
    folder = osb_env.config_dir() / "vault-writers"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = hashlib.sha256(bytes(vault.resolve(strict=True))).hexdigest()
    return folder / (key + ".sqlite3")


def reserve(db: sqlite3.Connection, owner: str) -> int:
    expires = int(time.time()) + LEASE_SECONDS
    db.execute("INSERT INTO active VALUES (?, ?)", (owner, expires))
    return expires


@contextmanager
def writer(vault: Path, *, finish: str | None = None):
    """Wait without consuming an idle offset. Only the owner may close a lease."""
    with closing(sqlite3.connect(database(vault), timeout=2, isolation_level=None)) as db:
        while True:
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if "database is locked" not in str(exc):
                    raise
                continue
            db.execute("CREATE TABLE IF NOT EXISTS active (owner TEXT, expires INTEGER)")
            row = db.execute("SELECT owner, expires FROM active").fetchone()
            if finish is not None:
                if not row or row[0] != finish:
                    raise SaveConflict("save no longer owns this vault; checkpoint not closed")
                break
            if row is None or row[1] <= time.time():
                break
            db.rollback()
            time.sleep(POLL_SECONDS)

        # Persist the release even when finalizing the Git snapshot fails.
        # Never resurrect an expired lease after another writer has entered.
        db.execute("DELETE FROM active")
        try:
            yield db
        finally:
            db.commit()
