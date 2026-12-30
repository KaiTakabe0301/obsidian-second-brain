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
import os
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import NamedTuple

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


class _Process(NamedTuple):
    parent: int
    started: str
    state: str
    executable: Path


def _process(pid: int) -> _Process | None:
    """Inspect a single process without reading arguments or its environment."""
    if os.name != "posix" or pid <= 1:
        return None
    try:
        line = subprocess.check_output(
            ["/bin/ps", "-ww", "-p", str(pid), "-o", "ppid=,lstart=,stat=,comm="],
            env={"LC_ALL": "C", "TZ": "UTC0"}, stderr=subprocess.DEVNULL,
            timeout=1, text=True, errors="replace",
        )
        parent, day, month, date, clock, year, state, command = line.strip().split(None, 7)
        return _Process(int(parent), " ".join((day, month, date, clock, year)), state, Path(command))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _session_key(host: str, session: str) -> str:
    return hashlib.sha256(f"{host}:{session}".encode()).hexdigest()


def _origin() -> tuple[int | None, str | None, str | None]:
    """Skip transient shells and uv. A Codex server may host several threads."""
    sessions = {
        "codex": os.getenv("CODEX_THREAD_ID") or os.getenv("CODEX_SESSION_ID"),
        "claude": os.getenv("CLAUDE_CODE_SESSION_ID"),
    }
    pid = os.getppid()
    for _ in range(10):
        proc = _process(pid)
        if not proc:
            break
        exe = proc.executable
        name = exe.name
        if exe.parent.parts[-2:] == ("claude", "versions"):
            name = "claude"
        if name in sessions:
            session = sessions[name]
            return pid, proc.started, _session_key(name, session) if session else None
        if name not in {"sh", "bash", "zsh", "dash", "fish", "uv", "env", "sandbox-exec"}:
            break
        pid = proc.parent
    # Sandboxes can block ps. A session remains useful if it is unambiguous.
    keys = [_session_key(host, sid) for host, sid in sessions.items() if sid]
    return None, None, keys[0] if len(keys) == 1 else None


def _exited(pid: int | None, started: str | None) -> bool:
    if os.name != "posix" or not pid or pid <= 1 or not started:
        return False
    try:
        os.kill(pid, 0)  # Existence check only. No signal is delivered.
    except ProcessLookupError:
        return True
    except (OSError, OverflowError):
        return False
    proc = _process(pid)
    return proc is not None and (proc.state.startswith("Z") or proc.started != started)


def _sessions() -> Path:
    # Separate from the vault transaction held by an idle save.
    return osb_env.config_dir() / "vault-writers" / "codex-sessions.db"


def remember_codex(session: str) -> None:
    """Codex hooks can identify the CLI even when its shell cannot run ps."""
    try:
        pid, started, _ = _origin()
        key = _session_key("codex", session)
        path = _sessions()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS hosts "
                       "(session TEXT PRIMARY KEY, pid INTEGER, started TEXT, expires INTEGER)")
            now = int(time.time())
            # Resume can reuse a thread id. Invalidate the previous observation
            # even when the new CLI cannot be identified.
            db.execute("DELETE FROM hosts WHERE session = ? OR expires <= ?", (key, now))
            if pid and started:
                db.execute("INSERT INTO hosts VALUES (?, ?, ?, ?)",
                           (key, pid, started, now + LEASE_SECONDS))
    except (sqlite3.Error, OSError):
        return


def _save_origin() -> tuple[int | None, str | None, str | None]:
    origin = _origin()
    pid, _, key = origin
    if pid is not None or not key:
        return origin
    try:
        path = _sessions()
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
                row = db.execute("SELECT pid, started FROM hosts WHERE session = ? AND expires > ?",
                                 (key, time.time())).fetchone()
            if row and not _exited(*row):
                return row[0], row[1], key
    except (sqlite3.Error, OSError):
        pass
    return origin


def session_ended(vault: Path, host: str, session: str) -> None:
    """Release only this host's abandoned save. Never block an exit hook on a writer."""
    if host not in ("codex", "claude") or not session:
        return
    try:
        path = database(vault)
        if not path.is_file():
            return
        with closing(sqlite3.connect(path, timeout=0.25, isolation_level=None)) as db:
            row = db.execute(
                "SELECT owner, pid, started FROM origin JOIN active USING(owner) WHERE session = ?",
                (_session_key(host, session),),
            ).fetchone()
            if not row:
                return
            if row[1] is not None:
                pid, started, _ = _origin()
                if pid is not None and (pid, started) != row[1:]:
                    return
            # Reopening a thread can reuse its session id. Restrict cleanup to
            # the reservation we observed before inspecting the hook's parent.
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM active WHERE owner = ?", (row[0],))
            db.execute("DELETE FROM origin WHERE owner = ?", (row[0],))
            db.commit()
    except (sqlite3.Error, OSError):
        # Older databases and busy writers must not suppress the idle event.
        return


def reserve(db: sqlite3.Connection, owner: str) -> int:
    origin = _save_origin()
    expires = int(time.time()) + LEASE_SECONDS
    db.execute("INSERT INTO active VALUES (?, ?)", (owner, expires))
    db.execute("INSERT INTO origin VALUES (?, ?, ?, ?)", (owner, *origin))
    return expires


@contextmanager
def writer(vault: Path, *, finish: str | None = None):
    """Wait without consuming an idle offset. Only the owner may close a lease."""
    with closing(sqlite3.connect(database(vault), timeout=2, isolation_level=None)) as db:
        abandoned = None
        while True:
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if "database is locked" not in str(exc):
                    raise
                continue
            db.execute("CREATE TABLE IF NOT EXISTS active (owner TEXT, expires INTEGER)")
            # Keep the original two-column table writable by older installations.
            db.execute("CREATE TABLE IF NOT EXISTS origin "
                       "(owner TEXT PRIMARY KEY, pid INTEGER, started TEXT, session TEXT)")
            row = db.execute("SELECT active.owner, expires, pid, started FROM active "
                             "LEFT JOIN origin USING(owner)").fetchone()
            if finish is not None:
                if not row or row[0] != finish:
                    raise SaveConflict("save no longer owns this vault; checkpoint not closed")
                break
            if row is None or row[1] <= time.time() or row[0] == abandoned:
                break
            db.rollback()
            # Probe outside the transaction. A different save may take over
            # before we reacquire the lock, so recheck the unique owner above.
            if _exited(row[2], row[3]):
                abandoned = row[0]
                continue
            time.sleep(POLL_SECONDS)

        # Persist the release even when finalizing the Git snapshot fails.
        # Never resurrect an expired lease after another writer has entered.
        db.execute("DELETE FROM active")
        db.execute("DELETE FROM origin")
        try:
            yield db
        finally:
            db.commit()
