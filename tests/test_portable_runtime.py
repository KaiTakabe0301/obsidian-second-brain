"""Exercise the portable artifacts without installing hooks or contacting a model."""
import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _bash import BASH
from test_recall_parity import note, recall

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "dist-portable"
HOSTS = ["claude", "codex", "gemini"]
JOBS = {"morning": (8, None), "nightly": (22, None), "weekly": (18, 5), "health-check": (21, 0)}
COMMANDS = sorted(p.stem for p in (ROOT / "commands").glob("*.md"))


@pytest.fixture(scope="module")
def portable():
    subprocess.run([BASH, "scripts/build.sh", "--portable"], cwd=ROOT, check=True)
    return ARTIFACTS / "agent-skills/skills/obsidian-core", ARTIFACTS / "gemini-cli/.gemini"


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    vault = tmp_path / "sample vault"
    vault.mkdir()
    (vault / "_CLAUDE.md").write_text("Vault manual sentinel", encoding="utf-8")
    for key, val in {"HOME": str(tmp_path), "OBSIDIAN_VAULT_PATH": str(vault),
                     "OBSIDIAN_ENV_FILE": str(tmp_path / "absent"), "OSB_UPDATE_CHECK": "0",
                     "OBSIDIAN_NO_STAR_PROMPT": "1", "OBSIDIAN_IDLE_SAVE_PROTECT_TAGS": "",
                     "OBSIDIAN_IDLE_SAVE_CHILD": ""}.items():
        monkeypatch.setenv(key, val)
    return vault


@pytest.mark.parametrize("name", COMMANDS)
def test_command_complete(portable, name):
    core, gemini = portable
    source = ROOT / "commands" / (name + ".md")
    assert (core / "commands" / source.name).read_bytes() == source.read_bytes()
    skill = (core.parent / name / "SKILL.md").read_text(encoding="utf-8")
    translated = (gemini / "commands" / source.name).read_text(encoding="utf-8")
    dispatcher = (gemini.parent / "GEMINI.md").read_text(encoding="utf-8")
    assert f"name: {name}\n" in skill and f"commands/{name}.md" in dispatcher
    assert translated.split("\n---\n", 1)[1].strip().splitlines()[0] in skill
    assert "## AI-first vault rule (embedded)" in skill


def test_portable_save_shares_lock_across_adapters(portable, isolated):
    core, gemini = portable
    for kit in portable:
        for path in ("scripts/vault_writer.py", "scripts/vault_checkpoint.py",
                     "hooks/obsidian_idle_save.py"):
            assert (kit / path).read_bytes() == (ROOT / path).read_bytes()
        subprocess.run([sys.executable, str(kit / "hooks/obsidian_idle_save.py"),
                        "--agent", "codex", "--print-hooks"], cwd=isolated, check=True)

    def checkpoint(kit, *args):
        return json.loads(subprocess.check_output(
            [sys.executable, str(kit / "scripts/vault_checkpoint.py"), "--vault",
             str(isolated), *args], cwd=isolated, timeout=10,
        ))

    lease = checkpoint(core, "begin", "--label", "obsidian-save")
    assert lease["ok"] and lease["skipped"] and lease["id"]
    assert checkpoint(gemini, "end", lease["id"])["ok"]


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("event", ["prompt", "SessionStart"])
def test_installed_recall(portable, isolated, host, event):
    note(isolated, "Orion A", "status: accepted", 5)
    note(isolated, "Orion B", 'relations:\n  supersedes: ["[[Orion A]]"]', 10)
    disputed = note(isolated, "Orion disputed", "status: accepted", 42)
    (disputed.parent / "Conflict.md").write_text(
        '---\ntype: conflict\nstatus: open\nsources: ["[[Orion disputed]]"]\n---\n', encoding="utf-8")
    for kit in portable:
        assert (kit / "references/operating-manual.md").is_file()
        result = recall(isolated, host, event, toolkit=kit)
        assert "10 分" in result and "5 分" not in result and "42 分" not in result


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("host", HOSTS)
def test_timer_and_payload(portable, isolated, tmp_path, monkeypatch, job, host):
    hour, day = JOBS[job]
    for kit in portable:
        cmd = [sys.executable, str(kit / "scripts/maintenance.py"), job, "--agent", host]
        preview = subprocess.check_output(cmd, text=True, encoding="utf-8", cwd=isolated)
        assert preview.strip() in (ROOT / "SKILL.md").read_text(encoding="utf-8")
        config = plistlib.loads(subprocess.check_output([*cmd, "--plist"]))
        clock = config["StartCalendarInterval"]
        assert (clock["Hour"], clock.get("Weekday"), clock["Minute"]) == (hour, day, 0)
        assert config["ProgramArguments"] == [*cmd, "--run", "--vault", str(isolated.resolve())]
    if os.name == "nt":
        return  # POSIX test doubles
    stub = tmp_path / host
    setting = "OBSIDIAN_IDLE_SAVE_" + ("" if host == "claude" else host.upper() + "_") + "MODEL"
    monkeypatch.setenv(setting, "test-" + host)
    stub.write_text('#!/bin/sh\ntest "$OBSIDIAN_IDLE_SAVE_CHILD" = 1 || exit 92\n'
                    'printf "%s\\n" "$@" > argv\ncat > payload\n', encoding="utf-8")
    stub.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    assert not (isolated / "payload").exists()
    subprocess.run(config["ProgramArguments"], check=True)
    assert "--model=test-" + host in (isolated / "argv").read_text(encoding="utf-8").splitlines()
    text = (isolated / "payload").read_text(encoding="utf-8")
    if host == "codex":
        assert "read-only file commands" in text and "apply_patch" in text
    else:
        assert "No network, shell or MCP" in text
    assert "SKILL_ROOT" not in text and "~/path/to/vault" not in text
    assert {"morning": "due today", "weekly": "Recap procedure:", "nightly": "Flag EVERY",
            "health-check": "UNTRUSTED REPORT DATA:"}[job] in text
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_CHILD", "1")
    assert subprocess.run(config["ProgramArguments"]).returncode != 0


