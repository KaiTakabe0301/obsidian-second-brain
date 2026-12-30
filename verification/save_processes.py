"""Local process fixtures shared by offline tests and the opt-in model check."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def child(command, env, cwd):
    with subprocess.Popen(command, env=env, cwd=cwd, stdin=subprocess.PIPE,
                          start_new_session=True) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)


def await_blocked(processes):
    deadline = time.monotonic() + 20
    for proc, ready in processes:
        while not ready.exists():
            if proc.poll() is not None:
                raise RuntimeError(f"process exited before {ready.name}")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"timed out waiting for {ready.name}")
            time.sleep(0.02)
    if any(proc.poll() is not None for proc, _ in processes):
        raise RuntimeError("unexpected exit while waiting")


# Observe actual waits without substituting a result for the owner check or skipping sleeps.
WORKER = """
import sys, time
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv.pop(1))
import obsidian_idle_save as hook
ready = Path(sys.argv.pop(1))
def observe(delay):
    ready.touch()
    time.sleep(delay)
hook.vault_writer.time = SimpleNamespace(time=time.time, sleep=observe)
sys.exit(hook.main())
"""


def worker(stack, root, vault, env, hook, host, sid, log, number):
    ready = root / f"blocked-{number}"
    command = [sys.executable, "-c", WORKER, str(hook.parent), str(ready), "--fire",
               "--agent", host, "--session", sid, "--token", "t",
               "--transcript", str(log), "--vault", str(vault)]
    return stack.enter_context(child(command, env, root)), ready


# A long-lived CLI double gives ps a real executable name, PID and start time.
HOST = """
import json, os, subprocess, sys
from pathlib import Path
command, payload, ready = json.loads(sys.argv[1])
os.environ.pop("PYTHONHOME", None)
output = subprocess.check_output(command, input=payload, text=True, timeout=10)
tmp = Path(ready + ".tmp")
tmp.write_text(output)
tmp.rename(ready)
sys.stdin.read()
"""


def codex_command(env, hook, event):
    config = json.loads(subprocess.check_output(
        [sys.executable, str(hook), "--agent", "codex", "--print-hooks"], env=env,
    ))
    command = shlex.split(config["hooks"][event][0]["hooks"][0]["command"])
    if command != [sys.executable, str(hook), "--agent", "codex"]:
        raise RuntimeError("unexpected Codex hook command")
    return command


def start_manual(stack, root, env, hook, host, begin, event="SessionStart"):
    if host == "codex":
        command = codex_command(env, hook, event)
        payload = json.dumps({"session_id": "manual", "hook_event_name": event, "prompt": "hello"})
    else:
        command = begin
        payload = ""
    ready = root / "dispatched"
    cli = shutil.copy(Path(sys.executable).resolve(), root / host)
    request = json.dumps([command, payload, str(ready)])
    host_env = dict(env, PYTHONHOME=sys.base_prefix)
    if sys.platform.startswith("linux"):
        # Relocated interpreters may use an origin-relative rpath for libpython.
        host_env["LD_LIBRARY_PATH"] = os.pathsep.join(
            [str(Path(sys.base_prefix) / "lib"), *filter(None, [env.get("LD_LIBRARY_PATH")])])
    owner = stack.enter_context(child([cli, "-S", "-c", HOST, request], host_env, root))
    await_blocked([(owner, ready)])
    if host == "codex":
        # The checkpoint process cannot discover the CLI from its own process tree.
        output = subprocess.check_output(begin, cwd=root, env=dict(env, CODEX_THREAD_ID="manual"),
                                         timeout=15)
    else:
        output = ready.read_text()
    return owner, json.loads(output)["id"]
