"""Use synthetic host logs and local CLI doubles. Never start a real agent."""

import json
import os
import subprocess
import sys

import pytest
from test_idle_save_hook import HOOK_PY, SID, Box, _load_module, args_of, stdin_of


def event(kind, message):
    return {"type": "event_msg", "payload": {"type": kind, "message": message}}


def conversation(host, tag):
    if host == "codex":
        return [
            event("user_message", tag + " user"),
            event("agent_reasoning", "hidden"),
            {"type": "response_item", "payload": {"type": "function_call_output", "output": "hidden"}},
            event("agent_message", tag + " reply"),
        ]
    return [
        {"type": "user", "id": tag, "content": [{"text": tag + " user"}]},
        {"type": "gemini", "id": tag + "2", "thoughts": ["hidden"],
         "content": [{"text": "hidden", "thought": True}, {"text": tag + " reply"},
                     {"functionResponse": {"response": "hidden"}}]},
    ]


def invoke(box, host, name="SessionEnd", **extra):
    payload = {"session_id": SID, "hook_event_name": name,
               "transcript_path": str(box.transcript), "cwd": "/project folder"}
    return subprocess.run([sys.executable, str(HOOK_PY), "--agent", host],
                          input=json.dumps(payload), capture_output=True, text=True,
                          env=box.env(OBSIDIAN_IDLE_SAVE_MIN_CHARS="0", **extra), timeout=15)


@pytest.mark.skipif(os.name == "nt", reason="POSIX stub")
@pytest.mark.parametrize("host,reply", [("codex", "Stop"), ("gemini", "AfterAgent")])
def test_same_host_idle_and_end(tmp_path, host, reply):
    box = Box(tmp_path)
    (box.bin / "claude").rename(box.bin / host)
    box.add(*conversation(host, "turn-A-41d8"))
    result = invoke(box, host, reply, OBSIDIAN_IDLE_SAVE_SECONDS="1")
    assert result.returncode == 0, result.stderr
    first, = box.wait_for_calls(1)
    assert "turn-A-41d8 user" in stdin_of(first) and "turn-A-41d8 reply" in stdin_of(first)
    assert "hidden" not in first and "/project folder" in stdin_of(first)
    assert "AI-FIRST RULES:" in first and "Read the appended AI-first rules" in first
    assert "CHILD=1" in first and "CWD=" + str(box.vault) in first
    args = args_of(first)
    assert not any("turn-A-41d8" in a for a in args)
    if host == "codex":
        assert "exec" in args and "--ephemeral" in args and "workspace-write" in args
    else:
        assert "--sandbox" in args and "auto_edit" in args
    box.add(*conversation(host, "SECOND"))
    assert invoke(box, host).returncode == 0
    second = box.wait_for_calls(2)[1]
    assert "SECOND user" in second and "turn-A-41d8" not in second
    assert len([r for r in box.runs() if r["status"] == "completed"]) == 2


@pytest.mark.parametrize("host", ["codex", "gemini"])
def test_no_fallback_or_lost_retry(tmp_path, host, monkeypatch):
    import argparse

    box = Box(tmp_path)
    hook = _load_module()
    for name, value in box.env(OBSIDIAN_IDLE_SAVE_MIN_CHARS="0").items():
        if name in ("HOME", "USERPROFILE") or name.startswith("OBSIDIAN_"):
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_NOTIFY", "0")
    box.add(*conversation(host, "retry"))
    args = argparse.Namespace(session=SID, vault=str(box.vault), transcript=str(box.transcript),
                              delay=0, token="t")
    monkeypatch.setattr(hook.shutil, "which", lambda name: None)
    hook.fire(args, host)
    assert box.runs()[-1]["exit_code"] == "no_" + host
    monkeypatch.setattr(hook.shutil, "which", lambda name: name)
    calls = []

    def fake(cmd, **kw):
        calls.append(cmd[0])
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_PROTECT_TAGS", "private")
    hook.fire(args, host)
    assert not calls
    monkeypatch.delenv("OBSIDIAN_IDLE_SAVE_PROTECT_TAGS")
    hook.fire(args, host)
    hook.fire(args, host)
    assert calls == [host]


