"""Exercise real hook commands, checkpoint processes and waiting saves with local CLI doubles."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing

import pytest
from test_idle_agents import conversation
from test_idle_save_hook import HOOK_PY, REPO_ROOT, SID, Box, args_of, chat, stdin_of

from verification.save_processes import await_blocked, start_manual, worker

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX process identity and CLI doubles")
CHECKPOINT = REPO_ROOT / "scripts/vault_checkpoint.py"


@pytest.fixture
def lab(tmp_path):
    box = Box(tmp_path)
    shutil.copy(box.bin / "claude", box.bin / "codex")
    env = box.env(OBSIDIAN_IDLE_SAVE_NOTIFY="0", OBSIDIAN_IDLE_SAVE_MIN_CHARS="0",
                  OBSIDIAN_RECALL_ENABLED="0")
    env = {k: v for k, v in env.items() if not k.startswith(("CODEX_", "CLAUDE_", "GIT_"))}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(["git", "init", "-q"], cwd=box.vault, env=env, check=True)
    return box, env


def checkpoint(lab, *args, ok=True):
    box, env = lab
    result = subprocess.run([sys.executable, str(CHECKPOINT), "--vault", str(box.vault), *args],
                            env=env, capture_output=True, timeout=15)
    assert result.returncode == (0 if ok else 1), result
    data = json.loads(result.stdout)
    assert data["ok"] is ok
    return data


def start_worker(stack, lab, host, sid, log, notes, number, daily=""):
    box, env = lab
    env = dict(env, STUB_NOTES=notes, STUB_DAILY=daily)
    return worker(stack, box.root, box.vault, env, HOOK_PY, host, sid, log, number)


@pytest.mark.parametrize("host,event", [
    ("codex", "SessionStart"), ("codex", "UserPromptSubmit"), ("claude", None),
])
def test_recover_after_kill_without_session_end(lab, host, event):
    box, env = lab
    begin = [sys.executable, str(CHECKPOINT), "--vault", str(box.vault),
             "begin", "--label", "obsidian-save"]
    with ExitStack() as stack:
        owner, key = start_manual(stack, box.root, env, HOOK_PY, host, begin, event)
        db = next((box.state.parent / "vault-writers").glob("*.sqlite3"))
        with closing(sqlite3.connect(db)) as conn:
            pid, started = conn.execute("SELECT pid, started FROM origin WHERE owner=?", (key,)).fetchone()
        assert pid == owner.pid and started
        partial = box.vault / "Partial.md"
        partial.write_text("unfinished")
        box.add(*(conversation(host, "RECOVER") if host == "codex" else chat("RECOVER")))
        worker, waiting = start_worker(stack, lab, host, SID, box.transcript, "Idle", 0)
        await_blocked([(worker, waiting)])
        offset = box.state / (f"codex.{SID}.offset" if host == "codex" else f"{SID}.offset")
        assert not offset.exists() and not box.runs() and not box.call_bodies()
        owner.kill()  # No SessionEnd.
        owner.wait(timeout=5)
        assert worker.wait(timeout=10) == 0
    assert [r["status"] for r in box.runs()] == ["starting", "completed"]
    assert int(offset.read_text()) == box.transcript.stat().st_size
    checkpoint(lab, "end", key, ok=False)
    checkpoint(lab, "undo", key, "--apply", ok=False)
    assert partial.read_text() == "unfinished"
    assert (box.vault / "Idle.md").read_text().strip() == "saved"


def test_duplicate_bursts_preserve_every_session_and_shared_note(lab):
    for wave in range(3):
        check_burst(lab, wave)


def check_burst(lab, wave):
    box, _ = lab
    logs = {}
    previous = {}
    # Intentionally collide raw session IDs across adapters.
    for index in range(3):
        sid = f"session{index}"
        for host in ("claude", "codex"):
            tag = f"TURN-{wave}-{host}-{index}"
            log = box.root / f"{host}-{sid}.jsonl"
            previous_size = log.stat().st_size if wave else 0
            rows = conversation(host, tag) if host == "codex" else chat(tag)
            with log.open("a") as stream:
                for row in rows:
                    row["sessionId"] = sid
                    stream.write(json.dumps(row) + "\n")
            prefix = "codex." if host == "codex" else ""
            offset = box.state / f"{prefix}{sid}.offset"
            logs[tag] = host, sid, log, offset
            previous[offset] = previous_size

    key = checkpoint(lab, "begin", "--label", "obsidian-save")["id"]
    manual = box.vault / "Manual.md"
    shared = box.vault / "Daily.md"
    manual.write_text("manual")
    prior = shared.read_text() if wave else ""
    shared.write_text(prior + f"manual-{wave}\n")
    before = box.runs()
    with ExitStack() as stack:
        workers = []
        for duplicate in range(2):
            for tag, (host, sid, log, _) in logs.items():
                workers.append(start_worker(stack, lab, host, sid, log, tag,
                                            f"{tag}-{duplicate}", daily=tag))
        await_blocked(workers)
        assert box.runs() == before and len(box.call_bodies()) == wave * len(logs)
        for offset, size in previous.items():
            assert int(offset.read_text()) == size if size else not offset.exists()
        assert shared.read_text() == prior + f"manual-{wave}\n"
        checkpoint(lab, "end", key)
        for proc, _ in workers:
            assert proc.wait(timeout=30) == 0

    calls = box.call_bodies()
    assert len(calls) == (wave + 1) * len(logs)
    current = [call for call in calls if f"TURN-{wave}-" in stdin_of(call)]
    for call in current:
        expected = "exec" if f"TURN-{wave}-codex-" in stdin_of(call) else "-p"
        assert expected in args_of(call)
    bodies = [stdin_of(call) for call in current]
    assert len(bodies) == len(logs)
    assert all(f"TURN-{old}-" not in body for old in range(wave) for body in bodies)
    assert all(sum(tag in body for tag in logs) == 1 for body in bodies)
    statuses = [row["status"] for row in box.runs()]
    assert sorted(statuses) == sorted(["starting", "completed", "too_small"] * len(calls))
    assert checkpoint(lab, "show", key)["added"] == (["Manual.md"] if wave else ["Daily.md", "Manual.md"])
    result = checkpoint(lab, "undo", key, "--apply")
    assert result["delete"] == ["Manual.md"] and not manual.exists()
    assert [r["path"] for r in result["refused"]] == ["Daily.md"]
    assert shared.read_text().startswith(prior + f"manual-{wave}\n")
    assert sorted(shared.read_text().splitlines()[-len(logs):]) == sorted(logs)
    for tag, (_, _, log, offset) in logs.items():
        assert sum(tag in body for body in bodies) == 1
        assert int(offset.read_text()) == log.stat().st_size
        assert (box.vault / f"{tag}.md").read_text().strip() == "saved"
    assert len(list(box.vault.glob("TURN-*.md"))) == len(calls)
