"""Manual release check. Only a synthetic Idle Save reaches a real model."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
from contextlib import ExitStack
from pathlib import Path

from verification.save_processes import await_blocked, start_manual, worker

ROOT = Path(__file__).resolve().parents[1]
KITS = {"codex": ROOT / "dist-portable/agent-skills/skills/obsidian-core",
        "claude": ROOT / "dist/claude-code"}


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def transcript(host, sid, marker):
    for role, message in [("user", f"試験用プロジェクト {marker} の観測間隔は23分に決定。"),
                          ("agent", "電池の消費を抑えるため観測間隔を23分に確定しました。")]:
        if host == "codex":
            row = {"type": "event_msg", "payload": {"type": role + "_message", "message": message}}
        else:
            role = "assistant" if role == "agent" else role
            row = {"type": role, "sessionId": sid, "message": {"role": role, "content": message}}
        yield json.dumps(row, ensure_ascii=False) + "\n"


def notes(vault):
    return {p.relative_to(vault): p.read_text(encoding="utf-8") for p in vault.rglob("*.md")
            if not p.is_symlink() and not any(s.startswith(".") for s in p.relative_to(vault).parts)}


def check_fact(saved, marker):
    require(any(marker in text and re.search(r"(?<!\d)23\s*分", text)
                for path, text in saved.items() if path.parts[0] in {"Projects", "Decisions", "Knowledge"}),
            "missing project and 23-minute interval in the same durable note")


def environment(root, vault, host, model):
    binary = shutil.which(host)
    require(binary and Path(binary).is_absolute(), "CLI missing from PATH")
    home = root / "home"
    home.mkdir()
    # Keep the real CLI separate from the simulated parent and the temporary vault.
    bindir = root / "bin"
    bindir.mkdir()
    env = dict(HOME=str(home), PATH=f"{bindir}:{os.environ['PATH']}", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1", OBSIDIAN_ENV_FILE=str(root / "absent"),
               OBSIDIAN_VAULT_PATH=str(vault), OBSIDIAN_IDLE_SAVE_NOTIFY="0",
               OBSIDIAN_IDLE_SAVE_ENABLED="1", OBSIDIAN_IDLE_SAVE_TIMEOUT="300",
               PYTHONDONTWRITEBYTECODE="1")
    for key in ("USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "SHELL"):
        if key in os.environ:
            env[key] = os.environ[key]
    if host == "codex":
        config = root / "codex-home"
        config.mkdir()
        auth = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"
        require(auth.is_absolute() and auth.is_file(), "Codex file login required")
        (config / "auth.json").symlink_to(auth)
        env.update(CODEX_HOME=str(config), OBSIDIAN_IDLE_SAVE_CODEX_MODEL=model)
    else:
        # Restore the login home only for the CLI. Suppress user settings, hooks and plugins.
        wrapper = bindir / "claude"
        wrapper.write_text("#!/bin/sh\nexport HOME=" + shlex.quote(str(Path.home()))
                           + "\nexec " + shlex.quote(binary) + ' --safe-mode --setting-sources "" "$@"\n')
        wrapper.chmod(0o700)
        env["OBSIDIAN_IDLE_SAVE_MODEL"] = model
    return env


def run(root, host, model, case):
    kit = KITS[host]
    for name in ("hooks/obsidian_idle_save.py", "scripts/vault_writer.py",
                 "scripts/vault_checkpoint.py", "scripts/idle_save_agents.py"):
        require((kit / name).is_file() and (kit / name).read_bytes() == (ROOT / name).read_bytes(),
                f"build missing or stale: {name}")
    vault = root / "vault"
    for folder in ("Projects", "Daily", "Decisions", "Knowledge"):
        (vault / folder).mkdir(parents=True)
    env = environment(root, vault, host, model)
    subprocess.run(["git", "init", "-q"], cwd=vault, env=env, check=True)
    (vault / "_CLAUDE.md").write_text(
        "Record confirmed decisions in Projects/ in Japanese Markdown with the exact project ID, "
        "value and unit. Link from Daily/. No external operations. Do not edit Manual.md.\n")
    hook = kit / "hooks/obsidian_idle_save.py"
    cp = [sys.executable, str(kit / "scripts/vault_checkpoint.py"), "--vault", str(vault)]

    def checkpoint(*args, ok=True):
        result = subprocess.run([*cp, *args], cwd=root, env=env, capture_output=True, timeout=20)
        require(result.returncode == (0 if ok else 1) and json.loads(result.stdout)["ok"] is ok,
                f"unexpected checkpoint result: {args[0]}")

    sid = str(uuid.uuid4())
    marker = "MARBLE-" + uuid.uuid4().hex[:8].upper()
    log = root / "synthetic.jsonl"
    log.write_text("".join(transcript(host, sid, marker)), encoding="utf-8")
    prefix = "codex." if host == "codex" else ""
    offset = root / "home/.config/obsidian-second-brain/idle-save" / f"{prefix}{sid}.offset"

    def statuses():
        return [json.loads(line)["status"] for p in (vault / ".claude-runs").glob("*.jsonl")
                for line in p.read_text().splitlines() if line]

    with ExitStack() as stack:
        owner, key = start_manual(stack, root, env, hook, host, [*cp, "begin", "--label", "obsidian-save"])
        manual = vault / "Manual.md"
        manual.write_text("manual sentinel\n")
        idle, ready = worker(stack, root, vault, env, hook, host, sid, log, 0)
        await_blocked([(idle, ready)])
        require(not offset.exists() and not statuses(), "save started while manual writer held vault")
        if case == "kill":
            owner.kill()
            owner.wait(timeout=5)
        else:
            checkpoint("end", key)
        print(f"{host} {case}: waiting confirmed, running Idle Save", flush=True)
        result = idle.wait(timeout=330)
        require(result == 0 and statuses() == ["starting", "completed"],
                f"Idle Save failed or never resumed (worker={result}, statuses={statuses()})")
        require(int(offset.read_text()) == log.stat().st_size, "wrong saved byte count")
        require(manual.read_text() == "manual sentinel\n", "manual note overwritten")
        saved = notes(vault)
        check_fact(saved, marker)
        if case == "kill":
            checkpoint("end", key, ok=False)
            checkpoint("undo", key, "--apply", ok=False)
        else:
            checkpoint("undo", key, "--apply")
            saved.pop(Path("Manual.md"))
        require(notes(vault) == saved, "undo changed unrelated notes")
        # A duplicate must not reach any CLI, even with a broken offset.
        retry_env = dict(env, PATH=str(root / "empty"))
        retry, _ = worker(stack, root, vault, retry_env, hook, host, sid, log, 1)
        require(retry.wait(timeout=15) == 0 and statuses() == ["starting", "completed", "too_small"]
                and int(offset.read_text()) == log.stat().st_size and notes(vault) == saved,
                "duplicate consumed the same input or changed notes")
    print(f"PASS {host} {case}: fact, offset, undo and duplicate")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", action="store_true", help="send a synthetic transcript (billable)")
    parser.add_argument("--agent", choices=KITS, required=True)
    parser.add_argument("--case", choices=["finish", "kill"], required=True)
    parser.add_argument("--model", required=True)
    args = parser.parse_args(argv)
    if not args.live or "CI" in os.environ or "PYTEST_CURRENT_TEST" in os.environ or os.name != "posix":
        parser.error("manual POSIX execution with --live only; never run from pytest or CI")
    with tempfile.TemporaryDirectory(prefix="save-model-") as temp:
        run(Path(temp).resolve(), args.agent, args.model, args.case)


if __name__ == "__main__":
    main()