@pytest.mark.parametrize("host,reply", [("codex", "Stop"), ("gemini", "AfterAgent")])
def test_hook_routes_only_explicit_host(tmp_path, monkeypatch, host, reply):
    import shlex

    box = Box(tmp_path)
    hook = _load_module()
    for key, value in box.env().items():
        if key in ("HOME", "USERPROFILE") or key.startswith("OBSIDIAN_"):
            monkeypatch.setenv(key, value)
    monkeypatch.delenv("OBSIDIAN_IDLE_SAVE_SECONDS", raising=False)
    monkeypatch.delenv(hook.CHILD_KEY, raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    proc = subprocess.run([sys.executable, str(HOOK_PY), "--agent", host, "--print-hooks"],
                          capture_output=True, text=True, check=True)
    config = json.loads(proc.stdout)["hooks"]
    compact = "PreCompress" if host == "gemini" else "PreCompact"
    prompt = "BeforeAgent" if host == "gemini" else "UserPromptSubmit"
    assert set(config) == {reply, "SessionEnd", "SessionStart", compact, prompt}
    for entries in config.values():
        cmd = entries[0]["hooks"][0]["command"]
        if os.name != "nt":
            assert shlex.split(cmd)[1:] == [str(HOOK_PY), "--agent", host]

    calls = []
    monkeypatch.setattr(hook, "_spawn_detached", calls.append)
    payload = {"session_id": SID, "transcript_path": str(box.transcript),
               "agent": "claude", "hook_event_name": reply}
    hook.hook(payload, host)
    hook.hook(dict(payload, hook_event_name="SessionEnd"), host)
    assert [c[c.index("--delay") + 1] for c in calls] == ["300", "0"]
    assert all(c[c.index("--agent") + 1] == host for c in calls)
    hook.hook(dict(payload, transcript_path=None), host)
    hook.hook(dict(payload, session_id="../escape"), host)
    hook.hook(dict(payload, hook_event_name="AfterAgent" if host == "codex" else "Stop"), host)
    monkeypatch.setenv(hook.CHILD_KEY, "1")
    hook.hook(payload, host)
    monkeypatch.delenv(hook.CHILD_KEY)
    monkeypatch.setenv(hook.ENABLE_KEY, "0")
    hook.hook(payload, host)
    assert len(calls) == 2


@pytest.mark.parametrize("host", ["codex", "gemini"])
def test_rollback_manual_save_and_redaction(tmp_path, host):
    hook = _load_module()
    before = conversation(host, "prior")
    marker = (event("user_message", "$obsidian-second-brain:obsidian-save")
              if host == "codex" else {"type": "user", "content": "/obsidian-save"})
    rollback = ({"type": "event_msg", "payload": {"type": "thread_rolled_back", "num_turns": 1}}
                if host == "codex" else {"$rewindTo": "undo"})
    key = "sk-ant-" + "a1B2c3D4e5" * 4
    rows = [*before, marker, *conversation(host, "undo"), rollback,
            *conversation(host, "keep"), *conversation(host, key), None, {"type": []}]
    lines = [json.dumps(row).encode() for row in rows] + [b"{"]
    adapted = hook.agents.spoken_lines(host, lines, "project")
    text, info, _ = hook.excerpt(hook.after_last_manual_save(adapted), tmp_path / "test")
    assert "keep user" in text and "keep reply" in text
    assert all(x not in text for x in ("hidden", "prior", "undo"))
    assert key not in text and "[REDACTED:api-key]" in text
    assert info["cwd"] == "project"


def test_distinct_offsets_shared_lock():
    hook = _load_module()
    assert hook.state_key("claude", SID) == SID
    assert len({hook.state_key(h, SID) for h in hook.agents.REPLY}) == 3


def test_gemini_parts_do_not_drop_plain_strings_or_expose_expansion():
    hook = _load_module()
    rows = [
        {"type": "user", "content": [{"text": "hidden expansion"}],
         "displayContent": ["first", {"text": "second"}]},
        {"type": "gemini", "content": {"text": "reply"}},
    ]
    converted = hook.agents.spoken_lines("gemini", [json.dumps(r).encode() for r in rows], "")
    assert [json.loads(line)["message"]["content"] for line in converted] == ["first\nsecond", "reply"]


@pytest.mark.parametrize("host", ["codex", "gemini"])
def test_child_failures_preserve_turns(tmp_path, host, monkeypatch):
    import argparse

    box = Box(tmp_path)
    hook = _load_module()
    monkeypatch.setenv("HOME", str(box.home))
    monkeypatch.setenv("USERPROFILE", str(box.home))
    monkeypatch.setenv("OBSIDIAN_ENV_FILE", str(tmp_path / "absent"))
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_MIN_CHARS", "0")
    monkeypatch.delenv("OBSIDIAN_IDLE_SAVE_PROTECT_TAGS", raising=False)
    monkeypatch.setenv("OBSIDIAN_IDLE_SAVE_NOTIFY", "0")
    monkeypatch.setattr(hook.shutil, "which", lambda name: name)
    box.add(*conversation(host, "retry"))
    args = argparse.Namespace(session=SID, vault=str(box.vault), transcript=str(box.transcript),
                              delay=0, token="t")
    prompts = []

    def fake(cmd, **kw):
        prompts.append(kw["input"])
        if len(prompts) == 1:
            raise subprocess.TimeoutExpired(cmd, 3)
        return subprocess.CompletedProcess(cmd, 7 if len(prompts) == 2 else 0)

    monkeypatch.setattr(subprocess, "run", fake)
    for result in ("timeout", 7, 0):
        hook.fire(args, host)
        assert box.runs()[-1]["exit_code"] == result
    hook.fire(args, host)
    assert len(prompts) == 3 and all("retry user" in prompt for prompt in prompts)


def completed(kind, value):
    content = [{"type": "text" if kind == "UserMessage" else "Text", "text": value},
               {"type": "Image", "text": "hidden"}]
    return {"type": "event_msg", "payload": {"type": "item_completed",
            "item": {"type": kind, "content": content}}}


def test_modern_codex_only_reads_public_messages():
    hook = _load_module()
    rows = [completed("UserMessage", "remove"), completed("AgentMessage", "remove"),
            {"type": "event_msg", "payload": {"type": "thread_rolled_back", "num_turns": 1}},
            completed("UserMessage", "question"), completed("Reasoning", "hidden"),
            completed("CommandExecution", "hidden"), completed("AgentMessage", "answer"),
            {"type": "response_item", "payload": {"type": "message", "content": "hidden"}},
            {"type": "event_msg", "payload": {"type": "item_completed", "item": []}}]
    lines = hook.agents.spoken_lines("codex", [json.dumps(r).encode() for r in rows], "")
    assert [json.loads(line)["message"]["content"] for line in lines] == ["question", "answer"]
    assert hook._short_update([{"role": "user", "text": "SQLite に決定。"}], False)
    assert not hook._short_update([{"role": "user", "text": "SQLite にする？"}], False)


@pytest.mark.skipif(os.name == "nt", reason="POSIX stub")
@pytest.mark.parametrize("host", ["codex", "gemini", "claude"])
def test_compaction_and_continuation(tmp_path, host):
    box = Box(tmp_path)
    if host != "claude":
        (box.bin / "claude").rename(box.bin / host)
    rows = {
        "codex": [completed("UserMessage", "first request"), completed("AgentMessage", "late reply")],
        "gemini": conversation(host, "sample"),
        "claude": [{"type": "user", "message": {"content": "first request"}},
                   {"type": "assistant", "message": {"content": "late reply"}}],
    }[host]
    box.add(rows[0])
    event_name = "PreCompress" if host == "gemini" else "PreCompact"
    payload = {"session_id": SID, "hook_event_name": event_name, "transcript_path": str(box.transcript)}
    subprocess.run([sys.executable, str(HOOK_PY), "--agent", host],
                   input=json.dumps(payload), text=True, check=True, capture_output=True,
                   env=box.env(OBSIDIAN_IDLE_SAVE_NOTIFY="0"))
    first, = box.wait_for_calls(1)
    assert box.runs()[0]["trigger"] == "compact"
    box.add(rows[1])
    assert invoke(box, host, OBSIDIAN_IDLE_SAVE_NOTIFY="0").returncode == 0
    _, second = box.wait_for_calls(2)
    assert "reply" in stdin_of(second)
    assert ("sample user" if host == "gemini" else "first request") not in stdin_of(second)


@pytest.mark.parametrize("host", ["codex", "gemini", "claude"])
def test_memory_context(tmp_path, host):
    box = Box(tmp_path)
    (box.vault / "_CLAUDE.md").touch()
    for name in ["Projects", "raw", "Finances", "Health", "Projects/.hidden"]:
        (box.vault / name).mkdir()
        (box.vault / name / "Orion.md").write_text(
            "保存方針を決定" if name == "Projects" else "hidden", encoding="utf-8")
    (box.vault / "Projects/Orion-2.md").write_text("tags: [private]\nhidden")
    if os.name != "nt":
        (box.vault / "Projects/Orion-link.md").symlink_to(box.vault / "raw/Orion.md")

    def query(event, prompt="", **env):
        payload = {"hook_event_name": event, "cwd": "/repo/orion", "prompt": prompt}
        proc = subprocess.run([sys.executable, str(HOOK_PY), "--agent", host],
                              input=json.dumps(payload), text=True, capture_output=True, check=True,
                              env=box.env(**{"OBSIDIAN_RECALL_ENABLED": "1", **env}))
        if host == "gemini":
            assert proc.stdout
        return json.loads(proc.stdout or "{}").get("hookSpecificOutput", {})

    prompt = "BeforeAgent" if host == "gemini" else "UserPromptSubmit"
    for output in (query("SessionStart"), query(prompt, "保存方針を教えて")):
        brief = output["additionalContext"]
        assert "保存方針" in brief and "hidden" not in brief and len(brief) <= 900
        assert ("hookEventName" in output) == (host != "gemini")
    assert not query(prompt, "unrelated")
    assert not query(prompt, "Orion", OBSIDIAN_IDLE_SAVE_CHILD="1")
    assert not query("SessionStart", OBSIDIAN_RECALL_ENABLED="0")
    assert not query("SessionStart", OBSIDIAN_IDLE_SAVE_PROTECT_TAGS="protected")
    assert not box.state.exists()
