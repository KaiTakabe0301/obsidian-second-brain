"""Ownership probes use synthetic processes and never signal an actual CLI."""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import vault_writer as writer  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(writer.osb_env, "config_dir", lambda: tmp_path / "cfg")
    for key in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize("name,host", [
    ("/bin/codex", "codex"),
    ("/home/test/.codex/packages/app-server-daemon/releases/current/bin/codex", "codex"),
    ("/bin/claude", "claude"),
    ("/home/test/.local/share/claude/versions/2.1.358", "claude"),
])
def test_origin_tracks_cli_through_wrappers(monkeypatch, name, host):
    monkeypatch.setenv("CODEX_THREAD_ID", "thread")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "chat")
    monkeypatch.setattr(os, "getppid", lambda: 12)
    stack = {12: (11, "/usr/bin/uv"), 11: (10, "/bin/zsh"), 10: (1, name)}

    def ps(cmd, **kwargs):
        parent, exe = stack[int(cmd[cmd.index("-p") + 1])]
        return f" {parent} Wed Dec  9 11:25:40 2026    S    {exe}\n"

    monkeypatch.setattr(writer.subprocess, "check_output", ps)
    if os.name == "posix":
        pid, started, key = writer._origin()
        assert pid == 10 and started == "Wed Dec 9 11:25:40 2026"
        assert key == writer._session_key(host, "thread" if host == "codex" else "chat")
    else:
        assert writer._origin() == (None, None, None)


def test_unknown_owner_uses_only_an_unambiguous_session(monkeypatch):
    monkeypatch.setattr(writer, "_process", lambda pid: None)
    monkeypatch.setenv("CODEX_SESSION_ID", "only")
    assert writer._origin() == (None, None, writer._session_key("codex", "only"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "nested")
    assert writer._origin() == (None, None, None)


@pytest.mark.skipif(os.name != "posix", reason="POSIX process identity")
@pytest.mark.parametrize("state,started,expected", [
    ("S", "original", False), ("Z+", "original", True), ("S", "reused", True),
])
def test_dead_zombie_or_reused_pid(monkeypatch, state, started, expected):
    monkeypatch.setattr(os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(writer, "_process", lambda pid: writer._Process(1, started, state, Path("codex")))
    assert writer._exited(123, "original") == expected


@pytest.mark.skipif(os.name != "posix", reason="POSIX process identity")
@pytest.mark.parametrize("exc,expected", [(ProcessLookupError, True), (PermissionError, False)])
def test_absent_and_inaccessible_are_distinct(monkeypatch, exc, expected):
    def probe(pid, signal):
        assert (pid, signal) == (123, 0)
        raise exc

    monkeypatch.setattr(os, "kill", probe)
    assert writer._exited(123, "start") == expected


def test_reclaim_only_the_observed_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(writer, "_origin", lambda: (123, "start", "session"))
    with writer.writer(tmp_path) as db:
        writer.reserve(db, "old")
    probes = []

    def exited(pid, started):
        assert (pid, started) == (123, "start")
        probes.append(pid)
        if len(probes) == 1:
            # Another process claimed the vault while the first waiter probed.
            with writer.writer(tmp_path, finish="old") as db:
                writer.reserve(db, "new")
            return True
        return False

    def stop_waiting(delay):
        raise TimeoutError

    monkeypatch.setattr(writer, "_exited", exited)
    monkeypatch.setattr(writer.time, "sleep", stop_waiting)
    with pytest.raises(TimeoutError), writer.writer(tmp_path):
        pytest.fail("stale observation released a newer save")
    assert probes == [123, 123]
    with writer.writer(tmp_path, finish="new"):
        pass


def test_late_session_end_cannot_release_a_resumed_cli(tmp_path, monkeypatch):
    session = writer._session_key("codex", "resumed")
    monkeypatch.setattr(writer, "_origin", lambda: (123, "new", session))
    with writer.writer(tmp_path) as db:
        writer.reserve(db, "current")
    monkeypatch.setattr(writer, "_origin", lambda: (123, "old", session))
    writer.session_ended(tmp_path, "codex", "resumed")
    with writer.writer(tmp_path, finish="current"):
        pass


def test_recovery_without_any_session_end(tmp_path, monkeypatch):
    monkeypatch.setattr(writer, "_origin", lambda: (123, "start", None))
    with writer.writer(tmp_path) as db:
        writer.reserve(db, "crash")
    monkeypatch.setattr(writer, "_exited", lambda pid, started: (pid, started) == (123, "start"))
    monkeypatch.setattr(writer.time, "sleep", lambda _: pytest.fail("dead process still blocking"))
    with writer.writer(tmp_path) as db:
        writer.reserve(db, "next")
    with pytest.raises(writer.SaveConflict), writer.writer(tmp_path, finish="crash"):
        pass
    with writer.writer(tmp_path, finish="next"):
        pass


def test_previous_database_without_origin_is_preserved(tmp_path):
    with sqlite3.connect(writer.database(tmp_path)) as old:
        old.execute("CREATE TABLE active (owner TEXT, expires INTEGER)")
        old.execute("INSERT INTO active VALUES ('existing', 9999999999)")
    writer.session_ended(tmp_path, "codex", "unknown")
    with writer.writer(tmp_path, finish="existing") as db:
        assert db.execute("SELECT * FROM origin").fetchall() == []
    with sqlite3.connect(writer.database(tmp_path)) as old:
        old.execute("INSERT INTO active VALUES ('legacy', 0)")
    with writer.writer(tmp_path) as db:
        assert db.execute("SELECT * FROM active").fetchall() == []


def test_sandbox_uses_only_the_current_codex_session(tmp_path, monkeypatch):
    from test_idle_save_hook import _load_module

    hook = _load_module()
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_ENABLED", "1")
    monkeypatch.delenv("OBSIDIAN_IDLE_SAVE_CHILD", raising=False)
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    monkeypatch.setattr(writer, "_origin", lambda: (234, "original", None))
    hook.hook({"hook_event_name": "SessionStart", "session_id": "original"}, "codex")
    monkeypatch.setattr(writer, "_origin", lambda: (345, "other", None))
    hook.hook({"hook_event_name": "UserPromptSubmit", "session_id": "other"}, "codex")

    def saved_origin(session):
        key = writer._session_key("codex", session)
        monkeypatch.setattr(writer, "_origin", lambda: (None, None, key))
        with writer.writer(tmp_path) as db:
            writer.reserve(db, "manual")
            row = db.execute("SELECT pid, started FROM origin").fetchone()
        with writer.writer(tmp_path, finish="manual"):
            return row

    monkeypatch.setattr(writer, "_exited", lambda pid, started: False)
    assert saved_origin("original") == (234, "original")
    assert saved_origin("other") == (345, "other")
    assert saved_origin("unrelated") == (None, None)
    monkeypatch.setattr(writer, "_exited", lambda pid, started: True)
    assert saved_origin("original") == (None, None)
    monkeypatch.setattr(writer, "_exited", lambda pid, started: False)
    monkeypatch.setattr(writer, "_origin", lambda: (None, None, None))
    hook.hook({"hook_event_name": "SessionStart", "session_id": "other"}, "codex")
    assert saved_origin("other") == (None, None)
    monkeypatch.setattr(writer.time, "time", lambda: 9999999999)
    assert saved_origin("original") == (None, None)
