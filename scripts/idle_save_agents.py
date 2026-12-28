# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Host-specific edges of Idle Save. Never infer a runner from transcript data."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

REPLY = {"claude": "Stop", "codex": "Stop", "gemini": "AfterAgent"}
COMPACT = {"claude": "PreCompact", "codex": "PreCompact", "gemini": "PreCompress"}
PROMPT = {"claude": "UserPromptSubmit", "codex": "UserPromptSubmit", "gemini": "BeforeAgent"}
LABEL = {"claude": "Claude Code", "codex": "Codex", "gemini": "Gemini CLI"}
_SAVE = re.compile(r"^(?:/|\$)(?:obsidian-second-brain:)?obsidian-save(?:\s|$)")


def _gemini_text(parts: object) -> str:
    # Gemini PartListUnion includes single parts and lists mixing strings and parts.
    texts = []
    for part in parts if isinstance(parts, list) else [parts]:
        if isinstance(part, str):
            texts.append(part)
        elif (isinstance(part, dict) and not part.get("thought")
              and isinstance(part.get("text"), str)):
            texts.append(part["text"])
    return "\n".join(texts)


def spoken_lines(host: str, lines: list[bytes], cwd: str) -> list[bytes]:
    """Adapt only public speech to the existing archive reader's turn format.

    Codex records a second copy in response_item alongside injected context,
    tool calls and reasoning. Read only completed speech or legacy events. Gemini stores
    Part lists: never serialize a tool response, attachment or thought.
    """
    turns: list[dict] = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if host == "codex":
            payload = row.get("payload")
            if row.get("type") != "event_msg" or not isinstance(payload, dict):
                continue
            kind = payload.get("type")
            if kind == "thread_rolled_back":
                count = payload.get("num_turns")
                if isinstance(count, int) and count > 0:
                    while turns and count:
                        if turns.pop()["type"] == "user":
                            count -= 1
                continue
            if kind == "item_completed":
                item = payload.get("item")
                if not isinstance(item, dict) or item.get("type") not in ("UserMessage", "AgentMessage"):
                    continue
                user = item["type"] == "UserMessage"
                parts = item.get("content")
                if not isinstance(parts, list):
                    continue
                text = "\n".join(
                    p["text"] for p in parts if isinstance(p, dict)
                    and p.get("type") in ("text", "Text") and isinstance(p.get("text"), str)
                )
            elif kind in ("user_message", "agent_message"):
                user = kind == "user_message"
                text = payload.get("message")
            else:
                continue
        elif host == "gemini":
            if "$rewindTo" in row:
                for i, turn in enumerate(turns):
                    if turn["uuid"] == row["$rewindTo"]:
                        del turns[i:]
                        break
                else:
                    turns.clear()
                continue
            if row.get("type") not in ("user", "gemini"):
                continue
            user = row["type"] == "user"
            content = row.get("content")
            if user:
                content = row.get("displayContent") or content
            text = _gemini_text(content)
        else:
            raise ValueError("unknown transcript format")
        if not isinstance(text, str) or not text.strip():
            continue
        stamp = row.get("timestamp")
        turns.append({
            "type": "user" if user else "assistant",
            "message": {"content": text},
            "timestamp": stamp if isinstance(stamp, str) else "",
            "cwd": cwd,
            "uuid": row.get("id") if isinstance(row.get("id"), str) else None,
        })
    for i in range(len(turns) - 1, -1, -1):
        turn = turns[i]
        if turn["type"] == "user" and _SAVE.match(turn["message"]["content"].strip()):
            # Preserve the manual-save boundary for after_last_manual_save().
            turn["message"]["content"] = "<command-name>/obsidian-save</command-name>"
            break
    return [json.dumps(t).encode() for t in turns]


def command(host: str, binary: str) -> list[str]:
    if host == "codex":
        return [binary, "--ask-for-approval", "never", "exec", "--ephemeral",
                "--sandbox", "workspace-write", "--skip-git-repo-check", "-"]
    if host == "gemini":
        return [binary, "--sandbox", "--approval-mode", "auto_edit", "-p",
                "Follow the vault instructions supplied on stdin."]
    raise ValueError("unknown idle save host")


def hooks_config(host: str, script: Path) -> dict:
    """Print a mergeable fragment. Never change user settings or grant trust."""
    if host not in ("codex", "gemini"):
        raise ValueError("Claude hooks ship with the plugin")
    parts = [sys.executable, str(script), "--agent", host]
    cmd = subprocess.list2cmdline(parts) if sys.platform == "win32" else shlex.join(parts)
    events = (REPLY[host], "SessionEnd", COMPACT[host], "SessionStart", PROMPT[host])
    groups = {}
    for event in events:
        handler = {"type": "command", "command": cmd}
        if host == "gemini":
            handler["name"] = ("obsidian-recall" if event in ("SessionStart", PROMPT[host])
                               else "obsidian-idle-save")
        groups[event] = [{"hooks": [handler]}]
    return {"hooks": groups}
