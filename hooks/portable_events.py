# SPDX-FileCopyrightText: 2026 Eugeniu Ghelbur and contributors
# SPDX-License-Identifier: MIT
# Author: Eugeniu Ghelbur (AI Automation Engineer working on agent memory), https://github.com/eugeniughelbur/obsidian-second-brain
# Questions or consulting: e.ghelbur@gmail.com | https://www.linkedin.com/in/eugeniu-ghelbur/ | More: https://theaioperator.io | https://x.com/eugeniu_ghelbur
"""Adapt opt-in session and Gemini events to the shipped upstream handlers."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HOOKS = Path(__file__).resolve().parent
sys.path.insert(0, str(HOOKS.parent / "scripts"))
import osb_env  # noqa: E402

SEARCH = {"grep_search": "Grep", "search_file_content": "Grep",
          "glob": "Glob", "run_shell_command": "Bash"}
WRITE = ("write_file", "replace", "edit_file")


def config(host: str) -> dict:
    args = [sys.executable, str(Path(__file__).resolve()), "--agent", host]
    cmd = subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
    if host == "codex":
        return {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": cmd}]}]}}
    hooks = {}
    for event, names in [("SessionStart", ()), ("BeforeTool", SEARCH), ("AfterTool", WRITE)]:
        group = {"hooks": [{"type": "command", "command": cmd, "name": "osb-" + event}]}
        if names:
            group["matcher"] = "^(" + "|".join(names) + ")$"
        hooks[event] = [group]
    return {"hooks": hooks}


def dispatch(host: str, payload: dict) -> dict:
    event = payload.get("hook_event_name")
    vault = osb_env.vault_path()
    if not vault or os.environ.get("OBSIDIAN_IDLE_SAVE_CHILD"):
        return {}
    tool = payload.get("tool_name")
    data = payload.get("tool_input", {})
    if not isinstance(data, dict):
        return {}
    if event == "SessionStart":
        cwd = payload.get("cwd")
        if not cwd or not Path(cwd).resolve().is_relative_to(Path(vault).expanduser().resolve()):
            return {}
        command = [sys.executable, str(HOOKS / "load_vault_context.py")]
        clean = {"cwd": cwd}
    elif host == "gemini" and event == "BeforeTool" and tool in SEARCH:
        command = [sys.executable, str(HOOKS / "vault_first_nudge.py")]
        clean = {**payload, "tool_name": SEARCH[tool],
                 "tool_input": {**data, "path": data.get("dir_path", data.get("path"))}}
    elif host == "gemini" and event == "AfterTool" and tool in WRITE:
        filename = data.get("file_path") or data.get("path")
        if not filename or not shutil.which("bash"):
            return {}
        target = Path(payload.get("cwd") or Path.cwd()) / filename
        if not target.resolve().is_relative_to(Path(vault).expanduser().resolve()):
            return {}
        command = [shutil.which("bash"), str(HOOKS / "validate-ai-first.sh")]
        clean = {"tool_name": "Write", "tool_input": {"file_path": str(target.resolve())}}
    else:
        return {}
    proc = subprocess.run(command, input=json.dumps(clean), text=True, capture_output=True,
                          timeout=10, check=True)
    body = json.loads(proc.stdout or "{}").get("hookSpecificOutput", {}).get("additionalContext")
    if not body:
        return {}
    if host == "gemini" and event == "BeforeTool":
        return {"systemMessage": body}
    output = {"additionalContext": body}
    if host == "codex":
        output["hookEventName"] = event
    return {"hookSpecificOutput": output}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--agent", choices=["gemini", "codex"], required=True)
    p.add_argument("--print-hooks", action="store_true")
    args = p.parse_args()
    if args.print_hooks:
        print(json.dumps(config(args.agent), indent=2))
        return
    try:
        result = dispatch(args.agent, json.load(sys.stdin))
    except (OSError, TypeError, AttributeError, ValueError, subprocess.SubprocessError):
        result = {}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