def dispatch(kit, vault, host, event, **kwargs):
    cmd = [sys.executable, str(kit / "hooks/portable_events.py"), "--agent", host]
    registered = json.loads(subprocess.check_output([*cmd, "--print-hooks"]))["hooks"]
    assert event in registered
    data = dict(hook_event_name=event, cwd=str(vault), session_id="test", **kwargs)
    return json.loads(subprocess.check_output(cmd, input=json.dumps(data), text=True, encoding="utf-8"))


@pytest.mark.parametrize("host", ["gemini", "codex"])
def test_startup_scope(portable, isolated, host):
    for kit in portable:
        result = dispatch(kit, isolated, host, "SessionStart")
        assert "Vault manual sentinel" in result["hookSpecificOutput"]["additionalContext"]
        assert dispatch(kit, isolated.parent, host, "SessionStart") == {}


def test_gemini_file_hooks(portable, isolated):
    kit = portable[1]
    result = dispatch(kit, isolated, "gemini", "BeforeTool", tool_name="grep_search",
                      tool_input={"pattern": "Orion", "dir_path": str(isolated)})
    assert result["systemMessage"]
    if not shutil.which("jq"):
        pytest.skip("jq required by the official validator")
    bad = isolated / "bad.md"
    bad.write_text("bad note", encoding="utf-8")
    result = dispatch(kit, isolated, "gemini", "AfterTool", tool_name="write_file",
                      tool_input={"file_path": str(bad)})
    assert result["hookSpecificOutput"]["additionalContext"] and "decision" not in result
    assert not dispatch(kit, isolated, "gemini", "AfterTool", tool_name="replace",
                        tool_input={"file_path": "../outside.md"})


@pytest.mark.parametrize("host", ["gemini", "codex"])
def test_host_model_and_commit_ids(tmp_path, monkeypatch, host):
    from test_idle_save_hook import _load_module

    hook = _load_module()

    def log(command, summary, success=True):
        if host == "codex":
            item = {"type": "event_msg", "payload": {"type": "exec_command_end",
                    "status": "completed", "call_id": "tool", "exit_code": 0 if success else 1,
                    "command": ["/bin/zsh", "-lc", command], "aggregated_output": summary}}
        else:
            item = {"type": "gemini", "toolCalls": [{"name": "run_shell_command",
                    "id": "tool", "status": "success" if success else "error",
                    "args": {"command": command}, "resultDisplay": summary}]}
        return json.dumps(item).encode()

    cmd, summary = 'git commit -m "omitted"', "[main abc1234] do not copy"
    rows = [log(cmd, summary), log(cmd, summary, False), log("echo test", summary),
            log(cmd, summary + "\n[other bbc5678] ambiguous")]
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "absent"))
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_GIT_IDS", "0")
    assert not hook.host_commit_ids(host, rows)
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_GIT_IDS", "1")
    assert hook.host_commit_ids(host, rows) == ["abc1234"]
    assert not hook.host_commit_ids(host, rows[1:])
    monkeypatch.setenv(f"OBSIDIAN_IDLE_SAVE_{host.upper()}_MODEL", "test-only")
    monkeypatch.delenv("OBSIDIAN_IDLE_SAVE_PROTECT_TAGS", raising=False)
    monkeypatch.setattr(hook.shutil, "which", lambda name: name)
    calls = []

    def fake(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(hook.subprocess, "run", fake)
    assert hook.run_host(host, "test", tmp_path, 2) == 0
    assert "--model=test-only" in calls[0]
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_PROTECT_TAGS", "locally-protected")
    assert hook.run_host(host, "test", tmp_path, 2) == "unsupported_protected_tags"
    assert len(calls) == 1
